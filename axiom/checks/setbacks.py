"""Exact planar containment for a pair of explicitly identified straight DXF rings.

A boundary is the inside of one simple polygon including its edges. A footprint
is material, with no holes. Distances are compared as rational squared metres.
A bounding rectangle is never substituted for a boundary.
"""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import pairwise
from time import perf_counter

from ..evidence import number
from . import State, result

Point = tuple[int, int]
Polygon = tuple[Point, ...]
MAX_VERTICES = 256


def turn(a: Point, b: Point, p: Point) -> int:
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def between(a, b, p):
    return (a[0] - p[0]) * (b[0] - p[0]) <= 0 and (a[1] - p[1]) * (b[1] - p[1]) <= 0


def intersection(a, b, c, d):
    """A proper crossing is different from a single contact or shared interval."""
    x, y = turn(a, b, c), turn(a, b, d)
    u, v = turn(c, d, a), turn(c, d, b)
    if x * y < 0 and u * v < 0:
        return "cross"
    if (
        (not x and between(a, b, c))
        or (not y and between(a, b, d))
        or (not u and between(c, d, a))
        or (not v and between(c, d, b))
    ):
        return "contact"
    return None


def edges(p: Polygon):
    return tuple(zip(p, p[1:] + p[:1], strict=True))


def validate(ring: Polygon):
    if not (3 <= len(ring) <= MAX_VERTICES) or len(set(ring)) != len(ring):
        raise ValueError("need distinct polygon vertices")
    segments = edges(ring)
    for i, (a, b) in enumerate(segments):
        c = ring[i - 1]
        if not turn(c, a, b) and not between(c, b, a):
            raise ValueError("backtracking polygon edge")
        for j in range(i + 2, len(segments)):
            if i == 0 and j == len(segments) - 1:
                continue
            if intersection(a, b, *segments[j]):
                raise ValueError("self-intersecting polygon")


def inside(x: int, y: int, segments) -> bool:
    """Use twice the query coordinates for integer midpoints on a half-open ray."""
    odd = False
    for (ax, ay), (bx, by) in segments:
        cross = (bx - ax) * (y - 2 * ay) - (by - ay) * (x - 2 * ax)
        if cross == 0 and (x - 2 * ax) * (x - 2 * bx) <= 0 and (y - 2 * ay) * (y - 2 * by) <= 0:
            return True
        if (2 * ay <= y < 2 * by and cross > 0) or (2 * by <= y < 2 * ay and cross < 0):
            odd = not odd
    return odd


def gap_ratio(p, a, b):
    """Numerator and denominator of squared point to segment distance."""
    ax, ay = p[0] - a[0], p[1] - a[1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    k = dx * ax + dy * ay
    if k <= 0:
        return ax * ax + ay * ay, 1
    size = dx * dx + dy * dy
    if k >= size:
        return (ax - dx) ** 2 + (ay - dy) ** 2, 1
    return (dx * ay - dy * ax) ** 2, size


def distance_squared(boundary: Polygon, footprint: Polygon) -> Fraction | None:
    """Return None for any escape from a validated simple boundary."""
    outer, inner = edges(boundary), edges(footprint)
    if not all(inside(2 * x, 2 * y, outer) for x, y in footprint):
        return None
    touching = False
    for a, b in inner:
        cuts = {a, b}
        for c, d in outer:
            hit = intersection(a, b, c, d)
            if hit == "cross":
                return None
            if hit:
                touching = True
                for p in (c, d):
                    if not turn(a, b, p) and between(a, b, p):
                        cuts.add(p)
        # Vertices alone miss a notch. If no proper crossing exists, only
        # boundary vertices on this segment can change inside/outside state.
        ordered = sorted(cuts)
        for (x, y), (u, v) in pairwise(ordered):
            if not inside(x + u, y + v, outer):
                return None
    if touching:
        return Fraction()
    best = None
    for ring, segments in ((boundary, inner), (footprint, outer)):
        for p in ring:
            for a, b in segments:
                n, d = gap_ratio(p, a, b)
                if best is None or n * best[1] < best[0] * d:
                    best = n, d
    if best is None:
        raise ValueError("empty boundary")
    return Fraction(*best)


@dataclass(frozen=True)
class Request:
    boundary: str
    footprint: str
    minimum: Fraction


def selection(items):
    if items is None:
        return ()
    if not isinstance(items, (list, tuple)) or not 1 <= len(items) <= 12:
        raise ValueError("select 1 to 12 directed pairs")
    out = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"boundary", "footprint", "minimum_m"}:
            raise ValueError("need boundary and footprint handles and minimum_m")
        a, b, limit = item["boundary"], item["footprint"], item["minimum_m"]
        if not all(type(h) is str and re.fullmatch(r"[1-9a-fA-F][0-9a-fA-F]{0,15}", h) for h in (a, b)):
            raise ValueError("invalid DXF handle")
        pair = (a.upper(), b.upper())
        if (
            pair in seen
            or pair[0] == pair[1]
            or type(limit) not in (int, float)
            or not 0 <= limit <= 1e9
        ):
            raise ValueError("invalid handle pair or minimum")
        seen.add(pair)
        out.append(Request(*pair, Fraction(number(limit))))
    return tuple(out)


