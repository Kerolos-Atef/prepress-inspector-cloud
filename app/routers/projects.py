"""Inspection workspace API: projects, files, barcode scan, alignment, comparison, export."""
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Optional

import cv2
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from .. import config, engine, reports, security as sec
from ..db import Asset, Project, User, get_db, utcnow

router = APIRouter(prefix="/api/projects")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".jp2", ".ppm", ".pgm")
METHOD_FEATURE = {"auto": "align_auto", "sift": "align_sift", "ecc": "align_ecc"}
METHOD_LABEL = {"auto": "Feature matching (ORB + ECC)", "sift": "SIFT feature matching",
                "ecc": "Edge detection (ECC)", "manual": "Manual points"}


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class OrderIn(BaseModel):
    ids: list[int]


class ToggleIn(BaseModel):
    enabled: bool


class ScanIn(BaseModel):
    asset_ids: Optional[list[int]] = None


class AlignIn(BaseModel):
    method: str = "auto"


class SelectIn(BaseModel):
    selection: dict[str, int]


class ManualIn(BaseModel):
    asset_id: int
    ref_points: list[list[float]] = Field(min_length=4, max_length=40)
    sample_points: list[list[float]] = Field(min_length=4, max_length=40)


class AnnotationsIn(BaseModel):
    annotations: list[dict] = Field(max_length=300)


class ExportIn(BaseModel):
    format: str = "gif"
    mode: str = "aligned"
    fps: float = Field(default=1, ge=0.2, le=30)
    max_res: int = Field(default=1600, ge=200, le=8000)
    include_annotations: bool = True


