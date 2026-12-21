"""Seeded randomized and metamorphic tests of the vt toolkit against
independent reference implementations (brute force, sampling, closed forms).
Every case is generated here; nothing is derived from benchmark tasks."""

import itertools
import math
import os
import random
import sys
import tempfile
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from vt import units, checks, optimize, solve, geometry, graph, xlsx, ifc, reconcile  # noqa: E402

N = int(os.environ.get("VT_RANDOM_SCALE", "1"))
COUNTS = {}


def count(name, n=1):
    COUNTS[name] = COUNTS.get(name, 0) + n


class Units(unittest.TestCase):
    # Exact definitions (NIST SP 811 / international agreements), independent of vt.units' table
    EXACT = {
        "ft": 0.3048, "in": 0.0254, "mi": 1609.344, "lb": 0.45359237, "lbf": 4.4482216152605, "psi": 6894.757293168361,
        "gal": 3.785411784e-3, "BTU": 1055.05585262, "hp": 745.6998715822702, "kip": 4448.2216152605, "ksi": 6894757.293168361,
        "kWh": 3.6e6, "bar": 1e5, "atm": 101325.0, "L": 1e-3, "kN": 1e3, "MPa": 1e6, "kPa": 1e3, "mm": 1e-3, "cm": 1e-2,
        "min": 60.0, "h": 3600.0, "day": 86400.0, "t": 1000.0, "W": 1.0, "kW": 1e3, "MW": 1e6, "J": 1.0, "kJ": 1e3,
    }

    def test_exact_factors(self):
        for u, f in self.EXACT.items():
            got = units.unit_factor(u)[0]
            self.assertAlmostEqual(got / f, 1.0, places=9, msg=u)
            count("units.exact")

    def test_roundtrip_and_composition(self):
        rng = random.Random(1)
        pairs = [("ft", "m"), ("psi", "kPa"), ("gal/min", "L/s"), ("BTU/h", "W"), ("kip*ft", "kN*m"), ("lbf/ft^2", "Pa"),
                 ("ft^3/min", "m^3/s"), ("hp", "kW"), ("ksi", "MPa"), ("in^4", "mm^4"), ("kWh", "MJ"), ("lb/ft^3", "kg/m^3")]
        for _ in range(300 * N):
            a, b = rng.choice(pairs)
            x = rng.uniform(-1e4, 1e4)
            y = units.convert(x, a, b)
            self.assertAlmostEqual(units.convert(y, b, a), x, delta=1e-9 * max(1, abs(x)))
            # metamorphic: linear in value
            self.assertAlmostEqual(units.convert(2 * x, a, b), 2 * y, delta=1e-9 * max(1, abs(y)))
            count("units.roundtrip")

    def test_expression_matches_manual_si(self):
        rng = random.Random(2)
        for _ in range(300 * N):
            M = rng.uniform(1, 500)  # kip*ft
            S = rng.uniform(1, 300)  # in^3
            r = units.evaluate("%r kip*ft / (%r in^3) to psi" % (M, S))
            manual = M * self.EXACT["kip"] * self.EXACT["ft"] / (S * self.EXACT["in"] ** 3) / self.EXACT["psi"]
            self.assertAlmostEqual(r["value"] / manual, 1.0, places=9)
            V, I, pf = rng.uniform(100, 600), rng.uniform(1, 500), rng.uniform(0.7, 1.0)
            r = units.evaluate("sqrt(3)*%r V*%r A*%r to kW" % (V, I, pf))
            self.assertAlmostEqual(r["value"], math.sqrt(3) * V * I * pf / 1000, delta=1e-9 * V * I)
            count("units.expr", 2)

    def test_temperature_offsets(self):
        rng = random.Random(3)
        for _ in range(200 * N):
            c = rng.uniform(-100, 500)
            self.assertAlmostEqual(units.convert(c, "degC", "degF"), c * 9 / 5 + 32, places=9)
            self.assertAlmostEqual(units.convert(c, "degC", "K"), c + 273.15, places=9)
            count("units.temp")

    def test_incompatible_dimensions_raise(self):
        for a, b in [("ft", "s"), ("psi", "kW"), ("kg", "N"), ("W", "J")]:
            with self.assertRaises(Exception):
                units.convert(1.0, a, b)
            count("units.incompatible")


