"""Read IFC/DXF files, resolve placements, and separate candidates from proven clashes."""

from __future__ import annotations

import io
import math
from collections import Counter
from pathlib import PurePosixPath
from time import perf_counter

from . import Check, State, compare, result
from . import setbacks as site
from .drawing import InvalidDrawing, declarations
from .meshes import survey
from .model_units import InvalidIFC, check_identities, project_scale
from .solids import evaluate, selection
from .sources import MAX_BYTES


def aabb(points):
    points = list(points)
    if not points or any(len(row) != 3 or any(not math.isfinite(x) for x in row) for row in points):
        raise ValueError("invalid geometry")
    return tuple(min(v) for v in zip(*points, strict=True)), tuple(
        max(v) for v in zip(*points, strict=True)
    )


def world(point, transform):
    """4x4 affine transform on a 3D point, never silently mix project frames."""
    if (
        len(point) != 3
        or len(transform) != 4
        or any(len(r) != 4 for r in transform)
        or tuple(transform[3]) != (0, 0, 0, 1)
        or not all(math.isfinite(x) for r in transform for x in r)
    ):
        raise ValueError("expected finite affine transform")
    return tuple(sum(a * b for a, b in zip(row, (*point, 1), strict=True)) for row in transform[:3])


def clearance(
    first,
    second,
    *,
    minimum: float = 0.0,
    boxes_proven: bool = False,
    frame: str = "",
    other_frame: str = "",
) -> Check:
    start = perf_counter()
    if not frame or frame != other_frame or minimum < 0 or not math.isfinite(minimum):
        return result(
            "geometry/clearance", State.UNKNOWN, "unresolved frame or limit", minimum, start=start
        )
    a, b = first
    c, d = second
    if any(len(p) != 3 or not all(math.isfinite(x) for x in p) for p in [a, b, c, d]):
        raise ValueError("invalid box")
    gap = []
    for lo, hi, u, v in zip(a, b, c, d, strict=True):
        if lo >= hi or u >= v:
            raise ValueError("degenerate box")
        gap.append(max(lo - v, u - hi))
    distance = math.sqrt(sum(max(0, x) ** 2 for x in gap))
    if any(x >= 0 for x in gap) and distance >= minimum:
        return result("geometry/clearance", State.PASS, distance, minimum, start=start, unit="m")
    if not boxes_proven:
        return result(
            "geometry/clearance",
            State.UNKNOWN,
            "bounding-box candidate",
            minimum,
            start=start,
            unit="m",
            reason="solid confirmation needed",
        )
    return result(
        "geometry/clearance",
        State.FAIL,
        "solid overlap" if max(gap) < 0 else distance,
        minimum,
        start=start,
        unit="m",
        reason="exact orthogonal solids",
    )


def _ifc(data: bytes, *, mesh_limit: int = 8, requested=frozenset(), full=False):
    # Finish before the isolated process reaches its 25 s CPU / 30 s wall
    # ceilings. An incomplete survey still returns any paired evidence.
    until = perf_counter() + 22
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.placement as placement
    import ifcopenshell.util.unit as units

    text = data.decode("utf-8-sig")
    if (
        not text.lstrip().startswith("ISO-10303-21;")
        or not text.rstrip().endswith("END-ISO-10303-21;")
        or text.count("\n#") > 150000
    ):
        raise ValueError("malformed or excessive IFC")
    model = ifcopenshell.file.from_string(text)
    project = model.by_type("IfcProject")
    if len(project) != 1:
        raise ValueError("require one IfcProject")
    products = model.by_type("IfcElement")
    if len(products) > 30_000:
        raise ValueError("oversized product collection")
    check_identities(model, project[0], products)
    scale, basis = project_scale(project[0], lambda: units.calculate_unit_scale(model))
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    frames = []
    eligible = []
    missing = 0
    for obj in products:
        loc = obj.ObjectPlacement
        if loc is None or not loc.is_a("IfcLocalPlacement"):
            missing += 1
            continue
        matrix = placement.get_local_placement(loc)
        origin = world((0, 0, 0), matrix.tolist())
        if scale and len(frames) < 32:
            frames.append(
                {"guid": obj.GlobalId, "type": obj.is_a(), "origin_m": [v * scale for v in origin]}
            )
        if scale and obj.Representation:
            eligible.append(obj)
    report, solids = survey(
        settings, eligible, requested, scale=scale, limit=mesh_limit, full=full, until=until
    )
    return {
        "schema": model.schema,
        "products": len(products),
        "classes": dict(Counter(p.is_a() for p in products)),
        "length_scale_m": scale,
        "scale_basis": basis,
        "placement_unknown": missing,
        "origins": frames,
        **report,
    }, solids


