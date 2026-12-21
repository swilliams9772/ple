"""DXF (ASCII) reading, summarising, editing and writing, stdlib only.

Reading: load(path) / parse(text) -> Drawing with header variables, layers,
blocks, model-space entities (LINE, POINT, CIRCLE, ARC, ELLIPSE, LWPOLYLINE,
POLYLINE/VERTEX, SPLINE, TEXT, MTEXT, INSERT with ATTRIBs, DIMENSION, ...),
plain text of TEXT/MTEXT/ATTRIB, and extents with block inserts expanded.

Editing keeps the file as its original (code, value) pairs, so everything not
touched is written back unchanged: add_layer, add (entities), set_text,
delete (by handle), save. New entities get handles, an owner and subclass
markers when the file is AutoCAD 2000 (AC1015) or later; R12 files get the
plain R12 form.

Writing: new_drawing() returns an empty R12 drawing to which add() works the
same way.

Entity specs for add(): {"type": "LINE", "layer": "A-WALL", "start": [x, y], "end": [x, y]},
{"type": "LWPOLYLINE", "points": [[x, y], ...], "closed": true},
{"type": "CIRCLE", "center": [x, y], "radius": r}, {"type": "ARC", "center", "radius", "start_angle", "end_angle"},
{"type": "TEXT", "insert": [x, y], "height": h, "text": "...", "rotation": 0},
{"type": "MTEXT", "insert": [x, y], "height": h, "text": "line1\\nline2", "width": w},
{"type": "POINT", "location": [x, y]}. Optional "color" (ACI int) on any.
"""

import math
import re

UNITS = {0: "unitless", 1: "in", 2: "ft", 3: "mi", 4: "mm", 5: "cm", 6: "m", 7: "km", 8: "microinch", 9: "mil", 10: "yd",
         11: "angstrom", 12: "nm", 13: "micron", 14: "dm", 15: "dam", 16: "hm", 17: "Gm", 18: "AU", 19: "ly", 20: "pc"}
UNIT_M = {"in": 0.0254, "ft": 0.3048, "mi": 1609.344, "mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0, "yd": 0.9144,
          "dm": 0.1, "micron": 1e-6, "nm": 1e-9}
VERSIONS = {"AC1009": "R12", "AC1012": "R13", "AC1014": "R14", "AC1015": "R2000", "AC1018": "R2004", "AC1021": "R2007",
            "AC1024": "R2010", "AC1027": "R2013", "AC1032": "R2018"}


class DXFError(ValueError):
    pass


# ------------------------------------------------------------------ pairs

def read_text(path):
    with open(path, "rb") as f:
        return decode(f.read())


def decode(data):
    if data.startswith(b"AutoCAD Binary DXF"):
        raise DXFError("binary DXF is not supported; ask for or export an ASCII DXF")
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def to_pairs(text):
    lines = text.splitlines()
    if len(lines) % 2:
        if lines and not lines[-1].strip():
            lines = lines[:-1]
        else:
            lines.append("")
    pairs = []
    for i in range(0, len(lines) - 1, 2):
        c = lines[i].strip()
        try:
            code = int(c)
        except ValueError:
            raise DXFError("line %d: group code expected, got %r" % (i + 1, c[:40]))
        pairs.append((code, lines[i + 1].rstrip("\r")))
    return pairs


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ entities

def _point(fields, base=10):
    x = y = z = None
    for c, v in fields:
        if c == base:
            x = num(v)
        elif c == base + 10:
            y = num(v)
        elif c == base + 20:
            z = num(v)
    if x is None or y is None:
        return None
    return (x, y, z or 0.0)


def _get(fields, code, default=None):
    for c, v in fields:
        if c == code:
            return v
    return default


MTEXT_CODES = re.compile(r"\\[ACcFfHhQqTtWw][^;\\]*;|\\[LlOoKk]|\\S[^;]*;|[{}]")


def clean_mtext(s):
    s = s.replace("\\P", "\n").replace("\\~", " ")
    s = MTEXT_CODES.sub("", s)
    s = s.replace("\\\\", "\\")
    return s.replace("%%c", "Ø").replace("%%d", "°").replace("%%p", "±").replace("%%C", "Ø").replace("%%D", "°").replace("%%P", "±")


