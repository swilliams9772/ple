"""Exact small-scale optimization: coupled discrete selection, LP (simplex), MILP.

select_shared: choose one option per group minimizing cost subject to
per-option feasibility and shared linear resource limits (branch and bound,
exact). linprog: dense two-phase simplex with Bland's rule. milp: branch and
bound over linprog. golden / nelder_mead: continuous 1-D / n-D minimization.
"""

import math

INF = float("inf")


def select_shared(groups, limits=None, objective="cost", minimize=True, max_nodes=2_000_000):
    """groups: {name: [{id, cost, use: {resource: amount}, feasible: bool}]};
    limits: {resource: max_total} (and optional {resource: {"min": x}}).
    Returns the exact optimum or feasible=False."""
    limits = limits or {}
    names = list(groups)
    sign = 1 if minimize else -1
    options = []
    for n in names:
        opts = [o for o in groups[n] if o.get("feasible", True)]
        if not opts:
            return {"feasible": False, "failed_group": n}
        opts.sort(key=lambda o: sign * float(o[objective]))
        options.append(opts)
    order = sorted(range(len(names)), key=lambda i: len(options[i]))
    best_rest = [0.0] * (len(order) + 1)
    for k in range(len(order) - 1, -1, -1):
        best_rest[k] = best_rest[k + 1] + sign * float(options[order[k]][0][objective])
    caps = {r: (v if not isinstance(v, dict) else v.get("max", INF)) for r, v in limits.items()}
    floors = {r: v.get("min") for r, v in limits.items() if isinstance(v, dict) and v.get("min") is not None}
    min_use_rest = {}
    max_use_rest = {}
    for r in set(caps) | set(floors):
        lo, hi = [0.0] * (len(order) + 1), [0.0] * (len(order) + 1)
        for k in range(len(order) - 1, -1, -1):
            uses = [float((o.get("use") or {}).get(r, 0)) for o in options[order[k]]]
            lo[k] = lo[k + 1] + min(uses)
            hi[k] = hi[k + 1] + max(uses)
        min_use_rest[r], max_use_rest[r] = lo, hi
    best = {"value": INF, "pick": None}
    nodes = [0]
    pick = [None] * len(names)
    used = {r: 0.0 for r in min_use_rest}

    def rec(k, value):
        nodes[0] += 1
        if nodes[0] > max_nodes:
            raise RuntimeError("search limit reached; reduce options or use milp")
        if value + best_rest[k] >= best["value"] - 1e-12:
            return
        for r in used:
            if r in caps and used[r] + min_use_rest[r][k] > caps[r] + 1e-9:
                return
            if r in floors and used[r] + max_use_rest[r][k] < floors[r] - 1e-9:
                return
        if k == len(order):
            best["value"] = value
            best["pick"] = list(pick)
            return
        i = order[k]
        for o in options[i]:
            for r in used:
                used[r] += float((o.get("use") or {}).get(r, 0))
            pick[i] = o
            rec(k + 1, value + sign * float(o[objective]))
            for r in used:
                used[r] -= float((o.get("use") or {}).get(r, 0))
        pick[i] = None

    rec(0, 0.0)
    if best["pick"] is None:
        return {"feasible": False, "nodes": nodes[0]}
    totals = {r: math.fsum(float((o.get("use") or {}).get(r, 0)) for o in best["pick"]) for r in used}
    return {
        "feasible": True,
        objective: sign * best["value"],
        "choices": {names[i]: best["pick"][i].get("id") for i in range(len(names))},
        "resource_totals": totals,
        "nodes": nodes[0],
        "optimal": True,
    }


def linprog(c, A_ub=None, b_ub=None, A_eq=None, b_eq=None, max_iter=20000):
    """minimize c.x subject to A_ub x <= b_ub, A_eq x = b_eq, x >= 0.
    Returns {status: optimal|infeasible|unbounded, x, fun}."""
    A_ub, b_ub = [list(map(float, r)) for r in (A_ub or [])], [float(v) for v in (b_ub or [])]
    A_eq, b_eq = [list(map(float, r)) for r in (A_eq or [])], [float(v) for v in (b_eq or [])]
    n = len(c)
    rows, rhs, kinds = [], [], []
    for r, b in zip(A_ub, b_ub):
        if b < 0:
            rows.append([-v for v in r]); rhs.append(-b); kinds.append(">=")
        else:
            rows.append(r); rhs.append(b); kinds.append("<=")
    for r, b in zip(A_eq, b_eq):
        if b < 0:
            rows.append([-v for v in r]); rhs.append(-b)
        else:
            rows.append(r); rhs.append(b)
        kinds.append("=")
    m = len(rows)
    n_slack = sum(k != "=" for k in kinds)
    n_art = sum(k != "<=" for k in kinds)
    width = n + n_slack + n_art
    T = []
    basis = []
    s = a = 0
    for i in range(m):
        row = rows[i] + [0.0] * (n_slack + n_art) + [rhs[i]]
        if kinds[i] == "<=":
            row[n + s] = 1.0; basis.append(n + s); s += 1
        elif kinds[i] == ">=":
            row[n + s] = -1.0; s += 1
            row[n + n_slack + a] = 1.0; basis.append(n + n_slack + a); a += 1
        else:
            row[n + n_slack + a] = 1.0; basis.append(n + n_slack + a); a += 1
        T.append(row)
    eps = 1e-9

    def pivot(r, col):
        p = T[r][col]
        T[r] = [v / p for v in T[r]]
        for i in range(len(T)):
            if i != r and abs(T[i][col]) > 0:
                f = T[i][col]
                T[i] = [vi - f * vr for vi, vr in zip(T[i], T[r])]
        basis[r] = col

    def run(cost, allowed):
        for _ in range(max_iter):
            z = [0.0] * (width + 1)
            for i, bi in enumerate(basis):
                cb = cost[bi]
                if cb:
                    z = [zv + cb * tv for zv, tv in zip(z, T[i])]
            entering = None
            for j in range(width):
                if j in allowed and cost[j] - z[j] < -eps:
                    entering = j
                    break
            if entering is None:
                return "optimal"
            best, leave = INF, None
            for i in range(m):
                if T[i][entering] > eps:
                    ratio = T[i][-1] / T[i][entering]
                    if ratio < best - 1e-12 or (abs(ratio - best) <= 1e-12 and basis[i] < basis[leave]):
                        best, leave = ratio, i
            if leave is None:
                return "unbounded"
            pivot(leave, entering)
        return "iteration_limit"

    if n_art:
        cost1 = [0.0] * (n + n_slack) + [1.0] * n_art + [0.0]
        run(cost1, set(range(width)))
        infeas = math.fsum(T[i][-1] for i, b in enumerate(basis) if b >= n + n_slack)
        if infeas > 1e-7 * max(1.0, max(rhs or [1.0])):
            return {"status": "infeasible"}
        for i, b in enumerate(basis):
            if b >= n + n_slack:
                for j in range(n + n_slack):
                    if abs(T[i][j]) > eps:
                        pivot(i, j)
                        break
    cost2 = [float(v) for v in c] + [0.0] * (n_slack + n_art) + [0.0]
    status = run(cost2, set(range(n + n_slack)))
    if status != "optimal":
        return {"status": status}
    x = [0.0] * n
    for i, b in enumerate(basis):
        if b < n:
            x[b] = T[i][-1]
    return {"status": "optimal", "x": x, "fun": math.fsum(ci * xi for ci, xi in zip(c, x))}


