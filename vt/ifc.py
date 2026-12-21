"""IFC (ISO 10303-21 STEP physical file) reading, checking and writing, stdlib only.

Reading: parse(text) -> Model with entities {id: Entity(type, args)}.
Geometry: world placement matrices and axis-aligned bounding boxes for
extruded solids, mapped items and point-based representations (breps,
polylines, triangulated face sets). Lengths are reported in metres using the
project's length unit.
Checks: header/schema, duplicate ids, dangling references, GlobalId format
and uniqueness, spatial containment, placement/representation presence,
property-set lookup, bounding-box clashes.
Writing: Writer builds a minimal valid IFC4 model (project/site/building/
storeys/elements with box or profile extrusions, property and quantity sets).
"""

import math
import re
import time
import uuid

B64 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"


# ---------------------------------------------------------------- GlobalId

def compress_guid(u):
    """uuid (str/UUID) -> 22-char IFC GlobalId."""
    n = (u if isinstance(u, uuid.UUID) else uuid.UUID(str(u))).int
    chars = []
    for _ in range(22):
        chars.append(B64[n % 64])
        n //= 64
    return "".join(reversed(chars))


def expand_guid(g):
    n = 0
    for ch in g:
        n = n * 64 + B64.index(ch)
    return str(uuid.UUID(int=n))


def valid_guid(g):
    return isinstance(g, str) and len(g) == 22 and g[0] in "0123" and all(c in B64 for c in g)


def new_guid():
    return compress_guid(uuid.uuid4())


# ---------------------------------------------------------------- parsing

class Ref(int):
    def __repr__(self):
        return "#%d" % self


class Enum(str):
    def __repr__(self):
        return ".%s." % self


class Typed(object):
    __slots__ = ("type", "value")

    def __init__(self, t, v):
        self.type, self.value = t, v

    def __repr__(self):
        return "%s(%r)" % (self.type, self.value)


class Entity(object):
    __slots__ = ("id", "type", "args")

    def __init__(self, i, t, a):
        self.id, self.type, self.args = i, t, a

    def __getitem__(self, k):
        return self.args[k] if k < len(self.args) else None

    def __repr__(self):
        return "#%d=%s%r" % (self.id, self.type, tuple(self.args))