class Entity:
    __slots__ = ("type", "fields", "start", "end", "children")

    def __init__(self, etype, fields, start=None, end=None):
        self.type = etype
        self.fields = fields
        self.start = start
        self.end = end
        self.children = []

    @property
    def layer(self):
        return _get(self.fields, 8, "0")

    @property
    def handle(self):
        return _get(self.fields, 5)

    @property
    def color(self):
        v = _get(self.fields, 62)
        return int(num(v)) if v is not None else None

    def text(self):
        t = self.type
        if t == "MTEXT":
            parts = [v for c, v in self.fields if c == 3] + [v for c, v in self.fields if c == 1]
            return clean_mtext("".join(parts))
        if t in ("TEXT", "ATTRIB", "ATTDEF"):
            return clean_mtext(_get(self.fields, 1, ""))
        if t == "DIMENSION":
            override = _get(self.fields, 1, "")
            meas = self.measurement()
            shown = ("%.6g" % meas) if meas is not None else ""
            if override and override not in ("<>", " "):
                return clean_mtext(override.replace("<>", shown))
            return shown
        return ""

    def measurement(self):
        """DIMENSION value: group 42, else computed from definition points for linear/aligned dims."""
        if self.type != "DIMENSION":
            return None
        v = _get(self.fields, 42)
        if v is not None and num(v, None) is not None and num(v) > 0:
            return num(v)
        kind = int(num(_get(self.fields, 70, 0))) & 7
        p13, p14 = _point(self.fields, 13), _point(self.fields, 14)
        if kind in (0, 1) and p13 and p14:
            if kind == 1:
                return math.dist(p13[:2], p14[:2])
            th = math.radians(num(_get(self.fields, 50)))
            return abs((p14[0] - p13[0]) * math.cos(th) + (p14[1] - p13[1]) * math.sin(th))
        return None

    def points(self):
        """Characteristic points in the entity's own coordinates (for extents)."""
        t, f = self.type, self.fields
        if t == "LINE":
            return [p for p in (_point(f, 10), _point(f, 11)) if p]
        if t in ("POINT", "TEXT", "MTEXT", "INSERT", "ATTRIB"):
            p = _point(f, 10)
            return [p] if p else []
        if t in ("CIRCLE", "ARC"):
            c, r = _point(f, 10), num(_get(f, 40))
            if not c:
                return []
            if t == "CIRCLE":
                return [(c[0] - r, c[1] - r, c[2]), (c[0] + r, c[1] + r, c[2])]
            a0, a1 = num(_get(f, 50)), num(_get(f, 51))
            if a1 < a0:
                a1 += 360.0
            angs = [a0, a1] + [k * 90.0 for k in range(int(a0 // 90) + 1, int(a1 // 90) + 1)]
            return [(c[0] + r * math.cos(math.radians(a)), c[1] + r * math.sin(math.radians(a)), c[2]) for a in angs]
        if t == "ELLIPSE":
            c, m, ratio = _point(f, 10), _point(f, 11), num(_get(f, 40), 1.0)
            if not c or not m:
                return []
            a = math.hypot(m[0], m[1])
            b = a * ratio
            return [(c[0] - a, c[1] - a, c[2]), (c[0] + a, c[1] + a, c[2])] if b <= a else [(c[0] - b, c[1] - b, c[2]), (c[0] + b, c[1] + b, c[2])]
        if t in ("LWPOLYLINE", "SPLINE"):
            xs = [num(v) for c, v in f if c == 10]
            ys = [num(v) for c, v in f if c == 20]
            return [(x, y, 0.0) for x, y in zip(xs, ys)]
        if t == "POLYLINE":
            return [p for p in (_point(v.fields, 10) for v in self.children if v.type == "VERTEX") if p]
        if t in ("SOLID", "3DFACE", "TRACE"):
            return [p for p in (_point(f, b) for b in (10, 11, 12, 13)) if p]
        if t == "DIMENSION":
            return [p for p in (_point(f, b) for b in (13, 14, 10)) if p]
        return []

    def geometry(self):
        t, f = self.type, self.fields
        g = {"type": t, "layer": self.layer}
        if self.handle:
            g["handle"] = self.handle
        if t == "LINE":
            a, b = _point(f, 10), _point(f, 11)
            g.update(start=a, end=b, length=math.dist(a, b) if a and b else None)
        elif t in ("CIRCLE", "ARC"):
            g.update(center=_point(f, 10), radius=num(_get(f, 40)))
            if t == "ARC":
                g.update(start_angle=num(_get(f, 50)), end_angle=num(_get(f, 51)))
        elif t in ("LWPOLYLINE", "POLYLINE"):
            pts = self.points()
            closed = bool(int(num(_get(f, 70, 0))) & 1)
            g.update(points=[p[:2] for p in pts], closed=closed, length=_poly_len(pts, closed))
            if closed and len(pts) >= 3:
                g["area"] = abs(_shoelace(pts))
        elif t in ("TEXT", "MTEXT", "ATTRIB"):
            g.update(insert=_point(f, 10), height=num(_get(f, 40)), text=self.text())
        elif t == "INSERT":
            g.update(block=_get(f, 2), insert=_point(f, 10), scale=(num(_get(f, 41), 1.0), num(_get(f, 42), 1.0)),
                     rotation=num(_get(f, 50)), attributes={_get(a.fields, 2): a.text() for a in self.children if a.type == "ATTRIB"})
        elif t == "DIMENSION":
            g.update(text=self.text(), measurement=self.measurement(), block=_get(f, 2))
        elif t == "POINT":
            g.update(location=_point(f, 10))
        return g


def _apply(xf, x, y):
    a, b, c, d, e, f = xf
    return (a * x + b * y + e, c * x + d * y + f)


def _compose(outer, inner):
    a, b, c, d, e, f = outer
    A, B, C, D, E, F = inner
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, a * E + b * F + e, c * E + d * F + f)


def _arc_box(cx, cy, r, a0, a1):
    if a1 < a0:
        a1 += 360.0
    angs = [a0, a1] + [k * 90.0 for k in range(int(math.floor(a0 / 90.0)) + 1, int(math.floor(a1 / 90.0)) + 1)]
    return [(cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))) for a in angs]


