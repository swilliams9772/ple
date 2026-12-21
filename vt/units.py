"""Dimensional analysis and unit conversion (stdlib only).

Quantities carry SI magnitudes and an exponent vector over
(m, kg, s, A, K, mol, cd, USD). Expressions support + - * / ^ (or **),
parentheses, functions, and juxtaposition, which binds tighter than * and /:
"12 kip*ft / 2.5 in^3" is (12 kip*ft)/(2.5 in^3) and "W/m^2 K" is W/(m^2 K).
Absolute temperatures (degC, degF) convert with offsets only as a single unit;
inside compound expressions they act as intervals, like delta_degC.
"""

import math
import re

BASE = ("m", "kg", "s", "A", "K", "mol", "cd", "USD")
N = len(BASE)


def dim(**e):
    return tuple(e.get(b, 0) for b in BASE)


D0 = dim()
L, M, T, I_, TH, CUR = dim(m=1), dim(kg=1), dim(s=1), dim(A=1), dim(K=1), dim(USD=1)


def mul(a, b, k=1):
    return tuple(x + k * y for x, y in zip(a, b))


def scale(a, k):
    return tuple(x * k for x in a)


G0 = 9.80665
INCH = 0.0254
FT = 0.3048
LB = 0.45359237
LBF = LB * G0
GAL = 231 * INCH ** 3
BTU = 1055.05585262
CAL = 4.184
HP = 550 * FT * LBF

FORCE = dim(kg=1, m=1, s=-2)
PRESS = dim(kg=1, m=-1, s=-2)
ENERGY = dim(kg=1, m=2, s=-2)
POWER = dim(kg=1, m=2, s=-3)
VOLT = dim(kg=1, m=2, s=-3, A=-1)