def decode_string(s):
    s = s.replace("''", "'")

    def x2(m):
        h = m.group(1)
        return "".join(chr(int(h[i:i + 4], 16)) for i in range(0, len(h), 4))

    def x4(m):
        h = m.group(1)
        return "".join(chr(int(h[i:i + 8], 16)) for i in range(0, len(h), 8))

    s = re.sub(r"\\X2\\([0-9A-Fa-f]*)\\X0\\", x2, s)
    s = re.sub(r"\\X4\\([0-9A-Fa-f]*)\\X0\\", x4, s)
    s = re.sub(r"\\X\\([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), s)
    s = re.sub(r"\\S\\(.)", lambda m: chr(ord(m.group(1)) + 128), s)
    return s.replace("\\\\", "\\")


def encode_string(s):
    out = []
    for ch in str(s):
        o = ord(ch)
        if ch == "'":
            out.append("''")
        elif ch == "\\":
            out.append("\\\\")
        elif 32 <= o < 127:
            out.append(ch)
        elif o <= 0xFFFF:
            out.append("\\X2\\%04X\\X0\\" % o)
        else:
            out.append("\\X4\\%08X\\X0\\" % o)
    return "'" + "".join(out) + "'"


TOK = re.compile(r"""
    (?P<str>'(?:[^']|'')*')
  | (?P<ref>\#\d+)
  | (?P<enum>\.[A-Za-z_][A-Za-z0-9_]*\.)
  | (?P<num>[+-]?(?:\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?))
  | (?P<kw>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<bin>"[0-9A-Fa-f]*")
  | (?P<p>[(),$*])
  | (?P<ws>\s+)
""", re.X)


def parse_args(s):
    stack = [[]]
    pending_type = None
    pos = 0
    n = len(s)
    while pos < n:
        m = TOK.match(s, pos)
        if not m:
            raise ValueError("bad token at %d: %r" % (pos, s[pos:pos + 30]))
        pos = m.end()
        kind = m.lastgroup
        v = m.group(kind)
        if kind == "ws":
            continue
        if kind == "str":
            stack[-1].append(decode_string(v[1:-1]))
        elif kind == "ref":
            stack[-1].append(Ref(int(v[1:])))
        elif kind == "enum":
            e = v[1:-1]
            stack[-1].append(True if e == "T" else False if e == "F" else None if e == "U" else Enum(e))
        elif kind == "num":
            stack[-1].append(float(v) if any(c in v for c in ".eE") else int(v))
        elif kind == "bin":
            stack[-1].append(v[1:-1])
        elif kind == "kw":
            pending_type = v.upper()
        elif v == "(":
            stack.append([])
            stack[-1].append(("__type__", pending_type))
            pending_type = None
        elif v == ")":
            lst = stack.pop()
            t = lst.pop(0)[1]
            if t:
                stack[-1].append(Typed(t, lst[0] if len(lst) == 1 else lst))
            else:
                stack[-1].append(lst)
        elif v == "$":
            stack[-1].append(None)
        elif v == "*":
            stack[-1].append("*")
        elif v == ",":
            pass
    return stack[0][0] if len(stack[0]) == 1 and isinstance(stack[0][0], list) else stack[0]


def _statements(text):
    """Split DATA section into statements, respecting quoted strings."""
    out, buf, inq = [], [], False
    i, n = 0, len(text)
    start = 0
    while i < n:
        c = text[i]
        if inq:
            if c == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                inq = False
        elif c == "'":
            inq = True
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            buf.append(text[start:i])
            i = j
            start = j
            continue
        elif c == ";":
            buf.append(text[start:i])
            out.append("".join(buf).strip())
            buf = []
            start = i + 1
        i += 1
    tail = "".join(buf) + text[start:]
    if tail.strip():
        out.append(tail.strip())
    return out


class Model(object):
    def __init__(self):
        self.entities = {}
        self.header = {}
        self.schema = ""
        self.errors = []
        self.duplicates = []
        self._inv = None
        self._mat = {}

    # --- queries
    def by_type(self, *types, **kw):
        sub = kw.get("subtypes", True)
        want = [t.upper() for t in types]
        out = []
        for e in self.entities.values():
            if e.type in want or (sub and any(e.type.startswith(w) for w in want if w in SUPERTYPES_PREFIXES)):
                out.append(e)
        if sub:
            expanded = set()
            for w in want:
                expanded |= SUBTYPES.get(w, set())
            if expanded:
                ids = {e.id for e in out}
                out += [e for e in self.entities.values() if e.type in expanded and e.id not in ids]
        return sorted(out, key=lambda e: e.id)

    def get(self, r):
        return self.entities.get(int(r)) if r is not None and isinstance(r, int) else None

    def inverse(self):
        if self._inv is None:
            inv = {}
            for e in self.entities.values():
                for r in refs_in(e.args):
                    inv.setdefault(int(r), []).append(e.id)
            self._inv = inv
        return self._inv

    def types(self):
        c = {}
        for e in self.entities.values():
            c[e.type] = c.get(e.type, 0) + 1
        return dict(sorted(c.items(), key=lambda kv: -kv[1]))

    def products(self):
        return [e for e in self.entities.values() if len(e.args) >= 7 and isinstance(e.args[0], str) and valid_guid_loose(e.args[0]) and (e[5] is None or isinstance(e[5], Ref)) and (e[6] is None or isinstance(e[6], Ref)) and e.type not in NON_PRODUCTS and not e.type.startswith("IFCREL")]

    # --- units
    def length_scale(self):
        """Metres per model length unit."""
        for e in self.entities.values():
            if e.type == "IFCSIUNIT" and e[1] == "LENGTHUNIT":
                return PREFIX.get(e[2], 1.0) if e[3] == "METRE" else 1.0
        for e in self.entities.values():
            if e.type == "IFCCONVERSIONBASEDUNIT" and e[1] == "LENGTHUNIT":
                mwu = self.get(e[3])
                if mwu is not None:
                    val = mwu[0].value if isinstance(mwu[0], Typed) else mwu[0]
                    base = self.get(mwu[1])
                    bs = PREFIX.get(base[2], 1.0) if base is not None and base.type == "IFCSIUNIT" else 1.0
                    try:
                        return float(val) * bs
                    except Exception:
                        pass
                name = str(e[2] or "").upper()
                return {"FOOT": 0.3048, "INCH": 0.0254, "'FOOT'": 0.3048}.get(name, 1.0)
        return 1.0

    # --- properties
    def psets(self, eid):
        """{pset_name: {prop: value}} including type-object psets (instance wins)."""
        out = {}
        inv = self.inverse()
        typeobjs = []
        for rid in inv.get(eid, []):
            rel = self.entities[rid]
            if rel.type == "IFCRELDEFINESBYPROPERTIES" and eid in [int(x) for x in (rel[4] or [])]:
                self._read_pdef(self.get(rel[5]), out)
            elif rel.type == "IFCRELDEFINESBYTYPE" and eid in [int(x) for x in (rel[4] or [])]:
                typeobjs.append(self.get(rel[5]))
        e = self.entities.get(eid)
        if e is not None and e.type.endswith("TYPE") and len(e.args) > 5 and isinstance(e[5], list):
            for p in e[5]:
                self._read_pdef(self.get(p), out)
        for t in typeobjs:
            if t is None:
                continue
            tp = {}
            for p in (t[5] or []) if isinstance(t[5], list) else []:
                self._read_pdef(self.get(p), tp)
            for k, v in tp.items():
                out.setdefault(k, {})
                for pk, pv in v.items():
                    out[k].setdefault(pk, pv)
        return out

    def _read_pdef(self, pdef, out):
        if pdef is None:
            return
        if pdef.type == "IFCPROPERTYSET":
            d = out.setdefault(pdef[2] or "", {})
            for pr in pdef[4] or []:
                p = self.get(pr)
                if p is None:
                    continue
                if p.type == "IFCPROPERTYSINGLEVALUE":
                    d[p[0]] = unwrap(p[2])
                elif p.type == "IFCPROPERTYENUMERATEDVALUE":
                    d[p[0]] = [unwrap(v) for v in (p[2] or [])]
                elif p.type == "IFCPROPERTYLISTVALUE":
                    d[p[0]] = [unwrap(v) for v in (p[2] or [])]
                elif p.type == "IFCPROPERTYBOUNDEDVALUE":
                    d[p[0]] = {"upper": unwrap(p[2]), "lower": unwrap(p[3])}
                else:
                    d[p[0]] = p.type
        elif pdef.type == "IFCELEMENTQUANTITY":
            d = out.setdefault(pdef[2] or "", {})
            for q in pdef[5] or []:
                qe = self.get(q)
                if qe is not None and qe.type.startswith("IFCQUANTITY"):
                    d[qe[0]] = unwrap(qe[3])

    def container(self, eid):
        inv = self.inverse()
        for rid in inv.get(eid, []):
            rel = self.entities[rid]
            if rel.type == "IFCRELCONTAINEDINSPATIALSTRUCTURE" and eid in [int(x) for x in (rel[4] or [])]:
                return int(rel[5])
            if rel.type == "IFCRELAGGREGATES" and eid in [int(x) for x in (rel[5] or [])]:
                return int(rel[4])
            if rel.type == "IFCRELNESTS" and eid in [int(x) for x in (rel[5] or [])]:
                return int(rel[4])
        return None

    def storey_of(self, eid, depth=0):
        c = self.container(eid)
        while c is not None and depth < 20:
            ce = self.entities.get(c)
            if ce is not None and ce.type == "IFCBUILDINGSTOREY":
                return c
            c = self.container(c)
            depth += 1
        return None

    def material(self, eid):
        inv = self.inverse()
        for rid in inv.get(eid, []):
            rel = self.entities[rid]
            if rel.type == "IFCRELASSOCIATESMATERIAL" and eid in [int(x) for x in (rel[4] or [])]:
                return self._mat_name(self.get(rel[5]))
        return None

    def _mat_name(self, m, depth=0):
        if m is None or depth > 6:
            return None
        if m.type == "IFCMATERIAL":
            return m[0]
        names = [self._mat_name(self.get(r), depth + 1) for r in refs_in(m.args)]
        names = [n for n in names if n]
        return " / ".join(dict.fromkeys(names)) or m.type

    # --- geometry
    def placement_matrix(self, pref, depth=0):
        if pref is None or depth > 64:
            return identity()
        key = int(pref)
        if key in self._mat:
            return self._mat[key]
        p = self.get(pref)
        if p is None:
            return identity()
        if p.type == "IFCLOCALPLACEMENT":
            parent = self.placement_matrix(p[0], depth + 1) if p[0] is not None else identity()
            m = matmul(parent, self.axis_matrix(p[1]))
        else:
            m = identity()
        self._mat[key] = m
        return m

    def axis_matrix(self, aref):
        a = self.get(aref)
        if a is None:
            return identity()
        if a.type in ("IFCAXIS2PLACEMENT3D", "IFCAXIS2PLACEMENT2D", "IFCCARTESIANTRANSFORMATIONOPERATOR3D", "IFCCARTESIANTRANSFORMATIONOPERATOR3DNONUNIFORM", "IFCCARTESIANTRANSFORMATIONOPERATOR2D"):
            if a.type.startswith("IFCAXIS2"):
                loc = self.point(a[0])
                if a.type == "IFCAXIS2PLACEMENT3D":
                    z = self.direction(a[1]) or (0.0, 0.0, 1.0)
                    x = self.direction(a[2]) or ((1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0))
                else:
                    z = (0.0, 0.0, 1.0)
                    d2 = self.direction(a[1])
                    x = (d2[0], d2[1], 0.0) if d2 else (1.0, 0.0, 0.0)
                z = normalize(z)
                x = normalize(sub3(x, scale3(z, dot3(x, z))))
                y = cross3(z, x)
                return [[x[0], y[0], z[0], loc[0]], [x[1], y[1], z[1], loc[1]], [x[2], y[2], z[2], loc[2]], [0.0, 0.0, 0.0, 1.0]]
            ax1 = self.direction(a[0]) or (1.0, 0.0, 0.0)
            ax2 = self.direction(a[1]) or (0.0, 1.0, 0.0)
            org = self.point(a[2])
            s = a[3] if isinstance(a[3], (int, float)) else 1.0
            ax3 = self.direction(a[4]) if len(a.args) > 4 else None
            ax3 = ax3 or cross3(normalize(ax1), normalize(ax2))
            sy = a[5] if len(a.args) > 5 and isinstance(a[5], (int, float)) else s
            sz = a[6] if len(a.args) > 6 and isinstance(a[6], (int, float)) else s
            X, Y, Z = normalize(ax1), normalize(ax2), normalize(ax3)
            return [[X[0] * s, Y[0] * sy, Z[0] * sz, org[0]], [X[1] * s, Y[1] * sy, Z[1] * sz, org[1]], [X[2] * s, Y[2] * sy, Z[2] * sz, org[2]], [0, 0, 0, 1.0]]
        return identity()

    def point(self, r):
        p = self.get(r)
        if p is None or p.type not in ("IFCCARTESIANPOINT",):
            return (0.0, 0.0, 0.0)
        c = [float(v) for v in (p[0] or [])] + [0.0, 0.0, 0.0]
        return (c[0], c[1], c[2])

    def direction(self, r):
        d = self.get(r)
        if d is None or d.type != "IFCDIRECTION":
            return None
        c = [float(v) for v in (d[0] or [])] + [0.0, 0.0, 0.0]
        return (c[0], c[1], c[2])

    def item_points(self, iref, depth=0):
        """Points (local to the representation) bounding a representation item."""
        it = self.get(iref)
        if it is None or depth > 32:
            return []
        t = it.type
        if t == "IFCEXTRUDEDAREASOLID" or t == "IFCEXTRUDEDAREASOLIDTAPERED":
            prof = self.profile_points(it[0])
            pos = self.axis_matrix(it[1]) if it[1] is not None else identity()
            d = normalize(self.direction(it[2]) or (0.0, 0.0, 1.0))
            depth_v = float(it[3] or 0.0)
            pts = []
            for (x, y) in prof:
                pts.append(apply(pos, (x, y, 0.0)))
                pts.append(apply(pos, (x + d[0] * depth_v, y + d[1] * depth_v, d[2] * depth_v)))
            return pts
        if t == "IFCMAPPEDITEM":
            rm = self.get(it[0])
            if rm is None:
                return []
            origin = self.axis_matrix(rm[0])
            target = self.axis_matrix(it[1])
            m = matmul(target, invert_rigid(origin))
            rep = self.get(rm[1])
            pts = []
            for sub_item in (rep[3] or []) if rep is not None else []:
                pts += [apply(m, p) for p in self.item_points(sub_item, depth + 1)]
            return pts
        if t in ("IFCBOOLEANRESULT", "IFCBOOLEANCLIPPINGRESULT"):
            return self.item_points(it[1], depth + 1)
        if t == "IFCBOUNDINGBOX":
            c = self.point(it[0])
            return [c, (c[0] + float(it[1]), c[1] + float(it[2]), c[2] + float(it[3]))]
        if t == "IFCSWEPTDISKSOLID":
            pts = self.collect_points(it[0], depth + 1)
            r = float(it[1] or 0.0)
            out = []
            for p in pts:
                out += [(p[0] - r, p[1] - r, p[2] - r), (p[0] + r, p[1] + r, p[2] + r)]
            return out
        if t in ("IFCTRIANGULATEDFACESET", "IFCPOLYGONALFACESET"):
            pl = self.get(it[0])
            if pl is not None and pl.type == "IFCCARTESIANPOINTLIST3D":
                return [tuple((list(map(float, c)) + [0, 0, 0])[:3]) for c in (pl[0] or [])]
        if t == "IFCSPHERE":
            c = apply(self.axis_matrix(it[0]), (0, 0, 0))
            r = float(it[1])
            return [(c[0] - r, c[1] - r, c[2] - r), (c[0] + r, c[1] + r, c[2] + r)]
        if t in ("IFCBLOCK",):
            m = self.axis_matrix(it[0])
            return [apply(m, (x, y, z)) for x in (0, float(it[1])) for y in (0, float(it[2])) for z in (0, float(it[3]))]
        if t in ("IFCRIGHTCIRCULARCYLINDER",):
            m = self.axis_matrix(it[0])
            h, r = float(it[1]), float(it[2])
            return [apply(m, (x, y, z)) for x in (-r, r) for y in (-r, r) for z in (0, h)]
        return self.collect_points(iref, depth + 1)

    def collect_points(self, r, depth=0, seen=None):
        seen = set() if seen is None else seen
        e = self.get(r)
        if e is None or e.id in seen or depth > 64:
            return []
        seen.add(e.id)
        if e.type == "IFCCARTESIANPOINT":
            return [self.point(r)]
        if e.type == "IFCCARTESIANPOINTLIST3D":
            return [tuple((list(map(float, c)) + [0, 0, 0])[:3]) for c in (e[0] or [])]
        out = []
        for sub in refs_in(e.args):
            se = self.get(sub)
            if se is not None and se.type in ("IFCDIRECTION", "IFCGEOMETRICREPRESENTATIONCONTEXT", "IFCAXIS2PLACEMENT3D"):
                continue
            out += self.collect_points(sub, depth + 1, seen)
        return out

    def profile_points(self, pref):
        p = self.get(pref)
        if p is None:
            return []
        pos = self.axis_matrix(p[2]) if len(p.args) > 2 and isinstance(p[2], Ref) else identity()
        t = p.type
        if t == "IFCRECTANGLEPROFILEDEF" or t == "IFCRECTANGLEHOLLOWPROFILEDEF" or t == "IFCROUNDEDRECTANGLEPROFILEDEF":
            hx, hy = float(p[3]) / 2, float(p[4]) / 2
            raw = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
        elif t in ("IFCCIRCLEPROFILEDEF", "IFCCIRCLEHOLLOWPROFILEDEF"):
            r = float(p[3])
            raw = [(-r, -r), (r, -r), (r, r), (-r, r)]
        elif t in ("IFCISHAPEPROFILEDEF", "IFCTSHAPEPROFILEDEF", "IFCUSHAPEPROFILEDEF", "IFCLSHAPEPROFILEDEF", "IFCCSHAPEPROFILEDEF", "IFCZSHAPEPROFILEDEF"):
            w = float(p[3])
            d = float(p[4]) if len(p.args) > 4 and isinstance(p[4], (int, float)) else w
            if t == "IFCLSHAPEPROFILEDEF":
                w, d = float(p[3]), float(p[4] if isinstance(p[4], (int, float)) else p[3])
            raw = [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2)]
            if t == "IFCISHAPEPROFILEDEF":
                raw = [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2)]
        elif t in ("IFCARBITRARYCLOSEDPROFILEDEF", "IFCARBITRARYPROFILEDEFWITHVOIDS"):
            pts = self.collect_points(p[2])
            return [(x, y) for (x, y, _) in pts]
        elif t == "IFCCOMPOSITEPROFILEDEF":
            out = []
            for sp in p[2] or []:
                out += self.profile_points(sp)
            return out
        elif t == "IFCDERIVEDPROFILEDEF":
            m = self.axis_matrix(p[3])
            return [apply(m, (x, y, 0))[:2] for (x, y) in self.profile_points(p[2])]
        else:
            pts = self.collect_points(pref)
            return [(x, y) for (x, y, _) in pts]
        return [apply(pos, (x, y, 0.0))[:2] for (x, y) in raw]

    def bbox(self, eid, rep_ids=("Body", "Facetation", "Mesh", "")):
        """World AABB in metres: ((xmin,ymin,zmin),(xmax,ymax,zmax)) or None."""
        e = self.entities.get(int(eid))
        if e is None or len(e.args) < 7:
            return None
        world = self.placement_matrix(e[5])
        shape = self.get(e[6])
        if shape is None:
            return None
        reps = [self.get(r) for r in (shape[2] or [])]
        reps = [r for r in reps if r is not None]
        chosen = [r for r in reps if (r[1] or "") in rep_ids] or [r for r in reps if (r[1] or "") not in ("Axis", "FootPrint", "Box", "Annotation")] or reps
        pts = []
        for rep in chosen:
            for item in rep[3] or []:
                pts += [apply(world, p) for p in self.item_points(item)]
        if not pts:
            return None
        s = self.length_scale()
        lo = tuple(min(p[i] for p in pts) * s for i in range(3))
        hi = tuple(max(p[i] for p in pts) * s for i in range(3))
        return (lo, hi)

    def origin(self, eid):
        e = self.entities.get(int(eid))
        if e is None or len(e.args) < 6:
            return None
        m = self.placement_matrix(e[5])
        s = self.length_scale()
        return (m[0][3] * s, m[1][3] * s, m[2][3] * s)


