"""Format checks for the deliverable types that dominate zip bundles:
CSV/TSV, Markdown, and members inside a zip. Fixtures are generated here."""

import io
import os
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "vt"))

import validate  # noqa: E402
import dxf  # noqa: E402
import docx  # noqa: E402
import docs_local  # noqa: E402


def write(path, data):
    mode = "wb" if isinstance(data, (bytes, bytearray)) else "w"
    with open(path, mode) as f:
        f.write(data)
    return path


class Formats(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fmt-")

    def path(self, name):
        return os.path.join(self.dir, name)

    def test_semicolon_csv_is_not_ragged(self):
        p = write(self.path("loads.csv"), "tag;kN;note\nB1;12.5;ok\nB2;9;ok\n")
        rep = validate.validate(p)
        self.assertTrue(rep["ok"], rep)
        self.assertTrue(any("semicolon" in c for c in rep["checks"]), rep)
        self.assertFalse(any("ragged" in w for w in rep["warnings"]), rep)

    def test_tsv_and_duplicate_headers(self):
        p = write(self.path("t.tsv"), "id\tqty\tqty\nA\t1\t2\n")
        rep = validate.validate(p)
        self.assertTrue(rep["ok"], rep)
        self.assertTrue(any("duplicate" in w for w in rep["warnings"]), rep)

    def test_ragged_comma_csv_warns(self):
        p = write(self.path("r.csv"), "a,b,c\n1,2\n3,4,5\n")
        rep = validate.validate(p)
        self.assertTrue(any("ragged" in w for w in rep["warnings"]), rep)

    def test_markdown_unclosed_fence(self):
        p = write(self.path("memo.md"), "# Memo\n\n```\nM = w L^2 / 8\n")
        rep = validate.validate(p)
        self.assertTrue(rep["ok"], rep)
        self.assertTrue(any("unclosed code fence" in w for w in rep["warnings"]), rep)

    def test_zip_checks_markdown_and_dxf_members(self):
        bad = self.path("bundle.zip")
        drawing = dxf.new_drawing("m", {"WALLS": 7})
        drawing.add([{"type": "LINE", "start": [0, 0], "end": [1, 0], "layer": "WALLS"}])
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("notes.md", "# Notes\n\n```\nunclosed\n")
            z.writestr("plan.dxf", drawing.text_out())
            z.writestr("table.csv", "a;b\n1;2\n")
            z.writestr("broken.dxf", "not a drawing")
        rep = validate.validate(bad)
        self.assertFalse(rep["ok"], rep)
        self.assertTrue(any(e.startswith("broken.dxf:") for e in rep["errors"]), rep)
        self.assertTrue(any("notes.md" in w and "unclosed" in w for w in rep["warnings"]), rep)
        self.assertFalse(any(e.startswith("plan.dxf:") for e in rep["errors"]), rep)
        self.assertFalse(any(e.startswith("table.csv:") for e in rep["errors"]), rep)

    def test_zip_listing_summarizes_members(self):
        buf = io.BytesIO()
        drawing = dxf.new_drawing("m", {"A": 1})
        drawing.add([{"type": "TEXT", "insert": [0, 0], "height": 1, "text": "GRID A", "layer": "A"}])
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("readme.md", "# Index\n\nSee the drawing.\n")
            z.writestr("sheet.dxf", drawing.text_out())
        text = docs_local.to_text("pack.zip", buf.getvalue())
        self.assertIn("readme.md", text)
        self.assertIn("# Index", text)
        self.assertIn("GRID A", text)

    def test_fenced_code_survives_md2docx(self):
        out = self.path("memo.docx")
        docx.write_markdown("# Calc\n\n```\nM = 18 * 7.5^2 / 8\n```\n\nDone.\n", out)
        text = docx.text(out)
        self.assertIn("M = 18 * 7.5^2 / 8", text)
        self.assertNotIn("```", text)


if __name__ == "__main__":
    unittest.main()