# name: (factor to SI, dims, offset in SI units)
UNITS = {
    "m": (1.0, L), "meter": (1.0, L), "metre": (1.0, L),
    "in": (INCH, L), "inch": (INCH, L), "ft": (FT, L), "foot": (FT, L), "feet": (FT, L),
    "yd": (3 * FT, L), "mi": (5280 * FT, L), "mile": (5280 * FT, L), "mil": (INCH / 1000, L),
    "kg": (1.0, M), "g": (1e-3, M), "t": (1000.0, M), "tonne": (1000.0, M),
    "lb": (LB, M), "lbm": (LB, M), "short_ton": (2000 * LB, M), "slug": (LBF / FT, M),
    "s": (1.0, T), "sec": (1.0, T), "min": (60.0, T), "h": (3600.0, T), "hr": (3600.0, T),
    "day": (86400.0, T), "d": (86400.0, T), "wk": (604800.0, T), "yr": (365 * 86400.0, T), "year": (365 * 86400.0, T),
    "A": (1.0, I_), "amp": (1.0, I_), "K": (1.0, TH), "mol": (1.0, dim(mol=1)), "cd": (1.0, dim(cd=1)),
    "USD": (1.0, CUR), "$": (1.0, CUR),
    "N": (1.0, FORCE), "lbf": (LBF, FORCE), "kip": (1000 * LBF, FORCE), "kgf": (G0, FORCE), "tonf": (2000 * LBF, FORCE),
    "Pa": (1.0, PRESS), "bar": (1e5, PRESS), "psi": (LBF / INCH ** 2, PRESS), "ksi": (1000 * LBF / INCH ** 2, PRESS),
    "psf": (LBF / FT ** 2, PRESS), "ksf": (1000 * LBF / FT ** 2, PRESS), "atm": (101325.0, PRESS),
    "inH2O": (249.0889, PRESS), "ftH2O": (2989.067, PRESS), "mmHg": (133.322387415, PRESS), "inHg": (3386.389, PRESS),
    "J": (1.0, ENERGY), "Wh": (3600.0, ENERGY), "BTU": (BTU, ENERGY), "Btu": (BTU, ENERGY), "therm": (1e5 * BTU, ENERGY),
    "cal": (CAL, ENERGY), "erg": (1e-7, ENERGY),
    "W": (1.0, POWER), "VA": (1.0, POWER), "var": (1.0, POWER), "VAR": (1.0, POWER), "hp": (HP, POWER),
    "TR": (12000 * BTU / 3600, POWER), "tonr": (12000 * BTU / 3600, POWER), "RT": (12000 * BTU / 3600, POWER),
    "MBH": (1000 * BTU / 3600, POWER), "BTUh": (BTU / 3600, POWER), "Btuh": (BTU / 3600, POWER),
    "V": (1.0, VOLT), "ohm": (1.0, dim(kg=1, m=2, s=-3, A=-2)), "S": (1.0, dim(kg=-1, m=-2, s=3, A=2)),
    "F": (1.0, dim(kg=-1, m=-2, s=4, A=2)), "H": (1.0, dim(kg=1, m=2, s=-2, A=-2)), "C": (1.0, dim(s=1, A=1)),
    "Wb": (1.0, dim(kg=1, m=2, s=-2, A=-1)), "T": (1.0, dim(kg=1, s=-2, A=-1)), "Hz": (1.0, dim(s=-1)),
    "L": (1e-3, scale(L, 3)), "l": (1e-3, scale(L, 3)), "gal": (GAL, scale(L, 3)), "cy": ((3 * FT) ** 3, scale(L, 3)),
    "ac": (43560 * FT ** 2, scale(L, 2)), "acre": (43560 * FT ** 2, scale(L, 2)), "ha": (1e4, scale(L, 2)),
    "sf": (FT ** 2, scale(L, 2)), "sqft": (FT ** 2, scale(L, 2)),
    "gpm": (GAL / 60, dim(m=3, s=-1)), "cfm": (FT ** 3 / 60, dim(m=3, s=-1)), "MGD": (1e6 * GAL / 86400, dim(m=3, s=-1)),
    "cfs": (FT ** 3, dim(m=3, s=-1)), "mph": (5280 * FT / 3600, dim(m=1, s=-1)), "fpm": (FT / 60, dim(m=1, s=-1)),
    "fps": (FT, dim(m=1, s=-1)), "knot": (1852 / 3600, dim(m=1, s=-1)),
    "rad": (1.0, D0), "deg": (math.pi / 180, D0), "percent": (0.01, D0), "%": (0.01, D0), "ppm": (1e-6, D0),
    "rpm": (2 * math.pi / 60, dim(s=-1)),
    "delta_degC": (1.0, TH), "delta_degF": (5 / 9, TH), "dC": (1.0, TH), "dF": (5 / 9, TH), "degR": (5 / 9, TH), "R": (5 / 9, TH),
    "degC": (1.0, TH), "degF": (5 / 9, TH), "C_abs": (1.0, TH),
}
OFFSETS = {"degC": 273.15, "degF": 459.67 * 5 / 9}
PREFIXES = {"T": 1e12, "G": 1e9, "M": 1e6, "k": 1e3, "h": 1e2, "c": 1e-2, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "n": 1e-9, "p": 1e-12}
PREFIXABLE = {"m", "g", "s", "A", "N", "Pa", "J", "W", "V", "VA", "var", "VAR", "ohm", "S", "F", "H", "C", "Wb", "T", "Hz", "L", "l", "Wh", "mol", "cal", "BTU", "Btu"}
ALIASES = {"Ω": "ohm", "°C": "degC", "°F": "degF", "℃": "degC", "℉": "degF", "lbs": "lb", "kips": "kip", "hrs": "hr",
           "mins": "min", "secs": "s", "ft2": "sf", "SF": "sf", "Mbtuh": "MBH",
           "sq_ft": "sf", "deg_C": "degC", "deg_F": "degF", "°": "deg", "um": "um"}
UNITS["kcmil"] = (1000 * (INCH / 1000) ** 2 * math.pi / 4, scale(L, 2))
UNITS["cmil"] = ((INCH / 1000) ** 2 * math.pi / 4, scale(L, 2))
CONSTANTS = {"pi": math.pi, "e": math.e}
CONST_Q = {"g0": (G0, dim(m=1, s=-2))}


class UnitError(ValueError):
    pass