def _dxf(data: bytes):
    import ezdxf
    import ezdxf.bbox
    from ezdxf import units

    text = data.decode("utf-8-sig").replace("\r\n", "\n")
    version, printed_unit = declarations(text)
    doc = ezdxf.read(io.StringIO(text))
    if doc.dxfversion != version:
        raise InvalidDrawing("native version differs from the printed version")
    msp = doc.modelspace()
    if len(msp) > 30000:
        raise ValueError("excessive model space")
    unit = int(doc.header.get("$INSUNITS", 0))
    if printed_unit != unit:
        raise InvalidDrawing("native insertion units differ from the printed code")
    scale = units.conversion_factor(unit, units.M) if unit else None
    if scale is not None and (scale <= 0 or not math.isfinite(scale)):
        raise InvalidDrawing("invalid length scale")
    box = ezdxf.bbox.extents(msp, fast=False)
    area = None
    if box.has_data and scale:
        area = [[v * scale for v in xyz] for xyz in (box.extmin, box.extmax)]
        if any(not math.isfinite(value) for point in area for value in point):
            raise InvalidDrawing("world extents are not finite")
    outlines = []
    for e in msp:
        if e.dxftype() == "LWPOLYLINE":
            outlines.append(
                dict(handle=e.dxf.handle, layer=e.dxf.layer, vertices=len(e), closed=e.closed)
            )
            if len(outlines) >= 32:
                break
    return (
        {
            "schema": doc.dxfversion,
            "products": len(msp),
            "classes": dict(Counter(e.dxftype() for e in msp)),
            "length_scale_m": scale,
            "extents_m": area,
            "layers": [layer.dxf.name for layer in doc.layers][:80],
            "outline_sample": outlines,
        },
        doc,
        text,
    )


def model_report(
    path: str,
    raw: bytes,
    *,
    schema: str = "",
    classes: tuple[str, ...] = (),
    require_mesh: bool = False,
    clearances: list[dict] | None = None,
    setbacks: list[dict] | None = None,
) -> tuple[dict, list[Check]]:
    start = perf_counter()
    k = "cad/" + path
    meta = {"outputs": (path,), "start": start}
    if not raw or len(raw) > MAX_BYTES:
        return {}, [result(k, State.UNKNOWN, "missing or oversized", "bounded file", **meta)]
    ext = PurePosixPath(path).suffix.lower()
    if ext not in {".ifc", ".dxf"}:
        return {}, [
            result(
                k,
                State.NA
                if clearances is None and setbacks is None and not require_mesh
                else State.UNKNOWN,
                ext,
                "IFC or DXF",
                **meta,
            )
        ]
    try:
        pairs = selection(clearances)
    except ValueError as exc:
        return {}, [result(k + "/clearance", State.UNKNOWN, str(exc), "valid pairs", **meta)]
    try:
        footprints = site.selection(setbacks)
        if footprints and ext != ".dxf":
            raise ValueError("setbacks require model-space DXF outlines")
    except ValueError as exc:
        return {}, [result(k + "/setback", State.UNKNOWN, str(exc), "valid DXF outlines", **meta)]
    try:
        requested = {guid for pair in pairs for guid in (pair.first, pair.second)}
        if ext == ".ifc":
            if type(require_mesh) is not bool:
                raise ValueError("require_mesh must be boolean")
            data, solids = _ifc(raw, requested=requested, full=require_mesh)
        else:
            data, drawing, text = _dxf(raw)
            solids = {}
    except InvalidDrawing as exc:
        return {}, [
            result(
                k + "/records",
                State.FAIL,
                str(exc),
                "consistent DXF records and finite geometry",
                **meta,
            )
        ]
    except InvalidIFC as exc:
        return {}, [
            result(k + "/identity", State.FAIL, str(exc), "unambiguous IFC elements and units", **meta)
        ]
    except ImportError:
        return {}, [result(k, State.UNKNOWN, "parser unavailable", ext, **meta)]
    except Exception as exc:
        state = (
            State.UNKNOWN
            if isinstance(exc, (RecursionError, UnicodeError)) or "excessive" in str(exc)
            else State.FAIL
        )
        return {}, [result(k, state, type(exc).__name__, "parseable geometry", **meta)]
    checks = [
        compare(
            k + "/schema",
            data["schema"] == schema if schema else bool(data["schema"]),
            data["schema"],
            schema or "parsed",
            **meta,
        ),
        compare(k + "/objects", data["products"] > 0, data["products"], ">0", **meta),
        compare(
            k + "/units",
            True if data["length_scale_m"] else None,
            data["length_scale_m"],
            "metres per unit",
            reason=data.get("scale_basis", ""),
            **meta,
        ),
    ]
    if classes:
        checks.append(
            compare(
                k + "/classes",
                all(data["classes"].get(name, 0) > 0 for name in classes),
                data["classes"],
                classes,
                **meta,
            )
        )
    if ext == ".ifc":
        checks.append(
            compare(
                k + "/placements",
                True if data["products"] and not data["placement_unknown"] else None,
                data["placement_unknown"],
                "no unresolved placements",
                **meta,
            )
        )
        if require_mesh:
            checks.append(
                compare(
                    k + "/mesh",
                    True if data["products"] and data["products"] == data["mesh_read"] else None,
                    data["mesh_read"],
                    data["products"],
                    reason="Time limit reached during full mesh review."
                    if data["mesh_interrupted"]
                    else "Count of products with finite, nondegenerate triangle meshes. Does not establish a closed solid.",
                    **meta,
                )
            )
    else:
        if data["extents_m"] is None:
            checks.append(
                result(
                    k + "/extents", State.UNKNOWN, "no resolved extents", "world coordinates", **meta
                )
            )
        if require_mesh:
            checks.append(result(k + "/mesh", State.UNKNOWN, "DXF extents", "confirmed mesh", **meta))
        if footprints:
            checks.extend(site.evaluate(path, text, drawing, footprints, start))
    if pairs:
        data["confirmed_prisms"] = sorted(solids)
        checks.extend(evaluate(path, pairs, solids, start))
    return data, checks


def inspect_model(path: str, raw: bytes) -> list[Check]:
    return model_report(path, raw)[1]
