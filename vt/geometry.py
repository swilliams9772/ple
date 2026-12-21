"""Geometry for clearance and clash checking (stdlib).

Boxes are axis-aligned: (xmin, ymin, zmin, xmax, ymax, zmax). Runs (pipes,
trays, busways) are segments with a radius or half-size. Distances are exact
for box-box, point-box, segment-segment; segment-box uses a convex 1-D search.
"""

import math


def box(x0, y0, z0, x1, y1, z1):
    return (min(x0, x1), min(y0, y1), min(z0, z1), max(x0, x1), max(y0, y1), max(z0, z1))


def box_from_center(cx, cy, cz, dx, dy, dz):
    return (cx - dx / 2, cy - dy / 2, cz - dz / 2, cx + dx / 2, cy + dy / 2, cz + dz / 2)


def inflate(b, d):
    return (b[0] - d, b[1] - d, b[2] - d, b[3] + d, b[4] + d, b[5] + d)


def box_overlap(a, b, tol=0.0):
    """Positive-volume intersection (touching faces do not count unless tol < 0)."""
    return all(min(a[i + 3], b[i + 3]) - max(a[i], b[i]) > tol for i in range(3))


def box_distance(a, b):
    gaps = [max(0.0, a[i] - b[i + 3], b[i] - a[i + 3]) for i in range(3)]
    return math.sqrt(sum(g * g for g in gaps))


def point_box_distance(p, b):
    d = [max(b[i] - p[i], 0.0, p[i] - b[i + 3]) for i in range(3)]
    return math.sqrt(sum(v * v for v in d))


def segment_point_distance(a, b, p):
    ab = [b[i] - a[i] for i in range(3)]
    ap = [p[i] - a[i] for i in range(3)]
    L2 = sum(v * v for v in ab)
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, sum(ab[i] * ap[i] for i in range(3)) / L2))
    c = [a[i] + t * ab[i] for i in range(3)]
    return math.dist(c, p)


def segment_distance(p1, q1, p2, q2):
    """Exact minimum distance between 3-D segments p1q1 and p2q2."""
    d1 = [q1[i] - p1[i] for i in range(3)]
    d2 = [q2[i] - p2[i] for i in range(3)]
    r = [p1[i] - p2[i] for i in range(3)]
    a = sum(v * v for v in d1)
    e = sum(v * v for v in d2)
    f = sum(d2[i] * r[i] for i in range(3))
    eps = 1e-15
    if a <= eps and e <= eps:
        return math.dist(p1, p2)
    if a <= eps:
        s, t = 0.0, max(0.0, min(1.0, f / e))
    else:
        c = sum(d1[i] * r[i] for i in range(3))
        if e <= eps:
            t, s = 0.0, max(0.0, min(1.0, -c / a))
        else:
            b = sum(d1[i] * d2[i] for i in range(3))
            denom = a * e - b * b
            s = max(0.0, min(1.0, (b * f - c * e) / denom)) if denom > eps else 0.0
            t = (b * s + f) / e
            if t < 0:
                t, s = 0.0, max(0.0, min(1.0, -c / a))
            elif t > 1:
                t, s = 1.0, max(0.0, min(1.0, (b - c) / a))
    c1 = [p1[i] + d1[i] * s for i in range(3)]
    c2 = [p2[i] + d2[i] * t for i in range(3)]
    return math.dist(c1, c2)


def segment_box_distance(a, b, bx, iters=100):
    """Distance from segment ab to box bx (convex in the segment parameter)."""
    def f(t):
        return point_box_distance([a[i] + t * (b[i] - a[i]) for i in range(3)], bx)

    lo, hi = 0.0, 1.0
    for _ in range(iters):
        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if f(m1) <= f(m2):
            hi = m2
        else:
            lo = m1
    return min(f((lo + hi) / 2), f(0.0), f(1.0))


def segment_box(a, b, r=0.0):
    """Bounding box of a run of radius/half-size r."""
    return (min(a[0], b[0]) - r, min(a[1], b[1]) - r, min(a[2], b[2]) - r,
            max(a[0], b[0]) + r, max(a[1], b[1]) + r, max(a[2], b[2]) + r)