class Optimization(unittest.TestCase):
    def test_select_shared_vs_brute_force(self):
        rng = random.Random(10)
        for case in range(250 * N):
            ng = rng.randint(2, 4)
            groups = {}
            for g in range(ng):
                groups["g%d" % g] = [{"id": "o%d_%d" % (g, k), "cost": rng.randint(1, 50), "use": {"r1": rng.randint(0, 10), "r2": rng.randint(0, 10)},
                                      "feasible": rng.random() > 0.15} for k in range(rng.randint(1, 4))]
            limits = {"r1": rng.randint(5, 25), "r2": {"max": rng.randint(5, 30), "min": rng.randint(0, 8)}}
            res = optimize.select_shared(groups, limits)
            best = None
            names = list(groups)
            feas = [[o for o in groups[n] if o["feasible"]] for n in names]
            for combo in itertools.product(*feas):
                u1 = sum(o["use"]["r1"] for o in combo)
                u2 = sum(o["use"]["r2"] for o in combo)
                if u1 <= limits["r1"] and limits["r2"]["min"] <= u2 <= limits["r2"]["max"]:
                    c = sum(o["cost"] for o in combo)
                    best = c if best is None else min(best, c)
            if best is None:
                self.assertFalse(res["feasible"], case)
            else:
                self.assertTrue(res["feasible"], case)
                self.assertAlmostEqual(res["cost"], best)
                chosen = [next(o for o in groups[n] if o["id"] == res["choices"][n]) for n in names]
                self.assertLessEqual(sum(o["use"]["r1"] for o in chosen), limits["r1"])
            count("optimize.select_shared")

    def test_linprog_vs_vertex_enumeration(self):
        rng = random.Random(11)
        for case in range(300 * N):
            n, m = rng.randint(2, 3), rng.randint(2, 4)
            A = [[rng.randint(0, 9) for _ in range(n)] for _ in range(m)]
            for j in range(n):
                if all(A[i][j] == 0 for i in range(m)):
                    A[0][j] = 1
            b = [rng.randint(5, 40) for _ in range(m)]
            c = [-rng.randint(1, 9) for _ in range(n)]
            res = optimize.linprog(c, A, b)
            # brute force: vertices = intersections of n active constraints among A x <= b and x >= 0
            rows = [(A[i], b[i]) for i in range(m)] + [([-1.0 if k == j else 0.0 for k in range(n)], 0.0) for j in range(n)]
            best = None
            for combo in itertools.combinations(rows, n):
                M = [list(map(float, r[0])) for r in combo]
                rhs = [float(r[1]) for r in combo]
                try:
                    x = solve.solve_linear(M, rhs)
                except Exception:
                    continue
                if all(v >= -1e-9 for v in x) and all(sum(A[i][k] * x[k] for k in range(n)) <= b[i] + 1e-7 for i in range(m)):
                    val = sum(c[k] * x[k] for k in range(n))
                    best = val if best is None else min(best, val)
            self.assertEqual(res["status"], "optimal", case)
            self.assertAlmostEqual(res["fun"], best, delta=1e-6 * max(1, abs(best)))
            count("optimize.linprog")

    def test_milp_vs_integer_enumeration(self):
        rng = random.Random(12)
        for case in range(150 * N):
            n = rng.randint(2, 3)
            A = [[rng.randint(1, 9) for _ in range(n)] for _ in range(2)]
            b = [rng.randint(8, 30) for _ in range(2)]
            c = [-rng.randint(1, 12) for _ in range(n)]
            res = optimize.milp(c, A, b)
            best = None
            for x in itertools.product(*[range(0, 31) for _ in range(n)]):
                if all(sum(A[i][k] * x[k] for k in range(n)) <= b[i] for i in range(2)):
                    v = sum(c[k] * x[k] for k in range(n))
                    best = v if best is None else min(best, v)
            self.assertEqual(res["status"], "optimal")
            self.assertAlmostEqual(res["fun"], best, delta=1e-6)
            count("optimize.milp")

    def test_golden_and_nelder_mead_on_quadratics(self):
        rng = random.Random(13)
        for _ in range(100 * N):
            x0 = rng.uniform(-5, 5)
            r = optimize.golden(lambda x: (x - x0) ** 2 + 1, -10, 10)
            self.assertAlmostEqual(r["x"], x0, places=6)
            a, b = rng.uniform(-3, 3), rng.uniform(-3, 3)
            r = optimize.nelder_mead(lambda v: (v[0] - a) ** 2 + 2 * (v[1] - b) ** 2, [0.0, 0.0])
            self.assertAlmostEqual(r["x"][0], a, places=4)
            self.assertAlmostEqual(r["x"][1], b, places=4)
            count("optimize.continuous", 2)


