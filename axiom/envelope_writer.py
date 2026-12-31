"""Native envelope authoring. Executed in the bounded parser process only."""

from __future__ import annotations

import base64
import hashlib
import io
import math
from pathlib import PurePosixPath

from .envelopes import LIMIT, Envelope, identity


def plan(items: tuple[Envelope, ...]) -> bytes:
    import ezdxf
    from ezdxf import units, zoom

    doc = ezdxf.new("R2010", units=units.M)
    doc.header["$MEASUREMENT"] = 1
    area = doc.modelspace()
    palette = (5, 3, 1, 6, 4, 30, 150, 94)
    for i, item in enumerate(items):
        doc.layers.add(item.tag, color=palette[i % len(palette)])
        turn = math.radians(item.yaw)
        x = complex(item.x, item.y)
        step = complex(math.cos(turn), math.sin(turn))
        corners = []
        for a, b in [(-1, -1), (1, -1), (1, 1), (-1, 1)]:
            p = x + step * complex(a * item.dx / 2, b * item.dy / 2)
            corners.append((p.real, p.imag))
        area.add_lwpolyline(corners, close=True, dxfattribs={"layer": item.tag})
    zoom.extents(area, factor=1.08)
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode("ascii")


def solid(path: str, items: tuple[Envelope, ...]) -> bytes:
    import ifcopenshell
    from ifcopenshell.guid import compress

    doc = ifcopenshell.file(schema="IFC4")
    # Never pass a local directory or author identity to the file header.
    doc.header.file_name.name = PurePosixPath(path).name
    doc.header.file_name.author = ("AxiomForge X",)
    doc.header.file_name.organization = ("",)
    doc.header.file_name.authorization = ""
    create = doc.create_entity

    def gid(key):
        return compress(identity(path, key))

    def place(x=0.0, y=0.0, z=0.0, turn=0.0):
        theta = math.radians(turn)
        return create(
            "IfcAxis2Placement3D",
            Location=create("IfcCartesianPoint", Coordinates=(x, y, z)),
            Axis=create("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)),
            RefDirection=create(
                "IfcDirection", DirectionRatios=(math.cos(theta), math.sin(theta), 0.0)
            ),
        )

    context = create(
        "IfcGeometricRepresentationContext",
        ContextType="Model",
        CoordinateSpaceDimension=3,
        Precision=1e-7,
        WorldCoordinateSystem=place(),
    )
    metre = create("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    project = create(
        "IfcProject",
        GlobalId=gid("_project"),
        Name="Spatial envelopes",
        RepresentationContexts=[context],
        UnitsInContext=create("IfcUnitAssignment", Units=[metre]),
    )
    site_origin = create("IfcLocalPlacement", RelativePlacement=place())
    site = create(
        "IfcSite",
        GlobalId=gid("_site"),
        Name="Local frame",
        ObjectPlacement=site_origin,
        CompositionType="ELEMENT",
    )
    create(
        "IfcRelAggregates", GlobalId=gid("_aggregate"), RelatingObject=project, RelatedObjects=[site]
    )
    products = []
    for item in items:
        frame = create(
            "IfcLocalPlacement",
            PlacementRelTo=site_origin,
            RelativePlacement=place(item.x, item.y, item.z, item.yaw),
        )
        rect = create("IfcRectangleProfileDef", ProfileType="AREA", XDim=item.dx, YDim=item.dy)
        prism = create(
            "IfcExtrudedAreaSolid",
            SweptArea=rect,
            Position=place(),
            Depth=item.dz,
            ExtrudedDirection=create("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)),
        )
        rep = create(
            "IfcShapeRepresentation",
            ContextOfItems=context,
            RepresentationIdentifier="Body",
            RepresentationType="SweptSolid",
            Items=[prism],
        )
        products.append(
            create(
                "IfcBuildingElementProxy",
                GlobalId=gid(item.tag),
                Name=item.tag,
                Tag=item.tag,
                ObjectType="Rectangular envelope",
                PredefinedType="USERDEFINED",
                ObjectPlacement=frame,
                Representation=create("IfcProductDefinitionShape", Representations=[rep]),
            )
        )
    create(
        "IfcRelContainedInSpatialStructure",
        GlobalId=gid("_containment"),
        RelatedElements=products,
        RelatingStructure=site,
    )
    return doc.to_string().encode("ascii")


def build(path: str, items: list[dict]) -> dict:
    from .checks.envelope_geometry import inspect

    extension = PurePosixPath(path).suffix.lower()
    if extension not in {".ifc", ".dxf"} or not 1 <= len(items) <= LIMIT:
        raise ValueError("unsupported geometry request")
    shapes = tuple(Envelope(**v) for v in items)
    raw = solid(path, shapes) if extension == ".ifc" else plan(shapes)
    if not 0 < len(raw) <= 2_000_000:
        raise ValueError("unbounded geometry")
    observed = inspect(path, raw)
    return dict(
        file=base64.b64encode(raw).decode(),
        observed=observed,
        reviewed_sha256=hashlib.sha256(raw).hexdigest(),
    )
