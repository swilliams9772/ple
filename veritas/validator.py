"""Standalone validator run inside the task container. No external services."""

import os, sys, json, hashlib, zipfile, tempfile, shutil, math, re
from pathlib import Path
from xml.etree import ElementTree as ET


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify(path, cells=None):
    p = Path(path)
    require(p.is_file() and p.stat().st_size > 0, "missing or empty")
    ext = p.suffix.lower()
    info = {"bytes": p.stat().st_size, "kind": ext, "checks": ["nonempty"]}
    if cells:
        require(ext == ".xlsx", "cells require xlsx")
    if ext in (".xlsx", ".docx", ".pptx"):
        name = {
            ".xlsx": "xl/workbook.xml",
            ".docx": "word/document.xml",
            ".pptx": "ppt/presentation.xml",
        }[ext]
        with zipfile.ZipFile(p) as z:
            require(z.getinfo(name).file_size < 64_000_000, "oversized XML")
            require(
                sum(o.file_size for o in z.infolist()) < 512_000_000,
                "oversized package",
            )
            require(z.testzip() is None, "corrupt package")
            ET.fromstring(z.read(name))
            info["checks"].append("package CRC and main XML")
            if ext == ".xlsx":
                missing = errors = 0
                for f in z.namelist():
                    if not re.fullmatch(r"xl/worksheets/sheet\d+.xml", f):
                        continue
                    with z.open(f) as stream:
                        for _, elem in ET.iterparse(stream):
                            if elem.tag.endswith("}c"):
                                if elem.get("t") == "e":
                                    errors += 1
                                if elem.find("{*}f") is not None and elem.findtext(
                                    "{*}v"
                                ) in (None, ""):
                                    missing += 1
                                elem.clear()
                            elif elem.tag.endswith("}row"):
                                elem.clear()
                info.update(uncached_or_blank=missing, excel_errors=errors)
                info["warnings"] = (
                    ["Check formula caches and error cells against required outputs"]
                    if missing + errors
                    else []
                )
        if cells:
            import openpyxl

            book = openpyxl.load_workbook(p, read_only=True, data_only=True)
            try:
                for item in cells:
                    c = book[item["sheet"]][item["cell"]]
                    require(
                        c.data_type != "e" and c.value is not None,
                        "invalid required cell " + item["cell"],
                    )
                    if "expected" in item:
                        require(
                            math.isclose(
                                float(c.value),
                                float(item["expected"]),
                                abs_tol=float(item.get("tol", 1e-7)),
                                rel_tol=1e-9,
                            ),
                            "wrong total " + item["cell"],
                        )
                info["checks"].append("required cells")
            finally:
                book.close()
    elif ext == ".json":
        with p.open() as f:
            json.load(f, parse_constant=lambda _: require(False, "nonfinite"))
        info["checks"].append("JSON")
    elif ext == ".pdf":
        with p.open("rb") as f:
            require(f.read(5) == b"%PDF-", "bad PDF")
            f.seek(max(0, p.stat().st_size - 4096))
            require(b"%%EOF" in f.read(), "missing EOF")
        info["checks"].append("PDF markers only")
    elif ext == ".ifc":
        try:
            import ifcopenshell
        except ImportError:
            with p.open("rb") as f:
                require(b"ISO-10303-21" in f.read(512), "bad IFC")
            info["warnings"] = ["IFC header only. Check GUIDs and geometry separately"]
        else:
            model = ifcopenshell.open(str(p))
            guids = [e.GlobalId for e in model.by_type("IfcRoot")]
            require(
                guids
                and len(set(guids)) == len(guids)
                and all(
                    re.fullmatch(r"[0-3][0-9A-Za-z_$]{21}", g or "") for g in guids
                ),
                "invalid or duplicate GUID",
            )
            info.update(schema=model.schema, roots=len(guids))
            info["checks"].append("parse and GUIDs only")
    with p.open("rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1048576), b""):
            h.update(block)
    info["sha256"] = h.hexdigest()
    return info


def promote(target, candidate, original, expected, cells=None):
    p, q = Path(target), Path(candidate)
    require(
        not p.is_symlink() and p.suffix.lower() == q.suffix.lower(),
        "unsafe target or format mismatch",
    )
    require(p.resolve() != q.resolve(), "use a separate candidate")
    with tempfile.TemporaryDirectory(dir=p.parent) as tmp:
        staged = Path(tmp) / p.name
        shutil.copy2(q, staged)
        result = verify(staged, cells)
        require(
            result["sha256"] == expected and verify(p, cells)["sha256"] == original,
            "stale candidate or target",
        )
        os.replace(staged, p)
    return result


if __name__ == "__main__":
    args = json.loads(sys.argv[1])
    print(json.dumps(promote(**args) if "target" in args else verify(**args)))