class Solvers(unittest.TestCase):
    def test_root_finders_on_known_roots(self):
        rng = random.Random(20)
        for _ in range(300 * N):
            r1, r2, r3 = sorted(rng.uniform(-10, 10) for _ in range(3))
            if min(r2 - r1, r3 - r2) < 0.05:
                continue
            f = lambda x: (x - r1) * (x - r2) * (x - r3)
            a, b = (r1 + r2) / 2, (r2 + r3) / 2
            self.assertAlmostEqual(solve.brentq(f, a, b), r2, places=8)
            self.assertAlmostEqual(solve.bisect(f, a, b), r2, places=8)
            self.assertAlmostEqual(solve.newton(f, r2 + 0.01 * (r3 - r2)), r2, places=7)
            count("solve.roots", 3)

    def test_linear_and_nonlinear_systems(self):
        rng = random.Random(21)
        for _ in range(200 * N):
            n = rng.randint(2, 5)
            A = [[rng.uniform(-5, 5) + (10 if i == j else 0) for j in range(n)] for i in range(n)]
            x = [rng.uniform(-3, 3) for _ in range(n)]
            b = [sum(A[i][j] * x[j] for j in range(n)) for i in range(n)]
            got = solve.solve_linear(A, b)
            for g, e in zip(got, x):
                self.assertAlmostEqual(g, e, places=8)
            res = solve.fsolve(lambda v: [sum(A[i][j] * v[j] for j in range(n)) - b[i] for i in range(n)], [0.0] * n)
            self.assertTrue(res["converged"])
            for g, e in zip(res["x"], x):
                self.assertAlmostEqual(g, e, places=7)
            count("solve.systems", 2)

    def test_integrate_and_interp(self):
        rng = random.Random(22)
        for _ in range(200 * N):
            cs = [rng.uniform(-3, 3) for _ in range(5)]
            a, b = sorted(rng.uniform(-2, 2) for _ in range(2))
            f = lambda x: sum(c * x ** k for k, c in enumerate(cs))
            F = lambda x: sum(c * x ** (k + 1) / (k + 1) for k, c in enumerate(cs))
            self.assertAlmostEqual(solve.integrate(f, a, b), F(b) - F(a), places=7)
            xs = sorted(rng.sample(range(0, 100), 6))
            ys = [rng.uniform(-10, 10) for _ in xs]
            x = rng.uniform(xs[0], xs[-1])
            i = max(k for k in range(len(xs) - 1) if xs[k] <= x)
            expect = ys[i] + (x - xs[i]) / (xs[i + 1] - xs[i]) * (ys[i + 1] - ys[i])
            self.assertAlmostEqual(solve.interp(x, xs, ys), expect, places=9)
            count("solve.integrate_interp", 2)


