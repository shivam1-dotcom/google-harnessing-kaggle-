"""Model units are an evidence path, independent of the native shape engine."""

from types import SimpleNamespace

import pytest

from axiom.checks import State
from axiom.checks.geometry import model_report
from axiom.checks.model_units import InvalidIFC, project_scale
from axiom.project import complete
from tests.prisms import pair_file


class Entity(SimpleNamespace):
    def id(self):
        return id(self)

    def is_a(self, name=None):
        return self.name if name is None else self.name == name


def base():
    return Entity(name="IfcSIUnit", Name="METRE", Prefix=None, UnitType="LENGTHUNIT")


def conversion(parent, amount=0.3048):
    v = Entity(name="IfcReal", wrappedValue=amount)
    return Entity(
        name="IfcConversionBasedUnit",
        UnitType="LENGTHUNIT",
        Dimensions=(1, 0, 0, 0, 0, 0, 0),
        ConversionFactor=Entity(UnitComponent=parent, ValueComponent=v),
    )


def project(*units):
    return Entity(UnitsInContext=Entity(Units=units))


def forbidden():
    raise AssertionError("native scale lookup ran without an unambiguous base")


def test_cycle_and_depth_are_resolved_before_any_native_helper():
    o = conversion(base())
    o.ConversionFactor.UnitComponent = conversion(o)
    with pytest.raises(InvalidIFC, match="cyclic"):
        project_scale(project(o), forbidden)
    x = base()
    for _ in range(64):
        x = conversion(x, 1.0)
    assert project_scale(project(x), forbidden)[0] is None


@pytest.mark.parametrize("factor", [0, -1, None, True, float("inf"), float("nan"), "2"])
def test_unsupported_conversion_factor(factor):
    with pytest.raises(InvalidIFC):
        project_scale(project(conversion(base(), factor)), forbidden)


def test_conversion_chain_and_independent_disagreement():
    inch = conversion(conversion(base()), 1 / 12)
    assert project_scale(project(inch), lambda: 0.0254)[0] == pytest.approx(0.0254)
    assert project_scale(project(inch), lambda: 0.3048)[0] is None
    inch.ConversionOffset = 0.5
    assert project_scale(project(inch), forbidden)[0] is None
    inch.ConversionOffset = 0.0
    inch.ConversionFactor.UnitComponent = None
    assert project_scale(project(inch), forbidden)[0] is None


@pytest.mark.parametrize(
    "invalid", ["symbol", "two", "copy", "alias", "id", "factor", "dimension", "value"]
)
def test_bad_unit_or_reference_prevents_geometry(monkeypatch, invalid):
    import ifcopenshell as lib
    import ifcopenshell.geom
    from ifcopenshell.api import unit

    raw, pair = pair_file(angle=31.0)
    m = lib.file.from_string(raw.decode())
    project = m.by_type("IfcProject")[0]
    (u,) = project.UnitsInContext.Units
    if invalid == "two":
        project.UnitsInContext.Units = (u, unit.add_si_unit(m, unit_type="LENGTHUNIT"))
    elif invalid == "copy":
        project.UnitsInContext.Units = (u, u)
    elif invalid == "symbol":
        u.Name = "SQUARE_METRE"
    elif invalid == "alias":
        project.GlobalId = pair["first"]
    elif invalid == "id":
        m.by_type("IfcWall")[1].GlobalId = "4" + pair["second"][1:]
    else:
        f = unit.add_conversion_based_unit(m, name="foot")
        project.UnitsInContext.Units = (f,)
        if invalid == "factor":
            f.ConversionFactor.UnitComponent = unit.add_si_unit(m, unit_type="AREAUNIT")
        elif invalid == "dimension":
            f.Dimensions.TimeExponent = 1
        else:
            f.ConversionFactor.ValueComponent = m.createIfcVolumeMeasure(0.3048)
    attempted = []
    monkeypatch.setattr(ifcopenshell.geom, "create_shape", lambda *args: attempted.append(True))
    data, checks = model_report(
        "drawing.ifc", m.to_string().encode(), require_mesh=True, clearances=[dict(pair, minimum_m=0.2)]
    )
    assert not attempted and not data and not complete(checks)
    assert checks[0].state == State.FAIL and "identity" in checks[0].key


@pytest.mark.parametrize("name", ["foot", "inch"])
def test_nonmetric_project_and_detached_unit(name):
    import ifcopenshell as lib
    from ifcopenshell.api import unit

    raw, pair = pair_file(angle=37, metric=None)
    m = lib.file.from_string(raw.decode())
    assign = m.by_type("IfcProject")[0].UnitsInContext
    m.createIfcUnitAssignment(assign.Units)
    assign.Units = [unit.add_conversion_based_unit(m, name=name)]
    scale = 0.3048 if name == "foot" else 0.0254
    data, checks = model_report(
        "drawing.ifc",
        m.to_string().encode(),
        require_mesh=True,
        clearances=[dict(pair, minimum_m=0.7 * scale)],
    )
    assert complete(checks)
    assert data["length_scale_m"] == pytest.approx(scale)
    assert float(checks[-1].observed) == pytest.approx(0.75 * scale, abs=1e-7)
