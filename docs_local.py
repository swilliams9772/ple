"""Document conversion done inside the serve container (never in the task box).

to_text(path, data, pages)                 -> text for read_file
inspect(path, data, mode, page, query)     -> structure / word positions / search hits
image(path, data, page, crop, max_px)      -> (data URL, description) for view_image

PDF work uses pypdfium2 and Pillow when installed; Office/IFC/ZIP use the
stdlib toolkit in vt/. Positions are fractions of the page with the origin
at the top-left, matching view_image crops.
"""

import base64
import io
import os
import re
import zipfile

from vt import docx as vt_docx
from vt import ifc as vt_ifc
from vt import dxf as vt_dxf
from vt import eml as vt_eml
from vt import xlsx as vt_xlsx

try:
    import pypdfium2 as pdfium
except Exception:  # pragma: no cover - optional dependency
    pdfium = None
try:
    from PIL import Image
except Exception:  # pragma: no cover - optional dependency
    Image = None

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
MAX_IMAGE_BYTES = 3_500_000


def ext_of(path):
    return os.path.splitext(path)[1].lower()


def is_pdf(path, data):
    return ext_of(path) == ".pdf" or data[:5] == b"%PDF-"


def page_list(spec, n):
    """'3-5,7' -> [2,3,4,6] (0-based), clipped to the document."""
    if not spec:
        return list(range(n))
    out = []
    for part in str(spec).replace(" ", "").split(","):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)?-(\d+)?|(\d+)", part)
        if not m:
            raise ValueError("pages must look like '3-5,7'")
        if m.group(3):
            a = b = int(m.group(3))
        else:
            a = int(m.group(1) or 1)
            b = int(m.group(2) or n)
        out += [i - 1 for i in range(a, b + 1) if 1 <= i <= n]
    return sorted(dict.fromkeys(out))


def looks_binary(data):
    sample = data[:4096]
    return b"\x00" in sample or (sample and sum(c < 9 or 13 < c < 32 for c in sample) / len(sample) > 0.1)


# ---------------------------------------------------------------- text

def pdf_text(data, pages=None):
    if pdfium is None:
        return "[PDF text extraction unavailable (pypdfium2 missing); run `pdftotext -layout FILE -` with exec]"
    doc = pdfium.PdfDocument(data)
    n = len(doc)
    parts = []
    empty = 0
    for i in page_list(pages, n):
        page = doc[i]
        w, h = page.get_size()
        t = page.get_textpage().get_text_range()
        t = t.replace("\r\n", "\n").replace("\r", "\n")
        if not t.strip():
            empty += 1
            t = "(no text layer on this page; it is a scan or vector-only drawing: use view_image, with crops for detail)"
        parts.append("=== page %d of %d (%.0fx%.0f pt%s)\n%s" % (i + 1, n, w, h, ", rotated %d" % page.get_rotation() if page.get_rotation() else "", t.strip()))
    head = "[PDF: %d pages%s]\n" % (n, "; %d without text" % empty if empty else "")
    return head + "\n\n".join(parts)


ZIP_TEXT = (".txt", ".md", ".csv", ".tsv", ".json", ".py", ".yaml", ".yml", ".ini", ".xml")
ZIP_RICH = (".xlsx", ".xlsm", ".docx", ".pptx", ".dxf", ".eml", ".pdf", ".ifc")


