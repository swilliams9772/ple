"""Balance, equilibrium and conservation checks; independent-group selection."""

import math
from decimal import Decimal, InvalidOperation


def number(value):
    try:
        x = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("invalid number %r" % (value,))
    if not x.is_finite():
        raise ValueError("non-finite number")
    return float(x)


def balance(data):
    """Signed terms (same unit, same sign convention) must sum to target within tol."""
    terms = [number(v) for v in data.get("terms") or []]
    if not terms:
        raise ValueError("terms required")
    target = number(data.get("target", 0))
    tol = number(data.get("tol", data.get("absolute_tolerance", 1e-6)))
    if tol < 0:
        raise ValueError("negative tolerance")
    residual = math.fsum(terms) - target
    return {"sum": math.fsum(terms), "target": target, "residual": residual, "passed": abs(residual) <= tol, "unit": data.get("unit", "")}


def equilibrium2d(forces, tol=1e-6):
    """forces: [{fx, fy, x, y}] (point loads) and optional {m} couples.
    Returns resultant force and moment about the origin (counter-clockwise +)."""
    fx = math.fsum(number(f.get("fx", 0)) for f in forces)
    fy = math.fsum(number(f.get("fy", 0)) for f in forces)
    m = math.fsum(number(f.get("x", 0)) * number(f.get("fy", 0)) - number(f.get("y", 0)) * number(f.get("fx", 0)) + number(f.get("m", 0)) for f in forces)
    return {"sum_fx": fx, "sum_fy": fy, "sum_m": m, "passed": max(abs(fx), abs(fy), abs(m)) <= tol}


def conservation(inflows, outflows, storage=0.0, rel_tol=1e-3, abs_tol=0.0):
    """in - out - change in storage = 0 (mass, energy, flow)."""
    i = math.fsum(number(v) for v in inflows)
    o = math.fsum(number(v) for v in outflows)
    r = i - o - number(storage)
    scale = max(abs(i), abs(o), 1e-300)
    return {"in": i, "out": o, "residual": r, "relative": r / scale, "passed": abs(r) <= max(abs_tol, rel_tol * scale)}


def close(a, b, rel=1e-6, abs_=0.0):
    return math.isclose(number(a), number(b), rel_tol=rel, abs_tol=abs_)


def select(data):
    """Minimum total cost choosing one option per independent group with all margins >= 0.
    data: {constraints: [names], groups: {group: [{id, cost, margins: {name: slack}}]}}"""
    groups = data.get("groups")
    if not isinstance(groups, dict) or not groups:
        raise ValueError("groups required")
    required = set(data.get("constraints") or [])
    if not required:
        raise ValueError("declare constraint names")
    picks, total = {}, []
    for name, choices in groups.items():
        best = None
        for c in choices:
            margins = c.get("margins") or {}
            if set(margins) != required:
                raise ValueError("choice %s in %s must report every constraint" % (c.get("id"), name))
            if min(number(v) for v in margins.values()) < 0:
                continue
            cost = number(c["cost"])
            if best is None or cost < best[0] or (cost == best[0] and str(c.get("id")) < str(best[1].get("id"))):
                best = (cost, c)
        if best is None:
            return {"feasible": False, "failed_group": name}
        picks[name] = best[1]
        total.append(best[0])
    return {"feasible": True, "cost": math.fsum(total), "choices": picks, "scope": "independent groups only; check shared constraints with optimize.select_shared"}
