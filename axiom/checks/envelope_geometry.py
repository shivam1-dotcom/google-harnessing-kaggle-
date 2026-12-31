"""Measure only the native geometry. This reader has no expected coordinates."""

from __future__ import annotations

import io
import math
from pathlib import PurePosixPath

from .drawing import declarations
from .meshes import triangulation
from .model_units import check_identities, project_scale
from .solids import extract


def inspect_plan(text: str) -> dict:
    import ezdxf

    version, code = declarations(text)
    drawing = ezdxf.read(io.StringIO(text))
    active = drawing.modelspace()
    if not (
        drawing.dxfversion == version == "AC1024"
        and code == drawing.units == 6
        and 1 <= len(active) <= 24
    ):
        raise ValueError("unexpected plan format, units or number of footprints")
    inspected = {}
    for entity in active:
        name = entity.dxf.layer
        layer = drawing.layers.get(name)
        if (
            name in inspected
            or entity.dxftype() != "LWPOLYLINE"
            or not entity.closed
            or len(entity) != 4
            or entity.has_arc
            or entity.has_width
            or entity.dxf.elevation
            or entity.dxf.thickness
            or entity.dxf.invisible
            or tuple(entity.dxf.extrusion) != (0, 0, 1)
            or layer.is_off()
            or layer.is_frozen()
            or not layer.dxf.plot
        ):
            raise ValueError("expected one visible, straight-sided footprint per layer")
        corners = [(float(x), float(y)) for x, y in entity.get_points("xy")]
        if not all(math.isfinite(c) for p in corners for c in p):
            raise ValueError("nonfinite DXF vertex")
        inspected[name] = dict(base=corners)
    return dict(schema=version, scale=1.0, objects=inspected)


def inspect_model(text: str) -> dict:
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.placement as placement
    import ifcopenshell.util.unit as units
    from ifcopenshell.guid import expand

    if not text.startswith("ISO-10303-21;") or not text.rstrip().endswith("END-ISO-10303-21;"):
        raise ValueError("incomplete STEP file")
    model = ifcopenshell.file.from_string(text)
    (project,) = model.by_type("IfcProject")
    (site,) = model.by_type("IfcSite")
    (context,) = project.RepresentationContexts
    devices = model.by_type("IfcElement")
    (assembly,) = model.by_type("IfcRelAggregates")
    (membership,) = model.by_type("IfcRelContainedInSpatialStructure")
    if not (
        model.schema == "IFC4"
        and 1 <= len(devices) <= 24
        and set(model.by_type("IfcProduct")) == {site, *devices}
        and assembly.RelatingObject == project
        and list(assembly.RelatedObjects) == [site]
        and membership.RelatingStructure == site
        and set(membership.RelatedElements) == set(devices)
        and len(membership.RelatedElements) == len(devices)
        and context.ContextType == "Model"
        and context.CoordinateSpaceDimension == 3
        and context.Precision == 1e-7
        and not model.by_type("IfcCoordinateOperation")
    ):
        raise ValueError("unexpected IFC assembly, precision or frame")
    unit_frame = [[float(i == j) for j in range(4)] for i in range(4)]
    if (
        placement.get_axis2placement(context.WorldCoordinateSystem).tolist() != unit_frame
        or not site.ObjectPlacement
        or placement.get_local_placement(site.ObjectPlacement).tolist() != unit_frame
    ):
        raise ValueError("undeclared model-to-project transformation")
    check_identities(model, project, devices)
    scale, _ = project_scale(project, lambda: units.calculate_unit_scale(model))
    if scale != 1.0:
        raise ValueError("expected explicit metres")
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    inspected = {}
    for obj in devices:
        if (
            obj.is_a() != "IfcBuildingElementProxy"
            or obj.PredefinedType != "USERDEFINED"
            or obj.ObjectType != "Rectangular envelope"
            or not obj.Tag
            or obj.Name != obj.Tag
            or obj.Tag in inspected
            or not obj.ObjectPlacement
            or not obj.ObjectPlacement.is_a("IfcLocalPlacement")
            or obj.ObjectPlacement.PlacementRelTo != site.ObjectPlacement
            or not obj.Representation
            or len(obj.Representation.Representations) != 1
        ):
            raise ValueError("unresolved proxy placement or identity")
        frame = placement.get_local_placement(obj.ObjectPlacement)
        shape = ifcopenshell.geom.create_shape(settings, obj)
        _, _, points, faces = triangulation(shape.geometry)
        prism = extract(obj, scale, tuple(points.ravel().tolist()), tuple(faces.ravel().tolist()))
        if prism.frame != context.id() or frame[:3, 2].tolist() != [0.0, 0.0, 1.0]:
            raise ValueError("unexpected IFC body frame")
        inspected[obj.Tag] = dict(
            base=prism.corners,
            low=prism.low,
            high=prism.high,
            origin=frame[:3, 3].tolist(),
            x_axis=frame[:3, 0].tolist(),
            uuid=expand(obj.GlobalId),
        )
    return dict(schema=model.schema, scale=scale, objects=inspected)


def inspect(path: str, raw: bytes) -> dict:
    if not 0 < len(raw) <= 2_000_000:
        raise ValueError("unsupported file size")
    ext = PurePosixPath(path).suffix.lower()
    text = raw.decode("ascii").replace("\r\n", "\n")
    if ext == ".dxf":
        return inspect_plan(text)
    if ext == ".ifc":
        return inspect_model(text)
    raise ValueError("expected IFC or DXF")