def zip_listing(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    lines = ["[ZIP: %d entries]" % len(z.infolist())]
    for info in z.infolist()[:500]:
        lines.append("%10d  %s" % (info.file_size, info.filename))
    budget = 24000
    shown = 0
    for info in z.infolist():
        if shown >= 12 or budget <= 0 or info.is_dir() or info.file_size > 2_000_000:
            continue
        ext = ext_of(info.filename)
        if ext not in ZIP_TEXT and ext not in ZIP_RICH:
            continue
        try:
            raw = z.read(info)
            body = raw.decode("utf-8", "replace") if ext in ZIP_TEXT else to_text(info.filename, raw)
        except Exception as e:
            body = "[could not read: %s]" % e
        chunk = body[: min(4000, budget)]
        lines.append("\n=== %s\n%s" % (info.filename, chunk))
        budget -= len(chunk)
        shown += 1
    return "\n".join(lines)


def to_text(path, data, pages=None):
    ext = ext_of(path)
    try:
        if is_pdf(path, data):
            return pdf_text(data, pages)
        if ext in (".xlsx", ".xlsm"):
            return vt_xlsx.dump(data, max_rows=5000, max_cols=60)
        if ext == ".docx":
            return vt_docx.text(data)
        if ext == ".pptx":
            return vt_docx.pptx_text(data)
        if ext == ".ifc":
            model = vt_ifc.parse(data)
            return "[IFC summary]\n%s\n\n[raw STEP text]\n%s" % (vt_ifc.summary(model, 80), data.decode("utf-8", "replace"))
        if ext == ".dxf":
            return "[DXF summary]\n%s" % vt_dxf.loads(data).summary(200)
        if ext == ".eml":
            return vt_eml.text(data)
        if ext == ".zip" or (data[:4] == b"PK\x03\x04" and ext not in (".jar",)):
            return zip_listing(data)
        if ext in IMAGE_EXT:
            desc = "%d bytes" % len(data)
            if Image is not None:
                im = Image.open(io.BytesIO(data))
                desc = "%dx%d %s" % (im.size[0], im.size[1], im.mode)
            return "[image %s: %s. Use view_image to look at it]" % (path, desc)
        if ext == ".msg":
            return "[Outlook .msg (OLE binary): not parsed; try `strings -n 6` via exec, or ask for .eml]"
        if ext in (".xls", ".doc", ".ppt", ".dwg"):
            return "[legacy binary format %s: convert with exec, e.g. `soffice --headless --convert-to %s` if available, or inspect with strings]" % (ext, {".xls": "xlsx", ".doc": "docx", ".ppt": "pptx"}.get(ext, "pdf"))
    except Exception as e:
        return "[could not convert %s (%s: %s); raw text follows]\n%s" % (path, type(e).__name__, e, data[:200000].decode("utf-8", "replace"))
    if looks_binary(data):
        return "[binary file, %d bytes; first bytes: %r. Inspect with exec (file, xxd, strings)]" % (len(data), data[:64])
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


# ---------------------------------------------------------------- inspect

def frac_box(page, l, b, r, t):
    """PDF user-space box -> fractions of the displayed (rotated) page, top-left origin."""
    try:
        x0c, y0c, x1c, y1c = page.get_cropbox()
    except Exception:
        x0c, y0c, x1c, y1c = page.get_mediabox()
    W0, H0 = (x1c - x0c) or 1.0, (y1c - y0c) or 1.0
    ul, ur = (l - x0c) / W0, (r - x0c) / W0
    ub, ut = (b - y0c) / H0, (t - y0c) / H0
    rot = page.get_rotation() % 360
    if rot == 90:
        return (ub, ul, ut, ur)
    if rot == 180:
        return (1 - ur, ub, 1 - ul, ut)
    if rot == 270:
        return (1 - ut, 1 - ur, 1 - ub, 1 - ul)
    return (ul, 1 - ut, ur, 1 - ub)


def pdf_words(page):
    """Words with boxes as page fractions (top-left origin)."""
    tp = page.get_textpage()
    n = tp.count_chars()
    text = tp.get_text_range(0, n) if n else ""
    words = []
    cur, box = [], None
    for i in range(min(n, len(text))):
        ch = text[i]
        if ch.isspace():
            if cur:
                words.append(("".join(cur), box))
            cur, box = [], None
            continue
        l, b, r, t = tp.get_charbox(i, loose=True)
        if r - l <= 0 and t - b <= 0:
            continue
        if box is None:
            box = [l, b, r, t]
        else:
            if l - box[2] > max(1.0, (t - b) * 0.25) or l < box[0] - 1.0 or abs(b - box[1]) > (t - b) * 0.5:
                words.append(("".join(cur), box))
                cur, box = [], [l, b, r, t]
            else:
                box = [min(box[0], l), min(box[1], b), max(box[2], r), max(box[3], t)]
        cur.append(ch)
    if cur:
        words.append(("".join(cur), box))
    return [(word, frac_box(page, *bx), bx) for word, bx in words]


def lines_from_words(words):
    """Group words into text lines in PDF user space (so rotated sheets read
    naturally), ordered top-to-bottom then left-to-right in that space."""
    rows = []
    for word, frac, (l, b, r, t) in sorted(words, key=lambda w: (-(w[2][1] + w[2][3]) / 2, w[2][0])):
        yc = (b + t) / 2
        hgt = max(t - b, 1e-3)
        if rows and abs(rows[-1]["yc"] - yc) < hgt * 0.5:
            rows[-1]["words"].append((word, frac))
        else:
            rows.append({"yc": yc, "words": [(word, frac)]})
    return rows


def inspect(path, data, mode="summary", page=None, query=None):
    mode = (mode or "summary").lower()
    ext = ext_of(path)
    if is_pdf(path, data):
        if pdfium is None:
            return "pypdfium2 unavailable; use exec with pdftotext/pdfinfo"
        doc = pdfium.PdfDocument(data)
        n = len(doc)
        if mode == "summary":
            lines = ["PDF %s: %d pages" % (path, n)]
            meta = {}
            try:
                meta = {k: v for k, v in doc.get_metadata_dict().items() if v}
            except Exception:
                pass
            if meta:
                lines.append("metadata: %s" % meta)
            for i in range(min(n, 200)):
                p = doc[i]
                w, h = p.get_size()
                tp = p.get_textpage()
                chars = tp.count_chars()
                first = re.sub(r"\s+", " ", tp.get_text_range(0, min(chars, 400)))[:160] if chars else ""
                objs = 0
                try:
                    objs = sum(1 for _ in p.get_objects(max_depth=1))
                except Exception:
                    pass
                lines.append("p%d %.0fx%.0f pt (%.1fx%.1f in)%s chars=%d objects=%d | %s" % (
                    i + 1, w, h, w / 72, h / 72, " rot=%d" % p.get_rotation() if p.get_rotation() else "", chars, objs, first))
            try:
                toc = [(" " * 2 * (it.level) + (it.title or "")) + " -> p%s" % ((it.page_index or 0) + 1) for it in doc.get_toc(max_depth=4)]
                if toc:
                    lines.append("bookmarks:\n" + "\n".join(toc[:100]))
            except Exception:
                pass
            return "\n".join(lines)
        if mode == "words":
            i = int(page or 1) - 1
            if not 0 <= i < n:
                raise ValueError("page must be 1..%d" % n)
            rows = lines_from_words(pdf_words(doc[i]))
            out = ["page %d: %d text lines; boxes are x0,y0,x1,y1 page fractions (top-left origin)" % (i + 1, len(rows))]
            for r in rows[:1500]:
                ws = r["words"]
                x0 = min(b[0] for _, b in ws)
                x1 = max(b[2] for _, b in ws)
                y0 = min(b[1] for _, b in ws)
                y1 = max(b[3] for _, b in ws)
                out.append("[%.3f,%.3f,%.3f,%.3f] %s" % (x0, y0, x1, y1, "  ".join(wd for wd, _ in ws)))
            return "\n".join(out)
        if mode == "find":
            if not query:
                raise ValueError("query required")
            hits = []
            pages = [int(page) - 1] if page else range(n)
            for i in pages:
                p = doc[i]
                tp = p.get_textpage()
                s = tp.search(str(query), match_case=False, match_whole_word=False)
                while True:
                    r = s.get_next()
                    if not r:
                        break
                    idx, cnt = r
                    boxes = [tp.get_charbox(k) for k in range(idx, idx + cnt)]
                    l = min(b[0] for b in boxes)
                    rr = max(b[2] for b in boxes)
                    b_ = min(b[1] for b in boxes)
                    t = max(b[3] for b in boxes)
                    ctx = tp.get_text_range(max(0, idx - 60), min(tp.count_chars() - max(0, idx - 60), cnt + 120))
                    hits.append("p%d [%.3f,%.3f,%.3f,%.3f] ...%s..." % ((i + 1,) + frac_box(p, l, b_, rr, t) + (re.sub(r"\s+", " ", ctx),)))
                    if len(hits) >= 300:
                        break
            return "%d hit(s) for %r\n%s" % (len(hits), query, "\n".join(hits))
        raise ValueError("mode must be summary, words or find")
    text = None
    if mode == "find":
        if not query:
            raise ValueError("query required")
        text = to_text(path, data)
        q = str(query).lower()
        hits = ["%d: %s" % (k + 1, line[:300]) for k, line in enumerate(text.splitlines()) if q in line.lower()]
        return "%d matching line(s) for %r\n%s" % (len(hits), query, "\n".join(hits[:400]))
    if ext in (".xlsx", ".xlsm"):
        book = vt_xlsx.load(data)
        lines = ["workbook: %d sheet(s)" % len(book.sheets)]
        for s in book.sheets:
            cells = book.cells[s]
            if cells:
                rmax = max(r for r, _ in cells)
                cmax = max(c for _, c in cells)
                nf = sum(1 for c in cells.values() if c.formula)
                unc = sum(1 for c in cells.values() if c.formula and c.value is None)
                lines.append("sheet %r: used range A1:%s, %d cells, %d formulas%s" % (s, vt_xlsx.cell_name(rmax, cmax), len(cells), nf, ", %d uncached" % unc if unc else ""))
            else:
                lines.append("sheet %r: empty" % s)
        if book.names:
            lines.append("defined names: " + ", ".join("%s=%s" % kv for kv in list(book.names.items())[:60]))
        return "\n".join(lines)
    if ext == ".docx":
        t = vt_docx.text(data)
        heads = [l for l in t.splitlines() if l.startswith("#")]
        trows = sum(1 for l in t.splitlines() if l.startswith("| "))
        return "docx: %d words, %d headings, %d table rows\n%s" % (len(t.split()), len(heads), trows, "\n".join(heads[:200]))
    if ext == ".ifc":
        model = vt_ifc.parse(data)
        rep = vt_ifc.check(model)
        return vt_ifc.summary(model, 200) + "\n\ncheck: " + repr({k: rep[k] for k in ("ok", "errors", "warnings")})
    if ext == ".dxf":
        d = vt_dxf.loads(data)
        return d.summary(200) + "\n\ncheck: " + repr(vt_dxf.check(d))
    if ext == ".zip" or data[:4] == b"PK\x03\x04":
        return zip_listing(data)
    if ext in IMAGE_EXT and Image is not None:
        im = Image.open(io.BytesIO(data))
        return "image %dx%d mode=%s format=%s frames=%s" % (im.size[0], im.size[1], im.mode, im.format, getattr(im, "n_frames", 1))
    text = to_text(path, data)
    return "%d chars, %d lines\n%s" % (len(text), text.count("\n") + 1, text[:3000])


# ---------------------------------------------------------------- images

def _encode(im, prefer_png=True):
    if im.mode not in ("RGB", "L"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1])
        else:
            bg.paste(im.convert("RGB"))
        im = bg
    buf = io.BytesIO()
    if prefer_png:
        im.save(buf, "PNG", optimize=True)
        if buf.tell() <= MAX_IMAGE_BYTES:
            return "image/png", buf.getvalue()
    for q in (88, 75, 60, 45):
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=q)
        if buf.tell() <= MAX_IMAGE_BYTES:
            break
    return "image/jpeg", buf.getvalue()