def _curve_points(e, xf):
    c, r = _point(e.fields, 10), num(_get(e.fields, 40))
    if not c:
        return []
    a0, a1 = (num(_get(e.fields, 50)), num(_get(e.fields, 51))) if e.type == "ARC" else (0.0, 360.0)
    a, b, cc, d = xf[:4]
    sx, sy = math.hypot(a, cc), math.hypot(b, d)
    det = a * d - b * cc
    cx, cy = _apply(xf, c[0], c[1])
    if abs(sx - sy) <= 1e-12 * max(sx, sy, 1.0) and abs(a * b + cc * d) <= 1e-12 * max(sx * sy, 1.0) and det > 0:
        rot = math.degrees(math.atan2(cc, a))
        if e.type == "CIRCLE":
            return [(cx - r * sx, cy - r * sx), (cx + r * sx, cy + r * sx)]
        return _arc_box(cx, cy, r * sx, a0 + rot, a1 + rot)
    # general affine: point(t) = C + r*(col0*cos t + col1*sin t); x/y extremes at t = atan2(b, a), atan2(d, cc) (+180)
    if e.type == "CIRCLE":
        hx, hy = r * math.hypot(a, b), r * math.hypot(cc, d)
        return [(cx - hx, cy - hy), (cx + hx, cy + hy)]
    if a1 < a0:
        a1 += 360.0
    cand = [a0, a1]
    for base in (math.degrees(math.atan2(b, a)), math.degrees(math.atan2(d, cc))):
        t = base + 180.0 * math.ceil((a0 - base) / 180.0)
        while t <= a1:
            cand.append(t)
            t += 180.0
    return [_apply(xf, c[0] + r * math.cos(math.radians(t)), c[1] + r * math.sin(math.radians(t))) for t in cand]


def _poly_len(pts, closed):
    if len(pts) < 2:
        return 0.0
    seq = list(pts) + ([pts[0]] if closed else [])
    return sum(math.dist(seq[i], seq[i + 1]) for i in range(len(seq) - 1))


def _shoelace(pts):
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))