# $INSUNITS defines the scale in model space. Keep exact conversions, including
# international inches and feet. Unsupported codes remain unresolved.
METRES = {
    1: Fraction(254, 10000),
    2: Fraction(3048, 10000),
    4: Fraction(1, 1000),
    5: Fraction(1, 100),
    6: Fraction(1),
    7: Fraction(1000),
}


def records(text):
    """Preserve numeric lexemes lost in the native binary64 geometry preview."""
    from ezdxf.lldxf.tagger import ascii_tags_loader

    kind = ""
    group = []
    for index, (code, value) in enumerate(ascii_tags_loader(io.StringIO(text))):
        if index > 600000 or len(group) > 100000:
            raise ValueError("drawing exceeds exact geometry budget")
        if code == 0:
            if kind:
                yield kind, group
            kind = value.strip().upper()
            group = []
        else:
            group.append((code, value.strip()))
    if kind:
        yield kind, group


def printed(text, selected):
    section = ""
    result = {}
    codes = []
    for kind, data in records(text):
        if kind == "SECTION" and data:
            section = data[0][1] if data[0][0] == 2 else ""
            if section == "HEADER":
                for i, (code, value) in enumerate(data):
                    if code == 9 and value == "$INSUNITS":
                        if i + 1 >= len(data) or data[i + 1][0] != 70:
                            raise ValueError("unreadable drawing units")
                        codes.append(int(data[i + 1][1]))
        elif kind == "ENDSEC":
            section = ""
        elif section == "ENTITIES":
            ids = [v.upper() for c, v in data if c == 5]
            for handle in set(ids) & selected:
                if len(ids) != 1 or handle in result or kind != "LWPOLYLINE":
                    raise ValueError("need unique printed LWPOLYLINE handles")
                result[handle] = data
    if len(codes) != 1 or codes[0] not in METRES:
        raise ValueError("unknown or repeated drawing units")
    return result, codes[0]


def coordinate(token):
    if len(token) > 56:
        raise ValueError("coordinate too long")
    v = number(token)
    if abs(v) > 10**12 or v.as_tuple().exponent < -32:
        raise ValueError("coordinate outside supported precision")
    return Fraction(v)


@dataclass(frozen=True)
class Outline:
    elevation: Fraction
    points: tuple[tuple[Fraction, Fraction], ...]


