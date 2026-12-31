"""The small calculator reuses actual source graph leaves, never guessed numbers."""

import json

import pytest

from axiom.evidence import expression
from axiom.forms import prepare
from axiom.symbols import choices
from tests.memory import project

INSTRUCTION = """Read stock.csv.
Write estimates.csv as one data row for NK2:
ID,Area (m2),Mass [kg]
"""
RAW = b"""id,dimension,value,unit,revision,status
NK2,Width,4,cm,C2,approved
NK2,Height,30,mm,C2,approved
NK8,Width,700,cm,C1,approved
NK2,Basis weight,300,kg/m2,C2,approved
"""


async def ready(raw=RAW, instruction=INSTRUCTION):
    p, m = project({"/app/stock.csv": raw}, instruction)
    f = await prepare(p.io, p.budget)
    assert f
    return p, m, f


@pytest.mark.asyncio
async def test_bound_names_and_separate_evidence_survive_source_audit():
    p, m, f = await ready()
    view = json.dumps(f.preview())
    assert {"width", "height", "basis_weight"} == set(f.symbols)
    assert "NK8" not in view and "NK2" in view and "stock.csv" in view and "C2" in view
    assert len(f.catalog) == 4
    data = f.compile({"area": "height * width", "mass": "basis_weight * area"})
    args = data["inputs"]
    assert len(args) == 3
    assert all(row["sources"][0]["match"]["id"] == "NK2" for row in args)
    assert all(
        set(expression(c["expression"])[1]) <= set(f.inputs) | {"area"} for c in data["calculations"]
    )
    p.plan(**data)
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert not p.report()["unresolved"]
    assert m.files["/app/stock.csv"] == RAW
    assert m.files["/app/estimates.csv"].decode().splitlines()[-1] == "NK2,0.0012,0.36"


@pytest.mark.parametrize(
    "bad",
    [
        "height + width",
        "z**2",
        "height.__class__",
        "height.value()",
        "width * globals()",
        "width/0",
        "2",
        "widthx",
        "width*height*1000",
        "height * __import__('os')",
        "height*width + 1",
        "height * width[0]",
        "height * width.value.real",
        "height * width**80",
        "width * height * None",
    ],
)
@pytest.mark.asyncio
async def test_aliases_do_not_enable_code_unknown_inputs_or_impossible_methods(bad):
    p, m, f = await ready()
    with pytest.raises((ValueError, ArithmeticError)):
        p.plan(**f.compile({"area": bad, "mass": "basis_weight * area"}))
    assert m.files == {"/app/stock.csv": RAW} and not m.promoted


@pytest.mark.asyncio
async def test_identifier_collisions_cannot_retarget_dependencies():
    raw = RAW.replace(b"Width", b"Mass").replace(b"Height", b"v3").replace(b"Basis weight", b"class")
    _, _, f = await ready(raw)
    assert len(f.symbols) == 3
    assert not set(f.symbols).intersection({"mass", "class", "v3", "area"})
    assert len(set(f.symbols.values())) == 3
    for name in f.symbols:
        assert expression(name)[1] == (name,)


@pytest.mark.asyncio
async def test_alternate_column_labels_remain_distinct():
    p, _, form = await ready(
        b"id,field,value,unit\nNK2,dim a,2,m\nNK2,dim-a,1.75,m\n",
        INSTRUCTION.replace(",Mass [kg]", ""),
    )
    assert len(form.symbols) == 2
    s, t = form.symbols
    p.plan(**form.compile({"area": f"{s}*{t}"}))
    assert p.facts["area"].value == 3.5


@pytest.mark.asyncio
async def test_applicable_aliases_cannot_access_another_part_by_position():
    p, m, f = await ready()
    (alien,) = [k for k, meta in f.catalog.items() if meta["match"]["id"] == "NK8"]
    with pytest.raises(ValueError):
        p.plan(**f.compile({"area": f"height*{alien}", "mass": "area * basis_weight"}))
    assert not m.promoted


@pytest.mark.asyncio
async def test_unmatched_requested_id_routes_to_general_worker():
    p, m = project({"/app/stock.csv": RAW}, INSTRUCTION.replace("NK2", "NA21"))
    assert await prepare(p.io, p.budget) is None
    assert not m.promoted


def test_units_only_suggest_terms_not_factors_values_or_verdicts():
    assert choices({"q": "kN/m", "x": "mm"}, "N") == ["q*x"]
    assert choices({"dt": "min", "s": "km"}, "m/s") == ["s/dt"]
    assert choices({"s": "m", "mass": "kg"}, "s") == []
    assert choices({"w": "m", "v": "m/s", "h": "m"}, "m3/h") == ["w*v*h"]
    assert choices({"efficiency": "%", "area": "m2"}, "m2") == ["area"]
    assert choices({f"q{i}": "m" for i in range(32)}, "m2") == []


@pytest.mark.asyncio
async def test_visible_example_omits_other_entities_and_never_fills_in_coefficients():
    _, _, f = await ready()
    desc = f.schema["function"]["parameters"]["properties"]
    assert (
        "height*width" in desc["area"]["description"] or "width*height" in desc["area"]["description"]
    )
    assert "area" in desc["mass"]["description"] and "basis_weight" in desc["mass"]["description"]
    assert "300" not in str(desc) and "0.36" not in str(desc)


@pytest.mark.asyncio
async def test_symbol_view_keeps_units_evidence_and_access_to_source_values():
    p, m, f = await ready()
    view = f.preview()
    width = view["symbols"]["width"]
    assert width["unit"] == "m"
    assert width["issues"] == ["C2"] and width["sources"] == ["/app/stock.csv"]
    assert "0.04" not in str(view) and "300" not in str(view)
    assert f.inputs[f.symbols["width"]]["value"] == "0.04"
    assert f.inputs[f.symbols["basis_weight"]]["value"] == "300"
    assert m.files["/app/stock.csv"] == await p.io.read("/app/stock.csv")
    assert not m.promoted
