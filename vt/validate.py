"""Deliverable integrity checks (format only; never judges engineering content).

validate(path, cells=None) -> {"path", "ok", "kind", "checks": [...], "errors": [...], "warnings": [...], ...}
errors   = the file is missing/corrupt/unusable.
warnings = the file opens but has a defect worth fixing (uncached formulas,
           error cells, ragged CSV, IFC elements outside the spatial tree...).
"""

import csv
import io
import json
import os
import re
import zipfile

try:
    from . import xlsx as _xlsx, docx as _docx, ifc as _ifc, dxf as _dxf, eml as _eml
except ImportError:  # running as a loose script directory
    import xlsx as _xlsx
    import docx as _docx
    import ifc as _ifc
    import dxf as _dxf
    import eml as _eml

ERROR_CODES = ("#REF!", "#DIV/0!", "#NAME?", "#VALUE!", "#N/A", "#NUM!", "#NULL!", "#CIRC!")


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def check_xlsx(data, info, cells=None):
    try:
        book = _xlsx.load(data)
    except Exception as e:
        info["errors"].append("cannot read workbook: %s" % e)
        return
    nform = uncached = 0
    errs = []
    for sheet in book.sheets:
        for (r, c), cell in book.cells[sheet].items():
            if cell.formula:
                nform += 1
                if cell.value is None:
                    uncached += 1
            if isinstance(cell.value, _xlsx.XLError) or (isinstance(cell.value, str) and cell.value in ERROR_CODES):
                errs.append("%s!%s=%s" % (sheet, _xlsx.cell_name(r, c), getattr(cell.value, "code", cell.value)))
    info["sheets"] = book.sheets
    info["formulas"] = nform
    info["checks"].append("workbook opens: %d sheet(s), %d formula(s)" % (len(book.sheets), nform))
    if uncached:
        info["warnings"].append("%d formula(s) have no cached value (graders reading values see blanks); run `python3 /tmp/vt/vt.py xlsx-recalc FILE`" % uncached)
    if errs:
        info["warnings"].append("%d error cell(s): %s" % (len(errs), ", ".join(errs[:12])))
    if not any(book.cells[s] for s in book.sheets):
        info["errors"].append("workbook has no cell content")
    for spec in cells or []:
        sheet = spec.get("sheet") or (book.sheets[0] if book.sheets else "")
        ref = str(spec.get("cell") or "")
        try:
            r, c = _xlsx.parse_cell(ref.replace("$", ""))
        except Exception:
            info["errors"].append("bad cell reference %r" % ref)
            continue
        cell = book.get(sheet, r, c)
        got = getattr(cell, "value", None)
        got = getattr(got, "code", got)
        exp = spec.get("expected")
        tol = spec.get("tol")
        if _num(exp) is not None and _num(got) is not None:
            t = float(tol) if tol is not None else max(1e-9, abs(float(exp)) * 1e-6)
            ok = abs(float(got) - float(exp)) <= t
        else:
            ok = str(got).strip().lower() == str(exp).strip().lower()
        line = "%s!%s = %r (expected %r%s)" % (sheet, ref, got, exp, ", tol %s" % tol if tol is not None else "")
        (info["checks"] if ok else info["errors"]).append(("ok " if ok else "MISMATCH ") + line)


def check_docx(data, info):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        if "word/document.xml" not in names:
            info["errors"].append("not a Word document (word/document.xml missing)")
            return
        text = _docx.text(data)
    except Exception as e:
        info["errors"].append("cannot read docx: %s" % e)
        return
    words = len(text.split())
    heads = [l for l in text.splitlines() if l.startswith("#")]
    tables = sum(1 for l in text.splitlines() if l.startswith("| "))
    info["checks"].append("docx opens: %d words, %d headings, %d table rows" % (words, len(heads), tables))
    info["words"] = words
    if words == 0:
        info["errors"].append("document has no text")
    if re.search(r"\b(TODO|TBD|lorem ipsum|\[insert)", text, re.I):
        info["warnings"].append("placeholder text found (TODO/TBD/lorem/[insert)")


def check_pptx(data, info):
    try:
        t = _docx.pptx_text(data)
    except Exception as e:
        info["errors"].append("cannot read pptx: %s" % e)
        return
    n = t.count("=== slide")
    info["checks"].append("pptx opens: %d slides" % n)
    if n == 0:
        info["errors"].append("presentation has no slides")