PREFIX = {None: 1.0, "MILLI": 1e-3, "CENTI": 1e-2, "DECI": 1e-1, "KILO": 1e3, "MICRO": 1e-6}
NON_PRODUCTS = {"IFCPROJECT", "IFCPROPERTYSET", "IFCELEMENTQUANTITY", "IFCOWNERHISTORY", "IFCPROJECTLIBRARY"}
SUPERTYPES_PREFIXES = set()
SUBTYPES = {
    "IFCWALL": {"IFCWALLSTANDARDCASE", "IFCWALLELEMENTEDCASE"},
    "IFCSLAB": {"IFCSLABSTANDARDCASE", "IFCSLABELEMENTEDCASE"},
    "IFCBEAM": {"IFCBEAMSTANDARDCASE"},
    "IFCCOLUMN": {"IFCCOLUMNSTANDARDCASE"},
    "IFCMEMBER": {"IFCMEMBERSTANDARDCASE"},
    "IFCPLATE": {"IFCPLATESTANDARDCASE"},
    "IFCOPENINGELEMENT": {"IFCOPENINGSTANDARDCASE"},
    "IFCDOOR": {"IFCDOORSTANDARDCASE"},
    "IFCWINDOW": {"IFCWINDOWSTANDARDCASE"},
    "IFCFLOWSEGMENT": {"IFCPIPESEGMENT", "IFCDUCTSEGMENT", "IFCCABLESEGMENT", "IFCCABLECARRIERSEGMENT"},
    "IFCFLOWFITTING": {"IFCPIPEFITTING", "IFCDUCTFITTING", "IFCCABLEFITTING", "IFCCABLECARRIERFITTING", "IFCJUNCTIONBOX"},
    "IFCFLOWTERMINAL": {"IFCAIRTERMINAL", "IFCSANITARYTERMINAL", "IFCLIGHTFIXTURE", "IFCOUTLET", "IFCLAMP", "IFCFIRESUPPRESSIONTERMINAL", "IFCSPACEHEATER", "IFCWASTETERMINAL"},
    "IFCFLOWCONTROLLER": {"IFCVALVE", "IFCDAMPER", "IFCSWITCHINGDEVICE", "IFCPROTECTIVEDEVICE", "IFCFLOWMETER", "IFCELECTRICDISTRIBUTIONBOARD"},
    "IFCFLOWMOVINGDEVICE": {"IFCPUMP", "IFCFAN", "IFCCOMPRESSOR"},
    "IFCENERGYCONVERSIONDEVICE": {"IFCBOILER", "IFCCHILLER", "IFCCOIL", "IFCAIRTOAIRHEATRECOVERY", "IFCTRANSFORMER", "IFCUNITARYEQUIPMENT", "IFCHEATEXCHANGER", "IFCCOOLINGTOWER", "IFCELECTRICGENERATOR", "IFCMOTORCONNECTION"},
}