def _entities(pairs, i, stop_names, n=None):
    """Parse entities from pairs[i] (a code-0 pair) until a code-0 in stop_names or index n. Returns (list, index)."""
    out = []
    n = len(pairs) if n is None else n
    while i < n:
        code, val = pairs[i]
        if code != 0:
            i += 1
            continue
        if val in stop_names:
            return out, i
        j = i + 1
        while j < n and pairs[j][0] != 0:
            j += 1
        ent = Entity(val, pairs[i + 1:j], i, j)
        i = j
        if val in ("POLYLINE",) or (val == "INSERT" and _get(ent.fields, 66) == "1"):
            while i < n and pairs[i][0] == 0 and pairs[i][1] in ("VERTEX", "ATTRIB"):
                j = i + 1
                while j < n and pairs[j][0] != 0:
                    j += 1
                ent.children.append(Entity(pairs[i][1], pairs[i + 1:j], i, j))
                i = j
            if i < n and pairs[i] == (0, "SEQEND"):
                j = i + 1
                while j < n and pairs[j][0] != 0:
                    j += 1
                i = j
            ent.end = i
        out.append(ent)
    return out, i


class Drawing:
    def __init__(self, pairs):
        self.pairs = pairs
        self.header = {}
        self.layers = {}
        self.layer_table = None
        self.blocks = {}
        self.entities = []
        self.sections = {}
        self.msp_owner = None
        self._index()

    def _index(self):
        p = self.pairs
        n = len(p)
        self.header, self.layers, self.blocks, self.entities, self.sections = {}, {}, {}, [], {}
        i = 0
        while i < n:
            if p[i] == (0, "SECTION") and i + 1 < n and p[i + 1][0] == 2:
                name = p[i + 1][1].strip()
                j = i + 2
                while j < n and p[j] != (0, "ENDSEC"):
                    j += 1
                self.sections[name] = (i, j)
                if name == "HEADER":
                    self._header(i + 2, j)
                elif name == "TABLES":
                    self._tables(i + 2, j)
                elif name == "BLOCKS":
                    self._blocks(i + 2, j)
                elif name == "ENTITIES":
                    self.entities, _ = _entities(p, i + 2, ("ENDSEC",), j)
                i = j + 1
            else:
                i += 1

    def _header(self, i, j):
        var = None
        vals = []
        for code, val in self.pairs[i:j]:
            if code == 9:
                if var:
                    self.header[var] = vals[0][1] if len(vals) == 1 else tuple(num(v) for _, v in vals)
                var, vals = val.strip(), []
            elif var:
                vals.append((code, val.strip()))
        if var:
            self.header[var] = vals[0][1] if len(vals) == 1 else tuple(num(v) for _, v in vals)

    def _tables(self, i, j):
        p = self.pairs
        k = i
        table = None
        while k < j:
            code, val = p[k]
            if code == 0 and val == "TABLE":
                table = p[k + 1][1].strip() if k + 1 < j else None
                if table == "LAYER":
                    self.layer_table = k
            elif code == 0 and val == "ENDTAB":
                table = None
            elif code == 0 and table in ("LAYER", "BLOCK_RECORD") and val == table:
                e = k + 1
                while e < j and p[e][0] != 0:
                    e += 1
                f = p[k + 1:e]
                if table == "LAYER":
                    color = int(num(_get(f, 62, 7)))
                    self.layers[_get(f, 2, "")] = {"color": abs(color), "off": color < 0, "frozen": bool(int(num(_get(f, 70, 0))) & 1),
                                                   "linetype": _get(f, 6), "handle": _get(f, 5)}
                elif _get(f, 2, "").upper() == "*MODEL_SPACE":
                    self.msp_owner = _get(f, 5)
                k = e
                continue
            k += 1

    def _blocks(self, i, j):
        p = self.pairs
        k = i
        while k < j:
            if p[k] == (0, "BLOCK"):
                e = k + 1
                while e < j and p[e][0] != 0:
                    e += 1
                f = p[k + 1:e]
                name = _get(f, 2, "")
                ents, end = _entities(p, e, ("ENDBLK",), j)
                self.blocks[name] = {"base": _point(f, 10) or (0, 0, 0), "entities": ents}
                k = end + 1
            else:
                k += 1

    # ------------------------------------------------------------ queries
    @property
    def version(self):
        return self.header.get("$ACADVER", "AC1009")

    @property
    def units(self):
        return UNITS.get(int(num(self.header.get("$INSUNITS", 0))), "unknown")

    def query(self, etype=None, layer=None, text=None):
        types = {t.upper() for t in ([etype] if isinstance(etype, str) else (etype or []))}
        out = []
        for e in self.entities:
            if types and e.type not in types:
                continue
            if layer and e.layer.lower() != layer.lower():
                continue
            if text and text.lower() not in self.all_text(e).lower():
                continue
            out.append(e)
        return out

    def dim_text(self, e):
        """Displayed dimension text: rendered text in its anonymous block, else value/override."""
        b = self.blocks.get(_get(e.fields, 2, "") or "")
        if b:
            shown = [x.text() for x in b["entities"] if x.type in ("MTEXT", "TEXT") and x.text()]
            if shown:
                return " ".join(shown)
        return e.text()

    def all_text(self, e):
        parts = [e.text()] + [c.text() for c in e.children if c.type == "ATTRIB"]
        return " ".join(x for x in parts if x)

    def texts(self, include_blocks=True):
        """[(layer, x, y, text, source)] for TEXT/MTEXT/ATTRIB/DIMENSION in model space (+ block definitions)."""
        out = []
        for e in self.entities:
            p = _point(e.fields, 10) or (None, None, None)
            t = e.text()
            if t:
                out.append((e.layer, p[0], p[1], t, e.type))
            for c in e.children:
                if c.type == "ATTRIB" and c.text():
                    q = _point(c.fields, 10) or p
                    out.append((c.layer, q[0], q[1], "%s=%s" % (_get(c.fields, 2, ""), c.text()), "ATTRIB"))
        if include_blocks:
            for name, b in self.blocks.items():
                if name.startswith("*"):
                    continue
                for e in b["entities"]:
                    t = e.text()
                    if t and e.type in ("TEXT", "MTEXT"):
                        out.append((e.layer, None, None, t, "BLOCK:" + name))
        return out

    def extents(self, entities=None, xf=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0), depth=0):
        """(xmin, ymin, xmax, ymax) of entities (default model space), block inserts expanded through
        their transforms. Circles/arcs are exact under any affine block transform;
        polyline bulges are ignored. ATTDEFs (definitions) are skipped."""
        pts = []
        for e in (self.entities if entities is None else entities):
            if e.type == "ATTDEF":
                continue
            if e.type == "INSERT" and depth < 8:
                b = self.blocks.get(_get(e.fields, 2, ""))
                if b:
                    ins = _point(e.fields, 10) or (0, 0, 0)
                    sx, sy = num(_get(e.fields, 41), 1.0), num(_get(e.fields, 42), 1.0)
                    rot = math.radians(num(_get(e.fields, 50)))
                    co, si = math.cos(rot), math.sin(rot)
                    bx, by = b["base"][0], b["base"][1]
                    local = (co * sx, -si * sy, si * sx, co * sy, 0.0, 0.0)
                    local = (local[0], local[1], local[2], local[3],
                             ins[0] - (local[0] * bx + local[1] * by), ins[1] - (local[2] * bx + local[3] * by))
                    ext = self.extents(b["entities"], _compose(xf, local), depth + 1)
                    if ext:
                        pts += [(ext[0], ext[1]), (ext[2], ext[3])]
                    continue
            if e.type in ("CIRCLE", "ARC"):
                pts += _curve_points(e, xf)
                continue
            pts.extend(_apply(xf, p[0], p[1]) for p in e.points())
        if not pts:
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    def summary(self, max_items=60):
        types, per_layer, inserts = {}, {}, {}
        for e in self.entities:
            types[e.type] = types.get(e.type, 0) + 1
            per_layer[e.layer] = per_layer.get(e.layer, 0) + 1
            if e.type == "INSERT":
                b = _get(e.fields, 2, "")
                inserts[b] = inserts.get(b, 0) + 1
        ext = self.extents()
        lines = ["DXF %s (%s), units %s, %d model-space entities, %d layers, %d blocks" % (
            self.version, VERSIONS.get(self.version, "?"), self.units, len(self.entities), len(self.layers),
            len([b for b in self.blocks if not b.startswith("*")]))]
        if ext:
            lines.append("extents: x %.4g..%.4g, y %.4g..%.4g (size %.4g x %.4g %s)" % (ext[0], ext[2], ext[1], ext[3], ext[2] - ext[0], ext[3] - ext[1], self.units))
        lines.append("entity types: " + ", ".join("%s %d" % kv for kv in sorted(types.items(), key=lambda kv: -kv[1])))
        lines.append("layers (entities): " + ", ".join("%s (%d)%s" % (name, per_layer.get(name, 0), " off" if info["off"] else "")
                                                       for name, info in sorted(self.layers.items())))
        extra = sorted(set(per_layer) - set(self.layers))
        if extra:
            lines.append("layers used but not in table: " + ", ".join(extra))
        if inserts:
            lines.append("block inserts: " + ", ".join("%s x%d" % kv for kv in sorted(inserts.items(), key=lambda kv: -kv[1])[:max_items]))
        dims = [e for e in self.entities if e.type == "DIMENSION"]
        if dims:
            lines.append("dimensions: " + "; ".join("%s [%s]" % (self.dim_text(d), d.layer) for d in dims[:max_items]))
        txt = self.texts()
        if txt:
            lines.append("text (%d):" % len(txt))
            for layer, x, y, t, src in txt[:max_items * 3]:
                pos = "(%.4g, %.4g)" % (x, y) if x is not None else ""
                lines.append("  [%s %s] %s %s" % (layer, src, pos, t.replace("\n", " / ")[:200]))
            if len(txt) > max_items * 3:
                lines.append("  ... %d more" % (len(txt) - max_items * 3))
        return "\n".join(lines)

    # ------------------------------------------------------------ editing
    def _handles(self):
        hs = []
        for c, v in self.pairs:
            if c in (5, 105):
                try:
                    hs.append(int(v.strip(), 16))
                except ValueError:
                    pass
        seed = self.header.get("$HANDSEED")
        if isinstance(seed, str):
            try:
                hs.append(int(seed, 16) - 1)
            except ValueError:
                pass
        return max(hs) if hs else 0x20

    def _modern(self):
        return self.version >= "AC1015"

    def _new_handle(self):
        self._next = getattr(self, "_next", None) or self._handles() + 1
        h = "%X" % self._next
        self._next += 1
        return h

    def _set_handseed(self):
        if not self._modern() or getattr(self, "_next", None) is None:
            return
        for k, (c, v) in enumerate(self.pairs):
            if c == 9 and v.strip() == "$HANDSEED" and k + 1 < len(self.pairs):
                self.pairs[k + 1] = (5, "%X" % self._next)
                return

    def add_layer(self, name, color=7, linetype="CONTINUOUS"):
        if name in self.layers:
            return False
        if self.layer_table is None:
            raise DXFError("drawing has no LAYER table")
        k = self.layer_table + 1
        while k < len(self.pairs) and self.pairs[k] != (0, "ENDTAB"):
            k += 1
        if self._modern():
            table_handle = _get(self.pairs[self.layer_table + 1:self.layer_table + 6], 5, "0")
            rec = [(0, "LAYER"), (5, self._new_handle()), (330, table_handle), (100, "AcDbSymbolTableRecord"), (100, "AcDbLayerTableRecord"),
                   (2, name), (70, "0"), (62, str(int(color))), (6, linetype), (370, "-3")]
        else:
            rec = [(0, "LAYER"), (2, name), (70, "0"), (62, str(int(color))), (6, linetype)]
        self.pairs[k:k] = rec
        self._set_handseed()
        self._index()
        return True

    def _entity_pairs(self, spec):
        t = spec["type"].upper()
        layer = spec.get("layer", "0")
        modern = self._modern()
        head = [(0, t)]
        if modern:
            head += [(5, self._new_handle()), (330, self.msp_owner or "1F"), (100, "AcDbEntity")]
        head.append((8, layer))
        if spec.get("color") is not None:
            head.append((62, str(int(spec["color"]))))

        def xyz(base, p):
            p = list(p) + [0.0] * (3 - len(p))
            return [(base, _f(p[0])), (base + 10, _f(p[1])), (base + 20, _f(p[2]))]

        if t == "LINE":
            return head + ([(100, "AcDbLine")] if modern else []) + xyz(10, spec["start"]) + xyz(11, spec["end"])
        if t == "POINT":
            return head + ([(100, "AcDbPoint")] if modern else []) + xyz(10, spec["location"])
        if t == "CIRCLE":
            return head + ([(100, "AcDbCircle")] if modern else []) + xyz(10, spec["center"]) + [(40, _f(spec["radius"]))]
        if t == "ARC":
            return (head + ([(100, "AcDbCircle")] if modern else []) + xyz(10, spec["center"]) + [(40, _f(spec["radius"]))]
                    + ([(100, "AcDbArc")] if modern else []) + [(50, _f(spec["start_angle"])), (51, _f(spec["end_angle"]))])
        if t == "TEXT":
            body = xyz(10, spec["insert"]) + [(40, _f(spec.get("height", 2.5))), (1, _one_line(spec["text"]))]
            if spec.get("rotation"):
                body.append((50, _f(spec["rotation"])))
            if modern:
                return head + [(100, "AcDbText")] + body + [(100, "AcDbText")]
            return head + body
        if t == "MTEXT":
            if not modern:
                spec = dict(spec, type="TEXT")
                lines = str(spec["text"]).split("\n")
                out = []
                h = float(spec.get("height", 2.5))
                x, y = spec["insert"][0], spec["insert"][1]
                for n, line in enumerate(lines):
                    out += self._entity_pairs(dict(spec, text=line, insert=[x, y - n * h * 1.6]))
                return out
            text = str(spec["text"]).replace("\r", "").replace("\n", "\\P")
            chunks = [text[i:i + 250] for i in range(0, len(text), 250)] or [""]
            body = xyz(10, spec["insert"]) + [(40, _f(spec.get("height", 2.5))), (41, _f(spec.get("width", 0.0))), (71, "1"), (72, "5")]
            body += [(3, c) for c in chunks[:-1]] + [(1, chunks[-1])]
            return head + [(100, "AcDbMText")] + body
        if t in ("LWPOLYLINE", "POLYLINE"):
            pts = spec["points"]
            closed = 1 if spec.get("closed") else 0
            if modern:
                body = [(100, "AcDbPolyline"), (90, str(len(pts))), (70, str(closed)), (43, "0.0")]
                for p in pts:
                    body += [(10, _f(p[0])), (20, _f(p[1]))]
                head[0] = (0, "LWPOLYLINE")
                return head + body
            head[0] = (0, "POLYLINE")
            out = head + [(66, "1"), (10, "0.0"), (20, "0.0"), (30, "0.0"), (70, str(closed))]
            for p in pts:
                out += [(0, "VERTEX"), (8, layer)] + xyz(10, p)
            return out + [(0, "SEQEND"), (8, layer)]
        raise DXFError("unsupported entity type for add(): %s" % t)

    def add(self, specs):
        """Append entities to model space. Returns new handles (modern files) or count."""
        if "ENTITIES" not in self.sections:
            raise DXFError("drawing has no ENTITIES section")
        for s in specs:
            if s.get("layer") and s["layer"] not in self.layers:
                self.add_layer(s["layer"], s.get("layer_color", 7))
        new = []
        handles = []
        for s in specs:
            ps = self._entity_pairs(s)
            handles += [v for c, v in ps if c == 5]
            new += ps
        end = self.sections["ENTITIES"][1]
        self.pairs[end:end] = new
        self._set_handseed()
        self._index()
        return handles or len(specs)

    def delete(self, handles):
        hs = {h.upper() for h in handles}
        doomed = [e for e in self.entities if (e.handle or "").upper() in hs]
        for e in sorted(doomed, key=lambda e: -e.start):
            del self.pairs[e.start:e.end]
        self._index()
        return len(doomed)

    def set_text(self, old, new, exact=False):
        """Replace text in TEXT/MTEXT/ATTRIB/DIMENSION values (codes 1 and 3) of model space and blocks. Returns count."""
        n = 0
        for k, (c, v) in enumerate(self.pairs):
            if c not in (1, 3):
                continue
            owner = k - 1
            while owner >= 0 and self.pairs[owner][0] != 0:
                owner -= 1
            if owner < 0 or self.pairs[owner][1] not in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF", "DIMENSION"):
                continue
            if exact:
                if clean_mtext(v) == old:
                    self.pairs[k] = (c, new)
                    n += 1
            elif old in v:
                self.pairs[k] = (c, v.replace(old, new))
                n += v.count(old)
        self._index()
        return n

    def text_out(self):
        return "".join("%3d\n%s\n" % (c, v) for c, v in self.pairs)

    def save(self, path):
        text = self.text_out()
        with open(path, "w", encoding="utf-8" if self.version >= "AC1021" else "cp1252", errors="replace", newline="\r\n") as f:
            f.write(text)
        return {"path": path, "version": self.version, "entities": len(self.entities), "layers": len(self.layers)}


