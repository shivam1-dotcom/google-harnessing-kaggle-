"""Round-trip, revise and perturb actual formula sheets through the same audit path."""

import io
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import openpyxl
import pytest

from axiom import render, worksheet
from axiom.checks import State
from axiom.forms import describe
from axiom.project import complete
from axiom.tools import catalog
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_forms import TEXT as STATIC

FILES = {
    "/app/survey.csv": b"tag,value,unit,revision,status,supersedes\n04,250,mm,A,approved,\n04,42,cm,B,approved,A\n",
    "/app/width.txt": b"width: 0.75 m\n",
}
BOOK = "/app/areas.xlsx"
NOTE = "/app/summary.md"
TASK = "Read survey.csv and width.txt. Use the approved revision. Create areas.xlsx with live formulas on sheet Area and write summary.md."
SHEET = "xl/worksheets/sheet1.xml"


def request():
    return dict(
        inputs=[
            dict(
                key="x",
                value=250,
                unit="mm",
                sources=[dict(path="survey.csv", field="value", match={"tag": "04"})],
            ),
            dict(key="y", value=0.75, unit="m", sources=[dict(path="width.txt", field="width")]),
        ],
        calculations=[
            dict(key="area", unit="m2", expression="x*y"),
            dict(key="adjusted", unit="mm2", expression="area*(1+0.125)"),
        ],
        outputs=[
            dict(
                path="areas.xlsx",
                sheet="Area",
                rows=[
                    ["Tag", "Length (mm)", "Width (m)", "Area (m2)", "Adjusted (mm2)"],
                    ["04", "{{x}}", "{{y}}", "{{area:formula}}", "{{adjusted:formula}}"],
                ],
            ),
            dict(path="summary.md", text="Adjusted {{adjusted}} {{adjusted:unit}}"),
        ],
    )


def setup(spec=None):
    p, m = project(FILES, TASK, "E")
    p.plan(**(spec or request()))
    return p, m


def rows(raw, *, cached):
    book = openpyxl.load_workbook(io.BytesIO(raw), data_only=cached)
    try:
        assert book.calculation.calcMode == "auto" and book.calculation.fullCalcOnLoad
        return list(book["Area"].values)
    finally:
        book.close()


@pytest.mark.asyncio
async def test_source_update_replaces_the_values_preserving_the_live_method():
    p, m = setup()
    await p.first_save()
    draft = p.saved[BOOK]
    assert rows(draft, cached=True)[1] == ("04", 250, 0.75, 0.1875, 210937.5)
    before = rows(draft, cached=False)[1][3:]
    assert all(v.startswith("=") for v in before) and "D2" in before[1]
    await p.audit()
    assert p.repairs == 1 and complete(p.checks)
    assert rows(p.saved[BOOK], cached=True)[1] == ("04", 420, 0.75, 0.315, 354375)
    assert rows(p.saved[BOOK], cached=False)[1][3:] == before
    assert p.saved[NOTE] == b"Adjusted 354375 mm2\n"
    assert all(m.files[k] == v for k, v in FILES.items())
    assert len([c for c in p.checks if "/formula/" in c.key]) == 2
    assert not complete(p.validate({**p.saved, BOOK: draft}))


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["(+x * y)", "-(x*(-y))", "x*y*1e-1*10", "y*(x/2+x/2)", "x**2*y/x"])
async def test_equivalent_methods_and_unprinted_subexpressions(method):
    spec = request()
    spec["calculations"][0]["expression"] = method
    for row in spec["outputs"][0]["rows"]:
        row.pop(3)
    p, _ = setup(spec)
    await p.first_save()
    await p.audit()
    assert p.repairs == 1 and complete(p.checks)
    assert rows(p.saved[BOOK], cached=True)[1][-1] == pytest.approx(354375)
    assert {"B2", "C2"} <= {k for k in ("B2", "C2") if k in rows(p.saved[BOOK], cached=False)[1][-1]}