# ------------------------------------------------------------------ helpers --
def pdir_of(p: Project) -> Path:
    d = config.STORAGE_DIR / str(p.user_id) / str(p.id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def own(db: Session, user: User, pid: int) -> Project:
    p = db.get(Project, pid)
    if not p or p.user_id != user.id:          # 404 (not 403) so ids cannot be probed
        raise HTTPException(404, "Project not found.")
    return p


def reset_alignment(p: Project):
    p.alignment = None
    for sub in ("frames", "cands"):
        shutil.rmtree(pdir_of(p) / sub, ignore_errors=True)


def asset_json(a: Asset) -> dict:
    return {"id": a.id, "name": a.display_name, "valid": a.valid, "error": a.error, "page": a.page,
            "overprint": a.overprint, "is_pdf": bool(a.pdf_src), "width": a.width, "height": a.height,
            "barcodes": a.barcodes, "v": a.file[:8]}


def project_json(p: Project, ent: dict, full: bool = True) -> dict:
    out = {"id": p.id, "name": p.name, "created_at": p.created_at.isoformat(),
           "updated_at": p.updated_at.isoformat(), "file_count": len(p.assets),
           "verdict": reports.build_insights(p, "barcode_insights" in ent["features"])["verdict"]}
    if not full:
        first = next((a for a in p.assets if a.valid), None)
        out["cover"] = first.id if first else None
        return out
    al = None
    if p.alignment:
        regions_ok = "diff_regions" in ent["features"]
        al = {k: v for k, v in p.alignment.items() if k not in ("items", "frames")}
        al["items"] = [{**it, "candidates": [{k: v for k, v in c.items() if k != "matrix"}
                                             for c in it["candidates"]]} for it in p.alignment["items"]]
        al["frames"] = [f if regions_ok else {**f, "regions": []} for f in p.alignment["frames"]]
    out.update(overprint=p.overprint, assets=[asset_json(a) for a in p.assets], alignment=al,
               annotations=p.annotations or [],
               insights=reports.build_insights(p, "barcode_insights" in ent["features"]))
    return out


def clean_name(name: str) -> str:
    name = os.path.basename((name or "file").replace("\\", "/"))
    return re.sub(r"[\x00-\x1f<>]", "", name)[:200] or "file"


def touch(p: Project):
    p.updated_at = utcnow()


# ----------------------------------------------------------------- projects --
@router.get("")
def list_projects(user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    ent = sec.entitlements(db, user)
    rows = db.scalars(select(Project).where(Project.user_id == user.id).order_by(Project.updated_at.desc()))
    return [project_json(p, ent, full=False) for p in rows]


@router.post("")
def create_project(body: ProjectIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    ent = sec.entitlements(db, user)
    lim = ent["limits"]["max_projects"]
    n = db.scalar(select(func.count(Project.id)).where(Project.user_id == user.id)) or 0
    if lim != -1 and n >= lim:
        raise HTTPException(402, f"Your {ent['plan']['name']} plan allows {lim} projects. "
                                 "Delete one or upgrade your plan.")
    p = Project(user_id=user.id, name=body.name.strip())
    db.add(p)
    db.commit()
    return project_json(p, ent)


@router.get("/{pid}")
def get_project(pid: int, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    return project_json(own(db, user, pid), sec.entitlements(db, user))


@router.patch("/{pid}")
def rename_project(pid: int, body: ProjectIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    p.name = body.name.strip()
    touch(p)
    db.commit()
    return {"ok": True}


@router.delete("/{pid}")
def delete_project(pid: int, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    shutil.rmtree(pdir_of(p), ignore_errors=True)
    db.delete(p)
    db.commit()
    return {"ok": True}


# -------------------------------------------------------------------- files --
def _add_pdf_pages(p: Project, pdir: Path, src_name: str, base: str, dpi: int, overprint: bool, pos: int,
                   room: int) -> list:
    prefix = uuid.uuid4().hex
    names, applied = engine.render_pdf(pdir / src_name, pdir, prefix, dpi=dpi, overprint=overprint,
                                       max_pages=min(config.PDF_MAX_PAGES, max(room, 0)))
    out = []
    for i, n in enumerate(names):
        img = engine.imread(pdir / n)
        h, w = img.shape[:2] if img is not None else (0, 0)
        out.append(Asset(project_id=p.id, position=pos + i, display_name=f"{base} [page {i + 1}]", file=n,
                         pdf_src=src_name, page=i + 1, overprint=applied, valid=img is not None,
                         error="" if img is not None else "Page render failed", width=w, height=h))
    return out


@router.post("/{pid}/files")
def upload_files(pid: int, files: list[UploadFile] = File(...), user: User = Depends(sec.get_user),
                 db: Session = Depends(get_db)):
    p = own(db, user, pid)
    ent = sec.entitlements(db, user)
    max_files = ent["limits"]["max_files_per_project"]
    max_mb = ent["limits"]["max_file_mb"]
    max_bytes = (max_mb if max_mb != -1 else 500) * 1024 * 1024
    pdir = pdir_of(p)
    pos = max([a.position for a in p.assets], default=-1) + 1
    count = len(p.assets)
    skipped = []
    for f in files:
        room = (max_files - count) if max_files != -1 else 10_000
        name = clean_name(f.filename)
        if room <= 0:
            skipped.append(f"{name}: plan limit of {max_files} files per project reached")
            continue
        data = f.file.read(max_bytes + 1)
        ext = os.path.splitext(name)[1].lower()
        new = []
        if len(data) > max_bytes:
            new = [Asset(project_id=p.id, position=pos, display_name=name, valid=False,
                         error=f"File exceeds your plan's {max_mb} MB upload limit")]
        elif data[:5] == b"%PDF-" or ext == ".pdf":
            src = uuid.uuid4().hex + ".pdf"
            (pdir / src).write_bytes(data)
            try:
                want_op = p.overprint and "overprint" in ent["features"]
                new = _add_pdf_pages(p, pdir, src, os.path.splitext(name)[0], ent["limits"]["pdf_dpi"],
                                     want_op, pos, room)
            except Exception as exc:
                (pdir / src).unlink(missing_ok=True)
                new = [Asset(project_id=p.id, position=pos, display_name=name, valid=False,
                             error=f"PDF read failed: {str(exc)[:200]}")]
        elif ext in IMAGE_EXTS or not ext:
            img = engine.decode_image(data)
            if img is None:
                new = [Asset(project_id=p.id, position=pos, display_name=name, valid=False,
                             error="Unreadable / corrupt image")]
            else:
                fn = uuid.uuid4().hex + ".png"
                engine.imwrite(pdir / fn, img)
                new = [Asset(project_id=p.id, position=pos, display_name=name, file=fn,
                             width=img.shape[1], height=img.shape[0])]
        else:
            new = [Asset(project_id=p.id, position=pos, display_name=name, valid=False,
                         error="Unsupported file type")]
        for a in new:
            p.assets.append(a)
        pos += len(new)
        count += len(new)
    reset_alignment(p)
    touch(p)
    db.commit()
    db.refresh(p)
    return {"project": project_json(p, ent), "skipped": skipped}


def _remove_asset_files(p: Project, a: Asset, remaining: list):
    pdir = pdir_of(p)
    if a.file:
        (pdir / a.file).unlink(missing_ok=True)
        (pdir / ("t_" + a.file + ".jpg")).unlink(missing_ok=True)
    if a.pdf_src and not any(o.pdf_src == a.pdf_src for o in remaining):
        (pdir / a.pdf_src).unlink(missing_ok=True)


@router.delete("/{pid}/files/{aid}")
def delete_file(pid: int, aid: int, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    a = next((x for x in p.assets if x.id == aid), None)
    if not a:
        raise HTTPException(404, "File not found.")
    _remove_asset_files(p, a, [x for x in p.assets if x.id != aid])
    p.assets.remove(a)
    reset_alignment(p)
    touch(p)
    db.commit()
    return project_json(p, sec.entitlements(db, user))


@router.post("/{pid}/order")
def reorder(pid: int, body: OrderIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    """The first valid file is the alignment reference - reordering changes the reference."""
    p = own(db, user, pid)
    rank = {aid: i for i, aid in enumerate(body.ids)}
    for a in p.assets:
        a.position = rank.get(a.id, len(rank) + a.position)
    reset_alignment(p)
    touch(p)
    db.commit()
    db.refresh(p)
    return project_json(p, sec.entitlements(db, user))


@router.post("/{pid}/overprint")
def set_overprint(pid: int, body: ToggleIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    """Re-render already-loaded PDF pages in place with / without overprint simulation."""
    p = own(db, user, pid)
    ent = sec.entitlements(db, user)
    if body.enabled:
        sec.need(ent, "overprint")
        if not engine.GHOSTSCRIPT:
            raise HTTPException(400, "Overprint preview needs Ghostscript, which is not installed on this server.")
    p.overprint = body.enabled
    pdir = pdir_of(p)
    for src in dict.fromkeys(a.pdf_src for a in p.assets if a.pdf_src):
        pages = [a for a in p.assets if a.pdf_src == src]
        try:
            names, applied = engine.render_pdf(pdir / src, pdir, uuid.uuid4().hex, dpi=ent["limits"]["pdf_dpi"],
                                               overprint=body.enabled, max_pages=config.PDF_MAX_PAGES)
        except Exception:
            continue
        for a in pages:
            if a.page and a.page <= len(names):
                old = a.file
                a.file, a.overprint, a.barcodes = names[a.page - 1], applied, None
                if old:
                    (pdir / old).unlink(missing_ok=True)
                    (pdir / ("t_" + old + ".jpg")).unlink(missing_ok=True)
        used = {a.file for a in pages}
        for n in names:
            if n not in used:
                (pdir / n).unlink(missing_ok=True)
    reset_alignment(p)
    touch(p)
    db.commit()
    return project_json(p, ent)


@router.get("/{pid}/files/{aid}/image")
def asset_image(pid: int, aid: int, thumb: int = 0, user: User = Depends(sec.get_user),
                db: Session = Depends(get_db)):
    p = own(db, user, pid)
    a = next((x for x in p.assets if x.id == aid), None)
    if not a or not a.file:
        raise HTTPException(404, "Image not found.")
    path = pdir_of(p) / a.file
    if thumb:
        tpath = pdir_of(p) / ("t_" + a.file + ".jpg")
        if not tpath.exists():
            img = engine.imread(path)
            if img is None:
                raise HTTPException(404, "Image not found.")
            engine.imwrite(tpath, engine.resize_max(img, 360)[0], 80)
        return FileResponse(tpath, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
    if not path.exists():
        raise HTTPException(404, "Image not found.")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


# ----------------------------------------------------------------- barcodes --
@router.post("/{pid}/scan")
def scan(pid: int, body: ScanIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    ent = sec.entitlements(db, user)
    sec.need(ent, "barcode_scan")
    targets = [a for a in p.assets if a.valid and (not body.asset_ids or a.id in body.asset_ids)]
    if not targets:
        raise HTTPException(400, "Add valid files first.")
    sec.consume(db, user, ent)
    validate = "barcode_insights" in ent["features"]
    total = 0
    for a in targets:
        img = engine.imread(pdir_of(p) / a.file)
        a.barcodes = engine.scan_barcodes(img, validate) if img is not None else []
        total += len(a.barcodes)
    touch(p)
    db.commit()
    return {"project": project_json(p, ent), "scanned": len(targets), "found": total}


# ---------------------------------------------------------------- alignment --
def _valid_assets(p: Project) -> list:
    v = [a for a in p.assets if a.valid]
    if len(v) < 2:
        raise HTTPException(400, "Add at least two valid images/pages to compare. "
                                 "The first valid file is the reference.")
    return v


def _save_overlay(pdir: Path, aid: int, idx: int, ref, sample, matrix):
    d = pdir / "cands"
    d.mkdir(exist_ok=True)
    ov = engine.difference_overlay(ref, engine.warp(sample, matrix, ref))
    engine.imwrite(d / f"{aid}_{idx}.jpg", engine.resize_max(ov, 800)[0], 82)


def _finalise(p: Project, images: dict = None):
    """Warp every sample with its selected candidate and precompute difference layers."""
    al = dict(p.alignment)
    pdir = pdir_of(p)
    fdir = pdir / "frames"
    shutil.rmtree(fdir, ignore_errors=True)
    fdir.mkdir()
    by_id = {a.id: a for a in p.assets}
    images = images or {}

    def load(aid):
        return images[aid] if aid in images else engine.imread(pdir / by_id[aid].file)

    ref = load(al["reference_id"])
    frames = [{"name": by_id[al["reference_id"]].display_name, "asset_id": al["reference_id"],
               "method": "Reference", "score": 0.0, "inliers": 0, "changed_pct": 0.0,
               "region_count": 0, "regions": []}]
    engine.imwrite(fdir / "aligned_000.png", ref)
    engine.imwrite(fdir / "diff_000.jpg", engine.difference_overlay(ref, ref))
    engine.imwrite(fdir / "heat_000.jpg", engine.heatmap(ref, ref))
    for i, it in enumerate(al["items"], 1):
        cand = it["candidates"][max(0, min(it["selected"], len(it["candidates"]) - 1))]
        warped = engine.warp(load(it["asset_id"]), cand["matrix"], ref)
        engine.imwrite(fdir / f"aligned_{i:03d}.png", warped)
        engine.imwrite(fdir / f"diff_{i:03d}.jpg", engine.difference_overlay(ref, warped))
        engine.imwrite(fdir / f"heat_{i:03d}.jpg", engine.heatmap(ref, warped))
        frames.append({"name": it["name"], "asset_id": it["asset_id"], "method": cand["name"],
                       "score": cand["score"], "inliers": cand["inliers"], **engine.diff_analysis(ref, warped)})
    al.update(frames=frames, finalised=True, stamp=uuid.uuid4().hex[:10],
              width=int(ref.shape[1]), height=int(ref.shape[0]))
    p.alignment = al
    touch(p)


@router.post("/{pid}/align")
def align(pid: int, body: AlignIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    """Registers every image to the reference, keeps up to 4 candidates per image and
    auto-selects the best (lowest residual). The user can override per image afterwards."""
    p = own(db, user, pid)
    ent = sec.entitlements(db, user)
    if body.method not in METHOD_FEATURE:
        raise HTTPException(400, "Unknown alignment method.")
    sec.need(ent, METHOD_FEATURE[body.method])
    valid = _valid_assets(p)
    sec.consume(db, user, ent)
    reset_alignment(p)
    pdir = pdir_of(p)
    images = {a.id: engine.imread(pdir / a.file) for a in valid}
    if any(v is None for v in images.values()):
        raise HTTPException(500, "A stored image could not be read.")
    ref = images[valid[0].id]
    aligner = engine.Aligner()
    items = []
    for a in valid[1:]:
        cands = aligner.candidates(ref, images[a.id], body.method)
        for i, c in enumerate(cands):
            _save_overlay(pdir, a.id, i, ref, images[a.id], c.matrix)
        items.append({"asset_id": a.id, "name": a.display_name, "selected": 0,
                      "candidates": [c.to_dict() for c in cands]})
    p.alignment = {"method": body.method, "method_label": METHOD_LABEL[body.method],
                   "reference_id": valid[0].id, "items": items}
    _finalise(p, images)
    db.commit()
    return project_json(p, ent)


@router.post("/{pid}/align/select")
def align_select(pid: int, body: SelectIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    if not p.alignment:
        raise HTTPException(400, "Run an alignment first.")
    al = dict(p.alignment)
    al["items"] = [{**it, "selected": max(0, min(int(body.selection.get(str(it["asset_id"]), it["selected"])),
                                                  len(it["candidates"]) - 1))} for it in al["items"]]
    p.alignment = al
    _finalise(p)
    db.commit()
    return project_json(p, sec.entitlements(db, user))


@router.post("/{pid}/align/manual")
def align_manual(pid: int, body: ManualIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    """Homography from 4+ user-picked point pairs (reference px -> sample px)."""
    p = own(db, user, pid)
    ent = sec.entitlements(db, user)
    sec.need(ent, "align_manual")
    if len(body.ref_points) != len(body.sample_points):
        raise HTTPException(400, "Pick the same number of points on both images (at least 4).")
    valid = _valid_assets(p)
    pdir = pdir_of(p)
    ref = engine.imread(pdir / valid[0].file)
    aligner = engine.Aligner()
    al = dict(p.alignment) if p.alignment and p.alignment.get("reference_id") == valid[0].id else None
    if al is None:                     # start from "no transform" for every sample
        sec.consume(db, user, ent)
        reset_alignment(p)
        items = []
        for a in valid[1:]:
            smp = engine.imread(pdir / a.file)
            c = aligner._identity(ref, smp)
            _save_overlay(pdir, a.id, 0, ref, smp, c.matrix)
            items.append({"asset_id": a.id, "name": a.display_name, "selected": 0, "candidates": [c.to_dict()]})
        al = {"method": "manual", "method_label": METHOD_LABEL["manual"], "reference_id": valid[0].id,
              "items": items}
    target = next((a for a in valid[1:] if a.id == body.asset_id), None)
    if not target:
        raise HTTPException(404, "Sample image not found.")
    smp = engine.imread(pdir / target.file)
    try:
        cand = aligner.from_points(ref, smp, body.ref_points, body.sample_points)
    except cv2.error:
        cand = None
    if cand is None:
        raise HTTPException(400, "Could not compute a transform from these points - "
                                 "spread them out and avoid three in a line.")
    items = []
    for it in al["items"]:
        if it["asset_id"] == target.id:
            cands = [c for c in it["candidates"] if c["name"] != "Manual points"] + [cand.to_dict()]
            for i, c in enumerate(cands):
                _save_overlay(pdir, target.id, i, ref, smp, c["matrix"])
            it = {**it, "candidates": cands, "selected": len(cands) - 1}
        items.append(it)
    al["items"] = items
    p.alignment = al
    _finalise(p)
    db.commit()
    return project_json(p, ent)


@router.get("/{pid}/cands/{aid}/{idx}")
def candidate_overlay(pid: int, aid: int, idx: int, user: User = Depends(sec.get_user),
                      db: Session = Depends(get_db)):
    path = pdir_of(own(db, user, pid)) / "cands" / f"{int(aid)}_{int(idx)}.jpg"
    if not path.exists():
        raise HTTPException(404, "Preview not found.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{pid}/frames/{idx}/{mode}")
def frame(pid: int, idx: int, mode: str, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    if mode not in ("aligned", "diff", "heat"):
        raise HTTPException(404, "Unknown layer.")
    if mode == "heat":
        sec.need(sec.entitlements(db, user), "diff_regions")
    ext = "png" if mode == "aligned" else "jpg"
    path = pdir_of(p) / "frames" / f"{mode}_{int(idx):03d}.{ext}"
    if not path.exists():
        raise HTTPException(404, "Frame not found.")
    return FileResponse(path, media_type=f"image/{'png' if ext == 'png' else 'jpeg'}",
                        headers={"Cache-Control": "private, max-age=86400"})


@router.put("/{pid}/annotations")
def save_annotations(pid: int, body: AnnotationsIn, user: User = Depends(sec.get_user),
                     db: Session = Depends(get_db)):
    p = own(db, user, pid)
    clean = []
    for a in body.annotations:
        try:
            color = str(a.get("color", "#ff0000"))
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                color = "#ff0000"
            clean.append({"x": float(a["x"]), "y": float(a["y"]), "w": float(a["w"]), "h": float(a["h"]),
                          "color": color, "width": max(1.0, min(40.0, float(a.get("width", 3))))})
        except (KeyError, TypeError, ValueError):
            continue
    p.annotations = clean
    db.commit()
    return {"count": len(clean)}


# ------------------------------------------------------------------ outputs --
def _load_frames(p: Project, mode: str) -> list:
    al = p.alignment or {}
    if not al.get("finalised"):
        raise HTTPException(400, "Run an alignment first.")
    ext = "png" if mode == "aligned" else "jpg"
    frames = [engine.imread(pdir_of(p) / "frames" / f"{mode}_{i:03d}.{ext}") for i in range(len(al["frames"]))]
    if any(f is None for f in frames):
        raise HTTPException(500, "Stored frames are missing - re-run the alignment.")
    return frames


def _metadata(p: Project) -> dict:
    al = p.alignment or {}
    return {"app": config.APP_NAME, "project": p.name, "generated": utcnow().isoformat() + "Z",
            "files": [a.display_name for a in p.assets if a.valid],
            "alignment": [{k: f[k] for k in ("name", "method", "score", "inliers", "changed_pct", "region_count")}
                          for f in al.get("frames", [])],
            "barcodes": {a.display_name: [{"type": b["type"], "data": b["data"], "quality": b["quality"]}
                                          for b in a.barcodes] for a in p.assets if a.barcodes}}


def _send_temp(path: str, filename: str, media: str):
    return FileResponse(path, media_type=media, filename=filename,
                        background=BackgroundTask(lambda: os.path.exists(path) and os.remove(path)))


@router.post("/{pid}/export")
def export(pid: int, body: ExportIn, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    ent = sec.entitlements(db, user)
    fmt = body.format.lower()
    if fmt not in ("gif", "mp4", "png"):
        raise HTTPException(400, "Unknown export format.")
    sec.need(ent, f"export_{fmt}")
    if body.mode not in ("aligned", "diff", "heat"):
        raise HTTPException(400, "Unknown layer.")
    if body.mode == "heat":
        sec.need(ent, "diff_regions")
    frames = _load_frames(p, body.mode)
    full_w = frames[0].shape[1]
    frames = [engine.resize_max(f, body.max_res)[0] for f in frames]
    if body.include_annotations and p.annotations:
        k = frames[0].shape[1] / full_w
        frames = [engine.burn_annotations(f, p.annotations, k, k) for f in frames]
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", p.name)[:60] or "comparison"
    fd, tmp = tempfile.mkstemp(suffix="." + ("zip" if fmt == "png" else fmt))
    os.close(fd)
    try:
        if fmt == "gif":
            engine.export_gif(frames, tmp, body.fps)
            return _send_temp(tmp, f"{safe}.gif", "image/gif")
        if fmt == "mp4":
            engine.export_mp4(frames, tmp, body.fps)
            return _send_temp(tmp, f"{safe}.mp4", "video/mp4")
        engine.export_png_zip(frames, tmp, metadata=_metadata(p))
        return _send_temp(tmp, f"{safe}_frames.zip", "application/zip")
    except HTTPException:
        raise
    except Exception as exc:
        os.path.exists(tmp) and os.remove(tmp)
        raise HTTPException(500, f"Export failed: {str(exc)[:200]}")


@router.get("/{pid}/stack.zip")
def aligned_stack(pid: int, user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    sec.need(sec.entitlements(db, user), "export_png")
    frames = _load_frames(p, "aligned")
    names = ["reference.png"] + [f"aligned_{i:03d}.png" for i in range(1, len(frames))]
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    engine.export_png_zip(frames, tmp, names=names, metadata=_metadata(p))
    return _send_temp(tmp, re.sub(r"[^A-Za-z0-9_-]+", "_", p.name)[:60] + "_aligned_stack.zip", "application/zip")


@router.get("/{pid}/report")
def report(pid: int, format: str = "html", user: User = Depends(sec.get_user), db: Session = Depends(get_db)):
    p = own(db, user, pid)
    ent = sec.entitlements(db, user)
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", p.name)[:60] or "inspection"
    insights = "barcode_insights" in ent["features"]
    if format == "pdf":
        sec.need(ent, "report_pdf")
        data = reports.build_pdf_report(p, user, pdir_of(p), insights)
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{safe}_report.pdf"'})
    sec.need(ent, "report_html")
    html = reports.build_html_report(p, user, pdir_of(p), insights)
    return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{safe}_report.html"'})
