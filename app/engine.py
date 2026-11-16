"""Headless inspection engine.

Ported from the desktop Prepress Inspector (the Qt layer removed, algorithms kept):
file loading / PDF rasterisation, barcode detection + heuristic grading, ORB / SIFT /
ECC / manual alignment, difference frames and GIF / MP4 / PNG export.

Added for the web version: OpenCV barcode fallback when zbar is absent, GS1
check-digit validation, clustered "smart difference regions", heatmaps.

NOTE: barcode quality numbers are pragmatic heuristics - NOT ISO/IEC 15415/15416 grades.
"""
import io
import json
import math
import os
import shutil
import subprocess
import zipfile
from typing import List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

try:
    from pyzbar import pyzbar as _pyzbar
    HAS_PYZBAR = True
except Exception:
    HAS_PYZBAR = False
try:
    import pymupdf as fitz
    HAS_FITZ = True
except Exception:
    try:
        import fitz
        HAS_FITZ = True
    except Exception:
        HAS_FITZ = False

GHOSTSCRIPT = next((p for p in (shutil.which(n) for n in (
    os.environ.get("PREPRESS_GS") or "gs", "gs", "gsc", "gswin64c", "ghostscript")) if p), None)
HAS_SIFT = hasattr(cv2, "SIFT_create")
Image.MAX_IMAGE_PIXELS = 250_000_000     # decompression-bomb guard


def capabilities() -> dict:
    return {"barcode_engine": "zbar" if HAS_PYZBAR else "opencv",
            "pdf": HAS_FITZ, "overprint": bool(GHOSTSCRIPT),
            "ghostscript": bool(GHOSTSCRIPT), "sift": HAS_SIFT}


# ===========================================================================
#  Small utilities
# ===========================================================================
def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def to_gray(img):
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def resize_max(img, max_side: int):
    h, w = img.shape[:2]
    longest = max(h, w)
    if longest <= max_side:
        return img, 1.0
    s = max_side / float(longest)
    return cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA), s


def decode_image(data: bytes) -> Optional[np.ndarray]:
    """Decode uploaded bytes to BGR. OpenCV first, Pillow fallback (CMYK TIFF, etc.)."""
    try:
        img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is not None and img.size:
            return img
    except Exception:
        pass
    try:
        pil = Image.open(io.BytesIO(data)).convert("RGB")
        return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
    except Exception:
        return None


def imread(path) -> Optional[np.ndarray]:
    try:
        return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None


def imwrite(path, img, quality: int = 90):
    ext = os.path.splitext(str(path))[1].lower()
    params = [cv2.IMWRITE_JPEG_QUALITY, quality] if ext in (".jpg", ".jpeg") else \
        [cv2.IMWRITE_PNG_COMPRESSION, 3]
    ok, buf = cv2.imencode(ext, img, params)
    if not ok:
        raise RuntimeError("image encode failed")
    buf.tofile(str(path))


