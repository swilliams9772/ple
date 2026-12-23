"""DOCX text extraction and Markdown -> DOCX writing (stdlib).

md2docx supports headings (#..######), paragraphs, **bold**, *italic*,
`code`, fenced code blocks, bullet and numbered lists, pipe tables,
horizontal rules and page breaks (a line with \\pagebreak). Headings use
real Heading styles so outlines and tables of contents work.
"""

import datetime
import io
import re
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape


def _read(path):
    with open(path, "rb") as f:
        return f.read()

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def text(source, max_chars=None):
    """Paragraph and table text in document order; headings marked with #."""
    data = source if isinstance(source, (bytes, bytearray)) else _read(source)
    z = zipfile.ZipFile(io.BytesIO(data))
    root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(W + "body")
    out = []

    def para_text(p):
        parts = []
        for node in p.iter():
            if node.tag == W + "t":
                parts.append(node.text or "")
            elif node.tag == W + "tab":
                parts.append("\t")
            elif node.tag in (W + "br", W + "cr"):
                parts.append("\n")
        return "".join(parts)

    def style(p):
        ppr = p.find(W + "pPr")
        if ppr is not None:
            ps = ppr.find(W + "pStyle")
            if ps is not None:
                return ps.get(W + "val") or ""
        return ""

    for el in list(body) if body is not None else []:
        if el.tag == W + "p":
            t = para_text(el)
            st = style(el)
            m = re.match(r"(?i)heading\s*(\d)", st) or re.match(r"(?i)^(title)$", st)
            if m and t.strip():
                level = int(m.group(1)) if m.group(1).isdigit() else 1
                out.append("#" * level + " " + t)
            else:
                out.append(t)
        elif el.tag == W + "tbl":
            for tr in el.iter(W + "tr"):
                cells = [" ".join(para_text(p) for p in tc.iter(W + "p")).strip() for tc in tr.findall(W + "tc")]
                out.append("| " + " | ".join(cells) + " |")
            out.append("")
    result = "\n".join(out)
    for part in sorted(n for n in z.namelist() if re.match(r"word/(footnotes|endnotes|comments)\.xml$", n)):
        r = ET.fromstring(z.read(part))
        notes = ["".join(t.text or "" for t in p.iter(W + "t")) for p in r.iter(W + "p")]
        notes = [n for n in notes if n.strip()]
        if notes:
            result += "\n\n[%s]\n" % part.split("/")[-1] + "\n".join(notes)
    return result[:max_chars] if max_chars else result


def outline(source):
    return [l for l in text(source).splitlines() if l.startswith("#")]


INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`)")


def _runs(s):
    out = []
    for part in INLINE.split(s):
        if not part:
            continue
        props = ""
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            part, props = part[2:-2], "<w:b/>"
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            part, props = part[1:-1], '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            part, props = part[1:-1], "<w:i/>"
        rpr = "<w:rPr>%s</w:rPr>" % props if props else ""
        out.append('<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>' % (rpr, escape(part)))
    return "".join(out)


def _code(s):
    return ('<w:p><w:pPr><w:spacing w:after="0"/></w:pPr><w:r><w:rPr>'
            '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/><w:sz w:val="20"/>'
            '</w:rPr><w:t xml:space="preserve">%s</w:t></w:r></w:p>' % escape(s if s else " "))


def _para(s, style=None, ind=None, align=None):
    ppr = ""
    if style or ind or align:
        ppr = "<w:pPr>%s%s%s</w:pPr>" % (
            '<w:pStyle w:val="%s"/>' % style if style else "",
            '<w:ind w:left="%d" w:hanging="360"/>' % ind if ind else "",
            '<w:jc w:val="%s"/>' % align if align else "",
        )
    return "<w:p>%s%s</w:p>" % (ppr, _runs(s))


def _table(rows):
    ncols = max(len(r) for r in rows)
    width = int(9360 / max(1, ncols))
    grid = "".join('<w:gridCol w:w="%d"/>' % width for _ in range(ncols))
    xml = ['<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="5000" w:type="pct"/></w:tblPr><w:tblGrid>%s</w:tblGrid>' % grid]
    for i, r in enumerate(rows):
        cells = []
        for c in range(ncols):
            v = r[c] if c < len(r) else ""
            v = "**%s**" % v if i == 0 and v and not v.startswith("**") else v
            cells.append('<w:tc><w:tcPr><w:tcW w:w="%d" w:type="dxa"/></w:tcPr>%s</w:tc>' % (width, _para(v)))
        header = "<w:trPr><w:tblHeader/></w:trPr>" if i == 0 else ""
        xml.append("<w:tr>%s%s</w:tr>" % (header, "".join(cells)))
    xml.append("</w:tbl>")
    return "".join(xml) + "<w:p/>"


def _split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


def markdown_body(md):
    lines = md.replace("\r\n", "\n").split("\n")
    out = []
    i = 0
    para = []

    def flush():
        if para:
            out.append(_para(" ".join(x.strip() for x in para)))
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if not s:
            flush()
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            flush()
            level = len(m.group(1))
            out.append(_para(m.group(2).strip().rstrip("#").strip(), "Heading%d" % min(level, 4)))
            i += 1
            continue
        if s.startswith("```"):
            flush()
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                out.append(_code(lines[i]))
                i += 1
            if i < len(lines):
                i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            flush()
            rows = [_split_row(s)]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_row(lines[i]))
                i += 1
            out.append(_table(rows))
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", s):
            flush()
            out.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="auto"/></w:pBdr></w:pPr></w:p>')
            i += 1
            continue
        if s in ("\\pagebreak", "<pagebreak>", "\\newpage"):
            flush()
            out.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
            i += 1
            continue
        m = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$", line)
        if m:
            flush()
            depth = len(m.group(1).replace("\t", "    ")) // 2
            marker = "\u2022" if m.group(2) in "-*+" else m.group(2)
            out.append(_para(marker + "\t" + m.group(3), "ListParagraph", ind=720 + 360 * depth))
            i += 1
            continue
        para.append(line)
        i += 1
    flush()
    return "".join(out)


STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="240"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>%s<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="60"/></w:pPr></w:style><w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/><w:tblPr><w:tblCellMar><w:left w:w="108" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style><w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:basedOn w:val="TableNormal"/><w:tblPr><w:tblBorders><w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/></w:tblBorders></w:tblPr></w:style></w:styles>"""
HEADING = '<w:style w:type="paragraph" w:styleId="Heading%d"><w:name w:val="heading %d"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="%d" w:after="80"/><w:outlineLvl w:val="%d"/></w:pPr><w:rPr><w:b/><w:sz w:val="%d"/></w:rPr></w:style>'


def write_markdown(md, path, title=None, author="Engineering"):
    body = markdown_body(md)
    title = title or next((l.lstrip("# ").strip() for l in md.splitlines() if l.strip()), "Document")
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>%s<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>' % body)
    styles = STYLES % "".join(HEADING % (n, n, 360 if n == 1 else 240, n - 1, {1: 32, 2: 28, 3: 24, 4: 22}[n]) for n in range(1, 5))
    now = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>')
        z.writestr("word/_rels/document.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr("word/document.xml", doc)
        z.writestr("word/styles.xml", styles)
        z.writestr("docProps/core.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>%s</dc:title><dc:creator>%s</dc:creator><dcterms:created xsi:type="dcterms:W3CDTF">%s</dcterms:created></cp:coreProperties>' % (escape(title), escape(author), now))
    with open(path, "wb") as f:
        f.write(buf.getvalue())
    return {"path": path, "bytes": len(buf.getvalue()), "paragraphs": body.count("<w:p>") + body.count("<w:p/>"), "tables": body.count("<w:tbl>")}


def pptx_text(source):
    data = source if isinstance(source, (bytes, bytearray)) else _read(source)
    z = zipfile.ZipFile(io.BytesIO(data))
    A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
    out = []
    for n in slides:
        root = ET.fromstring(z.read(n))
        paras = ["".join(t.text or "" for t in p.iter(A + "t")) for p in root.iter(A + "p")]
        out.append("=== slide %s\n%s" % (re.findall(r"\d+", n)[-1], "\n".join(p for p in paras if p.strip())))
    return "\n".join(out)