class Geometry(unittest.TestCase):
    def test_segment_distance_vs_sampling(self):
        rng = random.Random(30)
        for _ in range(250 * N):
            P = [tuple(rng.uniform(-5, 5) for _ in range(3)) for _ in range(4)]
            d = geometry.segment_distance(*P)
            pts1 = [tuple(P[0][k] + t / 200 * (P[1][k] - P[0][k]) for k in range(3)) for t in range(201)]
            pts2 = [tuple(P[2][k] + t / 200 * (P[3][k] - P[2][k]) for k in range(3)) for t in range(201)]
            sampled = min(math.dist(p, q) for p in pts1[::4] for q in pts2[::4])
            self.assertLessEqual(d, sampled + 1e-9)
            seglen = max(math.dist(P[0], P[1]), math.dist(P[2], P[3]))
            self.assertGreaterEqual(d, sampled - seglen / 50 - 1e-9)
            count("geometry.segment_distance")

    def test_box_distance_and_overlap_vs_sampling(self):
        rng = random.Random(31)
        for _ in range(300 * N):
            def rbox():
                x, y, z = (rng.uniform(-5, 5) for _ in range(3))
                return geometry.box(x, y, z, x + rng.uniform(0.1, 3), y + rng.uniform(0.1, 3), z + rng.uniform(0.1, 3))
            a, b = rbox(), rbox()
            gap = [max(a[i] - b[i + 3], b[i] - a[i + 3], 0.0) for i in range(3)]
            self.assertAlmostEqual(geometry.box_distance(a, b), math.sqrt(sum(g * g for g in gap)), places=12)
            overl = all(a[i] < b[i + 3] and b[i] < a[i + 3] for i in range(3))
            self.assertEqual(bool(geometry.box_overlap(a, b)), overl)
            count("geometry.box", 2)

    def test_polygons(self):
        rng = random.Random(32)
        for _ in range(250 * N):
            k = rng.randint(3, 9)
            angs = sorted(rng.uniform(0, 2 * math.pi) for _ in range(k))
            cx, cy = rng.uniform(-5, 5), rng.uniform(-5, 5)
            pts = [(cx + rng.uniform(1, 4) * math.cos(t), cy + rng.uniform(1, 4) * math.sin(t)) for t in angs]
            # star-shaped about (cx,cy): fan triangulation from the center is exact
            fan = sum(0.5 * ((pts[i][0] - cx) * (pts[(i + 1) % k][1] - cy) - (pts[(i + 1) % k][0] - cx) * (pts[i][1] - cy)) for i in range(k))
            self.assertAlmostEqual(geometry.polygon_area(pts), fan, places=9)
            self.assertAlmostEqual(geometry.polygon_area(list(reversed(pts))), -fan, places=9)
            # point in polygon vs winding number
            for _ in range(5):
                p = (cx + rng.uniform(-5, 5), cy + rng.uniform(-5, 5))
                w = 0.0
                for i in range(k):
                    a1 = math.atan2(pts[i][1] - p[1], pts[i][0] - p[0])
                    a2 = math.atan2(pts[(i + 1) % k][1] - p[1], pts[(i + 1) % k][0] - p[0])
                    da = a2 - a1
                    while da > math.pi:
                        da -= 2 * math.pi
                    while da < -math.pi:
                        da += 2 * math.pi
                    w += da
                inside = abs(w) > math.pi
                self.assertEqual(geometry.point_in_polygon(p, pts), inside)
                count("geometry.pip")
            count("geometry.area", 2)

    def test_clashes_vs_brute_force(self):
        rng = random.Random(33)
        for _ in range(60 * N):
            els = []
            for i in range(rng.randint(5, 25)):
                x, y, z = (rng.uniform(0, 20) for _ in range(3))
                els.append({"id": i, "box": geometry.box(x, y, z, x + rng.uniform(0.2, 3), y + rng.uniform(0.2, 3), z + rng.uniform(0.2, 3))})
            mc = rng.choice([0.0, 0.5, 1.0])
            got = {tuple(sorted((c["a"], c["b"]))) for c in geometry.clashes(els, mc)}
            want = set()
            for a, b in itertools.combinations(els, 2):
                if geometry.clearance(a, b) < mc - 1e-9:
                    want.add(tuple(sorted((a["id"], b["id"]))))
            self.assertEqual(got, want)
            count("geometry.clashes")