class Q:
    __slots__ = ("v", "d")

    def __init__(self, v, d=D0):
        self.v = float(v)
        self.d = tuple(d)

    def __add__(self, o):
        o = q(o)
        if o.d != self.d:
            raise UnitError("cannot add %s and %s" % (fmt_dims(self.d), fmt_dims(o.d)))
        return Q(self.v + o.v, self.d)

    def __sub__(self, o):
        return self + Q(-q(o).v, q(o).d)

    def __mul__(self, o):
        o = q(o)
        return Q(self.v * o.v, mul(self.d, o.d))

    def __truediv__(self, o):
        o = q(o)
        if o.v == 0:
            raise ZeroDivisionError("division by zero")
        return Q(self.v / o.v, mul(self.d, o.d, -1))

    def __pow__(self, k):
        k = q(k)
        if k.d != D0:
            raise UnitError("exponent must be dimensionless")
        e = k.v
        if self.d != D0 and abs(e * 2 - round(e * 2)) > 1e-9 and abs(e * 3 - round(e * 3)) > 1e-9:
            raise UnitError("fractional power of a dimensioned quantity")
        return Q(self.v ** e, tuple(round(x * e, 6) for x in self.d))

    def __neg__(self):
        return Q(-self.v, self.d)

    def __repr__(self):
        return "Q(%r, %s)" % (self.v, fmt_dims(self.d))


def q(x):
    return x if isinstance(x, Q) else Q(x)


def fmt_dims(d):
    parts = []
    for b, e in zip(BASE, d):
        if e:
            e = int(e) if float(e).is_integer() else e
            parts.append(b if e == 1 else "%s^%s" % (b, e))
    return "*".join(parts) or "1"


def lookup(name):
    """Return (factor, dims, offset) for a unit symbol, with SI prefixes."""
    name = ALIASES.get(name, name)
    if name in UNITS:
        f, d = UNITS[name][:2]
        return f, d, OFFSETS.get(name, 0.0)
    if name in CONST_Q:
        f, d = CONST_Q[name]
        return f, d, 0.0
    for p in sorted(PREFIXES, key=len, reverse=True):
        if name.startswith(p) and name[len(p):] in PREFIXABLE:
            f, d = UNITS[name[len(p):]][:2]
            return PREFIXES[p] * f, d, 0.0
    raise UnitError("unknown unit '%s'" % name)


TOKEN = re.compile(r"\s*(?:(\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)|(\*\*|[-+*/^(),²³])|([A-Za-z_$%°µΩ℃℉][A-Za-z0-9_$°µΩ℃℉]*))")
FUNCS = {
    "sqrt": lambda x: x ** 0.5, "cbrt": lambda x: x ** (1 / 3), "abs": lambda x: Q(abs(x.v), x.d),
    "exp": lambda x: Q(math.exp(_nodim(x)), D0), "ln": lambda x: Q(math.log(_nodim(x)), D0),
    "log10": lambda x: Q(math.log10(_nodim(x)), D0), "log": lambda x: Q(math.log10(_nodim(x)), D0),
    "sin": lambda x: Q(math.sin(_nodim(x)), D0), "cos": lambda x: Q(math.cos(_nodim(x)), D0),
    "tan": lambda x: Q(math.tan(_nodim(x)), D0), "asin": lambda x: Q(math.asin(_nodim(x)), D0),
    "acos": lambda x: Q(math.acos(_nodim(x)), D0), "atan": lambda x: Q(math.atan(_nodim(x)), D0),
}
MULTI = {"min": min, "max": max}


def _nodim(x):
    if x.d != D0:
        raise UnitError("function needs a dimensionless argument, got " + fmt_dims(x.d))
    return x.v


def tokenize(s):
    s = s.replace("·", "*").replace("×", "*").replace("−", "-")
    out, i = [], 0
    while i < len(s):
        if s[i].isspace():
            i += 1
            continue
        m = TOKEN.match(s, i)
        if not m or m.end() == i:
            raise UnitError("cannot parse near '%s'" % s[i:i + 12])
        num, op, name = m.groups()
        if num is not None:
            out.append(("num", float(num)))
        elif op is not None:
            if op == "²":
                out += [("op", "^"), ("num", 2.0)]
            elif op == "³":
                out += [("op", "^"), ("num", 3.0)]
            else:
                out.append(("op", "^" if op == "**" else op))
        else:
            out.append(("name", name))
        i = m.end()
    return out