def check_pdf(data, info):
    if not data.startswith(b"%PDF-"):
        info["errors"].append("missing %PDF- header")
        return
    if b"%%EOF" not in data[-2048:]:
        info["warnings"].append("no %%EOF marker near the end (file may be truncated)")
    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(data)
        n = len(doc)
        chars = 0
        for i in range(min(n, 30)):
            tp = doc[i].get_textpage()
            chars += tp.count_chars()
        info["pages"] = n
        info["checks"].append("pdf opens: %d page(s), %d text chars in first %d" % (n, chars, min(n, 30)))
        if n == 0:
            info["errors"].append("pdf has no pages")
    except ImportError:
        n = len(re.findall(rb"/Type\s*/Page[^s]", data))
        info["pages"] = n
        info["checks"].append("pdf structure: ~%d page object(s)" % n)
        if n == 0:
            info["errors"].append("no page objects found")
    except Exception as e:
        info["errors"].append("pdf does not open: %s" % e)


def check_zip(data, info, depth=0):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        bad = z.testzip()
    except Exception as e:
        info["errors"].append("not a valid zip: %s" % e)
        return
    if bad:
        info["errors"].append("CRC error in %s" % bad)
    names = [n for n in z.namelist() if not n.endswith("/")]
    info["entries"] = names[:200]
    info["checks"].append("zip opens: %d file(s)" % len(names))
    if not names:
        info["errors"].append("zip is empty")
    junk = [n for n in names if n.startswith("__MACOSX") or n.endswith(".DS_Store") or "/.ipynb_checkpoints/" in n]
    if junk:
        info["warnings"].append("junk entries: %s" % junk[:5])
    unsafe = [n for n in names if n.startswith("/") or ".." in n.split("/")]
    if unsafe:
        info["errors"].append("unsafe paths: %s" % unsafe[:5])
    if depth == 0:
        for n in names[:60]:
            ext = os.path.splitext(n)[1].lower()
            if ext in (".py", ".json", ".xlsx", ".docx", ".pdf", ".ifc", ".csv"):
                sub = {"path": n, "errors": [], "warnings": [], "checks": []}
                try:
                    _dispatch(n, z.read(n), sub, None, depth + 1)
                except Exception as e:
                    sub["errors"].append(str(e))
                for e in sub["errors"]:
                    info["errors"].append("%s: %s" % (n, e))
                for w in sub["warnings"]:
                    info["warnings"].append("%s: %s" % (n, w))


def check_py(data, info, name):
    try:
        src = data.decode("utf-8")
    except UnicodeDecodeError:
        info["errors"].append("not UTF-8")
        return
    try:
        compile(src, name, "exec")
        info["checks"].append("python compiles (%d lines)" % src.count("\n"))
    except SyntaxError as e:
        info["errors"].append("SyntaxError line %s: %s" % (e.lineno, e.msg))


def check_json(data, info):
    try:
        obj = json.loads(data.decode("utf-8-sig"))
        info["checks"].append("valid JSON (%s)" % type(obj).__name__)
    except Exception as e:
        info["errors"].append("invalid JSON: %s" % e)


def check_csv(data, info):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
        info["warnings"].append("not UTF-8")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(x.strip() for x in r)]
    if not rows:
        info["errors"].append("CSV has no rows")
        return
    widths = {}
    for r in rows:
        widths[len(r)] = widths.get(len(r), 0) + 1
    info["checks"].append("csv: %d rows, columns per row %s" % (len(rows), dict(sorted(widths.items()))))
    if len(widths) > 1:
        info["warnings"].append("ragged CSV: rows have differing column counts %s" % dict(sorted(widths.items())))


def check_ifc(data, info):
    try:
        model = _ifc.parse(data)
        rep = _ifc.check(model)
    except Exception as e:
        info["errors"].append("IFC parse failed: %s" % e)
        return
    info["checks"].append("IFC %s: %d entities, %d products, %d storeys" % (rep["schema"], rep["entities"], rep["products"], rep["storeys"]))
    info["errors"] += rep["errors"]
    info["warnings"] += [w for w in rep["warnings"] if not w.startswith("unusual") and not w.startswith("no IFCBUILDINGSTOREY")]
    info["notes"] = [w for w in rep["warnings"] if w.startswith("unusual") or w.startswith("no IFCBUILDINGSTOREY")]


def check_text(data, info):
    try:
        t = data.decode("utf-8")
    except UnicodeDecodeError:
        info["warnings"].append("not UTF-8")
        t = data.decode("latin-1")
    info["checks"].append("text: %d lines, %d words" % (t.count("\n") + 1, len(t.split())))
    if not t.strip():
        info["errors"].append("file is blank")


def check_xml(data, info):
    from xml.etree import ElementTree as ET
    try:
        root = ET.fromstring(data)
        info["checks"].append("well-formed XML, root <%s>" % root.tag.split("}")[-1])
    except Exception as e:
        info["errors"].append("malformed XML: %s" % e)