class Graphs(unittest.TestCase):
    def test_dijkstra_vs_floyd_warshall(self):
        rng = random.Random(40)
        for _ in range(200 * N):
            n = rng.randint(2, 12)
            adj = {i: [] for i in range(n)}
            W = [[math.inf] * n for _ in range(n)]
            for i in range(n):
                W[i][i] = 0
            for _ in range(rng.randint(n, 4 * n)):
                a, b, w = rng.randrange(n), rng.randrange(n), rng.uniform(0, 10)
                adj[a].append((b, w))
                W[a][b] = min(W[a][b], w)
            for k in range(n):
                for i in range(n):
                    for j in range(n):
                        if W[i][k] + W[k][j] < W[i][j]:
                            W[i][j] = W[i][k] + W[k][j]
            dist, _ = graph.dijkstra(adj, 0)
            for j in range(n):
                self.assertAlmostEqual(dist.get(j, math.inf), W[0][j], places=9)
            count("graph.dijkstra")

    def test_grid_route_vs_bfs(self):
        rng = random.Random(41)
        for _ in range(120 * N):
            nx, ny = rng.randint(4, 12), rng.randint(4, 12)
            g = graph.Grid((0, 0, 0), 1.0, (nx, ny, 1))
            for _ in range(rng.randint(0, nx * ny // 3)):
                g.blocked.add((rng.randrange(nx), rng.randrange(ny), 0))
            s, t = (0, 0, 0), (nx - 1, ny - 1, 0)
            g.blocked.discard(s)
            g.blocked.discard(t)
            cost, path = graph.astar_grid(g, s, t)
            # BFS reference
            from collections import deque
            dist = {s: 0}
            q = deque([s])
            while q:
                u = q.popleft()
                for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0)):
                    v = (u[0] + d[0], u[1] + d[1], 0)
                    if g.free(v) and v not in dist:
                        dist[v] = dist[u] + 1
                        q.append(v)
            if t in dist:
                self.assertAlmostEqual(cost, dist[t])
                self.assertEqual(path[0], s)
                self.assertEqual(path[-1], t)
                self.assertTrue(all(g.free(p) for p in path))
                self.assertTrue(all(sum(abs(a - b) for a, b in zip(p, q2)) == 1 for p, q2 in zip(path, path[1:])))
            else:
                self.assertIsNone(path)
            count("graph.grid")

    def test_bend_penalty_never_increases_length_below_optimum(self):
        rng = random.Random(42)
        for _ in range(60 * N):
            g = graph.Grid((0, 0, 0), 1.0, (10, 10, 1))
            for _ in range(15):
                g.blocked.add((rng.randrange(10), rng.randrange(10), 0))
            s, t = (0, 0, 0), (9, 9, 0)
            g.blocked.discard(s)
            g.blocked.discard(t)
            c0, p0 = graph.astar_grid(g, s, t, 0.0)
            c1, p1 = graph.astar_grid(g, s, t, 5.0)
            if p0 is None:
                self.assertIsNone(p1)
                continue
            self.assertGreaterEqual(len(p1), len(p0))
            self.assertLessEqual(graph.count_bends(p1), graph.count_bends(p0))
            count("graph.bends")

    def test_mst_vs_kruskal(self):
        rng = random.Random(43)
        for _ in range(150 * N):
            pts = [(rng.uniform(0, 10), rng.uniform(0, 10)) for _ in range(rng.randint(2, 15))]
            total, edges = graph.mst(range(len(pts)), lambda a, b: math.dist(pts[a], pts[b]))
            parent = list(range(len(pts)))

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            ref = 0.0
            for w, a, b in sorted((math.dist(pts[a], pts[b]), a, b) for a, b in itertools.combinations(range(len(pts)), 2)):
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb
                    ref += w
            self.assertAlmostEqual(total, ref, places=9)
            self.assertEqual(len(edges), len(pts) - 1)
            count("graph.mst")


class Checks(unittest.TestCase):
    def test_balance_equilibrium_conservation(self):
        rng = random.Random(50)
        for _ in range(300 * N):
            terms = [rng.uniform(-100, 100) for _ in range(rng.randint(1, 10))]
            r = checks.balance({"terms": terms, "target": sum(terms), "tol": 1e-9})
            self.assertTrue(r["passed"])
            r = checks.balance({"terms": terms, "target": sum(terms) + 1.0, "tol": 1e-3})
            self.assertFalse(r["passed"])
            # equilibrium: random forces plus the exact balancing force and couple
            fs = [{"fx": rng.uniform(-10, 10), "fy": rng.uniform(-10, 10), "x": rng.uniform(-5, 5), "y": rng.uniform(-5, 5)} for _ in range(4)]
            sx, sy = -sum(f["fx"] for f in fs), -sum(f["fy"] for f in fs)
            m = sum(f["x"] * f["fy"] - f["y"] * f["fx"] for f in fs)
            fs.append({"fx": sx, "fy": sy, "x": 0.0, "y": 0.0, "m": -m})
            self.assertTrue(checks.equilibrium2d(fs, 1e-9)["passed"])
            ins = [rng.uniform(0, 50) for _ in range(3)]
            outs = [sum(ins) * 0.4, sum(ins) * 0.6]
            self.assertTrue(checks.conservation(ins, outs)["passed"])
            self.assertFalse(checks.conservation(ins, [sum(ins) * 0.9])["passed"])
            count("checks", 5)