def valid_guid_loose(g):
    return isinstance(g, str) and len(g) == 22


def unwrap(v):
    return v.value if isinstance(v, Typed) else v


def refs_in(x):
    if isinstance(x, Ref):
        yield x
    elif isinstance(x, list):
        for y in x:
            for r in refs_in(y):
                yield r
    elif isinstance(x, Typed):
        for r in refs_in(x.value):
            yield r


def parse(text):
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8", "replace")
    m = Model()
    if "ISO-10303-21" not in text[:200]:
        m.errors.append("missing ISO-10303-21 magic")
    hm = re.search(r"HEADER\s*;(.*?)ENDSEC\s*;", text, re.S)
    if hm:
        for st in _statements(hm.group(1)):
            mm = re.match(r"([A-Z_]+)\s*\((.*)\)\s*$", st, re.S)
            if mm:
                try:
                    m.header[mm.group(1)] = parse_args("(" + mm.group(2) + ")")
                except Exception as ex:
                    m.errors.append("header %s: %s" % (mm.group(1), ex))
        fs = m.header.get("FILE_SCHEMA")
        if fs and isinstance(fs, list) and fs and isinstance(fs[0], list) and fs[0]:
            m.schema = str(fs[0][0]).upper()
    else:
        m.errors.append("missing HEADER section")
    dm = re.search(r"DATA\s*;(.*?)ENDSEC\s*;", text, re.S)
    if not dm:
        m.errors.append("missing DATA section")
        return m
    if not re.search(r"END-ISO-10303-21\s*;", text[-500:]):
        m.errors.append("missing END-ISO-10303-21 terminator")
    for st in _statements(dm.group(1)):
        if not st:
            continue
        mm = re.match(r"#(\d+)\s*=\s*([A-Za-z0-9_]+)\s*\((.*)\)\s*$", st, re.S)
        if not mm:
            m.errors.append("unparsable statement: %s" % st[:120])
            continue
        i = int(mm.group(1))
        try:
            args = parse_args("(" + mm.group(3) + ")")
        except Exception as ex:
            m.errors.append("#%d %s: %s" % (i, mm.group(2), ex))
            continue
        if i in m.entities:
            m.duplicates.append(i)
        m.entities[i] = Entity(i, mm.group(2).upper(), args if isinstance(args, list) else [args])
    return m


