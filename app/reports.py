"""Project insights (the 'smart' verdict layer) and HTML / PDF report generation."""
import base64
import io
from collections import Counter
from html import escape

import cv2

from . import engine
from .db import utcnow

LEVELS = {"ok": 0, "info": 0, "warn": 1, "bad": 2}


def build_insights(project, cross_check: bool = True) -> dict:
    """Turn raw results into a prioritised list of findings plus an overall verdict."""
    assets = list(project.assets)
    valid = [a for a in assets if a.valid]
    items, analysed = [], False

    def add(level, title, detail=""):
        items.append({"level": level, "title": title, "detail": detail})

    for a in assets:
        if not a.valid:
            add("bad", f"Unreadable file: {a.display_name}", a.error)
    if valid:
        ref = valid[0]
        for a in valid[1:]:
            if ref.height and a.height:
                r1, r2 = ref.width / ref.height, a.width / a.height
                if abs(r1 - r2) / r1 > 0.01:
                    add("warn", f"Proportions differ from reference: {a.display_name}",
                        f"{a.width}x{a.height}px vs reference {ref.width}x{ref.height}px - "
                        "trim size or bleed may have changed.")
        for a in valid:
            if max(a.width, a.height) < 1000:
                add("warn", f"Low resolution: {a.display_name}",
                    f"{a.width}x{a.height}px - fine detail and small barcodes cannot be judged reliably.")

    scanned = [a for a in valid if a.barcodes is not None]
    if scanned:
        analysed = True
        total = 0
        for a in scanned:
            for b in a.barcodes:
                total += 1
                label = f"{b['type']} in {a.display_name}"
                if b.get("check") and not b["check"]["valid"]:
                    add("bad", f"Invalid check digit: {label}",
                        f"Data {b['data']} - expected check digit {b['check']['expected']}.")
                elif b["severity"] == "bad":
                    add("bad", f"Poor barcode quality ({b['quality']}/100): {label}", b.get("note", ""))
                elif b["severity"] == "warn":
                    add("warn", f"Marginal barcode quality ({b['quality']}/100): {label}", b.get("note", ""))
        ref = valid[0]
        if cross_check and ref.barcodes is not None:
            want = Counter((b["type"], b["data"]) for b in ref.barcodes)
            for a in scanned:
                if a is ref:
                    continue
                got = Counter((b["type"], b["data"]) for b in a.barcodes)
                missing, extra = want - got, got - want
                if missing or extra:
                    parts = []
                    if missing:
                        parts.append("missing: " + ", ".join(f"{t} {d[:40]}" for t, d in missing))
                    if extra:
                        parts.append("new/changed: " + ", ".join(f"{t} {d[:40]}" for t, d in extra))
                    add("bad", f"Barcode content differs from reference: {a.display_name}", "; ".join(parts))
        if total == 0:
            add("info", "No barcodes detected in the scanned files")
        elif not any(i["title"].startswith(("Poor", "Marginal", "Invalid", "Barcode content")) for i in items):
            add("ok", f"All {total} barcode(s) decode cleanly and match across revisions")

    al = project.alignment or {}
    if al.get("finalised"):
        analysed = True
        for fr in al["frames"][1:]:
            pct, n = fr["changed_pct"], fr["region_count"]
            if fr["score"] > 30:
                add("warn", f"Alignment may be unreliable: {fr['name']}",
                    f"Mean difference {fr['score']:.1f} after registration - try another method or manual points.")
            if n == 0:
                add("ok", f"No visible differences: {fr['name']}", "Matches the reference within tolerance.")
            else:
                major = sum(1 for r in fr["regions"] if r["severity"] == "major")
                add("bad" if major else "warn",
                    f"{n} changed region(s) in {fr['name']}",
                    f"{pct:.2f}% of the page differs from the reference"
                    + (f", {major} major." if major else "."))

    worst = max([LEVELS[i["level"]] for i in items], default=0)
    verdict = "pending" if not analysed else ("attention", "review", "pass")[2 - worst]
    items.sort(key=lambda i: -LEVELS[i["level"]])
    return {"verdict": verdict, "items": items}


