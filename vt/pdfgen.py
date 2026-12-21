"""Markdown/text -> PDF with standard Type1 fonts (stdlib, no dependencies).

Supports headings, paragraphs, bullets, pipe tables (monospaced, wrapped)
and page breaks. Characters outside Latin-1 are transliterated or replaced.
Letter size by default; page numbers in the footer.
"""

import re
import zlib

# Helvetica / Helvetica-Bold advance widths (1/1000 em) for chars 32..126 (standard AFM metrics).
HELV = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]
HELVB = [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584]
TRANSLIT = {"\u2013": "-", "\u2014": "--", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2022": "-", "\u2264": "<=", "\u2265": ">=", "\u2260": "!=", "\u2248": "~", "\u00d7": "x", "\u2192": "->", "\u2026": "...", "\u221a": "sqrt", "\u0394": "Delta", "\u03c6": "phi", "\u03a6": "Phi", "\u03b1": "alpha", "\u03b2": "beta", "\u03b3": "gamma", "\u03b4": "delta", "\u03bc": "u", "\u03c0": "pi", "\u03c3": "sigma", "\u03c4": "tau", "\u03b8": "theta", "\u03bb": "lambda", "\u03c9": "omega", "\u03a9": "Ohm", "\u2211": "Sum"}


def latin1(s):
    s = "".join(TRANSLIT.get(ch, ch) for ch in s)
    return s.encode("latin-1", "replace").decode("latin-1")


def width(s, size, bold=False, mono=False):
    if mono:
        return 0.6 * size * len(s)
    table = HELVB if bold else HELV
    return sum(table[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in s) * size / 1000.0


def wrap(s, size, max_w, bold=False, mono=False):
    words = s.split(" ")
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w) if cur else w
        if width(trial, size, bold, mono) <= max_w or not cur:
            while width(trial, size, bold, mono) > max_w and len(trial) > 1:
                cut = len(trial)
                while cut > 1 and width(trial[:cut], size, bold, mono) > max_w:
                    cut -= 1
                lines.append(trial[:cut])
                trial = trial[cut:]
            cur = trial
        else:
            lines.append(cur)
            cur = w
            while width(cur, size, bold, mono) > max_w and len(cur) > 1:
                cut = len(cur)
                while cut > 1 and width(cur[:cut], size, bold, mono) > max_w:
                    cut -= 1
                lines.append(cur[:cut])
                cur = cur[cut:]
    lines.append(cur)
    return lines


def esc(s):
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class Doc:
    def __init__(self, page=(612, 792), margin=54):
        self.W, self.H = page
        self.m = margin
        self.pages = []
        self.ops = []
        self.y = self.H - margin
        self.new_page()

    def new_page(self):
        if self.ops:
            self.pages.append(self.ops)
        self.ops = []
        self.y = self.H - self.m

    def need(self, h):
        if self.y - h < self.m + 20:
            self.new_page()

    def line(self, s, size=10.5, bold=False, mono=False, indent=0.0, lead=1.3):
        self.need(size * lead)
        font = "F3" if mono else ("F2" if bold else "F1")
        self.y -= size * lead
        self.ops.append("BT /%s %.1f Tf %.2f %.2f Td (%s) Tj ET" % (font, size, self.m + indent, self.y, esc(latin1(s))))

    def text(self, s, size=10.5, bold=False, mono=False, indent=0.0):
        for l in wrap(latin1(s), size, self.W - 2 * self.m - indent, bold, mono):
            self.line(l, size, bold, mono, indent)

    def rule(self):
        self.need(8)
        self.y -= 6
        self.ops.append("%.2f %.2f m %.2f %.2f l S" % (self.m, self.y, self.W - self.m, self.y))

    def space(self, h):
        self.y -= h

    def build(self):
        pages = self.pages + ([self.ops] if self.ops else [])
        objs = []

        def add(b):
            objs.append(b if isinstance(b, bytes) else b.encode("latin-1"))
            return len(objs)

        catalog = add("")
        pages_id = add("")
        f1 = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        f2 = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        f3 = add("<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")
        kids = []
        for n, ops in enumerate(pages, 1):
            footer = "BT /F1 8 Tf %.2f %.2f Td (Page %d of %d) Tj ET" % (self.W / 2 - 25, self.m / 2, n, len(pages))
            stream = zlib.compress(("\n".join(ops + [footer])).encode("latin-1"))
            content = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream")
            kids.append(add("<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] /Resources << /Font << /F1 %d 0 R /F2 %d 0 R /F3 %d 0 R >> >> /Contents %d 0 R >>" % (pages_id, self.W, self.H, f1, f2, f3, content)))
        objs[catalog - 1] = ("<< /Type /Catalog /Pages %d 0 R >>" % pages_id).encode()
        objs[pages_id - 1] = ("<< /Type /Pages /Kids [%s] /Count %d >>" % (" ".join("%d 0 R" % k for k in kids), len(kids))).encode()
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for i, b in enumerate(objs, 1):
            offsets.append(len(out))
            out += b"%d 0 obj\n" % i + b + b"\nendobj\n"
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
        for o in offsets:
            out += b"%010d 00000 n \n" % o
        out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, catalog, xref)
        return bytes(out)