def load(path):
    with open(path, "rb") as f:
        return parse(f.read())


# ---------------------------------------------------------------- math

def identity():
    return [[1.0, 0, 0, 0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]


def matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def apply(m, p):
    x, y, z = (list(p) + [0.0])[:3]
    return (m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3], m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3], m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3])


def invert_rigid(m):
    r = [[m[j][i] for j in range(3)] for i in range(3)]
    t = [m[0][3], m[1][3], m[2][3]]
    nt = [-sum(r[i][k] * t[k] for k in range(3)) for i in range(3)]
    return [r[0] + [nt[0]], r[1] + [nt[1]], r[2] + [nt[2]], [0, 0, 0, 1.0]]


def normalize(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def dot3(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def sub3(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale3(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def cross3(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


# ---------------------------------------------------------------- checks

SPATIAL = {"IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCSPACE", "IFCPROJECT", "IFCFACILITY", "IFCFACILITYPART", "IFCBRIDGE", "IFCROAD", "IFCRAILWAY", "IFCEXTERNALSPATIALELEMENT", "IFCSPATIALZONE"}


NON_ROOT_PREFIX = ("IFCPROPERTYSINGLE", "IFCPROPERTYENUMERAT", "IFCPROPERTYLIST", "IFCPROPERTYBOUNDED", "IFCPROPERTYTABLE", "IFCPROPERTYREFERENCE",
                   "IFCCOMPLEXPROPERTY", "IFCQUANTITY", "IFCPHYSICALCOMPLEXQUANTITY", "IFCMATERIAL", "IFCPERSON", "IFCORGANIZATION", "IFCAPPLICATION",
                   "IFCCLASSIFICATION", "IFCDOCUMENTREFERENCE", "IFCDOCUMENTINFORMATION", "IFCLIBRARY", "IFCPRESENTATION", "IFCSURFACESTYLE",
                   "IFCTELECOMADDRESS", "IFCPOSTALADDRESS", "IFCACTORROLE", "IFCCOLOURRGB", "IFCEXTERNALREFERENCE", "IFCCURVESTYLE", "IFCTEXTSTYLE",
                   "IFCSHAPEREPRESENTATION", "IFCGEOMETRICREPRESENTATION", "IFCPRODUCTDEFINITIONSHAPE", "IFCSTYLEDITEM", "IFCPROFILE", "IFCPROPERTYDEPENDENCY")


def is_root(model, e):
    """True for IfcRoot instances (those carrying a GlobalId)."""
    if not e.args or not isinstance(e.args[0], str) or e.type.startswith(NON_ROOT_PREFIX) or e.type.endswith("PROFILEDEF"):
        return False
    if e.type.startswith("IFCREL") or e.type in SPATIAL or e.type in ("IFCPROPERTYSET", "IFCELEMENTQUANTITY", "IFCPROJECT"):
        return True
    oh = e[1] if len(e.args) > 1 else "x"
    if isinstance(oh, Ref):
        ref = model.entities.get(int(oh))
        return ref is not None and ref.type == "IFCOWNERHISTORY"
    return oh is None and len(e.args) >= 5 and (e.type.endswith("TYPE") or len(e.args) >= 7)


def check(model, clash_types=None, clash_tolerance=0.0):
    """Integrity report. Returns dict with errors (must-fix) and warnings."""
    errors = list(model.errors)
    warnings = []
    if model.duplicates:
        errors.append("duplicate entity ids: %s" % model.duplicates[:20])
    if model.schema not in ("IFC2X3", "IFC4", "IFC4X3", "IFC4X3_ADD2", "IFC4X1", "IFC4X2", "IFC4X3_TC1"):
        warnings.append("unusual or missing FILE_SCHEMA: %r" % model.schema)
    dangling = []
    for e in model.entities.values():
        for r in refs_in(e.args):
            if int(r) not in model.entities:
                dangling.append((e.id, int(r)))
    if dangling:
        errors.append("%d dangling references, e.g. %s" % (len(dangling), ["#%d->#%d" % d for d in dangling[:10]]))
    projects = [e for e in model.entities.values() if e.type == "IFCPROJECT"]
    if len(projects) != 1:
        errors.append("expected exactly one IFCPROJECT, found %d" % len(projects))
    guids = {}
    bad = []
    for e in model.entities.values():
        if is_root(model, e):
            g = e.args[0]
            if not valid_guid(g):
                bad.append("#%d %s %r" % (e.id, e.type, g))
            guids.setdefault(g, []).append(e.id)
    dup = {g: ids for g, ids in guids.items() if len(ids) > 1}
    if bad:
        errors.append("%d invalid GlobalIds, e.g. %s" % (len(bad), bad[:5]))
    if dup:
        errors.append("%d duplicated GlobalIds, e.g. %s" % (len(dup), list(dup.items())[:5]))
    if model.schema == "IFC2X3":
        noh = [e.id for e in model.products() if e[1] is None]
        if noh:
            errors.append("IFC2X3 requires OwnerHistory; missing on %d entities" % len(noh))
    prods = [e for e in model.products() if e.type not in SPATIAL and not e.type.endswith("TYPE") and e.type not in ("IFCOPENINGELEMENT", "IFCOPENINGSTANDARDCASE", "IFCANNOTATION", "IFCGRID", "IFCVIRTUALELEMENT")]
    uncontained = [e for e in prods if model.storey_of(e.id) is None and model.container(e.id) is None]
    if uncontained:
        warnings.append("%d elements not in a spatial structure, e.g. %s" % (len(uncontained), ["#%d %s %s" % (e.id, e.type, e[2]) for e in uncontained[:5]]))
    noplace = [e for e in prods if e[5] is None]
    if noplace:
        warnings.append("%d elements without ObjectPlacement" % len(noplace))
    norep = [e for e in prods if e[6] is None]
    if norep:
        warnings.append("%d elements without Representation, e.g. %s" % (len(norep), ["#%d %s" % (e.id, e.type) for e in norep[:5]]))
    storeys = [e for e in model.entities.values() if e.type == "IFCBUILDINGSTOREY"]
    if not storeys and prods:
        warnings.append("no IFCBUILDINGSTOREY")
    report = {"schema": model.schema, "entities": len(model.entities), "products": len(prods), "storeys": len(storeys),
              "length_unit_m": model.length_scale(), "errors": errors, "warnings": warnings, "ok": not errors}
    if clash_types is not None:
        report["clashes"] = clashes(model, clash_types, clash_tolerance)
    return report


def boxes(model, types=None):
    out = []
    for e in model.products():
        if e.type in SPATIAL or e.type.startswith("IFCOPENING"):
            continue
        if types and e.type not in [t.upper() for t in types] and not any(e.type in SUBTYPES.get(t.upper(), ()) for t in types):
            continue
        bb = model.bbox(e.id)
        if bb:
            out.append({"id": e.id, "type": e.type, "name": e[2], "guid": e[0], "min": bb[0], "max": bb[1]})
    return out


def clashes(model, types=None, tolerance=0.0, limit=200):
    """Pairs whose AABBs overlap by more than `tolerance` metres in all axes (or are closer than -tolerance)."""
    bx = boxes(model, types)
    bx.sort(key=lambda b: b["min"][0])
    out = []
    for i, a in enumerate(bx):
        for b in bx[i + 1:]:
            if b["min"][0] - a["max"][0] >= -tolerance:
                break
            ov = [min(a["max"][k], b["max"][k]) - max(a["min"][k], b["min"][k]) for k in range(3)]
            if all(o > tolerance for o in ov):
                out.append({"a": "#%d %s %s" % (a["id"], a["type"], a["name"]), "b": "#%d %s %s" % (b["id"], b["type"], b["name"]), "overlap_m": [round(o, 4) for o in ov]})
                if len(out) >= limit:
                    return out
    return out


def summary(model, max_items=60):
    lines = ["schema %s, %d entities, length unit %.6g m" % (model.schema, len(model.entities), model.length_scale())]
    t = model.types()
    lines.append("types: " + ", ".join("%s=%d" % kv for kv in list(t.items())[:40]))
    for s in sorted((e for e in model.entities.values() if e.type == "IFCBUILDINGSTOREY"), key=lambda e: float(unwrap(e[9]) or 0) if len(e.args) > 9 and isinstance(unwrap(e[9]), (int, float)) else 0):
        lines.append("storey #%d %r elevation=%r" % (s.id, s[2], s[9] if len(s.args) > 9 else None))
    shown = 0
    for e in model.products():
        if e.type in SPATIAL:
            continue
        if shown >= max_items:
            lines.append("... (%d more products)" % (len(model.products()) - shown))
            break
        bb = model.bbox(e.id)
        st = model.storey_of(e.id)
        lines.append("#%d %s name=%r tag=%r storey=%s bbox=%s" % (e.id, e.type, e[2], e[7] if len(e.args) > 7 else None, "#%d" % st if st else None, [[round(v, 3) for v in c] for c in bb] if bb else None))
        shown += 1
    return "\n".join(lines)


# ---------------------------------------------------------------- writer

def fmt(v):
    if v is None:
        return "$"
    if v is True:
        return ".T."
    if v is False:
        return ".F."
    if isinstance(v, Ref):
        return "#%d" % v
    if isinstance(v, Enum):
        return ".%s." % v
    if isinstance(v, Typed):
        return "%s(%s)" % (v.type, fmt(v.value))
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("non-finite number in IFC")
        r = repr(float(v))
        if "e" in r or "E" in r:
            mant, ex = r.lower().split("e")
            if "." not in mant:
                mant += "."
            return mant.upper() + "E" + ex
        return r if "." in r else r + "."
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "(" + ",".join(fmt(x) for x in v) + ")"
    if isinstance(v, str) and v == "*":
        return "*"
    return encode_string(v)


EXTRA_IFC4 = {"IFCDOOR": 5, "IFCWINDOW": 5, "IFCPILE": 2, "IFCELEMENTASSEMBLY": 2, "IFCFURNISHINGELEMENT": 0,
              "IFCFLOWSEGMENT": 0, "IFCFLOWFITTING": 0, "IFCFLOWTERMINAL": 0, "IFCFLOWCONTROLLER": 0, "IFCDISTRIBUTIONELEMENT": 0,
              "IFCDISTRIBUTIONFLOWELEMENT": 0, "IFCENERGYCONVERSIONDEVICE": 0, "IFCFLOWMOVINGDEVICE": 0, "IFCFLOWSTORAGEDEVICE": 0, "IFCFLOWTREATMENTDEVICE": 0,
              "IFCDISCRETEACCESSORY": 1, "IFCREINFORCINGBAR": 7, "IFCSPACE": None}


class Writer(object):
    """Minimal IFC4 model builder.

    w = Writer("Project", length_unit="METRE")
    s = w.storey("Level 1", elevation=0.0)
    w.element("IFCWALL", "W1", s, box=(x, y, z, dx, dy, dz), psets={"Pset_WallCommon": {"IsExternal": True}})
    w.save("model.ifc")
    """

    def __init__(self, project="Project", site="Site", building="Building", length_unit="METRE", schema="IFC4", author="Engineer", org="Organization", app="vt-ifc"):
        self.schema = schema
        self.lines = []
        self.n = 0
        self.unit_scale = {"METRE": 1.0, "MILLIMETRE": 0.001}[length_unit]
        now = int(time.time())
        person = self.add("IFCPERSON", None, author, None, None, None, None, None, None)
        orgn = self.add("IFCORGANIZATION", None, org, None, None, None)
        po = self.add("IFCPERSONANDORGANIZATION", person, orgn, None)
        appl = self.add("IFCAPPLICATION", orgn, "1.0", app, app)
        self.oh = self.add("IFCOWNERHISTORY", po, appl, None, Enum("ADDED"), now, po, appl, now)
        self.origin = self.add("IFCCARTESIANPOINT", (0.0, 0.0, 0.0))
        self.zdir = self.add("IFCDIRECTION", (0.0, 0.0, 1.0))
        self.xdir = self.add("IFCDIRECTION", (1.0, 0.0, 0.0))
        self.world = self.add("IFCAXIS2PLACEMENT3D", self.origin, self.zdir, self.xdir)
        self.ctx = self.add("IFCGEOMETRICREPRESENTATIONCONTEXT", None, "Model", 3, 1.0e-05, self.world, None)
        self.body_ctx = self.add("IFCGEOMETRICREPRESENTATIONSUBCONTEXT", "Body", "Model", "*", "*", "*", "*", self.ctx, None, Enum("MODEL_VIEW"), None)
        prefix = Enum("MILLI") if length_unit == "MILLIMETRE" else None
        units = [self.add("IFCSIUNIT", "*", Enum("LENGTHUNIT"), prefix, Enum("METRE")),
                 self.add("IFCSIUNIT", "*", Enum("AREAUNIT"), None, Enum("SQUARE_METRE")),
                 self.add("IFCSIUNIT", "*", Enum("VOLUMEUNIT"), None, Enum("CUBIC_METRE")),
                 self.add("IFCSIUNIT", "*", Enum("PLANEANGLEUNIT"), None, Enum("RADIAN")),
                 self.add("IFCSIUNIT", "*", Enum("MASSUNIT"), Enum("KILO"), Enum("GRAM")),
                 self.add("IFCSIUNIT", "*", Enum("TIMEUNIT"), None, Enum("SECOND"))]
        ua = self.add("IFCUNITASSIGNMENT", units)
        self.project = self.add("IFCPROJECT", new_guid(), self.oh, project, None, None, None, None, [self.ctx], ua)
        self.site_pl = self.add("IFCLOCALPLACEMENT", None, self.world)
        self.site = self.add("IFCSITE", new_guid(), self.oh, site, None, None, self.site_pl, None, None, Enum("ELEMENT"), None, None, None, None, None)
        self.bldg_pl = self.add("IFCLOCALPLACEMENT", self.site_pl, self.world)
        self.building = self.add("IFCBUILDING", new_guid(), self.oh, building, None, None, self.bldg_pl, None, None, Enum("ELEMENT"), None, None, None)
        self.add("IFCRELAGGREGATES", new_guid(), self.oh, None, None, self.project, [self.site])
        self.add("IFCRELAGGREGATES", new_guid(), self.oh, None, None, self.site, [self.building])
        self.storeys = []
        self.contained = {}
        self.storey_pl = {}

    def add(self, typ, *args):
        self.n += 1
        self.lines.append("#%d=%s(%s);" % (self.n, typ.upper(), ",".join(fmt(a) for a in args)))
        return Ref(self.n)

    def placement(self, x=0.0, y=0.0, z=0.0, rel=None, xdir=None, zdir=None):
        loc = self.add("IFCCARTESIANPOINT", (float(x), float(y), float(z)))
        ax = self.add("IFCAXIS2PLACEMENT3D", loc, self.add("IFCDIRECTION", tuple(map(float, zdir))) if zdir else None, self.add("IFCDIRECTION", tuple(map(float, xdir))) if xdir else None)
        return self.add("IFCLOCALPLACEMENT", rel, ax)

    def storey(self, name, elevation=0.0):
        pl = self.placement(0, 0, elevation, rel=self.bldg_pl)
        s = self.add("IFCBUILDINGSTOREY", new_guid(), self.oh, name, None, None, pl, None, None, Enum("ELEMENT"), float(elevation))
        self.storeys.append(s)
        self.storey_pl[int(s)] = (pl, float(elevation))
        self.contained[int(s)] = []
        return s

    def extrusion(self, profile, depth, direction=(0.0, 0.0, 1.0)):
        d = self.add("IFCDIRECTION", tuple(map(float, direction)))
        return self.add("IFCEXTRUDEDAREASOLID", profile, self.add("IFCAXIS2PLACEMENT3D", self.origin, None, None), d, float(depth))

    def rect_profile(self, dx, dy, cx=None, cy=None):
        cx = dx / 2.0 if cx is None else cx
        cy = dy / 2.0 if cy is None else cy
        p2 = self.add("IFCAXIS2PLACEMENT2D", self.add("IFCCARTESIANPOINT", (float(cx), float(cy))), None)
        return self.add("IFCRECTANGLEPROFILEDEF", Enum("AREA"), None, p2, float(dx), float(dy))

    def circle_profile(self, r):
        p2 = self.add("IFCAXIS2PLACEMENT2D", self.add("IFCCARTESIANPOINT", (0.0, 0.0)), None)
        return self.add("IFCCIRCLEPROFILEDEF", Enum("AREA"), None, p2, float(r))

    def polyline_profile(self, pts):
        ps = [self.add("IFCCARTESIANPOINT", (float(x), float(y))) for x, y in pts]
        ps.append(ps[0])
        return self.add("IFCARBITRARYCLOSEDPROFILEDEF", Enum("AREA"), None, self.add("IFCPOLYLINE", ps))

    def shape(self, items, kind="SweptSolid"):
        rep = self.add("IFCSHAPEREPRESENTATION", self.body_ctx, "Body", kind, list(items))
        return self.add("IFCPRODUCTDEFINITIONSHAPE", None, None, [rep])

    def element(self, ifc_class, name, storey, box=None, solid=None, origin=(0.0, 0.0, 0.0), xdir=None, zdir=None, tag=None,
                predefined=None, description=None, object_type=None, psets=None, quantities=None, material=None, extra=None):
        """box=(x,y,z,dx,dy,dz) in model units relative to the storey (z relative to storey elevation),
        or solid=(profile_ref, depth[, direction]) placed at origin."""
        cls = ifc_class.upper()
        rel_pl, _ = self.storey_pl.get(int(storey), (self.bldg_pl, 0.0)) if storey is not None else (self.bldg_pl, 0.0)
        if box is not None:
            x, y, z, dx, dy, dz = map(float, box)
            pl = self.placement(x, y, z, rel=rel_pl)
            rep = self.shape([self.extrusion(self.rect_profile(dx, dy), dz)])
        else:
            pl = self.placement(origin[0], origin[1], origin[2], rel=rel_pl, xdir=xdir, zdir=zdir)
            rep = None
            if solid is not None:
                prof, depth = solid[0], solid[1]
                direction = solid[2] if len(solid) > 2 else (0.0, 0.0, 1.0)
                rep = self.shape([self.extrusion(prof, depth, direction)])
        base = [new_guid(), self.oh, name, description, object_type, pl, rep, tag]
        if extra is not None:
            args = base + list(extra)
        elif cls == "IFCSPACE":
            args = base[:7] + [name if tag is None else tag, Enum("ELEMENT"), Enum(predefined) if predefined else None, None]
        else:
            n_extra = EXTRA_IFC4.get(cls, 1)
            tail = [None] * (n_extra or 0)
            if n_extra and predefined:
                tail[-1 if cls not in ("IFCDOOR", "IFCWINDOW") else 2] = Enum(predefined)
                if cls == "IFCPILE":
                    tail[0] = Enum(predefined)
                    tail[-1] = None
            args = base + tail
        e = self.add(cls, *args)
        if storey is not None:
            if cls == "IFCSPACE":
                self.add("IFCRELAGGREGATES", new_guid(), self.oh, None, None, storey, [e])
            else:
                self.contained.setdefault(int(storey), []).append(e)
        if psets:
            for pname, props in psets.items():
                self.pset(e, pname, props)
        if quantities:
            self.qset(e, "Qto_%sBaseQuantities" % cls[3:].title() if quantities is True else quantities.get("_name", "BaseQuantities"), quantities)
        if material:
            m = self.add("IFCMATERIAL", material, None, None)
            self.add("IFCRELASSOCIATESMATERIAL", new_guid(), self.oh, None, None, [e], m)
        return e

    def value(self, v):
        if isinstance(v, Typed):
            return v
        if isinstance(v, bool):
            return Typed("IFCBOOLEAN", v)
        if isinstance(v, int):
            return Typed("IFCINTEGER", v)
        if isinstance(v, float):
            return Typed("IFCREAL", v)
        return Typed("IFCLABEL", str(v))

    def pset(self, target, name, props):
        ps = [self.add("IFCPROPERTYSINGLEVALUE", k, None, self.value(v), None) for k, v in props.items()]
        pset = self.add("IFCPROPERTYSET", new_guid(), self.oh, name, None, ps)
        self.add("IFCRELDEFINESBYPROPERTIES", new_guid(), self.oh, None, None, [target] if not isinstance(target, list) else target, pset)
        return pset

    def qset(self, target, name, quantities):
        qs = []
        kinds = {"Length": ("IFCQUANTITYLENGTH", "IFCLENGTHMEASURE"), "Width": ("IFCQUANTITYLENGTH", None), "Height": ("IFCQUANTITYLENGTH", None),
                 "Depth": ("IFCQUANTITYLENGTH", None), "Area": ("IFCQUANTITYAREA", None), "Volume": ("IFCQUANTITYVOLUME", None), "Weight": ("IFCQUANTITYWEIGHT", None), "Count": ("IFCQUANTITYCOUNT", None)}
        for k, v in quantities.items():
            if k.startswith("_"):
                continue
            kind = next((q for key, (q, _) in kinds.items() if key.lower() in k.lower()), "IFCQUANTITYLENGTH")
            qs.append(self.add(kind, k, None, None, float(v), None))
        q = self.add("IFCELEMENTQUANTITY", new_guid(), self.oh, name, None, None, qs)
        self.add("IFCRELDEFINESBYPROPERTIES", new_guid(), self.oh, None, None, [target], q)
        return q

    def text(self, filename="model.ifc"):
        lines = list(self.lines)
        n = self.n
        for sid, elems in self.contained.items():
            if elems:
                n += 1
                lines.append("#%d=IFCRELCONTAINEDINSPATIALSTRUCTURE(%s);" % (n, ",".join(fmt(a) for a in [new_guid(), self.oh, None, None, elems, Ref(sid)])))
        if self.storeys:
            n += 1
            lines.append("#%d=IFCRELAGGREGATES(%s);" % (n, ",".join(fmt(a) for a in [new_guid(), self.oh, None, None, self.building, self.storeys])))
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        head = ["ISO-10303-21;", "HEADER;", "FILE_DESCRIPTION(('ViewDefinition [DesignTransferView]'),'2;1');",
                "FILE_NAME(%s,%s,(''),(''),'vt-ifc','vt-ifc','');" % (encode_string(filename), encode_string(ts)),
                "FILE_SCHEMA(('%s'));" % self.schema, "ENDSEC;", "DATA;"]
        return "\n".join(head + lines + ["ENDSEC;", "END-ISO-10303-21;", ""])

    def save(self, path):
        t = self.text(path.split("/")[-1])
        with open(path, "w", encoding="ascii", errors="strict") as f:
            f.write(t)
        return check(parse(t))