def outline(entity, raw, doc):
    if entity is None or raw is None or entity.dxftype() != "LWPOLYLINE" or not entity.closed:
        raise ValueError("need a closed model-space lightweight polyline")
    layer = doc.layers.get(entity.dxf.layer)
    if layer.is_off() or layer.is_frozen() or entity.dxf.invisible or entity.dxf.paperspace:
        raise ValueError("hidden or paper-space geometry")
    if len(entity) > MAX_VERTICES + 1 or entity.has_arc or entity.has_width:
        raise ValueError("use bounded straight polylines without widths")

    def once(code, default):
        values = [v for c, v in raw if c == code]
        if len(values) > 1:
            raise ValueError("ambiguous geometry property")
        return coordinate(values[0]) if values else Fraction(default)

    if once(70, 0) not in (1, 129) or once(90, -1) != len(entity):
        raise ValueError("missing closed flag or vertex count")
    if any(coordinate(v) for c, v in raw if c in (39, 40, 41, 42, 43, 60, 67)):
        raise ValueError("unsupported thickness, width, bulge or visibility")
    if tuple(once(code, n) for code, n in ((210, 0), (220, 0), (230, 1))) != (0, 0, 1):
        raise ValueError("unsupported object coordinate system")
    if tuple(entity.dxf.extrusion) != (0, 0, 1) or entity.dxf.thickness:
        raise ValueError("unsupported extrusion")
    elevation = once(38, 0)
    if float(elevation) != entity.dxf.elevation:
        raise ValueError("elevation disagreement")
    tags = [(c, coordinate(v)) for c, v in raw if c in (10, 20)]
    if [c for c, v in tags] != [10, 20] * len(entity):
        raise ValueError("unpaired vertex coordinates")
    points = tuple((tags[i][1], tags[i + 1][1]) for i in range(0, len(tags), 2))
    for (x, y), (u, v) in zip(points, entity.get_points("xy"), strict=True):
        if float(x) != u or float(y) != v:
            raise ValueError("entity and printed vertices disagree")
    if points and points[0] == points[-1]:
        points = points[:-1]
    return Outline(elevation, points)


def separation(a: Outline, b: Outline, scale: Fraction) -> Fraction | None:
    if a.elevation != b.elevation:
        raise ValueError("different elevations")
    # A finite shared lattice converts every orientation and distance test
    # to integer arithmetic, including translated and almost touching edges.
    stride = math.lcm(*(v.denominator for p in (*a.points, *b.points) for v in p))

    def grid(ring):
        points = tuple((int(x * stride), int(y * stride)) for x, y in ring.points)
        validate(points)
        return points

    gap = distance_squared(grid(a), grid(b))
    return gap * (scale / stride) ** 2 if gap is not None else None


def evaluate(path, text, doc, requests, start=None):
    start = perf_counter() if start is None else start
    selected = {h for req in requests for h in (req.boundary, req.footprint)}
    shapes = {}
    errors = {}
    try:
        raw, units = printed(text, selected)
        if units != doc.units:
            raise ValueError("conflicting drawing units")
        entities = {e.dxf.handle: e for e in doc.modelspace() if e.dxf.handle in selected}
        scale = METRES[units]
        for h in sorted(selected):
            try:
                shapes[h] = outline(entities.get(h), raw.get(h), doc)
            except (
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                ArithmeticError,
                IndexError,
            ) as exc:
                errors[h] = str(exc) if isinstance(exc, ValueError) else "unresolved outline"
    except Exception:
        errors = dict.fromkeys(selected, "cannot confirm the printed scale and entity records")
    checks = []
    for req in requests:
        a, b = req.boundary, req.footprint
        key = f"cad/{path}/setback/{a}/{b}"
        meta = dict(outputs=(path,), evidence=(a, b), start=start, unit="m")
        limit = str(float(req.minimum))
        try:
            if a in errors or b in errors:
                raise ValueError(errors.get(a) or errors[b])
            gap = separation(shapes[a], shapes[b], scale)
        except (ValueError, KeyError, ArithmeticError) as exc:
            checks.append(
                result(
                    key, State.UNKNOWN, str(exc), limit, reason="outline or frame unresolved", **meta
                )
            )
            continue
        if gap is None:
            checks.append(
                result(
                    key,
                    State.FAIL,
                    "outside",
                    limit,
                    reason="the footprint leaves the site boundary",
                    **meta,
                )
            )
            continue
        passed = gap >= req.minimum**2
        # Do not print a rounded equality when a very small violation is
        # visible in the original decimal coordinates. Retain the exact
        # squared distance as the audit trail for irrational lengths.
        with localcontext() as context:
            context.prec = 48
            observed = (Decimal(gap.numerator) / Decimal(gap.denominator)).sqrt()
        checks.append(
            result(
                key,
                State.PASS if passed else State.FAIL,
                format(observed, "f"),
                limit,
                reason=f"Contained. Exact squared gap {gap} m2",
                tolerance="0",
                **meta,
            )
        )
    return checks
