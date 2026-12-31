"""Type and verify a small, explicit set of rectangular spatial envelopes.

XY is the centre of the lower face in one local frame. Z points up. The
direction of the local X side is measured anticlockwise in degrees. All
nonzero lengths must come from the ordinary, unit-checked evidence graph.
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath
from time import perf_counter
from uuid import NAMESPACE_URL, uuid5

from .checks import Check, State, result
from .evidence import Quantity, number
from .parsers import isolated

TOLERANCE = 1e-6  # metres, also well above double precision error at the coordinate limit
LIMIT = 24
TOKEN = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_]*)\}\}")
TAG = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,30}")
HELP = (
    " Optional gross rectangular envelopes in a single local frame only. No ZIP. "
    "DXF horizontal footprint rows [tag,x,y,dx,dy,yaw], IFC4 upright proxy rows "
    "[tag,x,y,z,dx,dy,dz,yaw], no headings, 1-24 objects. Tag is a unique ASCII "
    "identifier starting with a letter. XYZ is bottom centre. Give each length as "
    "{{variable}} from a sourced dimension, converted automatically to metres. "
    "A zero coordinate can be '0'. Yaw is a decimal degree string CCW from +X. "
    "Use the same tag for the same object in different files. The projections must agree. "
    "These envelopes do not certify fit or clearance."
)


@dataclass(frozen=True)
class Envelope:
    tag: str
    x: float
    y: float
    dx: float
    dy: float
    yaw: float
    z: float = 0.0
    dz: float = 0.0


def applies(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in {".dxf", ".ifc"}


def identity(path: str, tag: str) -> str:
    """Stable IFC identifier across revisions, keyed by declared file and item only."""
    return uuid5(NAMESPACE_URL, "urn:axiomforge:envelopes:" + path + "#" + tag).hex


def dimension(value: str, facts: dict[str, Quantity], *, coordinate=False) -> float:
    if not isinstance(value, str):
        raise ValueError("length fields must be variable references")
    if coordinate and value == "0":
        return 0.0
    m = TOKEN.fullmatch(value)
    if not m or m[1] not in facts or facts[m[1]].value is None:
        raise ValueError("expected a resolved {{length}} reference")
    length = facts[m[1]].in_units("m")
    if coordinate:
        if abs(length) > 1_000_000:
            raise ValueError("use a local coordinate system")
    elif length < number("0.001") or length > 10_000:
        raise ValueError("side must be between 1 mm and 10 km")
    return float(length)


def layout(spec: dict, facts: dict[str, Quantity]) -> tuple[Envelope, ...]:
    path = spec["path"]
    if not applies(path) or set(spec) != {"path", "rows"}:
        raise ValueError("linked geometry requires path and rows only")
    space = path.lower().endswith(".ifc")
    rows = spec["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= LIMIT:
        raise ValueError("expected 1 to 24 rectangular envelopes")
    seen = {"defpoints"}
    shapes = []
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != (8 if space else 6)
            or not all(isinstance(c, str) for c in row)
        ):
            raise ValueError("check the envelope column order and row length")
        name, *cells, turn = row
        if not TAG.fullmatch(name) or name.casefold() in seen:
            raise ValueError("expected unique, literal ASCII identifiers")
        seen.add(name.casefold())
        if not re.fullmatch(r"[+-]?[0-9]{1,3}(?:\.[0-9]{1,8})?", turn) or abs(number(turn)) > 360:
            raise ValueError("explicit signed degrees required from -360 to 360")
        n = len(cells) // 2
        centre = [dimension(q, facts, coordinate=True) for q in cells[:n]]
        sides = [dimension(q, facts) for q in cells[n:]]
        shapes.append(
            Envelope(
                name,
                *centre[:2],
                *sides[:2],
                float(turn),
                centre[-1] if space else 0.0,
                sides[-1] if space else 0.0,
            )
        )
    return tuple(shapes)


def positions(spec: dict) -> set[str]:
    """Return only coordinate references from rows already checked by layout()."""
    found = set()
    for _, *cells, _ in spec["rows"]:
        for value in cells[: len(cells) // 2]:
            if value != "0":
                match = TOKEN.fullmatch(value)
                if not match:
                    raise ValueError("unresolved coordinate")
                found.add(match[1])
    return found


def agreement(specs: list[dict], facts: dict[str, Quantity]) -> Check:
    """A shared object tag binds all views, including an unaffected drawing."""
    start = perf_counter()
    seen: dict[str, Envelope] = {}
    conflicts = set()
    try:
        for spec in specs:
            for item in layout(spec, facts):
                key = item.tag.casefold()
                previous = seen.setdefault(key, item)
                if (
                    item.tag != previous.tag
                    or abs(math.remainder(item.yaw - previous.yaw, 360)) > 1e-9
                    or any(
                        abs(getattr(item, k) - getattr(previous, k)) > TOLERANCE
                        for k in ("x", "y", "dx", "dy")
                    )
                    or (
                        item.dz
                        and previous.dz
                        and (
                            abs(item.z - previous.z) > TOLERANCE
                            or abs(item.dz - previous.dz) > TOLERANCE
                        )
                    )
                ):
                    conflicts.add(item.tag)
                if item.dz:
                    seen[key] = item
        state = State.FAIL if conflicts else State.PASS
        description = sorted(conflicts) if conflicts else "no conflicting views"
    except (ValueError, KeyError, TypeError, ArithmeticError):
        state = State.UNKNOWN
        description = "geometry bindings incomplete"
    return result(
        "envelopes/views",
        state,
        description,
        "consistent shared object tags",
        outputs=tuple(spec["path"] for spec in specs),
        unit="m",
        tolerance="1e-6",
        start=start,
    )


def check_shape(path: str, item: Envelope, data: dict) -> None:
    """Resolve measured points into the requested basis, independent of the writer."""
    points = data["base"]
    if len(points) != 4 or not all(len(p) == 2 for p in points):
        raise ValueError("incomplete base")
    a = math.radians(item.yaw)
    c, s = math.cos(a), math.sin(a)
    xy = []
    quadrants = set()
    for px, py in points:
        x, y = px - item.x, py - item.y
        u, v = math.fsum((x * c, y * s)), math.fsum((y * c, -x * s))
        if not (abs(abs(u) - item.dx / 2) <= TOLERANCE and abs(abs(v) - item.dy / 2) <= TOLERANCE):
            raise ValueError("misplaced or incorrectly sized base")
        xy.append((u, v))
        quadrants.add((u > 0, v > 0))
    if len(quadrants) != 4:
        raise ValueError("duplicated corner")
    for i, first in enumerate(xy):
        u, v = xy[(i + 1) % 4]
        if (first[0] > 0) == (u > 0) and (first[1] > 0) == (v > 0):
            raise ValueError("zero length side")
        if not ((first[0] > 0) == (u > 0) or (first[1] > 0) == (v > 0)):
            raise ValueError("crossed perimeter")
    if path.lower().endswith(".ifc"):
        if data["uuid"] != identity(path, item.tag):
            raise ValueError("changed IFC identity")
        if not (
            abs(data["low"] - item.z) <= TOLERANCE
            and abs(data["high"] - item.z - item.dz) <= TOLERANCE
            and math.dist(data["x_axis"], [c, s, 0.0]) <= 1e-9
            and math.dist(data["origin"], [item.x, item.y, item.z]) <= TOLERANCE
        ):
            raise ValueError("IFC extrusion, pose or placement mismatch")
    else:
        # The DXF starts at the local lower-left corner, then follows +X.
        if not (xy[0][0] < 0 and xy[0][1] < 0 and xy[1][0] > 0 and xy[1][1] < 0):
            raise ValueError("unconfirmed DXF orientation")


def confirm(path: str, items: tuple[Envelope, ...], observed: dict) -> None:
    schema = "IFC4" if path.lower().endswith(".ifc") else "AC1024"
    if (
        observed["schema"] != schema
        or observed["scale"] != 1.0
        or set(observed["objects"]) != {i.tag for i in items}
        or len(observed["objects"]) != len(items)
    ):
        raise ValueError("unexpected schema, length scale or object inventory")
    for item in items:
        check_shape(path, item, observed["objects"][item.tag])


@dataclass
class Layouts:
    """Keep bounded geometry evidence in this project only. Never trust model-supplied receipts."""

    accepted: dict[str, list[tuple[bytes, tuple[Envelope, ...]]]] = field(default_factory=dict)

    async def compose(self, spec: dict, facts: dict[str, Quantity], seconds: float) -> bytes:
        items = layout(spec, facts)
        path = spec["path"]
        if seconds <= 0:
            raise ValueError("insufficient time for native geometry verification")
        try:
            reply = await isolated(
                "envelopes", path, b"", {"items": [asdict(t) for t in items]}, min(seconds, 30)
            )
            raw = base64.b64decode(reply["file"], validate=True)
            if not 0 < len(raw) <= 2_000_000:
                raise ValueError("excessive envelope drawing")
            digest = hashlib.sha256(raw).digest()
            if reply["reviewed_sha256"] != digest.hex():
                raise ValueError("geometry evidence bound to different bytes")
            confirm(path, items, reply["observed"])
        except (TimeoutError, OSError, TypeError, KeyError, ValueError, ArithmeticError) as exc:
            raise ValueError("could not confirm the requested world geometry") from exc
        versions = self.accepted.setdefault(path, [])
        versions.append((digest, items))
        # Keep the opening file, a previous version for rollback and the pending candidate.
        if len(versions) > 3:
            del versions[1:-2]
        return raw

    def verify(self, spec: dict, facts: dict[str, Quantity], raw: bytes | None) -> list[Check]:
        start = perf_counter()
        path = spec["path"]
        proof = self.accepted.get(path, ())
        state = State.FAIL
        desc = "missing or altered file"
        try:
            items = layout(spec, facts)
            if raw and not proof:
                desc = "missing native inspection"
                state = State.UNKNOWN
            elif raw and (hashlib.sha256(raw).digest(), items) in proof:
                desc = f"{len(items)} envelopes with matching inspected bytes, poses and dimensions"
                state = State.PASS
        except (ValueError, KeyError, TypeError, ArithmeticError):
            desc = "unresolved dimension or layout"
        return [
            result(
                "envelopes/" + path,
                state,
                desc,
                "matching verified geometry in the project frame",
                unit="m",
                tolerance="1e-6",
                start=start,
                outputs=(path,),
            )
        ]