def markdown_to_pdf(md, path):
    d = Doc()
    lines = md.replace("\r\n", "\n").split("\n")
    i = 0
    para = []

    def strip_inline(s):
        return re.sub(r"\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`", lambda m: m.group(1) or m.group(2) or m.group(3), s)

    def flush():
        if para:
            d.text(strip_inline(" ".join(p.strip() for p in para)))
            d.space(4)
            para.clear()

    while i < len(lines):
        s = lines[i].strip()
        if not s:
            flush()
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            flush()
            size = {1: 16, 2: 13.5, 3: 12}.get(len(m.group(1)), 11)
            d.need(size * 3)
            d.space(4)
            d.text(strip_inline(m.group(2)), size, bold=True)
            d.space(2)
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            flush()
            rows = [[c.strip() for c in s.strip("|").split("|")]]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            ncol = max(len(r) for r in rows)
            rows = [[strip_inline(latin1(c)) for c in r] + [""] * (ncol - len(r)) for r in rows]
            size = 8.5
            avail = int((d.W - 2 * d.m) / (0.6 * size))
            widths = [max(len(r[c]) for r in rows) for c in range(ncol)]
            total = sum(widths) + 3 * ncol
            if total > avail:
                widths = [max(4, int(w * (avail - 3 * ncol) / max(1, sum(widths)))) for w in widths]
            for k, r in enumerate(rows):
                cells = [wrap(r[c], size, widths[c] * 0.6 * size, mono=True) for c in range(ncol)]
                for j in range(max(len(c) for c in cells)):
                    d.line(" | ".join((cells[c][j] if j < len(cells[c]) else "").ljust(widths[c]) for c in range(ncol)), size, mono=True, lead=1.25)
                if k == 0:
                    d.line("-+-".join("-" * widths[c] for c in range(ncol)), size, mono=True, lead=1.1)
            d.space(6)
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", s):
            flush()
            d.rule()
            i += 1
            continue
        if s in ("\\pagebreak", "\\newpage", "<pagebreak>"):
            flush()
            d.new_page()
            i += 1
            continue
        m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", lines[i])
        if m:
            flush()
            depth = len(m.group(1)) // 2
            marker = "-" if m.group(2) in "-*+" else m.group(2)
            body = wrap(latin1(strip_inline(m.group(3))), 10.5, d.W - 2 * d.m - 18 - 12 * depth)
            for k, l in enumerate(body):
                d.line(((marker + " ") if k == 0 else "  ") + l, indent=6 + 12 * depth)
            i += 1
            continue
        if lines[i].startswith("    ") or lines[i].startswith("\t"):
            flush()
            d.line(lines[i].rstrip(), 9, mono=True)
            i += 1
            continue
        para.append(lines[i])
        i += 1
    flush()
    data = d.build()
    with open(path, "wb") as f:
        f.write(data)
    return {"path": path, "bytes": len(data), "pages": len(d.pages) + (1 if d.ops else 0)}