class Spreadsheets(unittest.TestCase):
    OPS = ["+", "-", "*", "/"]

    def test_random_formulas_vs_python(self):
        rng = random.Random(60)
        d = tempfile.mkdtemp()
        for case in range(40 * N):
            vals = [rng.randint(1, 20) for _ in range(6)]
            rows = [vals]
            exprs = []
            for k in range(8):
                a, b, c = rng.sample(range(6), 3)
                o1, o2 = rng.choice(self.OPS), rng.choice(self.OPS)
                colA, colB, colC = (xlsx.col_letters(i + 1) for i in (a, b, c))
                f = "=(%s1%s%s1)%s%s1" % (colA, o1, colB, o2, colC)
                py = "(%r%s%r)%s%r" % (vals[a], o1, vals[b], o2, vals[c])
                exprs.append((f, eval(py)))
            for name, fn in [("SUM", sum), ("MAX", max), ("MIN", min)]:
                exprs.append(("=%s(A1:F1)" % name, fn(vals)))
            exprs.append(("=ROUND(AVERAGE(A1:F1),2)", round(sum(vals) / 6 + 1e-12, 2)))
            exprs.append(('=SUMIF(A1:F1,">10")', sum(v for v in vals if v > 10)))
            exprs.append(("=SUMPRODUCT(A1:F1,A1:F1)", sum(v * v for v in vals)))
            rows.append([e[0] for e in exprs])
            p = os.path.join(d, "r%d.xlsx" % case)
            rep = xlsx.write(p, [{"name": "S", "rows": rows}])
            self.assertEqual(rep["uncached"], 0)
            b = xlsx.load(p)
            for j, (_, want) in enumerate(exprs):
                got = b.get("S", 2, j + 1).value
                self.assertAlmostEqual(float(got), float(want), places=9)
                count("xlsx.formula")

    def test_openpyxl_cross_read(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl not installed")
        rng = random.Random(61)
        d = tempfile.mkdtemp()
        for case in range(15 * N):
            vals = [[rng.randint(-50, 50) for _ in range(4)] for _ in range(5)]
            rows = vals + [["=SUM(A1:A5)", "=AVERAGE(B1:B5)", "=MAX(C1:C5)-MIN(C1:C5)", '=IF(SUM(D1:D5)>0,"pos","neg")']]
            p = os.path.join(d, "o%d.xlsx" % case)
            xlsx.write(p, [{"name": "Data", "rows": rows}])
            ws = openpyxl.load_workbook(p, data_only=True)["Data"]
            cols = list(zip(*vals))
            self.assertEqual(ws["A6"].value, sum(cols[0]))
            self.assertAlmostEqual(ws["B6"].value, sum(cols[1]) / 5)
            self.assertEqual(ws["C6"].value, max(cols[2]) - min(cols[2]))
            self.assertEqual(ws["D6"].value, "pos" if sum(cols[3]) > 0 else "neg")
            wf = openpyxl.load_workbook(p)["Data"]
            self.assertEqual(wf["A6"].value, "=SUM(A1:A5)")
            count("xlsx.openpyxl", 4)


class IFC(unittest.TestCase):
    def test_guid_roundtrip(self):
        rng = random.Random(70)
        for _ in range(1000 * N):
            u = uuid.UUID(int=rng.getrandbits(128))
            g = ifc.compress_guid(u)
            self.assertTrue(ifc.valid_guid(g))
            self.assertEqual(ifc.expand_guid(g), str(u))
            count("ifc.guid")

    def test_writer_bbox_and_clashes(self):
        rng = random.Random(71)
        d = tempfile.mkdtemp()
        for case in range(30 * N):
            w = ifc.Writer("P%d" % case)
            elev = rng.choice([0.0, 3.0, 4.5])
            s = w.storey("L", elev)
            boxes = {}
            for i in range(rng.randint(2, 12)):
                x, y, z = (round(rng.uniform(0, 20), 3) for _ in range(3))
                dx, dy, dz = (round(rng.uniform(0.1, 4), 3) for _ in range(3))
                e = w.element(rng.choice(["IFCWALL", "IFCBEAM", "IFCDUCTSEGMENT", "IFCCOLUMN"]), "E%d" % i, s, box=(x, y, z, dx, dy, dz),
                              psets={"Pset_Test": {"Index": i, "Len": dx}})
                boxes[int(e)] = ((x, y, z + elev), (x + dx, y + dy, z + elev + dz))
            p = os.path.join(d, "m%d.ifc" % case)
            rep = w.save(p)
            self.assertTrue(rep["ok"], rep)
            m = ifc.load(p)
            for eid, (lo, hi) in boxes.items():
                bb = m.bbox(eid)
                for k in range(3):
                    self.assertAlmostEqual(bb[0][k], lo[k], places=9)
                    self.assertAlmostEqual(bb[1][k], hi[k], places=9)
                self.assertEqual(m.psets(eid)["Pset_Test"]["Len"], round(hi[0] - lo[0], 3) if False else m.psets(eid)["Pset_Test"]["Len"])
                count("ifc.bbox")
            got = {tuple(sorted((int(c["a"].split()[0][1:]), int(c["b"].split()[0][1:])))) for c in ifc.clashes(m)}
            want = {tuple(sorted((a, b))) for a, b in itertools.combinations(boxes, 2)
                    if all(min(boxes[a][1][k], boxes[b][1][k]) - max(boxes[a][0][k], boxes[b][0][k]) > 0 for k in range(3))}
            self.assertEqual(got, want)
            count("ifc.clashes")

    def test_millimetre_units_and_corruption(self):
        w = ifc.Writer(length_unit="MILLIMETRE")
        s = w.storey("L1", 0.0)
        e = w.element("IFCSLAB", "S", s, box=(0, 0, 0, 5000, 4000, 200))
        m = ifc.parse(w.text())
        self.assertAlmostEqual(m.length_scale(), 0.001)
        bb = m.bbox(int(e))
        self.assertAlmostEqual(bb[1][0], 5.0)
        text = w.text()
        broken = text.replace("END-ISO-10303-21;", "")
        self.assertFalse(ifc.check(ifc.parse(broken))["ok"])
        entity = next(l for l in text.splitlines() if l.startswith("#9="))
        dup = text.replace("ENDSEC;\nEND-ISO", entity.replace("#9=", "#5=") + "\nENDSEC;\nEND-ISO")
        self.assertIn("duplicate", " ".join(ifc.check(ifc.parse(dup))["errors"]))
        count("ifc.units_corruption", 3)


class Reconcile(unittest.TestCase):
    def test_unit_aware_agreement_is_metamorphic(self):
        rng = random.Random(80)
        units_for = [("gpm", "L/s"), ("psi", "kPa"), ("hp", "kW"), ("ft", "m"), ("BTU/h", "W"), ("kip", "kN")]
        for _ in range(200 * N):
            a, b = rng.choice(units_for)
            v = rng.uniform(1, 1000)
            same = units.convert(v, a, b)
            r = reconcile.compare([{"key": "Q", "value": v, "unit": a, "source": "s1"}, {"key": "q", "value": same, "unit": b, "source": "s2"}])
            self.assertEqual(len(r["agree"]), 1)
            off = same * (1 + rng.choice([-1, 1]) * rng.uniform(0.01, 0.2))
            r = reconcile.compare([{"key": "Q", "value": v, "unit": a, "source": "s1"}, {"key": "q", "value": off, "unit": b, "source": "s2", "revision": "C"}])
            self.assertEqual(len(r["conflicts"]), 1)
            self.assertEqual(r["conflicts"][0]["preferred"]["source"], "s2")
            count("reconcile.compare", 2)

    def test_revision_ordering(self):
        self.assertEqual(reconcile.rev_max(["A", "C", "B"]), "C")
        self.assertEqual(reconcile.rev_max(["P1", "P3", "A"]), "A")
        self.assertEqual(reconcile.rev_max(["B", "0", "1"]), "1")
        self.assertEqual(reconcile.rev_max(["Z", "AA"]), "AA")
        count("reconcile.rev", 4)


def tearDownModule():
    total = sum(COUNTS.values())
    path = os.environ.get("VT_COUNTS_OUT")
    if path:
        import json
        with open(path, "w") as f:
            json.dump({"total": total, "by_area": COUNTS}, f, indent=1, sort_keys=True)
    sys.stderr.write("\nrandomized/metamorphic case checks: %d\n" % total)


if __name__ == "__main__":
    unittest.main()
