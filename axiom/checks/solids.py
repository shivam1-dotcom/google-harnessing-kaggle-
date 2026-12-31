"""Clearance of selected straight rectangular IFC extrusions in one model frame.

The mesh must reproduce the declared profile and depth. No hull approximation,
implicit shape replacement, tolerance waiver or automatic geometry edit.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from time import perf_counter

from . import Check, State, result

Point = tuple[float, float]


@dataclass(frozen=True)
class Pair:
    first: str
    second: str
    minimum_m: float


def selection(requests) -> tuple[Pair, ...]:
    if requests is None:
        return ()
    if not isinstance(requests, (tuple, list)) or not 1 <= len(requests) <= 12:
        raise ValueError("select 1 to 12 IFC clearance pairs")
    seen = set()
    pairs = []
    for item in requests:
        if not isinstance(item, dict) or set(item) != {"first", "second", "minimum_m"}:
            raise ValueError("need two GUIDs and a minimum in metres")
        a, b, limit = item["first"], item["second"], item["minimum_m"]
        if (
            not all(isinstance(k, str) and 0 < len(k) <= 64 and k == k.strip() for k in (a, b))
            or a == b
            or type(limit) not in (int, float)
            or not 0 <= limit <= 1e9
        ):
            raise ValueError("invalid GUID pair or minimum")
        key = tuple(sorted((a, b)))
        if key in seen:
            raise ValueError("duplicate pair")
        seen.add(key)
        pairs.append(Pair(a, b, float(limit)))
    return tuple(pairs)


def dot(a: Point, b: Point) -> float:
    return a[0] * b[0] + a[1] * b[1]


def difference(a: Point, b: Point) -> Point:
    return a[0] - b[0], a[1] - b[1]


def direction(a: Point, b: Point) -> tuple[Point, float]:
    vec = difference(b, a)
    length = math.hypot(*vec)
    if not length:
        raise ValueError("degenerate edge")
    return (vec[0] / length, vec[1] / length), length


def profile_edges(profile) -> tuple[float, float]:
    if profile.ProfileType != "AREA":
        raise ValueError("not an area profile")
    if profile.is_a() == "IfcRectangleProfileDef":
        return float(profile.XDim), float(profile.YDim)
    if profile.is_a() != "IfcArbitraryClosedProfileDef":
        raise ValueError("unsupported profile")
    curve = profile.OuterCurve
    if curve.is_a() == "IfcPolyline":
        points = [p.Coordinates for p in curve.Points]
    elif curve.is_a() == "IfcIndexedPolyCurve" and not curve.Segments:
        points = list(curve.Points.CoordList)
    else:
        raise ValueError("need a simple polygon without arcs")
    if (
        len(points) != 5
        or points[0] != points[-1]
        or not all(len(p) == 2 and all(map(math.isfinite, p)) for p in points)
    ):
        raise ValueError("expected a closed quadrilateral")
    points = points[:-1]
    edges = [direction(points[i - 1], points[i]) for i in range(4)]
    if any(abs(dot(edges[i - 1][0], edges[i][0])) > 1e-9 for i in range(4)) or any(
        dot(edges[i][0], edges[i + 2][0]) > -1 + 1e-10 for i in range(2)
    ):
        raise ValueError("not a rectangular profile")
    return edges[0][1], edges[1][1]


@dataclass(frozen=True)
class Prism:
    frame: int
    corners: tuple[Point, ...]
    axes: tuple[Point, Point]
    low: float
    high: float
    resolution: float

    def point_distance(self, point: Point) -> float:
        """Euclidean point-to-rectangle distance, with projections clamped to each edge."""
        delta = difference(point, self.corners[0])
        outside = []
        for axis, end in zip(self.axes, (self.corners[1], self.corners[-1]), strict=True):
            along = dot(delta, axis)
            outside.append(max(0.0, -along, along - math.dist(end, self.corners[0])))
        return math.hypot(*outside)


def validate_mesh(points, faces, footprint, lo, hi, epsilon):
    """Every directed edge needs its reverse. All faces must lie on the six box sides."""
    if len(faces) != 36 or any(i < 0 or i >= 8 for i in faces):
        raise ValueError("not a triangulated box")
    labels = []
    for x, y, z in points:
        nearest = min(range(4), key=lambda i: math.dist((x, y), footprint[i]))
        if math.dist((x, y), footprint[nearest]) > epsilon or min(abs(z - lo), abs(z - hi)) > epsilon:
            raise ValueError("vertices outside the prism")
        labels.append((nearest, int(abs(z - hi) <= epsilon)))
    if len(set(labels)) != 8:
        raise ValueError("missing or duplicated box corner")
    edges = Counter()
    panels = Counter()
    for i in range(0, 36, 3):
        tri = faces[i : i + 3]
        if len(set(tri)) != 3:
            raise ValueError("degenerate triangle")
        for j in range(3):
            edges[(tri[j - 1], tri[j])] += 1
        indices = {labels[k][0] for k in tri}
        levels = {labels[k][1] for k in tri}
        if len(levels) == 1:
            panels[("end", next(iter(levels)))] += 1
        elif len(indices) == 2 and any((n + 1) % 4 in indices for n in indices):
            panels[("side", tuple(sorted(indices)))] += 1
        else:
            raise ValueError("triangle is not on a box side")
    if (
        len(panels) != 6
        or set(panels.values()) != {2}
        or any(n != 1 or edges[(b, a)] != 1 for (a, b), n in edges.items())
    ):
        raise ValueError("box shell closure not established")


def extract(obj, scale, verts, faces) -> Prism:
    """Require agreement between typed IFC body geometry and world coordinates in metres."""
    if not scale or getattr(obj, "HasOpenings", None) or getattr(obj, "HasProjections", None):
        raise ValueError("unsupported openings, projections or units")
    bodies = [r for r in obj.Representation.Representations if r.RepresentationIdentifier == "Body"]
    if len(bodies) != 1 or len(bodies[0].Items) != 1 or bodies[0].RepresentationType != "SweptSolid":
        raise ValueError("need exactly one swept body")
    rep = bodies[0]
    solid = rep.Items[0]
    if solid.is_a() != "IfcExtrudedAreaSolid":
        raise ValueError("expect a straight extrusion")
    context = rep.ContextOfItems
    if context.is_a("IfcGeometricRepresentationSubContext"):
        context = context.ParentContext
    if context.ContextType != "Model" or context.CoordinateSpaceDimension != 3 or not context.Precision:
        raise ValueError("unresolved model precision or context")
    precision = float(context.Precision) * scale
    sides = sorted(x * scale for x in profile_edges(solid.SweptArea))
    depth = float(solid.Depth) * scale
    if not all(math.isfinite(x) and x > 0 for x in [precision, depth, *sides]):
        raise ValueError("invalid dimensions")
    if len(verts) != 24 or not all(map(math.isfinite, verts)):
        raise ValueError("need eight finite world vertices")
    eps = max(1e-7, precision, 64 * max(map(math.ulp, verts)))
    if min(depth, *sides) <= 100 * eps:
        raise ValueError("insufficient resolution")
    points = tuple(tuple(verts[i : i + 3]) for i in range(0, len(verts), 3))
    lo, hi = min(verts[2::3]), max(verts[2::3])
    base = [(x, y) for x, y, z in points if abs(z - lo) <= eps]
    if len(base) != 4 or abs(hi - lo - depth) > eps:
        raise ValueError("need an upright extrusion with matching height")
    cx, cy = (math.fsum(v) / 4 for v in zip(*base, strict=True))
    foot = tuple(sorted(base, key=lambda p: math.atan2(p[1] - cy, p[0] - cx)))
    u, a = direction(foot[0], foot[1])
    v, b = direction(foot[0], foot[3])
    if (
        abs(dot(u, v)) * max(a, b) > eps
        or math.dist(difference(foot[2], foot[1]), difference(foot[3], foot[0])) > eps
        or any(abs(x - y) > eps for x, y in zip(sorted((a, b)), sides, strict=True))
    ):
        raise ValueError("profile and world rectangle disagree")
    validate_mesh(points, faces, foot, lo, hi, eps)
    return Prism(context.id(), foot, (u, v), lo, hi, eps)


def distance(a: Prism, b: Prism) -> tuple[float, bool]:
    """For disjoint rectangles a closest pair includes a vertex of one polygon."""
    if a.frame != b.frame:
        raise ValueError("different geometric representation contexts")
    origin = a.corners[0]
    gaps = []
    for axis in (*a.axes, *b.axes):
        left = [dot(difference(p, origin), axis) for p in a.corners]
        right = [dot(difference(p, origin), axis) for p in b.corners]
        gaps.append(max(min(left) - max(right), min(right) - max(left)))
    horizontal = 0.0
    if max(gaps) > 0:
        horizontal = min(
            min(a.point_distance(p) for p in b.corners), min(b.point_distance(p) for p in a.corners)
        )
    vertical = max(a.low - b.high, b.low - a.high)
    overlap = max(*gaps, vertical) < -4 * max(a.resolution, b.resolution)
    return math.hypot(horizontal, max(0.0, vertical)), overlap


def evaluate(
    path: str, pairs: tuple[Pair, ...], prisms: dict[str, Prism], start: float | None = None
) -> list[Check]:
    start = perf_counter() if start is None else start
    checks = []
    for pair in pairs:
        a, b = prisms.get(pair.first), prisms.get(pair.second)
        meta = {"outputs": (path,), "evidence": (pair.first, pair.second), "start": start, "unit": "m"}
        key = f"cad/{path}/clearance/{pair.first}/{pair.second}"
        if not a or not b or a.frame != b.frame:
            checks.append(
                result(
                    key,
                    State.UNKNOWN,
                    "insufficient geometry",
                    pair.minimum_m,
                    **meta,
                    reason="need both GUIDs as verified upright rectangular extrusions in one frame",
                )
            )
            continue
        gap, overlap = distance(a, b)
        tolerance = 4 * max(a.resolution, b.resolution)
        if overlap:
            state, reason = State.FAIL, "confirmed interior overlap"
        elif gap < pair.minimum_m - tolerance:
            state, reason = State.FAIL, "short of the specified minimum"
        elif gap > pair.minimum_m + tolerance:
            state, reason = State.PASS, "separated beyond the specified minimum"
        else:
            state, reason = State.UNKNOWN, "contact or threshold within model resolution"
        checks.append(
            result(key, state, gap, pair.minimum_m, tolerance=str(tolerance), reason=reason, **meta)
        )
    return checks