def milp(c, A_ub=None, b_ub=None, A_eq=None, b_eq=None, integer=None, upper=None, max_nodes=20000):
    """linprog with integer variables (indices in `integer`) and optional upper bounds."""
    n = len(c)
    integer = set(range(n)) if integer is None else set(integer)
    A_ub = [list(r) for r in (A_ub or [])]
    b_ub = list(b_ub or [])
    if upper:
        for j, u in enumerate(upper):
            if u is not None and u != INF:
                row = [0.0] * n
                row[j] = 1.0
                A_ub.append(row)
                b_ub.append(u)
    best = {"fun": INF, "x": None}
    stack = [([], [])]
    nodes = 0
    while stack and nodes < max_nodes:
        extra_a, extra_b = stack.pop()
        nodes += 1
        r = linprog(c, A_ub + extra_a, b_ub + extra_b, A_eq, b_eq)
        if r["status"] != "optimal" or r["fun"] >= best["fun"] - 1e-9:
            continue
        frac = [(abs(r["x"][j] - round(r["x"][j])), j) for j in integer if abs(r["x"][j] - round(r["x"][j])) > 1e-6]
        if not frac:
            best = {"fun": r["fun"], "x": [round(v) if j in integer else v for j, v in enumerate(r["x"])]}
            continue
        _, j = max(frac)
        v = r["x"][j]
        lo = [0.0] * n
        lo[j] = 1.0
        hi = [0.0] * n
        hi[j] = -1.0
        stack.append((extra_a + [lo], extra_b + [math.floor(v)]))
        stack.append((extra_a + [hi], extra_b + [-math.ceil(v)]))
    if best["x"] is None:
        return {"status": "infeasible" if nodes < max_nodes else "node_limit", "nodes": nodes}
    return {"status": "optimal" if not stack else "node_limit", "x": best["x"], "fun": best["fun"], "nodes": nodes}


def golden(f, a, b, tol=1e-9, max_iter=500):
    g = (math.sqrt(5) - 1) / 2
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = f(c), f(d)
    for _ in range(max_iter):
        if abs(b - a) < tol:
            break
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = f(c)
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = f(d)
    x = (a + b) / 2
    return {"x": x, "fun": f(x)}


def nelder_mead(f, x0, step=0.1, tol=1e-10, max_iter=5000):
    n = len(x0)
    pts = [list(map(float, x0))]
    for i in range(n):
        p = list(map(float, x0))
        p[i] += step if p[i] == 0 else step * abs(p[i])
        pts.append(p)
    vals = [f(p) for p in pts]
    for _ in range(max_iter):
        order = sorted(range(n + 1), key=lambda i: vals[i])
        pts = [pts[i] for i in order]
        vals = [vals[i] for i in order]
        if abs(vals[-1] - vals[0]) < tol:
            break
        cen = [sum(p[j] for p in pts[:-1]) / n for j in range(n)]
        xr = [cen[j] + (cen[j] - pts[-1][j]) for j in range(n)]
        fr = f(xr)
        if fr < vals[0]:
            xe = [cen[j] + 2 * (cen[j] - pts[-1][j]) for j in range(n)]
            fe = f(xe)
            pts[-1], vals[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = xr, fr
        else:
            xc = [cen[j] + 0.5 * (pts[-1][j] - cen[j]) for j in range(n)]
            fc = f(xc)
            if fc < vals[-1]:
                pts[-1], vals[-1] = xc, fc
            else:
                for i in range(1, n + 1):
                    pts[i] = [pts[0][j] + 0.5 * (pts[i][j] - pts[0][j]) for j in range(n)]
                    vals[i] = f(pts[i])
    i = min(range(n + 1), key=lambda k: vals[k])
    return {"x": pts[i], "fun": vals[i]}