def _f(v):
    v = float(v)
    s = repr(v) if v != int(v) or abs(v) >= 1e15 else "%.1f" % v
    return s


def _one_line(s):
    return str(s).replace("\r", " ").replace("\n", " ")


def parse(text):
    return Drawing(to_pairs(text))


def load(path):
    return parse(read_text(path))


def loads(data):
    """Drawing from bytes or str."""
    return parse(decode(data) if isinstance(data, (bytes, bytearray)) else data)


def new_drawing(units="mm", layers=None):
    """Empty R12 drawing ($INSUNITS set) with layer 0 and optional {name: color} layers."""
    code = {v: k for k, v in UNITS.items()}.get(units, 0)
    pairs = [(0, "SECTION"), (2, "HEADER"), (9, "$ACADVER"), (1, "AC1009"), (9, "$INSUNITS"), (70, str(code)), (0, "ENDSEC"),
             (0, "SECTION"), (2, "TABLES"),
             (0, "TABLE"), (2, "LTYPE"), (70, "1"), (0, "LTYPE"), (2, "CONTINUOUS"), (70, "0"), (3, "Solid line"), (72, "65"), (73, "0"), (40, "0.0"), (0, "ENDTAB"),
             (0, "TABLE"), (2, "LAYER"), (70, "1"), (0, "LAYER"), (2, "0"), (70, "0"), (62, "7"), (6, "CONTINUOUS"), (0, "ENDTAB"),
             (0, "TABLE"), (2, "STYLE"), (70, "1"), (0, "STYLE"), (2, "STANDARD"), (70, "0"), (40, "0.0"), (41, "1.0"), (50, "0.0"), (71, "0"), (42, "2.5"), (3, "txt"), (4, ""), (0, "ENDTAB"),
             (0, "ENDSEC"),
             (0, "SECTION"), (2, "BLOCKS"), (0, "ENDSEC"),
             (0, "SECTION"), (2, "ENTITIES"), (0, "ENDSEC"), (0, "EOF")]
    d = Drawing(pairs)
    for name, color in (layers or {}).items():
        d.add_layer(name, color)
    return d