def check_image(data, info):
    sig = {b"\x89PNG": "png", b"\xff\xd8\xff": "jpeg", b"GIF8": "gif", b"RIFF": "webp", b"BM": "bmp", b"II*\x00": "tiff", b"MM\x00*": "tiff"}
    kind = next((v for k, v in sig.items() if data.startswith(k)), None)
    if not kind:
        info["errors"].append("unrecognized image signature")
        return
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.verify()
        info["checks"].append("%s image %dx%d" % (kind, im.size[0], im.size[1]))
    except ImportError:
        info["checks"].append("%s signature ok" % kind)
    except Exception as e:
        info["errors"].append("image does not decode: %s" % e)


def _dispatch(path, data, info, cells, depth=0):
    ext = os.path.splitext(path)[1].lower()
    info["kind"] = ext.lstrip(".") or "file"
    if ext in (".xlsx", ".xlsm"):
        check_xlsx(data, info, cells)
    elif ext == ".docx":
        check_docx(data, info)
    elif ext == ".pptx":
        check_pptx(data, info)
    elif ext == ".pdf":
        check_pdf(data, info)
    elif ext == ".zip":
        check_zip(data, info, depth)
    elif ext == ".py":
        check_py(data, info, path)
    elif ext in (".json", ".geojson"):
        check_json(data, info)
    elif ext in (".csv", ".tsv"):
        check_csv(data, info)
    elif ext in (".ifc",):
        check_ifc(data, info)
    elif ext in (".xml", ".svg", ".kml", ".gpx"):
        check_xml(data, info)
    elif ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"):
        check_image(data, info)
    elif ext in (".step", ".stp"):
        if b"ISO-10303-21" not in data[:200] or b"END-ISO-10303-21" not in data[-300:]:
            info["errors"].append("not a complete STEP file")
        else:
            info["checks"].append("STEP envelope ok")
    elif ext == ".dxf":
        check_dxf(data, info)
    elif ext == ".eml":
        check_eml(data, info)
    elif ext in (".txt", ".md", ".rst", ".html", ".htm", ".tex", ".yaml", ".yml", ".ini", ".cfg", ".toml", ".sh", ".m", ".js", ".ts", ".sql", ".inp", ".dat", ".log", ""):
        check_text(data, info)
    else:
        info["checks"].append("%d bytes (no format-specific check for %s)" % (len(data), ext))


def check_dxf(data, info):
    try:
        d = _dxf.loads(data)
    except Exception as e:
        info["errors"].append("DXF does not parse: %s" % e)
        return
    rep = _dxf.check(d)
    info["errors"] += rep["errors"]
    info["warnings"] += rep["warnings"]
    ext = d.extents()
    info["checks"].append("DXF %s, %d entities, %d layers, units %s%s" % (
        d.version, len(d.entities), len(d.layers), d.units, ", extents %.4g x %.4g" % (ext[2] - ext[0], ext[3] - ext[1]) if ext else ""))
    if not d.entities:
        info["warnings"].append("DXF has no model-space entities")


def check_eml(data, info):
    msg = _eml.parse(data)
    missing = [h for h in ("From", "To", "Subject") if not msg[h]]
    if missing:
        info["warnings"].append("e-mail lacks header(s): " + ", ".join(missing))
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is None or not body.get_content().strip():
        info["errors"].append("e-mail has no text body")
    else:
        info["checks"].append("e-mail: %d chars body, %d attachment(s)" % (len(body.get_content()), len(list(msg.iter_attachments()))))


def validate(path, cells=None):
    info = {"path": path, "ok": False, "checks": [], "errors": [], "warnings": []}
    if not os.path.exists(path):
        parent = os.path.dirname(path) or "."
        near = sorted(os.listdir(parent))[:30] if os.path.isdir(parent) else []
        info["errors"].append("missing" + ("; directory contains: %s" % near if near else "; parent directory does not exist"))
        return info
    if os.path.isdir(path):
        files = []
        for root, dirs, fs in os.walk(path):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for f in fs:
                files.append(os.path.join(root, f))
        info["kind"] = "directory"
        info["checks"].append("directory with %d file(s)" % len(files))
        if not files:
            info["errors"].append("directory is empty")
        for f in files[:40]:
            sub = validate(f)
            for e in sub["errors"]:
                info["errors"].append("%s: %s" % (os.path.relpath(f, path), e))
            for w in sub["warnings"]:
                info["warnings"].append("%s: %s" % (os.path.relpath(f, path), w))
        info["ok"] = not info["errors"]
        return info
    size = os.path.getsize(path)
    info["bytes"] = size
    if size == 0:
        info["errors"].append("file is empty")
        return info
    with open(path, "rb") as f:
        data = f.read()
    try:
        _dispatch(path, data, info, cells)
    except Exception as e:
        info["errors"].append("validator error: %s: %s" % (type(e).__name__, e))
    info["ok"] = not info["errors"]
    return info