def _crop_fracs(crop):
    if not crop:
        return (0.0, 0.0, 1.0, 1.0)
    if not isinstance(crop, (list, tuple)) or len(crop) != 4:
        raise ValueError("crop must be [x0,y0,x1,y1] fractions")
    x0, y0, x1, y1 = [min(1.0, max(0.0, float(v))) for v in crop]
    if x1 - x0 < 0.005 or y1 - y0 < 0.005:
        raise ValueError("crop region is empty or reversed; need x1>x0 and y1>y0 (fractions 0..1)")
    return (x0, y0, x1, y1)


def image(path, data, page=None, crop=None, max_px=None):
    max_px = int(min(2400, max(256, int(max_px or 1600))))
    x0, y0, x1, y1 = _crop_fracs(crop)
    if is_pdf(path, data):
        if pdfium is None or Image is None:
            raise RuntimeError("PDF rendering unavailable; use exec with pdftoppm")
        doc = pdfium.PdfDocument(data)
        n = len(doc)
        i = int(page or 1) - 1
        if not 0 <= i < n:
            raise ValueError("page must be 1..%d" % n)
        p = doc[i]
        vw, vh = p.get_size()
        cw, ch = (x1 - x0) * vw, (y1 - y0) * vh
        scale = min(max_px / max(cw, ch), 16.0)
        crop_pts = (x0 * vw, (1 - y1) * vh, (1 - x1) * vw, y0 * vh)
        im = p.render(scale=scale, crop=crop_pts).to_pil()
        if im.size[0] < 2 or im.size[1] < 2:
            raise ValueError("crop rendered to an empty image")
        mime, raw = _encode(im)
        info = "%s page %d/%d, region [%.3f,%.3f,%.3f,%.3f] of a %.0fx%.0f pt page, rendered %dx%d px (%.0f dpi)" % (
            path, i + 1, n, x0, y0, x1, y1, vw, vh, im.size[0], im.size[1], 72 * scale)
        return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode()), info
    if Image is None:
        if ext_of(path) in (".png", ".jpg", ".jpeg") and len(data) <= MAX_IMAGE_BYTES and not crop:
            mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
            return "data:%s;base64,%s" % (mime, base64.b64encode(data).decode()), "%s (%d bytes, unprocessed)" % (path, len(data))
        raise RuntimeError("Pillow unavailable; convert with exec")
    im = Image.open(io.BytesIO(data))
    frame = int(page or 1) - 1
    if frame > 0 and getattr(im, "n_frames", 1) > frame:
        im.seek(frame)
    W, H = im.size
    box = (int(x0 * W), int(y0 * H), max(int(x0 * W) + 1, int(x1 * W)), max(int(y0 * H) + 1, int(y1 * H)))
    im = im.crop(box)
    s = min(1.0 if not crop else 6.0, max_px / max(im.size))
    if abs(s - 1.0) > 1e-3:
        im = im.resize((max(1, int(im.size[0] * s)), max(1, int(im.size[1] * s))), Image.LANCZOS)
    mime, raw = _encode(im)
    info = "%s %dx%d, region [%.3f,%.3f,%.3f,%.3f] shown at %dx%d" % (path, W, H, x0, y0, x1, y1, im.size[0], im.size[1])
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode()), info
