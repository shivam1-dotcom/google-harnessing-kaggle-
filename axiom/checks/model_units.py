"""Establish a usable project length and unique geometric identities before meshing."""

import math
import re

# Keep this conversion independent of the geometry kernel's prefix lookup.
POWERS = {
    "EXA": 18,
    "PETA": 15,
    "TERA": 12,
    "GIGA": 9,
    "MEGA": 6,
    "KILO": 3,
    "HECTO": 2,
    "DECA": 1,
    None: 0,
    "DECI": -1,
    "CENTI": -2,
    "MILLI": -3,
    "MICRO": -6,
    "NANO": -9,
    "PICO": -12,
    "FEMTO": -15,
    "ATTO": -18,
}
GUID = re.compile(r"[0-3][A-Za-z0-9_$]{21}")
MEASURES = frozenset(
    (
        "IfcLengthMeasure",
        "IfcPositiveLengthMeasure",
        "IfcNonNegativeLengthMeasure",
        "IfcReal",
        "IfcInteger",
        "IfcNumericMeasure",
    )
)


class InvalidIFC(ValueError):
    """A contradiction in the declarations used for this geometry."""


def check_identities(model, project, products):
    """A product reference must not silently alias a project, element or relation."""
    selected = set()
    for obj in (project, *products):
        key = obj.GlobalId
        if not key or not GUID.fullmatch(key) or key in selected:
            raise InvalidIFC("missing, malformed or repeated project or product GUID")
        selected.add(key)
    for obj in model.by_type("IfcRoot"):
        if not obj.is_a("IfcElement") and not obj.is_a("IfcProject") and obj.GlobalId in selected:
            raise InvalidIFC("ambiguous project or product GUID")


def positive(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
        raise InvalidIFC("length conversion must be finite and positive")
    return value


def project_scale(project, kernel_scale):
    """Trace the active assignment to metres before calling an unbounded native lookup.

    A missing assignment or a project-specific measure without a conversion is
    unresolved. Names like 'feet' cannot replace a quantitative conversion.
    """
    assignment = project.UnitsInContext
    candidates = [
        unit
        for unit in (assignment.Units or () if assignment else ())
        if unit is not None and getattr(unit, "UnitType", None) == "LENGTHUNIT"
    ]
    if not candidates:
        return None, "no project length assignment"
    if len(candidates) != 1:
        raise InvalidIFC("multiple project length units")
    value = 1.0
    seen = set()
    unit = candidates[0]
    while unit is not None:
        if unit.id() in seen:
            raise InvalidIFC("cyclic length conversion")
        if len(seen) >= 32:
            return None, "length conversion exceeds the review limit"
        seen.add(unit.id())
        if getattr(unit, "UnitType", None) != "LENGTHUNIT":
            raise InvalidIFC("conversion uses a non-length unit")
        if unit.is_a("IfcSIUnit"):
            if unit.Name != "METRE":
                raise InvalidIFC("SI length must be based on metres")
            if unit.Prefix not in POWERS:
                return None, "unsupported length prefix"
            value = positive(value * 10.0 ** POWERS[unit.Prefix])
            observed = positive(kernel_scale())
            if not math.isclose(value, observed, rel_tol=1e-12, abs_tol=0):
                return None, "parser and project length scales disagree"
            return value, "checked SI scale" if len(seen) == 1 else "checked conversion to SI"
        if not unit.is_a("IfcConversionBasedUnit"):
            return None, "no quantitative length conversion"
        if getattr(unit, "ConversionOffset", 0) != 0:
            return None, "length offset unsupported"
        if not unit.Dimensions or tuple(unit.Dimensions) != (1, 0, 0, 0, 0, 0, 0):
            raise InvalidIFC("length conversion has inconsistent dimensions")
        factor = unit.ConversionFactor
        if not factor or factor.ValueComponent is None:
            return None, "incomplete length conversion"
        measure = factor.ValueComponent
        if measure.is_a() not in MEASURES:
            raise InvalidIFC("length conversion uses an incompatible measure")
        value = positive(value * positive(measure.wrappedValue))
        unit = factor.UnitComponent
    return None, "missing base unit"
