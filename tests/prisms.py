"""Original, analytically positioned IFC fixtures for selected clearance checks."""

from __future__ import annotations

import math

import numpy as np
from ifcopenshell.api import context, geometry, project, root, unit

LENGTH, THICKNESS, HEIGHT = 8.0, 0.25, 2.5


def parallel_distance(x, y, z):
    """Known local-axis clearance, before either object is rotated into the project."""
    return math.hypot(max(abs(x) - LENGTH, 0), max(abs(y) - THICKNESS, 0), max(abs(z) - HEIGHT, 0))


def pair_file(
    offset=(0, 1, 0),
    angle=0,
    *,
    spin=0,
    zero=(0, 0, 0),
    metric="MILLI",
    prefix=0,
    modification="",
    other=(LENGTH, THICKNESS, HEIGHT),
):
    m = project.create_file(version="IFC4")
    root.create_entity(m, ifc_class="IfcProject", name="Local fixture")
    unit.assign_unit(m, units=[unit.add_si_unit(m, unit_type="LENGTHUNIT", prefix=metric)])
    base = context.add_context(m, context_type="Model")
    body = context.add_context(
        m, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=base
    )

    def rotation(deg):
        a = math.radians(deg)
        c, s = math.cos(a), math.sin(a)
        return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=float)

    def install(name, position, turn, dims, selected=body):
        obj = root.create_entity(m, ifc_class="IfcWall", name=name)
        span, width, height = dims
        rep = geometry.add_wall_representation(
            m, context=selected, length=span, height=height, thickness=width
        )
        geometry.assign_representation(m, product=obj, representation=rep)
        matrix = np.eye(4)
        matrix[:3, :3] = rotation(turn)
        matrix[:3, 3] = np.array(zero, dtype=float) + rotation(angle) @ position
        geometry.edit_object_placement(m, product=obj, matrix=matrix)
        return obj

    dims = (LENGTH, THICKNESS, HEIGHT)
    for i in range(prefix):
        install(f"Other {i}", (10 + 12 * i, 0, 0), angle, dims)
    a = install("West", (0, 0, 0), angle, dims)
    b = install("East", offset, angle + spin, other)
    rep = b.Representation.Representations[0]
    extrusion = rep.Items[0]
    if modification == "hole":
        cut = root.create_entity(m, ifc_class="IfcOpeningElement", name="Void")
        m.createIfcRelVoidsElement("2uZoARfST6AvAfuV0lqj6k", None, None, None, b, cut)
    elif modification == "triangular":
        points = extrusion.SweptArea.OuterCurve.Points
        pts = list(points.CoordList)
        points.CoordList = pts[:3] + [pts[0]]
    elif modification == "unplaced":
        b.ObjectPlacement = None
    elif modification == "duplicate":
        b.GlobalId = a.GlobalId
    elif modification == "project":
        m.by_type("IfcProject")[0].UnitsInContext = None
    elif modification == "scale":
        m.by_type("IfcSIUnit")[0].Prefix = None
    elif modification == "other frame":
        rep.ContextOfItems = context.add_context(m, context_type="Model")
    elif modification == "extra":
        rep.Items = (extrusion, extrusion)
    elif modification == "curved":
        extrusion.SweptArea = m.createIfcCircleProfileDef("AREA", None, None, 2.0)
    elif modification == "tilted":
        extrusion.ExtrudedDirection.DirectionRatios = (0.2, 0.0, 1.0)
    elif modification == "rectangular":
        # Centered rectangle in the same position as the original polygon.
        factor = 1000 if metric == "MILLI" else 1
        span, width, _ = other
        center = m.createIfcCartesianPoint((factor * span / 2, factor * width / 2))
        pos = m.createIfcAxis2Placement2D(center, None)
        extrusion.SweptArea = m.createIfcRectangleProfileDef(
            "AREA", None, pos, span * factor, width * factor
        )
    elif modification:
        raise ValueError("unsupported fixture")
    return m.to_string().encode(), dict(first=a.GlobalId, second=b.GlobalId)