class Parser:
    def __init__(self, tokens, interval=True):
        self.t = tokens
        self.i = 0
        self.temps = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, op):
        k, v = self.take()
        if v != op:
            raise UnitError("expected '%s'" % op)

    def expr(self):
        v = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            r = self.term()
            v = v + r if op == "+" else v - r
        return v

    def term(self):
        v = self.implicit()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            r = self.implicit()
            v = v * r if op == "*" else v / r
        return v

    def starts_factor(self):
        k, v = self.peek()
        return k in ("num", "name") or (k == "op" and v == "(")

    def implicit(self):
        v = self.unary()
        while self.starts_factor():
            v = v * self.power()
        return v

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return -self.unary()
        if self.peek() == ("op", "+"):
            self.take()
            return self.unary()
        return self.power()

    def power(self):
        base = self.atom()
        if self.peek() == ("op", "^"):
            self.take()
            return base ** self.unary()
        return base

    def atom(self):
        k, v = self.take()
        if k == "num":
            return Q(v)
        if k == "op" and v == "(":
            r = self.expr()
            self.expect(")")
            return r
        if k == "name":
            if (v in FUNCS or v in MULTI or v == "round") and self.peek() == ("op", "("):
                self.expect("(")
                args = [self.expr()]
                while self.peek() == ("op", ","):
                    self.take()
                    args.append(self.expr())
                self.expect(")")
                if v in MULTI:
                    if len({a.d for a in args}) != 1:
                        raise UnitError(v + " needs arguments with the same units")
                    return Q(MULTI[v](a.v for a in args), args[0].d)
                if v == "round":
                    n = int(args[1].v) if len(args) > 1 else 0
                    return Q(round(args[0].v, n), args[0].d)
                return FUNCS[v](args[0])
            if v in CONSTANTS:
                return Q(CONSTANTS[v])
            f, d, off = lookup(v)
            if off:
                self.temps += 1
            return Q(f, d)
        raise UnitError("unexpected token %r" % (v,))


def parse(text):
    p = Parser(tokenize(text))
    v = p.expr()
    if p.i != len(p.t):
        raise UnitError("unexpected trailing input")
    return v


def unit_factor(unit):
    """SI factor and dims of a unit expression such as 'kip*ft' or 'W/m^2 K'."""
    if unit.strip() in OFFSETS or ALIASES.get(unit.strip()) in OFFSETS:
        f, d, _ = lookup(unit.strip())
        return f, d
    v = parse(unit)
    return v.v, v.d


def convert(value, src, dst):
    """Convert a number between units; absolute temperatures use offsets."""
    s, d = src.strip(), dst.strip()
    s, d = ALIASES.get(s, s), ALIASES.get(d, d)
    if s in OFFSETS or d in OFFSETS or s == "K" and d in OFFSETS or d == "K" and s in OFFSETS:
        fs, ds, os_ = lookup(s)
        fd, dd, od = lookup(d)
        if ds != dd:
            raise UnitError("incompatible units")
        return ((value * fs + os_) - od) / fd
    fs, ds = unit_factor(s)
    fd, dd = unit_factor(d)
    if ds != dd:
        raise UnitError("incompatible units: %s is %s, %s is %s" % (src, fmt_dims(ds), dst, fmt_dims(dd)))
    return value * fs / fd


def evaluate(text):
    """Evaluate 'expr' or 'expr to unit'. Returns a dict with value and unit."""
    text = text.strip()
    target = None
    m = re.search(r"\s(?:to|->)\s+([^\s].*)$", text)
    if m and not re.search(r"[-+*/^(]\s*$", text[: m.start()]):
        target = m.group(1).strip()
        text = text[: m.start()].strip()
    single = re.fullmatch(r"\s*(-?\d+\.?\d*(?:[eE][-+]?\d+)?)\s*(°C|°F|degC|degF|℃|℉|K|degR)\s*", text)
    if single and target:
        return {"value": convert(float(single.group(1)), single.group(2), target), "unit": target, "note": "absolute temperature conversion"}
    v = parse(text)
    result = {"si_value": v.v, "si_unit": fmt_dims(v.d)}
    if target:
        f, d = unit_factor(target)
        if d != v.d:
            raise UnitError("result is %s, not convertible to %s (%s)" % (fmt_dims(v.d), target, fmt_dims(d)))
        result.update(value=v.v / f, unit=target)
    else:
        result.update(value=v.v, unit=fmt_dims(v.d))
    if "degC" in text or "degF" in text or "°" in text:
        result["note"] = "temperatures inside expressions are treated as intervals (no offset)"
    return result


def check_dims(expr, expected):
    """True if expr has the same dimensions as the unit expression `expected`."""
    return parse(expr).d == unit_factor(expected)[1]
