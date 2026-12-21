"""Graph search and routing (stdlib): Dijkstra, A* on 3-D grids with clearance
and bend penalties, minimum spanning tree, path simplification."""

import heapq
import itertools
import math


def dijkstra(adj, source, target=None):
    """adj: {node: [(neighbor, weight)]}. Returns (dist, prev)."""
    dist = {source: 0.0}
    prev = {}
    seen = set()
    count = itertools.count()
    heap = [(0.0, next(count), source)]
    while heap:
        d, _, u = heapq.heappop(heap)
        if u in seen:
            continue
        seen.add(u)
        if u == target:
            break
        for v, w in adj.get(u, ()):
            if w < 0:
                raise ValueError("negative edge weight")
            nd = d + w
            if nd < dist.get(v, math.inf):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(heap, (nd, next(count), v))
    return dist, prev


def path_to(prev, source, target):
    if target != source and target not in prev:
        return None
    path = [target]
    while path[-1] != source:
        path.append(prev[path[-1]])
    return path[::-1]


def shortest_path(adj, source, target):
    dist, prev = dijkstra(adj, source, target)
    p = path_to(prev, source, target)
    return (dist[target], p) if p else (math.inf, None)


class Grid:
    """Regular 3-D occupancy grid over [origin, origin + shape*cell)."""

    def __init__(self, origin, cell, shape):
        self.o = tuple(float(v) for v in origin)
        self.c = float(cell)
        self.shape = tuple(int(v) for v in shape)
        self.blocked = set()

    def index(self, p):
        return tuple(int(math.floor((p[i] - self.o[i]) / self.c + 1e-9)) for i in range(3))

    def center(self, idx):
        return tuple(self.o[i] + (idx[i] + 0.5) * self.c for i in range(3))

    def inside(self, idx):
        return all(0 <= idx[i] < self.shape[i] for i in range(3))

    def block_box(self, b, clearance=0.0):
        """Block every cell whose center is within `clearance` of box b."""
        lo = self.index((b[0] - clearance - self.c, b[1] - clearance - self.c, b[2] - clearance - self.c))
        hi = self.index((b[3] + clearance + self.c, b[4] + clearance + self.c, b[5] + clearance + self.c))
        for i in range(max(0, lo[0]), min(self.shape[0], hi[0] + 1)):
            for j in range(max(0, lo[1]), min(self.shape[1], hi[1] + 1)):
                for k in range(max(0, lo[2]), min(self.shape[2], hi[2] + 1)):
                    c = self.center((i, j, k))
                    d = [max(b[n] - c[n], 0.0, c[n] - b[n + 3]) for n in range(3)]
                    if math.sqrt(sum(v * v for v in d)) < clearance + 1e-9:
                        self.blocked.add((i, j, k))

    def free(self, idx):
        return self.inside(idx) and idx not in self.blocked


DIRS = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]


def astar_grid(grid, start, goal, bend_penalty=0.0, axis_cost=(1.0, 1.0, 1.0), max_expand=3_000_000):
    """Orthogonal route between grid indices; cost = length (cells * axis cost)
    + bend_penalty per direction change. Returns (cost, [indices]) or (inf, None)."""
    if not grid.free(start) or not grid.free(goal):
        return math.inf, None
    count = itertools.count()
    cmin = min(axis_cost)

    def h(n):
        return cmin * sum(abs(n[i] - goal[i]) for i in range(3))

    start_state = (start, -1)
    g = {start_state: 0.0}
    prev = {}
    heap = [(h(start), next(count), start_state)]
    expanded = 0
    closed = set()
    while heap:
        f, _, state = heapq.heappop(heap)
        if state in closed:
            continue
        closed.add(state)
        node, d = state
        if node == goal:
            path = [node]
            s = state
            while s in prev:
                s = prev[s]
                path.append(s[0])
            return g[state], path[::-1]
        expanded += 1
        if expanded > max_expand:
            break
        for k, dv in enumerate(DIRS):
            nb = (node[0] + dv[0], node[1] + dv[1], node[2] + dv[2])
            if not grid.free(nb):
                continue
            step = axis_cost[k // 2] + (bend_penalty if d not in (-1, k) else 0.0)
            ns = (nb, k)
            ng = g[state] + step
            if ng < g.get(ns, math.inf) - 1e-12:
                g[ns] = ng
                prev[ns] = state
                heapq.heappush(heap, (ng + h(nb), next(count), ns))
    return math.inf, None


def simplify(points):
    """Drop collinear interior points of a polyline."""
    if len(points) < 3:
        return list(points)
    out = [points[0]]
    for p, q in zip(points[1:], points[2:]):
        a = [p[i] - out[-1][i] for i in range(len(p))]
        b = [q[i] - p[i] for i in range(len(p))]
        cross = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]] if len(p) == 3 else [a[0] * b[1] - a[1] * b[0]]
        if any(abs(c) > 1e-12 for c in cross) or sum(a[i] * b[i] for i in range(len(p))) < 0:
            out.append(p)
    out.append(points[-1])
    return out


def count_bends(points):
    return max(0, len(simplify(points)) - 2)


def mst(nodes, weight):
    """Prim's minimum spanning tree over a complete graph; weight(a, b)."""
    nodes = list(nodes)
    if not nodes:
        return 0.0, []
    in_tree = {nodes[0]}
    edges = []
    best = {n: (weight(nodes[0], n), nodes[0]) for n in nodes[1:]}
    total = 0.0
    while best:
        n = min(best, key=lambda k: best[k][0])
        w, p = best.pop(n)
        in_tree.add(n)
        edges.append((p, n, w))
        total += w
        for m in best:
            wm = weight(n, m)
            if wm < best[m][0]:
                best[m] = (wm, n)
    return total, edges