# ===========================================================================
#  PDF rasterisation
# ===========================================================================
def render_pdf(pdf_path, out_dir, prefix: str, dpi: int = 200, overprint: bool = False,
               max_pages: int = 40) -> Tuple[List[str], bool]:
    """Rasterise each page to PNG. Returns (file names, overprint_applied).

    Overprint simulation is only possible through Ghostscript; without it (or on
    failure) pages fall back to the standard knockout rendering via PyMuPDF."""
    if overprint and GHOSTSCRIPT:
        try:
            pattern = os.path.join(str(out_dir), prefix + "_p%03d.png")
            subprocess.run(
                [GHOSTSCRIPT, "-q", "-dBATCH", "-dNOPAUSE", "-dSAFER", "-sDEVICE=png16m",
                 "-sOverprint=simulate", "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4",
                 f"-dLastPage={max_pages}", f"-r{int(dpi)}", "-sOutputFile=" + pattern,
                 str(pdf_path)],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
            names, i = [], 1
            while os.path.exists(pattern % i):
                names.append(os.path.basename(pattern % i))
                i += 1
            if names:
                return names, True
        except Exception:
            pass
    if not HAS_FITZ:
        raise RuntimeError("No PDF backend available on the server")
    names = []
    doc = fitz.open(str(pdf_path))
    try:
        if doc.needs_pass:
            raise RuntimeError("PDF is password protected")
        mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            name = f"{prefix}_p{i + 1:03d}.png"
            page.get_pixmap(matrix=mat, alpha=False).save(os.path.join(str(out_dir), name))
            names.append(name)
    finally:
        doc.close()
    if not names:
        raise RuntimeError("PDF has no pages")
    return names, False


# ===========================================================================
#  Barcodes
# ===========================================================================
def gs1_check(sym_type: str, data: str) -> Optional[dict]:
    """Validate the mod-10 check digit of GTIN-style symbols (EAN/UPC/ITF-14)."""
    t = sym_type.upper().replace("-", "").replace("_", "")
    if not data.isdigit():
        return None
    if not ((t in ("EAN13", "ISBN13") and len(data) == 13) or (t == "EAN8" and len(data) == 8)
            or (t == "UPCA" and len(data) == 12) or (t in ("I25", "ITF", "ITF14") and len(data) == 14)):
        return None
    body = data[:-1]
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    expected = (10 - total % 10) % 10
    return {"valid": expected == int(data[-1]), "expected": expected}


def _data_kind(data: str) -> str:
    low = data.lower()
    if low.startswith(("http://", "https://", "www.")):
        return "URL"
    if data.isdigit():
        return "Numeric"
    if data.startswith("]") or "\x1d" in data or data.startswith("(01)"):
        return "GS1"
    return "Text"


def _grade(gray, x, y, w, h) -> dict:
    H, W = gray.shape[:2]
    x0, y0 = clamp(x, 0, W - 1), clamp(y, 0, H - 1)
    x1, y1 = clamp(x + w, 1, W), clamp(y + h, 1, H)
    region = gray[y0:y1, x0:x1]
    if region.size == 0:
        return {"contrast": 0, "quiet_zone": 0, "decodability": 0, "edge_sharpness": 0}
    # Symbol contrast: spread between light & dark elements (percentiles avoid outliers).
    p5, p95 = np.percentile(region, 5), np.percentile(region, 95)
    contrast = clamp((p95 - p5) / 255.0 * 100.0 * 1.15, 0, 100)
    # Quiet zone: light & uniform margin around the symbol.
    margin = int(clamp(0.18 * min(w, h), 8, 60))
    ex0, ey0 = clamp(x0 - margin, 0, W - 1), clamp(y0 - margin, 0, H - 1)
    ex1, ey1 = clamp(x1 + margin, 1, W), clamp(y1 + margin, 1, H)
    outer = gray[ey0:ey1, ex0:ex1].astype(np.float32).copy()
    outer[y0 - ey0:y0 - ey0 + region.shape[0], x0 - ex0:x0 - ex0 + region.shape[1]] = np.nan
    border = outer[~np.isnan(outer)]
    if border.size:
        brightness = float(border.mean()) / 255.0
        uniformity = 1.0 - clamp(float(border.std()) / 110.0, 0, 1)
        lighter = clamp((float(border.mean()) - p5) / 160.0, 0, 1)
        quiet = clamp((0.45 * brightness + 0.30 * uniformity + 0.25 * lighter) * 100.0, 0, 100)
    else:
        quiet = 50.0
    # Edge sharpness: normalised Laplacian variance.
    edge = clamp(math.tanh(float(cv2.Laplacian(region, cv2.CV_64F).var()) / 600.0) * 100.0, 0, 100)
    # Decodability proxy: it decoded, so start from a solid base.
    decode = clamp(55 + 0.25 * contrast + 0.20 * edge, 0, 100)
    return {"contrast": round(float(contrast), 1), "quiet_zone": round(float(quiet), 1),
            "decodability": round(float(decode), 1), "edge_sharpness": round(float(edge), 1)}


def _detect_symbols(gray) -> list:
    """Returns [(type, data, (x,y,w,h), polygon)] using zbar, else OpenCV detectors."""
    found = []
    if HAS_PYZBAR:
        try:
            syms = _pyzbar.decode(gray)
            if not syms:   # retry with contrast normalisation - helps faint scans
                syms = _pyzbar.decode(cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX))
            for s in syms:
                try:
                    data = s.data.decode("utf-8", errors="replace")
                except Exception:
                    data = str(s.data)
                found.append((s.type, data, (s.rect.left, s.rect.top, s.rect.width, s.rect.height),
                              [(int(p.x), int(p.y)) for p in (s.polygon or [])]))
        except Exception:
            pass
        if found:
            return found

    def _add(kind, data, pts):
        pts = np.array(pts, dtype=np.float32).reshape(-1, 2)
        x, y, w, h = cv2.boundingRect(pts)
        found.append((kind, data, (int(x), int(y), int(w), int(h)),
                      [(int(a), int(b)) for a, b in pts]))
    try:
        ok, infos, pts, _ = cv2.QRCodeDetector().detectAndDecodeMulti(gray)
        if ok:
            for d, p in zip(infos, pts):
                if d:
                    _add("QRCODE", d, p)
    except Exception:
        pass
    try:
        res = cv2.barcode.BarcodeDetector().detectAndDecodeWithType(gray)
        ok, infos, types, pts = res[:4]
        if ok:
            for d, t, p in zip(infos, types, pts):
                if d:
                    _add(str(t).replace("_", ""), d, p)
    except Exception:
        pass
    return found


