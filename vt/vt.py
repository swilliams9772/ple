#!/usr/bin/env python3
"""vt: engineering toolkit CLI (stdlib only; Python 3.8+).

Library use from your own scripts:
    import sys; sys.path.insert(0, "/tmp/vt")
    import units, checks, optimize, solve, geometry, graph, xlsx, docx, pdfgen, ifc, dxf, eml, reconcile

Run `python3 /tmp/vt/vt.py help` for commands.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import units  # noqa: E402
import checks  # noqa: E402
import optimize  # noqa: E402
import solve  # noqa: E402
import geometry  # noqa: E402
import graph  # noqa: E402
import xlsx  # noqa: E402
import docx  # noqa: E402
import pdfgen  # noqa: E402
import ifc  # noqa: E402
import reconcile  # noqa: E402
import validate as _validate  # noqa: E402
import snap  # noqa: E402
import dxf  # noqa: E402
import eml  # noqa: E402

HELP = """vt commands (python3 /tmp/vt/vt.py CMD ...):
  calc "EXPR [to UNIT]"             units-aware arithmetic, e.g. calc "12 kip*ft / 2.5 in^3 to psi"
  convert VALUE FROM TO             e.g. convert 68 degF degC
  validate PATH [CELLS_JSON]        integrity check of a deliverable (xlsx/docx/pdf/zip/ifc/py/csv/json/dir)
  xlsx-dump FILE [SHEET]            text dump of values and formulas (with cached values)
  xlsx-recalc FILE [OUT]            evaluate formulas and store cached values (no Excel/LibreOffice needed)
  xlsx-write OUT SPEC.json          build a workbook from [{name, rows, bold_rows, widths}] then recalc
  docx-text FILE                    text with headings (#) and tables (|)
  md2docx IN.md OUT.docx [TITLE]    Markdown -> Word with real heading styles and tables
  md2pdf IN.md OUT.pdf              Markdown -> PDF (Helvetica, tables, page numbers)
  pptx-text FILE                    slide text
  ifc-summary FILE [N]              schema, units, storeys, products with bounding boxes (metres)
  ifc-check FILE                    integrity report (references, GlobalIds, containment, ...)
  ifc-clash FILE [TOL_M] [TYPES]    bounding-box clashes, TYPES comma-separated (e.g. IFCDUCTSEGMENT,IFCBEAM)
  ifc-psets FILE ID                 property/quantity sets of entity #ID (incl. type psets)
  dxf-summary FILE [N]              version, units, extents, layers, entity counts, blocks, dimensions, all text
  dxf-query FILE [TYPE] [LAYER] [TEXT]   entity geometry as JSON (handles, points, lengths, areas, attributes)
  dxf-check FILE                    structural report (sections, handles, $HANDSEED, undefined blocks/layers)
  dxf-edit IN OUT SPEC.json         {"layers":{name:color},"add":[entity specs],"set_text":[[old,new]],"delete":[handles]}
                                    keeps every untouched entity; entity spec e.g. {"type":"LWPOLYLINE","layer":"REV","points":[[x,y],..],"closed":true}
  dxf-new OUT SPEC.json             {"units":"mm","layers":{name:color},"add":[entity specs]} -> R12 DXF
  eml-text FILE                     headers, body, attachment list of an e-mail
  eml-write OUT SPEC.json           {"from","to":[..],"cc":[..],"subject","body","attachments":[paths],"in_reply_to"}
  guid [N | expand G | compress UUID]
  tags FILE...                      equipment/document identifier inventory across files (text/pdf/docx/xlsx)
  reconcile FACTS.json              compare [{key,value,unit,source,revision}] across sources
  select SPEC.json                  exact coupled selection: {"groups":{g:[{id,cost,use:{r:x}}]},"limits":{r:max}}
  lp SPEC.json                      linear/integer program: {"c":[],"A_ub":[[]],"b_ub":[],"A_eq":..,"integer":[i..]}
  route SPEC.json                   orthogonal grid routing around boxes: {"origin","cell","shape","obstacles":[[x0,y0,z0,x1,y1,z1]],"clearance","start","goal","bend_penalty"}
  snap save|hash|restore TAG PATHS_JSON
  selftest
Library: units.evaluate/convert, checks.balance/equilibrium2d/conservation/select, optimize.select_shared/linprog/milp/
golden/nelder_mead, solve.brentq/newton/fsolve/integrate/interp/interp2, geometry.clashes/segment_distance/
polygon_area/point_in_polygon, graph.dijkstra/astar_grid/mst, xlsx.load/write/recalc/dump, docx.write_markdown/text,
pdfgen.markdown_to_pdf, ifc.parse/check/Writer/compress_guid, dxf.load/new_drawing/check (Drawing.add/set_text/delete/save),
eml.text/write, reconcile.compare/inventory/revisions/Ledger."""


def out(obj):
    print(json.dumps(obj, default=str))


def read_json_arg(a):
    if os.path.exists(a):
        with open(a) as f:
            return json.load(f)
    return json.loads(a)


def file_text(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        return docx.text(path)
    if ext == ".pptx":
        return docx.pptx_text(path)
    if ext in (".xlsx", ".xlsm"):
        return xlsx.dump(path, max_rows=100000)
    if ext == ".dxf":
        return "\n".join(t[3] for t in dxf.load(path).texts())
    if ext == ".eml":
        with open(path, "rb") as f:
            return eml.text(f.read())
    if ext == ".zip":
        import zipfile
        with zipfile.ZipFile(path) as z:
            lines = ["[ZIP: %d entries]" % len(z.infolist())]
            for info in z.infolist()[:500]:
                lines.append("%10d  %s" % (info.file_size, info.filename))
            return "\n".join(lines)
    if ext == ".pdf":
        try:
            import pypdfium2 as pdfium
            d = pdfium.PdfDocument(path)
            return "\n".join(d[i].get_textpage().get_text_range() for i in range(len(d)))
        except ImportError:
            import subprocess
            try:
                return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, timeout=120).stdout
            except Exception:
                return ""
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def selftest():
    r = units.evaluate("12 kip*ft / 2.5 in^3 to psi")
    assert abs(r["value"] - 57600) < 1e-6, r
    assert abs(units.convert(212, "degF", "degC") - 100) < 1e-9
    assert checks.balance({"terms": [1, 2, -3]})["passed"]
    assert abs(solve.brentq(lambda x: x * x - 2, 0, 2) - 2 ** 0.5) < 1e-10
    lp = optimize.linprog([-1, -1], A_ub=[[1, 2], [3, 1]], b_ub=[4, 6])
    assert abs(lp["fun"] + 2.8) < 1e-9, lp
    g = graph.dijkstra({"a": [("b", 1), ("c", 4)], "b": [("c", 1)]}, "a")
    assert g[0]["c"] == 2, g
    assert geometry.box_overlap(geometry.box(0, 0, 0, 1, 1, 1), geometry.box(0.5, 0.5, 0.5, 2, 2, 2))
    tmp = os.environ.get("TMPDIR", "/tmp")
    p = os.path.join(tmp, "_vt_selftest.xlsx")
    rep = xlsx.write(p, [{"name": "S", "rows": [[1, 2, "=A1+B1*2"], ["=SUM(A1:C1)"]]}])
    b = xlsx.load(p)
    assert b.get("S", 1, 3).value == 5 and b.get("S", 2, 1).value == 8, rep
    os.remove(p)
    w = ifc.Writer()
    s = w.storey("L1", 0.0)
    w.element("IFCWALL", "W", s, box=(0, 0, 0, 4, 0.2, 3))
    m = ifc.parse(w.text())
    assert ifc.check(m)["ok"], ifc.check(m)
    d = dxf.new_drawing("mm", {"REV": 1})
    d.add([{"type": "LWPOLYLINE", "layer": "REV", "points": [[0, 0], [4, 0], [4, 3]], "closed": True}, {"type": "TEXT", "insert": [0, 5], "height": 2.5, "text": "P-101"}])
    d2 = dxf.parse(d.text_out())
    assert dxf.check(d2)["ok"] and abs(d2.entities[0].geometry()["area"] - 6) < 1e-9 and d2.texts()[0][3] == "P-101"
    g1 = ifc.new_guid()
    assert ifc.compress_guid(ifc.expand_guid(g1)) == g1
    print("ok")


def main(argv):
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP)
        return 0
    cmd, a = argv[0], argv[1:]
    if cmd == "selftest":
        selftest()
    elif cmd == "calc":
        out(units.evaluate(" ".join(a)))
    elif cmd == "convert":
        out({"value": units.convert(float(a[0]), a[1], a[2]), "unit": a[2]})
    elif cmd == "validate":
        if a and a[0].lstrip().startswith("{"):
            spec = json.loads(a[0])
            out(_validate.validate(spec["path"], spec.get("cells")))
        else:
            out(_validate.validate(a[0], read_json_arg(a[1]) if len(a) > 1 else None))
    elif cmd == "xlsx-dump":
        print(xlsx.dump(a[0], sheet=a[1] if len(a) > 1 else None))
    elif cmd == "xlsx-recalc":
        out(xlsx.recalc(a[0], a[1] if len(a) > 1 else None))
    elif cmd == "xlsx-write":
        out(xlsx.write(a[0], read_json_arg(a[1])))
    elif cmd == "docx-text":
        print(docx.text(a[0]))
    elif cmd == "pptx-text":
        print(docx.pptx_text(a[0]))
    elif cmd == "md2docx":
        with open(a[0], encoding="utf-8") as f:
            out(docx.write_markdown(f.read(), a[1], a[2] if len(a) > 2 else None))
    elif cmd == "md2pdf":
        with open(a[0], encoding="utf-8") as f:
            out(pdfgen.markdown_to_pdf(f.read(), a[1]))
    elif cmd == "ifc-summary":
        print(ifc.summary(ifc.load(a[0]), int(a[1]) if len(a) > 1 else 60))
    elif cmd == "ifc-check":
        out(ifc.check(ifc.load(a[0])))
    elif cmd == "ifc-clash":
        types = a[2].split(",") if len(a) > 2 else None
        out(ifc.clashes(ifc.load(a[0]), types, float(a[1]) if len(a) > 1 else 0.0))
    elif cmd == "ifc-psets":
        m = ifc.load(a[0])
        eid = int(a[1].lstrip("#"))
        e = m.entities.get(eid)
        out({"entity": repr(e)[:300], "psets": m.psets(eid), "container": m.container(eid), "storey": m.storey_of(eid), "material": m.material(eid), "bbox_m": m.bbox(eid)})
    elif cmd == "dxf-summary":
        print(dxf.load(a[0]).summary(int(a[1]) if len(a) > 1 else 60))
    elif cmd == "dxf-query":
        d = dxf.load(a[0])
        ents = d.query(a[1] if len(a) > 1 and a[1] not in ("", "*") else None, a[2] if len(a) > 2 and a[2] not in ("", "*") else None, a[3] if len(a) > 3 else None)
        out({"count": len(ents), "entities": [e.geometry() for e in ents[:2000]]})
    elif cmd == "dxf-check":
        out(dxf.check(dxf.load(a[0])))
    elif cmd in ("dxf-edit", "dxf-new"):
        spec = read_json_arg(a[2] if cmd == "dxf-edit" else a[1])
        d = dxf.load(a[0]) if cmd == "dxf-edit" else dxf.new_drawing(spec.get("units", "mm"))
        for name, color in (spec.get("layers") or {}).items():
            d.add_layer(name, color)
        changed = {"text_replacements": sum(d.set_text(o, n) for o, n in spec.get("set_text", [])),
                   "deleted": d.delete(spec["delete"]) if spec.get("delete") else 0,
                   "added": d.add(spec["add"]) if spec.get("add") else 0}
        rep = d.save(a[1] if cmd == "dxf-edit" else a[0])
        rep.update(changed, check=dxf.check(dxf.load(rep["path"])))
        out(rep)
    elif cmd == "eml-text":
        with open(a[0], "rb") as f:
            print(eml.text(f.read()))
    elif cmd == "eml-write":
        s = read_json_arg(a[1])
        out(eml.write(a[0], s["from"], s["to"], s["subject"], s["body"], s.get("cc"), s.get("attachments"), s.get("in_reply_to"), s.get("date")))
    elif cmd == "guid":
        if a and a[0] == "expand":
            out(ifc.expand_guid(a[1]))
        elif a and a[0] == "compress":
            out(ifc.compress_guid(a[1]))
        else:
            out([ifc.new_guid() for _ in range(int(a[0]) if a else 1)])
    elif cmd == "tags":
        docs = {p: file_text(p) for p in a}
        res = reconcile.inventory(docs)
        res["revisions"] = {p: reconcile.revisions(t) for p, t in docs.items()}
        out(res)
    elif cmd == "reconcile":
        out(reconcile.compare(read_json_arg(a[0])))
    elif cmd == "select":
        spec = read_json_arg(a[0])
        out(optimize.select_shared(spec["groups"], spec.get("limits"), spec.get("objective", "cost"), spec.get("minimize", True)))
    elif cmd == "lp":
        s = read_json_arg(a[0])
        if s.get("integer"):
            out(optimize.milp(s["c"], s.get("A_ub"), s.get("b_ub"), s.get("A_eq"), s.get("b_eq"), integer=s["integer"], upper=s.get("upper")))
        else:
            out(optimize.linprog(s["c"], s.get("A_ub"), s.get("b_ub"), s.get("A_eq"), s.get("b_eq")))
    elif cmd == "route":
        s = read_json_arg(a[0])
        gr = graph.Grid(s["origin"], s["cell"], s["shape"])
        for b in s.get("obstacles", []):
            gr.block_box(b, s.get("clearance", 0.0))
        st, go = gr.index(s["start"]), gr.index(s["goal"])
        gr.blocked.discard(st)
        gr.blocked.discard(go)
        cost, path = graph.astar_grid(gr, st, go, s.get("bend_penalty", 0.0))
        pts = graph.simplify([gr.center(i) for i in path]) if path else None
        out({"cost": cost, "points": pts, "bends": graph.count_bends(pts) if pts else None, "length": geometry.polyline_length(pts) if pts else None})
    elif cmd == "snap":
        op, tag, paths = a[0], a[1], read_json_arg(a[2])
        if op == "save":
            out(snap.save(tag, paths))
        elif op == "hash":
            out(snap.hashes(paths))
        elif op == "restore":
            out(snap.restore(tag, paths))
        else:
            raise SystemExit("snap save|hash|restore")
    else:
        print("unknown command %r\n%s" % (cmd, HELP))
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as e:
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
