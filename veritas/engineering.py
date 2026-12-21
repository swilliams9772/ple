"""Small, deterministic engineering checks. No model or filesystem access."""

import math
from decimal import Decimal, InvalidOperation


def number(value):
    try:
        x = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Invalid number")
    if not x.is_finite() or abs(x.adjusted()) > 50 or len(x.as_tuple().digits) > 16:
        raise ValueError("Expected finite engineering magnitude with <=16 digits")
    return x


def balance(data):
    # Each term should be derived independently in the same unit and direction.
    if not data.get("unit") or not data.get("terms"):
        raise ValueError("Provide unit and terms")
    terms = [float(number(v)) for v in data["terms"]]
    target = float(number(data.get("target", 0)))
    tol = float(number(data["absolute_tolerance"]))
    if tol < 0:
        raise ValueError("Negative tolerance")
    residual = math.fsum(terms + [-target])
    return dict(residual=residual, unit=data["unit"], passed=abs(residual) <= tol)


def select(data):
    """Minimum cost, one choice per independent group with every margin >=0."""
    groups = data["groups"]
    if not isinstance(groups, dict) or not groups:
        raise ValueError("Missing groups")
    required = set(data["constraints"])
    if not required:
        raise ValueError("Declare all required margins")
    picks = {}
    costs = []
    for name, choices in groups.items():
        best = None
        for choice in choices:
            margins = choice["margins"]
            if set(margins) != required:
                raise ValueError("Inconsistent constraints in " + name)
            if min(number(m) for m in margins.values()) < 0:
                continue
            cost = number(choice["cost"])
            if best is None or cost < best[0]:
                best = (cost, choice)
        if best is None:
            return dict(feasible=False, failed_group=name)
        costs.append(float(best[0]))
        picks[name] = best[1]
    return dict(
        feasible=True,
        cost=math.fsum(costs),
        choices=picks,
        scope="Independent groups only. Verify units, inputs and shared constraints separately.",
    )