def annotate_barcodes(img, barcodes):
    out = img.copy()
    colors = {"good": (60, 180, 75), "warn": (0, 165, 255), "bad": (40, 40, 230)}
    for b in barcodes or []:
        x, y, w, h = b["rect"]
        c = colors[b["severity"]]
        cv2.rectangle(out, (x, y), (x + w, y + h), c, 3)
        tag = f"{b['type']} {b['quality']}"
        (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        cv2.rectangle(out, (x, max(0, y - th - 8)), (x + tw + 8, y), c, -1)
        cv2.putText(out, tag, (x + 4, max(th, y - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    return out


def _jpg_bytes(img, max_side=1000) -> bytes:
    small, _ = engine.resize_max(img, max_side)
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes()


def collect_previews(project, pdir, limit=6):
    """[(title, BGR image)] - annotated barcode pages + difference overlays."""
    out = []
    for a in project.assets:
        if a.valid and a.barcodes:
            img = engine.imread(pdir / a.file)
            if img is not None:
                out.append((f"Barcodes - {a.display_name}", annotate_barcodes(img, a.barcodes)))
        if len(out) >= 3:
            break
    al = project.alignment or {}
    if al.get("finalised"):
        for i, fr in enumerate(al["frames"][1:], 1):
            img = engine.imread(pdir / "frames" / f"diff_{i:03d}.jpg")
            if img is not None:
                for r in fr["regions"]:
                    cv2.rectangle(img, (r["x"], r["y"]), (r["x"] + r["w"], r["y"] + r["h"]), (0, 212, 255), 2)
                out.append((f"Differences - {fr['name']} vs reference", img))
            if len(out) >= limit:
                break
    return out


VERDICT_TEXT = {"pass": ("PASS", "#1e7e34"), "review": ("REVIEW", "#b8860b"),
                "attention": ("ATTENTION REQUIRED", "#c0392b"), "pending": ("NOT ANALYSED", "#666666")}


def build_html_report(project, user, pdir, cross_check: bool = True) -> str:
    ins = build_insights(project, cross_check)
    vt, vc = VERDICT_TEXT[ins["verdict"]]
    e = escape
    rows = []
    for a in project.assets:
        if not a.valid:
            rows.append(f"<tr><td>{e(a.display_name)}</td><td colspan='5'>invalid file - {e(a.error)}</td></tr>")
        elif a.barcodes is None:
            rows.append(f"<tr><td>{e(a.display_name)}</td><td colspan='5'>not scanned</td></tr>")
        elif not a.barcodes:
            rows.append(f"<tr><td>{e(a.display_name)}</td><td colspan='5'>no barcodes detected</td></tr>")
        for b in a.barcodes or []:
            color = {"good": "#1e7e34", "warn": "#b8860b", "bad": "#c0392b"}[b["severity"]]
            m = b["metrics"]
            rows.append(
                f"<tr><td>{e(a.display_name)}</td><td>{e(b['type'])}</td>"
                f"<td class='data'>{e(b['data'])}</td><td style='color:{color};font-weight:700'>{b['quality']}</td>"
                f"<td>{m['contrast']} / {m['quiet_zone']} / {m['decodability']} / {m['edge_sharpness']}</td>"
                f"<td>{e(b.get('note') or '')}</td></tr>")
    table = "\n".join(rows) or "<tr><td colspan='6'>No files</td></tr>"

    al = project.alignment or {}
    align_html = "<p>No alignment performed.</p>"
    if al.get("finalised"):
        ar = "".join(
            f"<tr><td>{e(f['name'])}</td><td>{e(f['method'])}</td><td>{f['score']:.2f}</td>"
            f"<td>{f['inliers'] or '-'}</td><td>{f['changed_pct']:.2f}%</td><td>{f['region_count']}</td></tr>"
            for f in al["frames"][1:])
        align_html = ("<table><tr><th>Image</th><th>Method</th><th>Diff score</th><th>Inliers</th>"
                      f"<th>Changed area</th><th>Regions</th></tr>{ar}</table>")
    findings = "".join(
        f"<li class='{i['level']}'><b>{e(i['title'])}</b>" + (f"<br><span>{e(i['detail'])}</span>" if i["detail"] else "") + "</li>"
        for i in ins["items"]) or "<li>No findings.</li>"
    previews = "".join(
        f"<h3>{e(t)}</h3><img src='data:image/jpeg;base64,{base64.b64encode(_jpg_bytes(img)).decode()}'/>"
        for t, img in collect_previews(project, pdir))
    valid = sum(1 for a in project.assets if a.valid)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Inspection Report - {e(project.name)}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:32px auto;max-width:980px;padding:0 20px;color:#222}}
h1{{color:#12233f;margin-bottom:4px}} h2{{color:#0b7fb5;border-bottom:2px solid #0b7fb5;padding-bottom:4px;margin-top:32px}}
table{{border-collapse:collapse;width:100%;margin:12px 0}}
th,td{{border:1px solid #ccd3da;padding:6px 8px;font-size:13px;text-align:left;vertical-align:top}}
th{{background:#12233f;color:#fff}} td.data{{max-width:240px;word-break:break-all;font-family:Consolas,monospace}}
.summary{{background:#f3f6fa;padding:14px 18px;border-left:5px solid {vc};display:flex;justify-content:space-between;gap:20px;flex-wrap:wrap}}
.verdict{{font-size:22px;font-weight:800;color:{vc}}}
ul.f{{list-style:none;padding:0}} ul.f li{{padding:8px 12px;margin:6px 0;border-left:4px solid #999;background:#fafbfc;font-size:14px}}
ul.f li.bad{{border-color:#c0392b}} ul.f li.warn{{border-color:#d99a00}} ul.f li.ok{{border-color:#1e7e34}}
ul.f span{{color:#555;font-size:13px}} img{{max-width:100%;border:1px solid #ccc}} .note{{font-size:12px;color:#777}}
@media print{{body{{margin:0}} h2{{break-after:avoid}}}}
</style></head><body>
<h1>Prepress Inspection Report</h1><div class="note">{e(project.name)}</div>
<div class="summary"><div>
<b>Generated:</b> {utcnow().strftime('%Y-%m-%d %H:%M')} UTC<br>
<b>Inspector:</b> {e(user.name)} ({e(user.email)})<br>
<b>Files:</b> {len(project.assets)} ({valid} valid / {len(project.assets) - valid} invalid)
</div><div class="verdict">{vt}</div></div>
<h2>Findings</h2><ul class="f">{findings}</ul>
<h2>Barcode Inspection</h2>
<table><tr><th>File</th><th>Type</th><th>Data</th><th>Quality</th><th>Contrast / Quiet zone / Decode / Edge</th><th>Notes</th></tr>{table}</table>
<p class="note">Quality values are heuristic estimates (contrast, quiet zone, decodability, edge sharpness),
not certified ISO/IEC 15415/15416 grades.</p>
<h2>Alignment &amp; Differences</h2>{align_html}
<h2>Previews</h2>{previews or '<p>No previews available.</p>'}
</body></html>"""


def build_pdf_report(project, user, pdir, cross_check: bool = True) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Image as RLImage, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)
    ins = build_insights(project, cross_check)
    vt, vc = VERDICT_TEXT[ins["verdict"]]
    st = getSampleStyleSheet()
    small = ParagraphStyle("s", parent=st["Normal"], fontSize=7.5, leading=9)
    title = ParagraphStyle("t", parent=st["Title"], textColor=colors.HexColor("#12233f"))
    P = lambda s, style=small: Paragraph(escape(str(s)), style)   # noqa: E731
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=16 * mm, bottomMargin=14 * mm,
                            leftMargin=15 * mm, rightMargin=15 * mm, title=f"Inspection - {project.name}")
    head = TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#12233f")),
                       ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                       ("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")])
    valid = sum(1 for a in project.assets if a.valid)
    story = [Paragraph("Prepress Inspection Report", title),
             Paragraph(escape(project.name), st["Heading3"]),
             Paragraph(f"Generated {utcnow().strftime('%Y-%m-%d %H:%M')} UTC &nbsp;|&nbsp; {escape(user.name)} "
                       f"&nbsp;|&nbsp; {len(project.assets)} files ({valid} valid)", st["Normal"]),
             Spacer(1, 3 * mm),
             Paragraph(f"<font color='{vc}' size='14'><b>Verdict: {vt}</b></font>", st["Normal"]),
             Spacer(1, 4 * mm), Paragraph("Findings", st["Heading2"])]
    mark = {"bad": "#c0392b", "warn": "#b8860b", "ok": "#1e7e34", "info": "#555555"}
    for i in ins["items"] or [{"level": "info", "title": "No findings.", "detail": ""}]:
        story.append(Paragraph(
            f"<font color='{mark[i['level']]}'>&#9632;</font> <b>{escape(i['title'])}</b>"
            + (f" - {escape(i['detail'])}" if i["detail"] else ""), st["Normal"]))
    data = [["File", "Type", "Data", "Q", "C / QZ / Dec / Edge", "Notes"]]
    for a in project.assets:
        for b in a.barcodes or []:
            m = b["metrics"]
            data.append([P(a.display_name), b["type"], P(b["data"][:80]), str(b["quality"]),
                         f"{m['contrast']}/{m['quiet_zone']}/{m['decodability']}/{m['edge_sharpness']}",
                         P(b.get("note") or "")])
    if len(data) == 1:
        data.append(["(no barcodes detected)", "", "", "", "", ""])
    tbl = Table(data, repeatRows=1, colWidths=[105, 48, 130, 20, 95, 110])
    tbl.setStyle(head)
    story += [Spacer(1, 4 * mm), Paragraph("Barcode Inspection", st["Heading2"]), tbl]
    al = project.alignment or {}
    if al.get("finalised"):
        ad = [["Image", "Method", "Diff score", "Inliers", "Changed area", "Regions"]]
        for f in al["frames"][1:]:
            ad.append([P(f["name"]), P(f["method"]), f"{f['score']:.2f}", str(f["inliers"] or "-"),
                       f"{f['changed_pct']:.2f}%", str(f["region_count"])])
        at = Table(ad, repeatRows=1, colWidths=[150, 150, 50, 40, 65, 50])
        at.setStyle(head)
        story += [Spacer(1, 5 * mm), Paragraph("Alignment & Differences", st["Heading2"]), at]
    for t, img in collect_previews(project, pdir, limit=4):
        h, w = img.shape[:2]
        scale = min(170 * mm / w, 105 * mm / h)
        story += [Spacer(1, 5 * mm), Paragraph(escape(t), st["Heading3"]),
                  RLImage(io.BytesIO(_jpg_bytes(img, 1400)), width=w * scale, height=h * scale)]
    story += [Spacer(1, 5 * mm), Paragraph(
        "Barcode quality values are heuristic estimates, not certified ISO/IEC 15415/15416 grades.", small)]
    doc.build(story)
    return buf.getvalue()
