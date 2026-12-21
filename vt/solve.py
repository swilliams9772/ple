"""Nonlinear equation solving, integration and interpolation (stdlib)."""

import math


class NoConvergence(ArithmeticError):
    pass


def bisect(f, a, b, tol=1e-12, max_iter=300):
    fa, fb = f(a), f(b)
    if fa == 0:
        return a
    if fb == 0:
        return b
    if fa * fb > 0:
        raise ValueError("root not bracketed: f(a) and f(b) have the same sign")
    for _ in range(max_iter):
        m = (a + b) / 2
        fm = f(m)
        if fm == 0 or (b - a) / 2 < tol:
            return m
        if fa * fm < 0:
            b, fb = m, fm
        else:
            a, fa = m, fm
    return (a + b) / 2


def brentq(f, a, b, xtol=1e-12, rtol=4 * 2.2e-16, max_iter=200):
    fa, fb = f(a), f(b)
    if fa * fb > 0:
        raise ValueError("root not bracketed")
    if fa == 0:
        return a
    if fb == 0:
        return b
    c, fc, d = a, fa, b - a
    e = d
    for _ in range(max_iter):
        if fb * fc > 0:
            c, fc = a, fa
            d = e = b - a
        if abs(fc) < abs(fb):
            a, b, c = b, c, b
            fa, fb, fc = fb, fc, fb
        tol = 2 * rtol * abs(b) + xtol / 2
        m = (c - b) / 2
        if abs(m) <= tol or fb == 0:
            return b
        if abs(e) >= tol and abs(fa) > abs(fb):
            s = fb / fa
            if a == c:
                p, qq = 2 * m * s, 1 - s
            else:
                qa, r = fa / fc, fb / fc
                p = s * (2 * m * qa * (qa - r) - (b - a) * (r - 1))
                qq = (qa - 1) * (r - 1) * (s - 1)
            if p > 0:
                qq = -qq
            else:
                p = -p
            if 2 * p < min(3 * m * qq - abs(tol * qq), abs(e * qq)):
                e, d = d, p / qq
            else:
                d = e = m
        else:
            d = e = m
        a, fa = b, fb
        b += d if abs(d) > tol else (tol if m > 0 else -tol)
        fb = f(b)
    raise NoConvergence("brentq did not converge")


def find_bracket(f, x0, step=1.0, grow=1.6, max_iter=80):
    """Expand outward from x0 until a sign change is found."""
    a, b = x0 - step, x0 + step
    fa, fb = f(a), f(b)
    for _ in range(max_iter):
        if fa * fb <= 0:
            return a, b
        if abs(fa) < abs(fb):
            a -= grow * (b - a)
            fa = f(a)
        else:
            b += grow * (b - a)
            fb = f(b)
    raise NoConvergence("no sign change found")


def newton(f, x0, df=None, tol=1e-12, max_iter=100, h=None):
    x = float(x0)
    for _ in range(max_iter):
        fx = f(x)
        if df is not None:
            d = df(x)
        else:
            step = h or (1e-7 * max(1.0, abs(x)))
            d = (f(x + step) - f(x - step)) / (2 * step)
        if d == 0:
            raise NoConvergence("zero derivative")
        nx = x - fx / d
        if abs(nx - x) <= tol * max(1.0, abs(nx)):
            return nx
        x = nx
    raise NoConvergence("newton did not converge")


def _lu_solve(A, b):
    n = len(A)
    M = [list(map(float, A[i])) + [float(b[i])] for i in range(n)]
    for k in range(n):
        p = max(range(k, n), key=lambda i: abs(M[i][k]))
        if abs(M[p][k]) < 1e-300:
            raise ArithmeticError("singular matrix")
        M[k], M[p] = M[p], M[k]
        for i in range(k + 1, n):
            f = M[i][k] / M[k][k]
            if f:
                for j in range(k, n + 1):
                    M[i][j] -= f * M[k][j]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (M[i][n] - sum(M[i][j] * x[j] for j in range(i + 1, n))) / M[i][i]
    return x


def solve_linear(A, b):
    return _lu_solve(A, b)


def fsolve(F, x0, tol=1e-10, max_iter=100):
    """Damped Newton for F(x) = 0 (list -> list), finite-difference Jacobian."""
    x = [float(v) for v in x0]
    n = len(x)

    def norm(v):
        return math.sqrt(sum(t * t for t in v))

    fx = list(F(x))
    for it in range(max_iter):
        if norm(fx) < tol:
            return {"x": x, "iterations": it, "residual": norm(fx), "converged": True}
        J = [[0.0] * n for _ in range(n)]
        for j in range(n):
            h = 1e-7 * max(1.0, abs(x[j]))
            xp = list(x)
            xp[j] += h
            fp = F(xp)
            for i in range(n):
                J[i][j] = (fp[i] - fx[i]) / h
        dx = _lu_solve(J, [-v for v in fx])
        lam = 1.0
        while lam > 1e-6:
            xn = [xi + lam * di for xi, di in zip(x, dx)]
            fn = list(F(xn))
            if norm(fn) < (1 - 1e-4 * lam) * norm(fx):
                break
            lam /= 2
        x, fx = xn, fn
    return {"x": x, "iterations": max_iter, "residual": norm(fx), "converged": norm(fx) < tol * 1e3}


def fixed_point(g, x0, tol=1e-12, max_iter=1000, relax=1.0):
    x = x0
    for i in range(max_iter):
        nx = (1 - relax) * x + relax * g(x)
        if abs(nx - x) <= tol * max(1.0, abs(nx)):
            return nx
        x = nx
    raise NoConvergence("fixed point did not converge")


def integrate(f, a, b, tol=1e-10, depth=50):
    """Adaptive Simpson quadrature."""

    def simpson(a, b, fa, fm, fb):
        return (b - a) / 6 * (fa + 4 * fm + fb)

    def rec(a, b, fa, fm, fb, whole, tol, depth):
        m = (a + b) / 2
        lm, rm = (a + m) / 2, (m + b) / 2
        flm, frm = f(lm), f(rm)
        left, right = simpson(a, m, fa, flm, fm), simpson(m, b, fm, frm, fb)
        if depth <= 0 or abs(left + right - whole) <= 15 * tol:
            return left + right + (left + right - whole) / 15
        return rec(a, m, fa, flm, fm, left, tol / 2, depth - 1) + rec(m, b, fm, frm, fb, right, tol / 2, depth - 1)

    fa, fb, fm = f(a), f(b), f((a + b) / 2)
    return rec(a, b, fa, fm, fb, simpson(a, b, fa, fm, fb), tol, depth)


def interp(x, xs, ys, extrapolate=False):
    """Piecewise-linear interpolation on increasing xs."""
    if len(xs) != len(ys) or len(xs) < 2:
        raise ValueError("need matching xs, ys with >= 2 points")
    if any(b <= a for a, b in zip(xs, xs[1:])):
        raise ValueError("xs must increase")
    if x <= xs[0] or x >= xs[-1]:
        if not extrapolate and (x < xs[0] or x > xs[-1]):
            raise ValueError("x outside table range")
        i = 0 if x <= xs[0] else len(xs) - 2
    else:
        lo, hi = 0, len(xs) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if xs[mid] <= x:
                lo = mid
            else:
                hi = mid
        i = lo
    t = (x - xs[i]) / (xs[i + 1] - xs[i])
    return ys[i] + t * (ys[i + 1] - ys[i])


def interp2(x, y, xs, ys, table):
    """Bilinear interpolation; table[i][j] at (xs[i], ys[j])."""
    col = [interp(y, ys, row) for row in table]
    return interp(x, xs, col)