def clearance(e1, e2):
    """Clear distance between two elements:
    {'box': (...)} or {'seg': (p, q), 'r': radius}. Negative = interference depth bound."""
    if "box" in e1 and "box" in e2:
        if box_overlap(e1["box"], e2["box"]):
            return -min(min(e1["box"][i + 3], e2["box"][i + 3]) - max(e1["box"][i], e2["box"][i]) for i in range(3))
        return box_distance(e1["box"], e2["box"])
    if "seg" in e1 and "seg" in e2:
        return segment_distance(*e1["seg"], *e2["seg"]) - e1.get("r", 0) - e2.get("r", 0)
    s, bx = (e1, e2) if "seg" in e1 else (e2, e1)
    return segment_box_distance(s["seg"][0], s["seg"][1], bx["box"]) - s.get("r", 0)


def clashes(elements, min_clear=0.0, ignore=None):
    """All pairs closer than min_clear. elements: [{id, box|seg(+r), group?}].
    Pairs in the same `group` or listed in `ignore` are skipped. Sweep on x."""
    ignore = {tuple(sorted(p)) for p in (ignore or [])}
    items = []
    for e in elements:
        bb = e["box"] if "box" in e else segment_box(e["seg"][0], e["seg"][1], e.get("r", 0))
        items.append((bb[0] - min_clear, bb[3] + min_clear, e, bb))
    items.sort(key=lambda t: t[0])
    out = []
    active = []
    for lo, hi, e, bb in items:
        active = [a for a in active if a[1] >= lo]
        for alo, ahi, other, obb in active:
            if e.get("group") is not None and e.get("group") == other.get("group"):
                continue
            if tuple(sorted((str(e["id"]), str(other["id"])))) in ignore:
                continue
            if any(max(bb[i], obb[i]) - min(bb[i + 3], obb[i + 3]) > min_clear for i in (1, 2)):
                continue
            d = clearance(e, other)
            if d < min_clear - 1e-9:
                out.append({"a": other["id"], "b": e["id"], "clearance": d})
        active.append((lo, hi, e, bb))
    return out


def polygon_area(pts):
    """Signed shoelace area (counter-clockwise positive)."""
    return 0.5 * math.fsum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))


def polygon_centroid(pts):
    a = polygon_area(pts)
    if a == 0:
        raise ValueError("degenerate polygon")
    cx = math.fsum((pts[i][0] + pts[(i + 1) % len(pts)][0]) * (pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]) for i in range(len(pts)))
    cy = math.fsum((pts[i][1] + pts[(i + 1) % len(pts)][1]) * (pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]) for i in range(len(pts)))
    return cx / (6 * a), cy / (6 * a)


def point_in_polygon(p, pts):
    """Ray casting; points on the boundary count as inside."""
    x, y = p
    inside = False
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if abs((x2 - x1) * (y - y1) - (x - x1) * (y2 - y1)) < 1e-12 and min(x1, x2) - 1e-12 <= x <= max(x1, x2) + 1e-12 and min(y1, y2) - 1e-12 <= y <= max(y1, y2) + 1e-12:
            return True
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if xi > x:
                inside = not inside
    return inside


def rect_setback_ok(rect, boundary, setback):
    """rect=(x0,y0,x1,y1) lies inside the polygon boundary with >= setback to every edge."""
    corners = [(rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])]
    if not all(point_in_polygon(c, boundary) for c in corners):
        return False
    n = len(boundary)
    for i in range(n):
        a = (boundary[i][0], boundary[i][1], 0.0)
        b = (boundary[(i + 1) % n][0], boundary[(i + 1) % n][1], 0.0)
        for j in range(4):
            c = (corners[j][0], corners[j][1], 0.0)
            d = (corners[(j + 1) % 4][0], corners[(j + 1) % 4][1], 0.0)
            if segment_distance(a, b, c, d) < setback - 1e-9:
                return False
    return True


def rects_gap(r1, r2):
    """Clear distance between 2-D rectangles (x0,y0,x1,y1); negative if overlapping."""
    dx = max(r1[0] - r2[2], r2[0] - r1[2])
    dy = max(r1[1] - r2[3], r2[1] - r1[3])
    if dx < 0 and dy < 0:
        return max(dx, dy)
    return math.hypot(max(dx, 0), max(dy, 0))


def polyline_length(pts):
    return math.fsum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