def check(d):
    """Structural problems as a report {ok, errors, warnings, ...}."""
    errors, warnings = [], []
    if not d.pairs or d.pairs[-1] != (0, "EOF"):
        errors.append("missing EOF")
    for s in ("ENTITIES",):
        if s not in d.sections:
            errors.append("missing %s section" % s)
    opens = sum(1 for p in d.pairs if p == (0, "SECTION"))
    closes = sum(1 for p in d.pairs if p == (0, "ENDSEC"))
    if opens != closes:
        errors.append("SECTION/ENDSEC mismatch (%d/%d)" % (opens, closes))
    if d._modern():
        seen = {}
        h0, h1 = d.sections.get("HEADER", (0, -1))
        for k, (c, v) in enumerate(d.pairs):
            if c == 5 and not h0 <= k <= h1:
                seen[v.upper()] = seen.get(v.upper(), 0) + 1
        dup = [h for h, n in seen.items() if n > 1]
        if dup:
            errors.append("duplicate handles: %s" % ", ".join(dup[:10]))
        seed = d.header.get("$HANDSEED")
        if isinstance(seed, str) and seen:
            try:
                if int(seed, 16) <= max(int(h, 16) for h in seen if re.fullmatch(r"[0-9A-F]+", h)):
                    errors.append("$HANDSEED %s is not above the largest handle" % seed)
            except ValueError:
                pass
    used = {e.layer for e in d.entities}
    missing = sorted(used - set(d.layers) - {"0"})
    if missing:
        warnings.append("layers used but not defined: %s" % ", ".join(missing[:20]))
    undefined_blocks = sorted({_get(e.fields, 2, "") for e in d.entities if e.type == "INSERT"} - set(d.blocks))
    if undefined_blocks:
        errors.append("INSERT of undefined blocks: %s" % ", ".join(undefined_blocks[:20]))
    return {"ok": not errors, "errors": errors, "warnings": warnings, "version": d.version, "entities": len(d.entities), "layers": len(d.layers)}
