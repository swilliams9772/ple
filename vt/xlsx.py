"""XLSX read / formula evaluation / cached-value recalculation / writing (stdlib).

recalc(path) evaluates every formula with a built-in Excel subset and writes
the results as cached values (<v>) next to the unchanged formulas, then marks
the workbook for full recalculation on open. Unsupported functions are
reported and left uncached rather than guessed.
"""

import datetime
import io
import math
import re
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape


def _read(path):
    with open(path, "rb") as f:
        return f.read()

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PNS = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class XLError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

    def __repr__(self):
        return self.code

    def __eq__(self, other):
        return isinstance(other, XLError) and other.code == self.code

    def __hash__(self):
        return hash(self.code)


DIV0, NA, VALUE, REF, NAME, NUM = (XLError(c) for c in ("#DIV/0!", "#N/A", "#VALUE!", "#REF!", "#NAME?", "#NUM!"))
ERRORS = {e.code: e for e in (DIV0, NA, VALUE, REF, NAME, NUM, XLError("#NULL!"))}


def col_num(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


def col_letters(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")


def parse_cell(ref):
    m = CELL_RE.match(ref.strip())
    if not m:
        raise ValueError("bad cell reference " + ref)
    return int(m.group(2)), col_num(m.group(1))


def cell_name(row, col):
    return "%s%d" % (col_letters(col), row)


class Cell:
    __slots__ = ("value", "formula", "shared")

    def __init__(self, value=None, formula=None):
        self.value = value
        self.formula = formula
        self.shared = None


class Book:
    def __init__(self):
        self.sheets = []
        self.cells = {}
        self.paths = {}
        self.names = {}

    def get(self, sheet, row, col):
        c = self.cells.get(sheet, {}).get((row, col))
        return c


def _text(el):
    if el is None:
        return ""
    parts = []
    for t in el.iter(NS + "t"):
        parts.append(t.text or "")
    return "".join(parts)


def load(source):
    """Read an .xlsx (path or bytes) into a Book with values and formulas."""
    data = source if isinstance(source, (bytes, bytearray)) else _read(source)
    z = zipfile.ZipFile(io.BytesIO(data))
    book = Book()
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = {}
    try:
        for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
            rels[r.get("Id")] = r.get("Target")
    except KeyError:
        pass
    strings = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(NS + "si"):
            strings.append(_text(si))
    for s in wb.iter(NS + "sheet"):
        name = s.get("name")
        target = rels.get(s.get(RNS + "id"), "")
        target = target.lstrip("/")
        path = target if target.startswith("xl/") else "xl/" + target
        book.sheets.append(name)
        book.paths[name] = path
        book.cells[name] = {}
    for dn in wb.iter(NS + "definedName"):
        if dn.text and dn.get("localSheetId") is None:
            book.names[dn.get("name").upper()] = dn.text
    for name in book.sheets:
        path = book.paths[name]
        if path not in z.namelist():
            continue
        cells = book.cells[name]
        masters = {}
        root = ET.fromstring(z.read(path))
        for row in root.iter(NS + "row"):
            rnum = int(row.get("r") or 0)
            col = 0
            for c in row.findall(NS + "c"):
                ref = c.get("r")
                if ref:
                    rnum, col = parse_cell(ref)
                else:
                    col += 1
                t = c.get("t", "n")
                v = c.find(NS + "v")
                f = c.find(NS + "f")
                raw = v.text if v is not None else None
                if t == "s" and raw is not None:
                    value = strings[int(raw)]
                elif t == "inlineStr":
                    value = _text(c.find(NS + "is"))
                elif t == "str":
                    value = raw or ""
                elif t == "b":
                    value = raw == "1"
                elif t == "e":
                    value = ERRORS.get(raw, XLError(raw or "#VALUE!"))
                elif raw is None or raw == "":
                    value = None
                else:
                    try:
                        value = float(raw)
                    except ValueError:
                        value = raw
                cell = Cell(value)
                if f is not None:
                    if f.get("t") == "shared" and f.get("si") is not None:
                        si = f.get("si")
                        if f.text:
                            masters[si] = (f.text, rnum, col)
                            cell.formula = f.text
                        elif si in masters:
                            text, mr, mc = masters[si]
                            cell.formula = shift_formula(text, rnum - mr, col - mc)
                    elif f.text:
                        cell.formula = f.text
                cells[(rnum, col)] = cell
    return book


# ---------------- formula tokenizer / parser ----------------
TOKEN_RE = re.compile(
    r"""\s*(?:
    (?P<str>"(?:[^"]|"")*")|
    (?P<err>\#(?:DIV/0!|N/A|VALUE!|REF!|NAME\?|NUM!|NULL!))|
    (?P<ref>(?:(?:'(?:[^']|'')+'|[A-Za-z_][\w.]*)!)?\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?(?![\w(]))|
    (?P<colref>(?:(?:'(?:[^']|'')+'|[A-Za-z_][\w.]*)!)?\$?[A-Za-z]{1,3}:\$?[A-Za-z]{1,3}(?![\w(]))|
    (?P<num>\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)|
    (?P<func>[A-Za-z_][\w.]*(?=\())|
    (?P<name>[A-Za-z_\\][\w.]*)|
    (?P<op><>|<=|>=|[-+*/^&=<>%(),;:{}])
    )""",
    re.X,
)


def tokenize(formula):
    s = formula.lstrip("=")
    out, i = [], 0
    while i < len(s):
        if s[i].isspace():
            i += 1
            continue
        m = TOKEN_RE.match(s, i)
        if not m or m.end() == i:
            raise ValueError("cannot tokenize formula near: " + s[i:i + 15])
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        i = m.end()
    return out


def _shift_ref(ref, dr, dc):
    def one(part):
        m = re.match(r"^(\$?)([A-Za-z]{1,3})(\$?)(\d+)$", part)
        cabs, col, rabs, row = m.groups()
        c = col_num(col) + (0 if cabs else dc)
        r = int(row) + (0 if rabs else dr)
        if c < 1 or r < 1:
            return "#REF!"
        return "%s%s%s%d" % (cabs, col_letters(c), rabs, r)

    sheet = ""
    if "!" in ref:
        sheet, ref = ref.rsplit("!", 1)
        sheet += "!"
    return sheet + ":".join(one(p) for p in ref.split(":"))


def shift_formula(formula, dr, dc):
    parts = []
    for kind, text in tokenize(formula):
        parts.append(_shift_ref(text, dr, dc) if kind == "ref" else text)
    return "".join(_join(parts))


def _join(parts):
    return parts


class Range:
    def __init__(self, rows):
        self.rows = rows

    def values(self):
        for r in self.rows:
            for v in r:
                yield v


class Parser:
    def __init__(self, tokens):
        self.t = tokens
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        node = self.comparison()
        if self.i != len(self.t):
            raise ValueError("unexpected token %r" % (self.peek(),))
        return node

    def comparison(self):
        node = self.concat()
        while self.peek()[0] == "op" and self.peek()[1] in ("=", "<>", "<", ">", "<=", ">="):
            op = self.take()[1]
            node = ("bin", op, node, self.concat())
        return node

    def concat(self):
        node = self.additive()
        while self.peek() == ("op", "&"):
            self.take()
            node = ("bin", "&", node, self.additive())
        return node

    def additive(self):
        node = self.multiplicative()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            node = ("bin", op, node, self.multiplicative())
        return node

    def multiplicative(self):
        node = self.power()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            op = self.take()[1]
            node = ("bin", op, node, self.power())
        return node

    def power(self):
        node = self.percent()
        while self.peek() == ("op", "^"):
            self.take()
            node = ("bin", "^", node, self.percent())
        return node

    def percent(self):
        node = self.unary()
        while self.peek() == ("op", "%"):
            self.take()
            node = ("bin", "/", node, ("num", 100.0))
        return node

    def unary(self):
        if self.peek()[0] == "op" and self.peek()[1] in ("-", "+"):
            op = self.take()[1]
            node = self.unary()
            return ("neg", node) if op == "-" else node
        return self.primary()

    def primary(self):
        kind, text = self.take()
        if kind == "num":
            return ("num", float(text))
        if kind == "str":
            return ("str", text[1:-1].replace('""', '"'))
        if kind == "err":
            return ("err", text)
        if kind == "ref":
            return ("ref", text)
        if kind == "colref":
            return ("colref", text)
        if kind == "func":
            name = text.upper()
            for prefix in ("_XLFN._XLWS.", "_XLFN.", "_XLWS."):
                if name.startswith(prefix):
                    name = name[len(prefix):]
            self.take()
            args = []
            if self.peek() != ("op", ")"):
                while True:
                    if self.peek()[0] == "op" and self.peek()[1] in (",", ";"):
                        args.append(("blank",))
                    else:
                        args.append(self.comparison())
                    if self.peek()[0] == "op" and self.peek()[1] in (",", ";"):
                        self.take()
                        if self.peek() == ("op", ")"):
                            args.append(("blank",))
                        continue
                    break
            if self.take() != ("op", ")"):
                raise ValueError("missing )")
            return ("call", name, args)
        if kind == "name":
            up = text.upper()
            if up in ("TRUE", "FALSE"):
                return ("bool", up == "TRUE")
            return ("name", text)
        if kind == "op" and text == "(":
            node = self.comparison()
            if self.take() != ("op", ")"):
                raise ValueError("missing )")
            return node
        raise ValueError("unexpected %r" % ((kind, text),))


# ---------------- evaluation ----------------
def to_num(v):
    if isinstance(v, XLError):
        raise v
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip().replace(",", "")
        if s == "":
            return 0.0
        try:
            return float(s[:-1]) / 100 if s.endswith("%") else float(s)
        except ValueError:
            raise VALUE
    if isinstance(v, Range):
        vals = list(v.values())
        if len(vals) == 1:
            return to_num(vals[0])
        raise VALUE
    raise VALUE


def to_str(v):
    if isinstance(v, XLError):
        raise v
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    if isinstance(v, Range):
        vals = list(v.values())
        if len(vals) == 1:
            return to_str(vals[0])
        raise VALUE
    return str(v)


def to_bool(v):
    if isinstance(v, XLError):
        raise v
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        if v.upper() in ("TRUE", "FALSE"):
            return v.upper() == "TRUE"
        raise VALUE
    return to_num(v) != 0


def scalar(v):
    if isinstance(v, Range):
        vals = list(v.values())
        if len(vals) == 1:
            return vals[0]
        raise VALUE
    return v


def flat(args, numbers_only_in_ranges=True):
    """Yield numeric values: direct args are coerced, range text/bools skipped."""
    for a in args:
        if isinstance(a, Range):
            for v in a.values():
                if isinstance(v, XLError):
                    raise v
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    yield float(v)
        else:
            yield to_num(a)


def compare(a, b, op):
    a, b = scalar(a), scalar(b)
    for v in (a, b):
        if isinstance(v, XLError):
            raise v

    def rank(v):
        if v is None:
            return (0, 0.0)
        if isinstance(v, bool):
            return (2, float(v))
        if isinstance(v, (int, float)):
            return (0, float(v))
        return (1, str(v).lower())

    if a is None and isinstance(b, str):
        a = ""
    if b is None and isinstance(a, str):
        b = ""
    if a is None and isinstance(b, bool):
        a = False
    if b is None and isinstance(a, bool):
        b = False
    ra, rb = rank(a), rank(b)
    return {"=": ra == rb, "<>": ra != rb, "<": ra < rb, ">": ra > rb, "<=": ra <= rb, ">=": ra >= rb}[op]


def criteria(c):
    c = scalar(c)
    if isinstance(c, str):
        m = re.match(r"^(<=|>=|<>|<|>|=)?(.*)$", c, re.S)
        op, val = m.group(1) or "=", m.group(2)
        try:
            target = float(val)
        except ValueError:
            target = val
            if op == "=" and ("*" in val or "?" in val):
                pat = re.compile("^" + re.escape(val).replace(r"\*", ".*").replace(r"\?", ".") + "$", re.I)
                return lambda v: isinstance(v, str) and bool(pat.match(v))
    else:
        op, target = "=", c

    def test(v):
        if isinstance(target, float) or isinstance(target, (int, bool)):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                if op == "<>":
                    return True
                return False
        try:
            return compare(v, target, op)
        except XLError:
            return False

    return test


def _round(x, n, mode):
    f = 10.0 ** n
    y = x * f
    if mode == "half":
        r = math.floor(abs(y) + 0.5 + 1e-9) * (1 if y >= 0 else -1)
    elif mode == "up":
        r = math.ceil(abs(y) - 1e-9) * (1 if y >= 0 else -1)
    else:
        r = math.floor(abs(y) + 1e-9) * (1 if y >= 0 else -1)
    return r / f


def _pmt(rate, nper, pv, fv=0.0, typ=0.0):
    if rate == 0:
        return -(pv + fv) / nper
    f = (1 + rate) ** nper
    return -(rate * (pv * f + fv)) / ((1 + rate * typ) * (f - 1))


def _pv(rate, nper, pmt, fv=0.0, typ=0.0):
    if rate == 0:
        return -(fv + pmt * nper)
    f = (1 + rate) ** nper
    return -(fv + pmt * (1 + rate * typ) * (f - 1) / rate) / f


def _fv(rate, nper, pmt, pv=0.0, typ=0.0):
    if rate == 0:
        return -(pv + pmt * nper)
    f = (1 + rate) ** nper
    return -(pv * f + pmt * (1 + rate * typ) * (f - 1) / rate)


def _lookup_match(value, values, mode):
    value = scalar(value)
    if mode == 0:
        test = criteria(value) if isinstance(value, str) and any(ch in value for ch in "*?") else None
        for i, v in enumerate(values):
            if test is not None:
                if test(v):
                    return i
            elif v is not None and compare(v, value, "="):
                return i
        raise NA
    best = None
    for i, v in enumerate(values):
        if v is None or isinstance(v, XLError):
            continue
        if mode > 0 and compare(v, value, "<="):
            best = i
        elif mode < 0 and compare(v, value, ">="):
            best = i
        elif mode > 0:
            break
    if best is None:
        raise NA
    return best


class Evaluator:
    def __init__(self, book):
        self.book = book
        self.cache = {}
        self.stack = set()
        self.unsupported = set()
        self.cycles = set()
        self.parsed = {}

    def cell_value(self, sheet, row, col):
        key = (sheet, row, col)
        if key in self.cache:
            return self.cache[key]
        c = self.book.get(sheet, row, col)
        if c is None:
            return None
        if not c.formula:
            return c.value
        if key in self.stack:
            self.cycles.add(cell_name(row, col))
            raise XLError("#CIRC!")
        self.stack.add(key)
        try:
            try:
                v = self.eval_formula(c.formula, sheet)
                v = scalar(v) if isinstance(v, Range) else v
            except XLError as e:
                v = e
            except _Unsupported as e:
                self.unsupported.add(str(e))
                v = _Unsupported(str(e))
            except (ValueError, ZeroDivisionError, OverflowError, RecursionError, TypeError):
                v = VALUE
        finally:
            self.stack.discard(key)
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            v = NUM
        self.cache[key] = v
        return v

    def eval_formula(self, formula, sheet):
        node = self.parsed.get(formula)
        if node is None:
            node = Parser(tokenize(formula)).parse()
            self.parsed[formula] = node
        return self.ev(node, sheet)

    def resolve_ref(self, text, sheet):
        if "!" in text:
            sh, ref = text.rsplit("!", 1)
            sh = sh[1:-1].replace("''", "'") if sh.startswith("'") else sh
            if sh not in self.book.cells:
                match = [s for s in self.book.sheets if s.lower() == sh.lower()]
                if not match:
                    raise REF
                sh = match[0]
        else:
            sh, ref = sheet, text
        return sh, ref

    def range_value(self, sh, ref):
        parts = ref.split(":")
        r1, c1 = parse_cell(parts[0])
        r2, c2 = parse_cell(parts[-1])
        r1, r2 = min(r1, r2), max(r1, r2)
        c1, c2 = min(c1, c2), max(c1, c2)
        if len(parts) == 1:
            v = self.cell_value(sh, r1, c1)
            if isinstance(v, _Unsupported):
                raise v
            return v
        if (r2 - r1 + 1) * (c2 - c1 + 1) > 2_000_000:
            raise VALUE
        rows = []
        for r in range(r1, r2 + 1):
            row = []
            for c in range(c1, c2 + 1):
                v = self.cell_value(sh, r, c)
                if isinstance(v, _Unsupported):
                    raise v
                row.append(v)
            rows.append(row)
        return Range(rows)

    def ev(self, node, sheet):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind == "str":
            return node[1]
        if kind == "bool":
            return node[1]
        if kind == "blank":
            return None
        if kind == "err":
            return ERRORS.get(node[1], VALUE)
        if kind == "ref":
            sh, ref = self.resolve_ref(node[1], sheet)
            return self.range_value(sh, ref)
        if kind == "colref":
            sh, ref = self.resolve_ref(node[1], sheet)
            a, b = ref.replace("$", "").split(":")
            rows = [r for (r, c) in self.book.cells.get(sh, {})]
            maxr = max(rows) if rows else 1
            return self.range_value(sh, "%s1:%s%d" % (a, b, maxr))
        if kind == "name":
            target = self.book.names.get(node[1].upper())
            if target is None:
                raise NAME
            return self.eval_formula(target, sheet)
        if kind == "neg":
            return -to_num(self.ev(node[1], sheet))
        if kind == "bin":
            op = node[1]
            a = self.ev(node[2], sheet)
            b = self.ev(node[3], sheet)
            if op == "&":
                return to_str(a) + to_str(b)
            if op in ("=", "<>", "<", ">", "<=", ">="):
                return compare(a, b, op)
            x, y = to_num(scalar(a)), to_num(scalar(b))
            if op == "+":
                return x + y
            if op == "-":
                return x - y
            if op == "*":
                return x * y
            if op == "/":
                if y == 0:
                    raise DIV0
                return x / y
            if op == "^":
                if x == 0 and y < 0:
                    raise DIV0
                try:
                    r = x ** y
                except (OverflowError, ValueError):
                    raise NUM
                if isinstance(r, complex):
                    raise NUM
                return r
        if kind == "call":
            return self.call(node[1], node[2], sheet)
        raise VALUE

    def call(self, name, args, sheet):
        ev = lambda n: self.ev(n, sheet)
        if name == "IF":
            cond = to_bool(scalar(ev(args[0])))
            if cond:
                return ev(args[1]) if len(args) > 1 else True
            return ev(args[2]) if len(args) > 2 else False
        if name in ("IFERROR", "IFNA"):
            try:
                v = ev(args[0])
                v = scalar(v) if isinstance(v, Range) else v
                if isinstance(v, XLError):
                    raise v
                return v
            except XLError as e:
                if name == "IFNA" and e != NA:
                    raise
                return ev(args[1])
        if name == "CHOOSE":
            i = int(to_num(scalar(ev(args[0]))))
            if not 1 <= i < len(args):
                raise VALUE
            return ev(args[i])
        if name in ("AND", "OR", "XOR"):
            vals = []
            for a in args:
                v = ev(a)
                if isinstance(v, Range):
                    vals += [to_bool(x) for x in v.values() if x is not None and not isinstance(x, str)]
                else:
                    vals.append(to_bool(v))
            if not vals:
                raise VALUE
            return all(vals) if name == "AND" else any(vals) if name == "OR" else sum(vals) % 2 == 1
        vals = [ev(a) for a in args]
        fn = FUNCS.get(name)
        if fn is None:
            raise _Unsupported(name)
        return fn(*vals)


class _Unsupported(Exception):
    pass


def _sumif(rng, crit, sum_rng=None):
    test = criteria(crit)
    a = list(rng.values()) if isinstance(rng, Range) else [rng]
    b = list(sum_rng.values()) if isinstance(sum_rng, Range) else a
    return math.fsum(float(y) for x, y in zip(a, b) if test(x) and isinstance(y, (int, float)) and not isinstance(y, bool))


def _ifs_mask(pairs):
    mask = None
    for rng, crit in zip(pairs[::2], pairs[1::2]):
        test = criteria(crit)
        vals = list(rng.values()) if isinstance(rng, Range) else [rng]
        m = [test(v) for v in vals]
        mask = m if mask is None else [p and q for p, q in zip(mask, m)]
    return mask or []


def _sumifs(sum_rng, *pairs):
    mask = _ifs_mask(pairs)
    vals = list(sum_rng.values()) if isinstance(sum_rng, Range) else [sum_rng]
    return math.fsum(float(v) for v, k in zip(vals, mask) if k and isinstance(v, (int, float)) and not isinstance(v, bool))


def _countifs(*pairs):
    return float(sum(_ifs_mask(pairs)))


def _maxminifs(fn):
    def f(rng, *pairs):
        mask = _ifs_mask(pairs)
        vals = [float(v) for v, k in zip(rng.values(), mask) if k and isinstance(v, (int, float)) and not isinstance(v, bool)]
        return fn(vals) if vals else 0.0
    return f


def _vlookup(value, table, col, approx=True, horizontal=False):
    rows = table.rows if not horizontal else [list(r) for r in zip(*table.rows)]
    col = int(to_num(col))
    exact = approx is not None and not to_bool(approx) if not isinstance(approx, bool) else not approx
    i = _lookup_match(value, [r[0] for r in rows], 0 if exact else 1)
    if not 1 <= col <= len(rows[i]):
        raise REF
    return rows[i][col - 1]


def _index(rng, row, col=None):
    if not isinstance(rng, Range):
        return rng
    r = int(to_num(row)) if row is not None else 0
    c = int(to_num(col)) if col is not None else 0
    rows = rng.rows
    if len(rows) == 1 and c == 0:
        r, c = 1, r
    if r == 0 and c > 0:
        return Range([[row_[c - 1]] for row_ in rows])
    if c == 0:
        c = 1
    if not (1 <= r <= len(rows) and 1 <= c <= len(rows[0])):
        raise REF
    return rows[r - 1][c - 1]


def _match(value, rng, mode=1.0):
    vals = list(rng.values()) if isinstance(rng, Range) else [rng]
    return float(_lookup_match(value, vals, int(to_num(mode)) if mode is not None else 1) + 1)


def _xlookup(value, look, ret, if_na=None, mode=0.0, *_):
    vals = list(look.values())
    try:
        i = _lookup_match(value, vals, int(to_num(mode)) if mode is not None else 0)
    except XLError:
        if if_na is not None:
            return if_na
        raise
    out = list(ret.values())
    return out[i]


def _npv(rate, *flows):
    r = to_num(rate)
    return math.fsum(v / (1 + r) ** (i + 1) for i, v in enumerate(flat(flows)))


def _count(*args):
    n = 0
    for a in args:
        if isinstance(a, Range):
            n += sum(1 for v in a.values() if isinstance(v, (int, float)) and not isinstance(v, bool))
        else:
            try:
                to_num(a)
                n += 1
            except XLError:
                pass
    return float(n)


def _counta(*args):
    n = 0
    for a in args:
        if isinstance(a, Range):
            n += sum(1 for v in a.values() if v is not None and v != "")
        elif a is not None:
            n += 1
    return float(n)


def _median(*args):
    v = sorted(flat(args))
    if not v:
        raise NUM
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def _sumproduct(*arrays):
    lists = [list(a.values()) if isinstance(a, Range) else [a] for a in arrays]
    if len({len(l) for l in lists}) != 1:
        raise VALUE
    total = 0.0
    for items in zip(*lists):
        p = 1.0
        for v in items:
            if isinstance(v, XLError):
                raise v
            p *= float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
        total += p
    return total


def _ceiling(x, sig=1.0):
    x, s = to_num(x), to_num(sig)
    if s == 0:
        return 0.0
    return math.ceil(x / s - 1e-12) * s


def _floor(x, sig=1.0):
    x, s = to_num(x), to_num(sig)
    if s == 0:
        raise DIV0
    return math.floor(x / s + 1e-12) * s


def _text_fn(v, fmt):
    v = to_num(v)
    fmt = to_str(fmt)
    m = re.search(r"0(?:\.(0+))?", fmt)
    places = len(m.group(1) or "") if m else 0
    s = ("{:,.%df}" if "," in fmt else "{:.%df}") % places
    out = s.format(v * (100 if "%" in fmt else 1))
    return out + ("%" if "%" in fmt else "")


def _avg(*a):
    v = list(flat(a))
    if not v:
        raise DIV0
    return math.fsum(v) / len(v)


def _stdev(sample):
    def f(*a):
        v = list(flat(a))
        n = len(v)
        if n < (2 if sample else 1):
            raise DIV0
        m = math.fsum(v) / n
        return math.sqrt(math.fsum((x - m) ** 2 for x in v) / (n - 1 if sample else n))
    return f


def _mod(a, b):
    a, b = to_num(a), to_num(b)
    if b == 0:
        raise DIV0
    return a - b * math.floor(a / b)


def _guard(fn):
    def g(*a):
        try:
            return fn(*a)
        except (ValueError, OverflowError):
            raise NUM
    return g


FUNCS = {
    "SUM": lambda *a: math.fsum(flat(a)),
    "PRODUCT": lambda *a: math.prod(flat(a)),
    "AVERAGE": _avg,
    "MIN": lambda *a: min(list(flat(a)) or [0.0]),
    "MAX": lambda *a: max(list(flat(a)) or [0.0]),
    "COUNT": _count, "COUNTA": _counta, "MEDIAN": _median,
    "COUNTBLANK": lambda r: float(sum(1 for v in r.values() if v is None or v == "")),
    "SUMPRODUCT": _sumproduct, "SUMIF": _sumif, "SUMIFS": _sumifs,
    "COUNTIF": lambda r, c: _countifs(r, c), "COUNTIFS": _countifs,
    "AVERAGEIF": lambda r, c, s=None: _sumif(r, c, s) / max(1e-300, _countifs(r, c)) if _countifs(r, c) else (_ for _ in ()).throw(DIV0),
    "MAXIFS": _maxminifs(max), "MINIFS": _maxminifs(min),
    "ROUND": lambda x, n=0.0: _round(to_num(x), int(to_num(n)), "half"),
    "ROUNDUP": lambda x, n=0.0: _round(to_num(x), int(to_num(n)), "up"),
    "ROUNDDOWN": lambda x, n=0.0: _round(to_num(x), int(to_num(n)), "down"),
    "MROUND": lambda x, m: _round(to_num(x) / to_num(m), 0, "half") * to_num(m) if to_num(m) else 0.0,
    "INT": lambda x: float(math.floor(to_num(x))),
    "TRUNC": lambda x, n=0.0: _round(to_num(x), int(to_num(n)), "down"),
    "ABS": lambda x: abs(to_num(x)),
    "SIGN": lambda x: float((to_num(x) > 0) - (to_num(x) < 0)),
    "SQRT": _guard(lambda x: math.sqrt(to_num(x))),
    "POWER": lambda x, y: to_num(x) ** to_num(y),
    "EXP": lambda x: math.exp(to_num(x)),
    "LN": _guard(lambda x: math.log(to_num(x))),
    "LOG10": _guard(lambda x: math.log10(to_num(x))),
    "LOG": _guard(lambda x, b=10.0: math.log(to_num(x), to_num(b))),
    "PI": lambda: math.pi,
    "MOD": _mod,
    "CEILING": _ceiling, "CEILING.MATH": _ceiling, "FLOOR": _floor, "FLOOR.MATH": _floor,
    "SIN": lambda x: math.sin(to_num(x)), "COS": lambda x: math.cos(to_num(x)), "TAN": lambda x: math.tan(to_num(x)),
    "ASIN": _guard(lambda x: math.asin(to_num(x))), "ACOS": _guard(lambda x: math.acos(to_num(x))),
    "ATAN": lambda x: math.atan(to_num(x)), "ATAN2": lambda x, y: math.atan2(to_num(y), to_num(x)),
    "RADIANS": lambda x: math.radians(to_num(x)), "DEGREES": lambda x: math.degrees(to_num(x)),
    "NOT": lambda x: not to_bool(scalar(x)),
    "TRUE": lambda: True, "FALSE": lambda: False,
    "ISBLANK": lambda x: scalar(x) is None,
    "ISNUMBER": lambda x: isinstance(scalar(x), (int, float)) and not isinstance(scalar(x), bool),
    "ISTEXT": lambda x: isinstance(scalar(x), str),
    "ISERROR": lambda x: isinstance(scalar(x), XLError),
    "N": lambda x: to_num(x) if not isinstance(scalar(x), str) else 0.0,
    "VALUE": lambda x: to_num(to_str(x)),
    "LEN": lambda x: float(len(to_str(x))),
    "UPPER": lambda x: to_str(x).upper(), "LOWER": lambda x: to_str(x).lower(), "TRIM": lambda x: " ".join(to_str(x).split()),
    "LEFT": lambda x, n=1.0: to_str(x)[: int(to_num(n))], "RIGHT": lambda x, n=1.0: to_str(x)[-int(to_num(n)):] if int(to_num(n)) else "",
    "MID": lambda x, s, n: to_str(x)[int(to_num(s)) - 1: int(to_num(s)) - 1 + int(to_num(n))],
    "CONCATENATE": lambda *a: "".join(to_str(scalar(v)) for v in a),
    "CONCAT": lambda *a: "".join(to_str(v) for x in a for v in (x.values() if isinstance(x, Range) else [x])),
    "TEXT": _text_fn,
    "VLOOKUP": lambda v, t, c, a=True: _vlookup(v, t, c, a),
    "HLOOKUP": lambda v, t, c, a=True: _vlookup(v, t, c, a, horizontal=True),
    "INDEX": _index, "MATCH": _match, "XLOOKUP": _xlookup,
    "PMT": lambda r, n, pv, fv=0.0, t=0.0: _pmt(to_num(r), to_num(n), to_num(pv), to_num(fv), to_num(t)),
    "PV": lambda r, n, p, fv=0.0, t=0.0: _pv(to_num(r), to_num(n), to_num(p), to_num(fv), to_num(t)),
    "FV": lambda r, n, p, pv=0.0, t=0.0: _fv(to_num(r), to_num(n), to_num(p), to_num(pv), to_num(t)),
    "NPV": _npv,
    "STDEV": _stdev(True), "STDEV.S": _stdev(True), "STDEV.P": _stdev(False), "STDEVP": _stdev(False),
    "NA": lambda: (_ for _ in ()).throw(NA),
}


def evaluate_book(book):
    ev = Evaluator(book)
    results = {}
    for sheet in book.sheets:
        for (r, c), cell in sorted(book.cells[sheet].items()):
            if cell.formula:
                results[(sheet, r, c)] = ev.cell_value(sheet, r, c)
    return results, ev


CELL_EL = re.compile(r"<c\b([^>]*?)(/>|>(.*?)</c>)", re.S)
ATTR = re.compile(r'(\w+(?::\w+)?)="([^"]*)"')


def _fmt_number(v):
    if v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    return repr(v)


def recalc(path, out=None):
    """Write cached values for every formula. Returns a report dict."""
    data = _read(path)
    book = load(data)
    results, ev = evaluate_book(book)
    zin = zipfile.ZipFile(io.BytesIO(data))
    by_path = {book.paths[s]: s for s in book.sheets}
    written = errors = skipped = 0
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename in by_path:
                sheet = by_path[info.filename]
                text = raw.decode("utf-8")
                counters = {"row": 0, "col": 0}

                def repl(m):
                    nonlocal written, errors, skipped
                    attrs = dict(ATTR.findall(m.group(1)))
                    inner = m.group(3) or ""
                    if "<f" not in inner:
                        return m.group(0)
                    ref = attrs.get("r")
                    if not ref:
                        skipped += 1
                        return m.group(0)
                    r, c = parse_cell(ref)
                    v = results.get((sheet, r, c))
                    fm = re.search(r"<f\b[^>]*/>|<f\b[^>]*>.*?</f>", inner, re.S)
                    ftext = fm.group(0) if fm else ""
                    if isinstance(v, _Unsupported) or v is None and (sheet, r, c) not in results:
                        skipped += 1
                        return m.group(0)
                    attrs.pop("t", None)
                    if isinstance(v, XLError):
                        attrs["t"] = "e"
                        val = v.code if v.code != "#CIRC!" else "#REF!"
                        errors += 1
                    elif isinstance(v, bool):
                        attrs["t"] = "b"
                        val = "1" if v else "0"
                    elif isinstance(v, (int, float)):
                        val = _fmt_number(float(v))
                    elif v is None:
                        val = "0"
                    else:
                        attrs["t"] = "str"
                        val = escape(str(v))
                    written += 1
                    a = " ".join('%s="%s"' % kv for kv in attrs.items())
                    return "<c %s>%s<v>%s</v></c>" % (a, ftext, val)

                text = CELL_EL.sub(repl, text)
                raw = text.encode("utf-8")
            elif info.filename == "xl/workbook.xml":
                text = raw.decode("utf-8")
                if "<calcPr" in text:
                    if "fullCalcOnLoad" not in text:
                        text = re.sub(r"<calcPr\b", '<calcPr fullCalcOnLoad="1"', text, count=1)
                else:
                    anchor = "</definedNames>" if "</definedNames>" in text else "</sheets>"
                    text = text.replace(anchor, anchor + '<calcPr fullCalcOnLoad="1"/>', 1)
                raw = text.encode("utf-8")
            elif info.filename == "xl/calcChain.xml":
                continue
            zout.writestr(info, raw)
    if "xl/calcChain.xml" in zin.namelist():
        pass
    result = buf.getvalue()
    if "xl/calcChain.xml" in zin.namelist():
        result = _drop_calcchain_refs(result)
    with open(out or path, "wb") as f:
        f.write(result)
    return {"formulas": len(results), "cached": written, "error_values": errors, "uncached": skipped,
            "unsupported_functions": sorted(ev.unsupported), "circular": sorted(ev.cycles)[:20]}


def _drop_calcchain_refs(data):
    zin = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == "[Content_Types].xml":
                raw = re.sub(rb'<Override[^>]*calcChain[^>]*/>', b"", raw)
            elif info.filename == "xl/_rels/workbook.xml.rels":
                raw = re.sub(rb'<Relationship[^>]*calcChain[^>]*/>', b"", raw)
            zout.writestr(info, raw)
    return buf.getvalue()


def dump(source, max_rows=200, max_cols=40, sheet=None):
    """Readable text of sheets: values, and formulas with their cached values."""
    book = load(source)
    lines = []
    for name in book.sheets:
        if sheet and name != sheet:
            continue
        cells = book.cells[name]
        if not cells:
            lines.append("=== sheet %s: empty" % name)
            continue
        rows = sorted({r for r, _ in cells})
        maxc = max(c for _, c in cells)
        nf = sum(1 for c in cells.values() if c.formula)
        unc = sum(1 for c in cells.values() if c.formula and c.value is None)
        lines.append("=== sheet %s: %d rows x %d cols, %d formulas%s" % (name, len(rows), maxc, nf, (", %d without cached values" % unc) if unc else ""))
        for r in rows[:max_rows]:
            parts = []
            for c in range(1, min(maxc, max_cols) + 1):
                cell = cells.get((r, c))
                if cell is None or (cell.value is None and not cell.formula):
                    continue
                v = cell.value
                vs = v.code if isinstance(v, XLError) else ("%g" % v if isinstance(v, float) else repr(v) if isinstance(v, bool) else str(v))
                parts.append("%s=%s%s" % (cell_name(r, c), vs if not cell.formula else "", (" [=%s -> %s]" % (cell.formula, vs if v is not None else "uncached")) if cell.formula else ""))
            if parts:
                lines.append(" | ".join(parts))
        if len(rows) > max_rows:
            lines.append("... %d more rows" % (len(rows) - max_rows))
    return "\n".join(lines)


CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>%s<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>"""
STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00"/></numFmts><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/><xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>"""


def write(path, sheets, title="Workbook"):
    """sheets: [{name, rows: [[value | '=FORMULA' | None]], bold_rows: [1], widths: {A: 20}}].
    Writes a valid .xlsx, then caches formula values with recalc()."""
    names = [s["name"] for s in sheets]
    if len(set(n.lower() for n in names)) != len(names) or any(len(n) > 31 or re.search(r"[\[\]:*?/\\]", n) for n in names):
        raise ValueError("sheet names must be unique, <=31 chars, without []:*?/\\")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        overrides = "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1) for i in range(len(sheets)))
        z.writestr("[Content_Types].xml", CONTENT_TYPES % overrides)
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>')
        now = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        z.writestr("docProps/core.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>%s</dc:title><dcterms:created xsi:type="dcterms:W3CDTF">%s</dcterms:created></cp:coreProperties>' % (escape(title), now))
        sheet_xml = "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(n, {'"': "&quot;"}), i + 1, i + 1) for i, n in enumerate(names))
        z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>%s</sheets><calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>' % sheet_xml)
        rels = "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1) for i in range(len(sheets)))
        rels += '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>' % (len(sheets) + 1)
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>' % rels)
        z.writestr("xl/styles.xml", STYLES)
        for i, s in enumerate(sheets):
            bold = set(s.get("bold_rows") or [])
            rows_xml = []
            for r, row in enumerate(s.get("rows") or [], start=1):
                cells = []
                for c, v in enumerate(row, start=1):
                    ref = cell_name(r, c)
                    style = ' s="1"' if r in bold else ""
                    if v is None or v == "":
                        continue
                    if isinstance(v, bool):
                        cells.append('<c r="%s" t="b"%s><v>%d</v></c>' % (ref, style, v))
                    elif isinstance(v, (int, float)):
                        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                            raise ValueError("non-finite value at %s!%s" % (s["name"], ref))
                        cells.append('<c r="%s"%s><v>%s</v></c>' % (ref, style, _fmt_number(float(v))))
                    elif isinstance(v, str) and v.startswith("=") and len(v) > 1:
                        cells.append('<c r="%s"%s><f>%s</f></c>' % (ref, style, escape(v[1:])))
                    else:
                        cells.append('<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (ref, style, escape(str(v))))
                rows_xml.append('<row r="%d">%s</row>' % (r, "".join(cells)))
            cols = ""
            if s.get("widths"):
                cols = "<cols>%s</cols>" % "".join('<col min="%d" max="%d" width="%s" customWidth="1"/>' % (col_num(k), col_num(k), float(w)) for k, w in sorted(s["widths"].items(), key=lambda kv: col_num(kv[0])))
            z.writestr("xl/worksheets/sheet%d.xml" % (i + 1), '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">%s<sheetData>%s</sheetData></worksheet>' % (cols, "".join(rows_xml)))
    with open(path, "wb") as f:
        f.write(buf.getvalue())
    return recalc(path)