def xml_change(raw, mode):
    dest = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as original, ZipFile(dest, "w") as out:
        for info in original.infolist():
            payload = original.read(info)
            if info.filename == SHEET and mode != "manual":
                root = ET.fromstring(payload)
                cells = {cell.get("r"): cell for cell in root.findall(".//{*}c")}
                target = cells["D2"]
                if mode == "stale":
                    target.find("{*}v").text = "0.315"
                elif mode == "missing":
                    target.remove(target.find("{*}v"))
                elif mode == "constant":
                    target.remove(target.find("{*}f"))
                elif mode == "formula":
                    target.find("{*}f").text = "0.1875"
                elif mode == "other":
                    target.find("{*}f").text = "'Other'!B2"
                elif mode == "hidden":
                    cells["B2"].append(ET.Element(target.find("{*}f").tag))
                    cells["B2"][-1].text = "250"
                elif mode == "text":
                    cells["B2"].set("t", "str")
                elif mode == "empty":
                    cells["B2"].remove(cells["B2"].find("{*}v"))
                elif mode == "unit":
                    cells["B1"].find(".//{*}t").text = "Length (m)"
                elif mode == "asset":
                    cells["A2"].find(".//{*}t").text = "4"
                else:
                    raise AssertionError(mode)
                payload = ET.tostring(root)
            if info.filename == "xl/workbook.xml" and mode == "manual":
                root = ET.fromstring(payload)
                root.find("{*}calcPr").set("calcMode", "manual")
                payload = ET.tostring(root)
            out.writestr(info, payload)
    return dest.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "stale",
        "missing",
        "constant",
        "formula",
        "other",
        "hidden",
        "text",
        "empty",
        "unit",
        "asset",
        "manual",
        "memo",
        "sheet",
    ],
)
async def test_damaged_output_prevents_repair_and_retains_all_saved_edits(mode):
    p, m = setup()
    await p.first_save()
    if mode == "memo":
        m.files[NOTE] = b"another editor\n"
    elif mode == "sheet":
        b = openpyxl.load_workbook(io.BytesIO(m.files[BOOK]))
        b.create_sheet("Second").sheet_state = "hidden"
        out = io.BytesIO()
        b.save(out)
        b.close()
        m.files[BOOK] = worksheet.cache_new(
            out.getvalue(), worksheet.obligations(p.specs[BOOK], p.facts)
        )
    else:
        m.files[BOOK] = xml_change(m.files[BOOK], mode)
    before = dict(m.files)
    await p.audit()
    assert not complete(p.checks)
    assert not p.repairs and m.files == before
    if mode in {"missing", "stale", "sheet", "manual"}:
        assert any(c.key.endswith("/cached") and c.state == State.FAIL for c in p.checks)
        # Keep testing the independent arithmetic. A conflicting D2 display
        # also makes both D2 and its dependent E2 uncertain as saved results.
        formulas = {c.key.split("!")[-1]: c for c in p.checks if "/formula/" in c.key}
        assert {k: c.observed for k, c in formulas.items()} == {"D2": "0.1875", "E2": "210937.5"}
        assert all(c.observed == c.expected for c in formulas.values())
        if mode == "stale":
            assert all(c.state == State.UNKNOWN and "cache" in c.reason for c in formulas.values())
        else:
            assert all(c.state == State.PASS for c in formulas.values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    [
        "{{x:fixed2}}",
        "{{x:2}}",
        "length {{x}}",
        "{{y}}",
        "123",
        "{{x:formula}}",
        "=B2",
        "={{x}}",
        "{{area}}",
        "{{area:formula}}",
        "{{bad:formula}}",
    ],
)
async def test_missing_ambiguous_or_substituted_sources_declined(field):
    spec = request()
    spec["outputs"][0]["rows"][1][1] = field
    p, m = project(FILES, TASK)
    with pytest.raises(ValueError):
        p.plan(**spec)
        await p.first_save()
    assert not p.saved and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    ["internal", "manual", "embedded", "rounded", "second", "memo", "cycle", "precision", "power"],
)
async def test_no_injection_ambiguous_methods_or_unstable_results(change):
    spec = request()
    output = spec["outputs"][0]
    r = output["rows"][1]
    if change == "internal":
        output["_links"] = {"D2": "=1"}
    if change == "manual":
        r[0] = "=1+2"
    if change == "embedded":
        r[-1] = "result {{adjusted:formula}}"
    if change == "rounded":
        r[3] = "{{area:fixed1}}"
    if change == "second":
        r[0] = "{{x}}"
    if change == "memo":
        spec["outputs"][1]["text"] = "{{area:formula}}"
    if change == "cycle":
        spec["calculations"][0]["expression"] = "adjusted"
    if change == "precision":
        spec["calculations"][0]["expression"] = "(x*1e18+x-x*1e18)*y"
    if change == "power":
        spec["calculations"][0]["expression"] = "x*y/(y**0)"
    p, m = project(FILES, TASK)
    with pytest.raises(ValueError):
        p.plan(**spec)
        await p.first_save()
    assert not m.promoted


def test_workbook_instruction_does_not_change_other_worker_catalogs():
    def desc(text):
        return next(
            t["function"]["description"]
            for t in catalog(text)
            if t["function"]["name"] == "linked_outputs"
        )

    prior = desc(STATIC)
    assert ":formula}}" in desc(TASK)
    assert desc(STATIC) == prior and ":formula}}" not in prior
    p, _ = project({}, STATIC)
    assert describe(p.io.contracts)
    p, _ = project({}, STATIC + " Use live formulas in the workbook.")
    assert not describe(p.io.contracts)
    with pytest.raises(ValueError):
        render.render({"path": "x.xlsx", "rows": [["=1"]]}, {})


@pytest.mark.asyncio
async def test_disk_and_controller_preserve_the_same_evidence():
    script = [[call("linked_outputs", request(), "calc")], "Files saved."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(FILES, TASK, model, real_storage=True)
        await ev.run(url)
    assert rows(ev.memory.files[BOOK], cached=True)[1] == ("04", 420, 0.75, 0.315, 354375)
    assert ev.memory.files[NOTE] == b"Adjusted 354375 mm2\n"
    assert all(ev.memory.files[k] == v for k, v in FILES.items())