def scan_barcodes(img_bgr, validate: bool = True) -> List[dict]:
    gray = to_gray(img_bgr)
    out = []
    for sym_type, data, (x, y, w, h), poly in _detect_symbols(gray):
        m = _grade(gray, x, y, w, h)
        quality = int(clamp(round(0.30 * m["contrast"] + 0.20 * m["quiet_zone"] +
                                  0.30 * m["decodability"] + 0.20 * m["edge_sharpness"]), 0, 100))
        note = ""
        if m["contrast"] < 50:
            note = "Low contrast"
        elif m["quiet_zone"] < 50:
            note = "Tight/dirty quiet zone"
        elif m["edge_sharpness"] < 45:
            note = "Soft / blurred edges"
        check = gs1_check(sym_type, data) if validate else None
        if check and not check["valid"]:
            note = f"Check digit invalid (expected {check['expected']})"
        severity = "good" if quality >= 75 else "warn" if quality >= 55 else "bad"
        if check and not check["valid"]:
            severity = "bad"
        out.append({"type": sym_type, "data": data, "rect": [x, y, w, h], "polygon": poly,
                    "quality": quality, "metrics": m, "note": note, "severity": severity,
                    "check": check, "kind": _data_kind(data)})
    return out


# ===========================================================================
#  Alignment
# ===========================================================================
class Candidate:
    def __init__(self, name, matrix, score, inliers=0):
        self.name, self.matrix, self.score, self.inliers = name, np.asarray(matrix, dtype=np.float64), float(score), int(inliers)

    def to_dict(self):
        return {"name": self.name, "matrix": self.matrix.tolist(),
                "score": round(self.score, 3), "inliers": self.inliers}


def warp(sample, H, reference):
    h, w = reference.shape[:2]
    return cv2.warpPerspective(sample, np.asarray(H, dtype=np.float64), (w, h), flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))


def identity_matrix(reference, sample):
    """'No transform' = plain resize of the sample onto the reference canvas."""
    return np.diag([reference.shape[1] / sample.shape[1], reference.shape[0] / sample.shape[0], 1.0])


def score_of(reference, warped) -> float:
    a = to_gray(reference).astype(np.float32)
    b = to_gray(warped).astype(np.float32)
    return float(np.mean(np.abs(a - b)))


def difference_overlay(reference, warped):
    """Red-overlay difference visual on a dim grayscale base."""
    a, b = to_gray(reference), to_gray(warped)
    if a.shape != b.shape:
        b = cv2.resize(b, (a.shape[1], a.shape[0]))
    base = cv2.cvtColor((a * 0.45).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    base[cv2.absdiff(a, b) > 28] = (40, 40, 235)
    return base


def heatmap(reference, warped):
    a, b = to_gray(reference), to_gray(warped)
    diff = cv2.GaussianBlur(cv2.absdiff(a, b), (0, 0), 1.5)
    heat = cv2.applyColorMap(cv2.convertScaleAbs(diff, alpha=3.0), cv2.COLORMAP_INFERNO)
    base = cv2.cvtColor((a * 0.55 + 60).clip(0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    mask = diff > 8
    base[mask] = heat[mask]
    return base


def tolerant_diff(a, b, r: int = 3):
    """Absolute difference that forgives +-1px misregistration: each pixel is compared
    with the min/max of the other image's 3x3 neighbourhood (both directions), so edge
    slivers left by resampling vanish while genuinely new or missing content stays."""
    k = np.ones((r, r), np.uint8)
    a16, b16 = a.astype(np.int16), b.astype(np.int16)
    d1 = np.maximum(a16 - cv2.dilate(b, k).astype(np.int16), cv2.erode(b, k).astype(np.int16) - a16)
    d2 = np.maximum(b16 - cv2.dilate(a, k).astype(np.int16), cv2.erode(a, k).astype(np.int16) - b16)
    return np.clip(np.maximum(d1, d2), 0, 255).astype(np.uint8)


def diff_analysis(reference, warped, max_regions: int = 40) -> dict:
    """Cluster changed pixels into ranked bounding boxes so reviewers jump straight to
    what changed instead of hunting through a blink animation."""
    a, b = to_gray(reference), to_gray(warped)
    diff = tolerant_diff(a, b)
    mask = (diff > 40).astype(np.uint8)
    changed_pct = float(mask.mean() * 100.0)
    k = max(5, int(round(max(a.shape) / 60))) | 1          # merge letters/strokes of one edit
    merged = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(merged, 8)
    min_px = max(20.0, a.size * 3e-5)
    regions = []
    for i in range(1, n):
        x, y, w, h, _area = (int(v) for v in stats[i])
        sel = (labels[y:y + h, x:x + w] == i) & (mask[y:y + h, x:x + w] > 0)
        px = int(sel.sum())
        if px < min_px:
            continue
        pad = 4
        x0, y0 = max(0, x - pad), max(0, y - pad)
        area_pct = px / a.size * 100.0
        sev = "major" if area_pct >= 0.2 else "moderate" if area_pct >= 0.02 else "minor"
        regions.append({"x": x0, "y": y0, "w": min(a.shape[1] - x0, w + 2 * pad),
                        "h": min(a.shape[0] - y0, h + 2 * pad), "area_pct": round(area_pct, 3),
                        "intensity": round(float(diff[y:y + h, x:x + w][sel].mean()), 1), "severity": sev})
    regions.sort(key=lambda r: -r["area_pct"])
    return {"changed_pct": round(changed_pct, 3), "region_count": len(regions),
            "regions": regions[:max_regions]}


class Aligner:
    """Produces several candidate alignments of `sample` onto `reference`."""
    WORK_MAX = 1400

    def __init__(self):
        self._sift = None
        if HAS_SIFT:
            try:
                self._sift = cv2.SIFT_create(nfeatures=4000)
            except Exception:
                self._sift = None

    def candidates(self, reference, sample, method: str) -> List[Candidate]:
        if method == "sift":
            cands = self._feature_candidates(reference, sample, use_sift=True)
        elif method == "ecc":
            cands = self._ecc_candidates(reference, sample)
        else:
            cands = self._feature_candidates(reference, sample, use_sift=False)
            cands += self._ecc_candidates(reference, sample, limit=1)
        raw = self._identity(reference, sample)
        if not any(c.name == raw.name for c in cands):
            cands.append(raw)                       # always offer "do nothing" as a baseline
        cands.sort(key=lambda c: c.score)
        return cands[:4]

    def from_points(self, reference, sample, ref_pts, smp_pts) -> Optional[Candidate]:
        src = np.float32(smp_pts).reshape(-1, 1, 2)
        dst = np.float32(ref_pts).reshape(-1, 1, 2)
        if len(ref_pts) == 4:
            H, inl = cv2.getPerspectiveTransform(np.float32(smp_pts), np.float32(ref_pts)), 4
        else:
            H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
            inl = int(mask.sum()) if mask is not None else 0
        if H is None or not np.all(np.isfinite(H)):
            return None
        return Candidate("Manual points", H, score_of(reference, warp(sample, H, reference)), inl)

    def _feature_candidates(self, reference, sample, use_sift):
        ref_w, sca_r = resize_max(reference, self.WORK_MAX)
        smp_w, sca_s = resize_max(sample, self.WORK_MAX)
        gref, gsmp = to_gray(ref_w), to_gray(smp_w)
        if use_sift and self._sift is not None:
            det, norm, label = self._sift, cv2.NORM_L2, "SIFT"
        else:
            det, norm, label = cv2.ORB_create(nfeatures=4000), cv2.NORM_HAMMING, "ORB"
        k1, d1 = det.detectAndCompute(gref, None)
        k2, d2 = det.detectAndCompute(gsmp, None)
        out = []
        if d1 is None or d2 is None or len(k1) < 4 or len(k2) < 4:
            return out
        try:   # Candidate 1: kNN + Lowe ratio test
            knn = cv2.BFMatcher(norm).knnMatch(d2, d1, k=2)
            good = [p[0] for p in knn if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
            c = self._homography_from(good, k2, k1, sca_s, sca_r, reference, sample, f"{label} ratio-test")
            if c:
                out.append(c)
        except Exception:
            pass
        try:   # Candidate 2: cross-check (symmetric best match)
            matches = sorted(cv2.BFMatcher(norm, crossCheck=True).match(d2, d1), key=lambda m: m.distance)
            matches = matches[:max(30, int(0.4 * len(matches)))]
            c = self._homography_from(matches, k2, k1, sca_s, sca_r, reference, sample, f"{label} cross-check")
            if c:
                out.append(c)
        except Exception:
            pass
        return out

    def _homography_from(self, matches, k_src, k_dst, sca_src, sca_dst, reference, sample, name):
        if matches is None or len(matches) < 4:
            return None
        src = np.float32([k_src[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2) / sca_src
        dst = np.float32([k_dst[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2) / sca_dst
        H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
        if H is None:
            return None
        inliers = int(mask.sum()) if mask is not None else 0
        if inliers < 4:
            return None
        return Candidate(f"{name} ({inliers} inliers)", H,
                         score_of(reference, warp(sample, H, reference)), inliers)

    # -- ECC / edge registration ----------------------------------------
    @staticmethod
    def _ecc_prep_gray(g):
        """Edge/gradient field with smooth basins: print artwork is piecewise-constant,
        so raw intensity is a poor ECC surface; blurred edges give smooth ridges."""
        g = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 1.0)
        mag = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
        mag = cv2.GaussianBlur(mag, (0, 0), 2.0)
        mn, mx = float(mag.min()), float(mag.max())
        return np.zeros_like(mag) if mx - mn < 1e-6 else (mag - mn) / (mx - mn)

    @staticmethod
    def _to3(warp_m, mode):
        return warp_m.astype(np.float64) if mode == cv2.MOTION_HOMOGRAPHY else \
            np.vstack([warp_m.astype(np.float64), [0, 0, 1]])

    @classmethod
    def _rescale_warp(cls, warp_m, mode, r):
        M2 = np.diag([r, r, 1.0]) @ cls._to3(warp_m, mode) @ np.diag([1.0 / r, 1.0 / r, 1.0])
        return (M2 if mode == cv2.MOTION_HOMOGRAPHY else M2[:2, :]).astype(np.float32)

    @classmethod
    def _pyramid_ecc(cls, ref_gray, smp_gray, mode, levels=4):
        """Coarse-to-fine ECC: the coarse level widens the capture range, each finer
        level is warm-started from the previous estimate."""
        longest = max(ref_gray.shape[:2])
        scales = [1.0 / (2 ** i) for i in range(levels - 1, -1, -1) if longest / (2 ** i) >= 48 or i == 0]
        warp_m = np.eye(3 if mode == cv2.MOTION_HOMOGRAPHY else 2, 3, dtype=np.float32)
        prev_s, got = None, False
        for s in scales:
            if prev_s is not None:
                warp_m = cls._rescale_warp(warp_m, mode, s / prev_s)
            rs = cv2.resize(ref_gray, (0, 0), fx=s, fy=s) if s != 1.0 else ref_gray
            ss = cv2.resize(smp_gray, (0, 0), fx=s, fy=s) if s != 1.0 else smp_gray
            crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 300, 1e-6)
            try:
                try:
                    _, warp_m = cv2.findTransformECC(cls._ecc_prep_gray(rs), cls._ecc_prep_gray(ss),
                                                     warp_m, mode, crit, None, 5)
                except TypeError:
                    _, warp_m = cv2.findTransformECC(cls._ecc_prep_gray(rs), cls._ecc_prep_gray(ss),
                                                     warp_m, mode, crit)
                got = True
            except cv2.error:
                if not got:
                    return None
                break
            prev_s = s
        return warp_m if got else None

    def _ecc_candidates(self, reference, sample, limit=2):
        ref_w, sca = resize_max(reference, 900)
        smp_w = cv2.resize(sample, (ref_w.shape[1], ref_w.shape[0]), interpolation=cv2.INTER_AREA)
        ref_gray, smp_gray = to_gray(ref_w).astype(np.float32), to_gray(smp_w).astype(np.float32)
        out = []
        for name, mode in [("Edge align (homography)", cv2.MOTION_HOMOGRAPHY),
                           ("Edge align (affine)", cv2.MOTION_AFFINE)][:limit]:
            try:
                w_m = self._pyramid_ecc(ref_gray, smp_gray, mode)
                if w_m is None:
                    continue
                # ECC returns reference->sample; invert, then lift working-res -> full-res.
                M = np.linalg.inv(self._to3(w_m, mode))
                Sref = np.diag([sca, sca, 1.0])
                Ssmp = np.diag([smp_w.shape[1] / sample.shape[1], smp_w.shape[0] / sample.shape[0], 1.0])
                H = np.linalg.inv(Sref) @ M @ Ssmp
                if not np.all(np.isfinite(H)):
                    continue
                out.append(Candidate(name, H, score_of(reference, warp(sample, H, reference))))
            except Exception:
                continue
        # Divergence guard: never return a transform worse than doing nothing.
        ident = self._identity(reference, sample)
        kept = [c for c in out if c.score <= ident.score + 1e-6]
        return kept if kept else [ident]

    def _identity(self, reference, sample):
        H = identity_matrix(reference, sample)
        return Candidate("No transform (raw)", H, score_of(reference, warp(sample, H, reference)))


# ===========================================================================
#  Export
# ===========================================================================
def burn_annotations(frame, annotations, fx: float = 1.0, fy: float = 1.0):
    if not annotations:
        return frame
    out = frame.copy()
    for a in annotations:
        try:
            x, y, w, h = int(a["x"] * fx), int(a["y"] * fy), int(a["w"] * fx), int(a["h"] * fy)
            c = str(a.get("color", "#ff0000")).lstrip("#")
            r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
            cv2.rectangle(out, (x, y), (x + w, y + h), (b, g, r), max(1, int(round(float(a.get("width", 3)) * fx))))
        except Exception:
            continue
    return out


def export_gif(frames, path, fps: float = 1.0):
    pil = [Image.fromarray(cv2.cvtColor(f, cv2.COLOR_BGR2RGB)) for f in frames]
    pil[0].save(path, save_all=True, append_images=pil[1:], duration=int(1000.0 / max(0.1, fps)),
                loop=0, disposal=2)


def export_mp4(frames, path, fps: float = 1.0):
    """H.264 via ffmpeg when present (plays in browsers), otherwise OpenCV's mp4v."""
    h, w = frames[0].shape[:2]
    w, h = w - w % 2, h - h % 2
    frames = [cv2.resize(f, (w, h)) if f.shape[:2] != (h, w) else f for f in frames]
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            p = subprocess.Popen(
                [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                 "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-r", str(max(10, fps)), "-movflags", "+faststart", str(path)],
                stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            for _ in range(2):                       # two loops so short stacks are watchable
                for f in frames:
                    p.stdin.write(np.ascontiguousarray(f).tobytes())
            p.stdin.close()
            if p.wait(timeout=300) == 0 and os.path.getsize(path) > 0:
                return
        except Exception:
            pass
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), max(1.0, fps), (w, h))
    if not vw.isOpened():
        raise RuntimeError("MP4 export failed (no working encoder on the server)")
    for f in frames:
        vw.write(f)
    vw.release()
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        raise RuntimeError("MP4 export failed")


def export_png_zip(frames, path, names=None, metadata=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for i, f in enumerate(frames):
            ok, buf = cv2.imencode(".png", f)
            z.writestr(names[i] if names else f"frame_{i + 1:04d}.png", buf.tobytes())
        if metadata:
            z.writestr("metadata.json", json.dumps(metadata, indent=2))
