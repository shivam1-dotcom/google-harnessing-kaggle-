"""Preserve an original office form on the real linked calculation and repair path."""

import io
from zipfile import ZipFile

import openpyxl
import pytest
from openpyxl.styles import Font, PatternFill

from axiom.project import complete
from axiom.tools import catalog
from tests.memory import project
from tests.test_live_workbooks import BOOK, FILES, NOTE, request

ORIGINAL = "/app/blank.xlsx"
PAGE = "xl/worksheets/sheet2.xml"
SHEET = "Area"
BRIEF = (
    "Read survey.csv, width.txt and blank.xlsx. Use the approved revision. "
    "Write areas.xlsx as a copy of the supplied form with live formulas on sheet Area. "
    "Preserve the layout. Write summary.md."
)


def template(change=None):
    book = openpyxl.Workbook()
    other = book.active
    other.title = "Register"
    other["D9"] = "Do not alter"
    page = book.create_sheet(SHEET)
    page.merge_cells("A1:D1")
    page["A1"] = "Unit schedule"
    page["A1"].font = Font(bold=True, color="173855")
    page["A1"].fill = PatternFill("solid", fgColor="A0D0D0")
    page.column_dimensions["C"].width = 19
    page.freeze_panes = "A3"
    for i, title, amount, unit in [
        (5, "Length", 0.25, "m"),
        (6, "Width", 0.75, "m"),
        (8, "Area", "=$C$5*C6", "m2"),
        (9, "Allowances", "=C8*(1+0.125)", "m2"),
    ]:
        page[f"B{i}"] = title
        page[f"C{i}"] = amount
        page[f"C{i}"].number_format = "0.000000"
        page[f"D{i}"] = unit
    if change:
        change(book, page)
    data = io.BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def example():
    spec = request()
    spec["inputs"][0].update(unit="m", value=0.25)
    spec["calculations"][1].update(unit="m2")
    spec["outputs"][0] = dict(
        path="areas.xlsx",
        sheet=SHEET,
        template="blank.xlsx",
        bindings={"C5": "{{x}}", "C6": "{{y}}", "C8": "{{area:formula}}", "C9": "{{adjusted:formula}}"},
    )
    return spec


def build(arm="E", change=None):
    files = {**FILES, ORIGINAL: template(change)}
    p, m = project(files, BRIEF, arm)
    p.plan(**example())
    return p, m


def read(raw, cached=True, extra=()):
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=cached)
    try:
        assert wb.sheetnames == ["Register", SHEET, *extra]
        assert wb["Register"]["D9"].value == "Do not alter"
        page = wb[SHEET]
        assert page["A1"].font.bold and "A1:D1" in page.merged_cells
        assert page["A1"].fill.fgColor.rgb.endswith("A0D0D0")
        assert page.column_dimensions["C"].width == 19 and page.freeze_panes == "A3"
        return tuple(page[f"C{i}"].value for i in (5, 6, 8, 9))
    finally:
        wb.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
async def test_template_integration(arm):
    p, m = build(arm)
    original = m.files[ORIGINAL]
    await p.first_save()
    draft = p.saved[BOOK]
    assert read(draft) == (0.25, 0.75, 0.1875, 0.2109375)
    await p.audit()
    assert p.audit_complete and complete(p.checks)
    assert p.repairs == int(arm != "B")
    assert p.saved[BOOK] == m.files[BOOK] and m.files[ORIGINAL] == original
    assert read(p.saved[BOOK]) == ((0.42, 0.75, 0.315, 0.354375) if arm != "B" else read(draft))
    assert read(p.saved[BOOK], False)[2:] == ("=$C$5*C6", "=C8*(1+0.125)")
    assert p.saved[NOTE] == (b"Adjusted 0.2109375 m2\n" if arm == "B" else b"Adjusted 0.354375 m2\n")
    node = p.specs[BOOK]["_form"].identity
    assert p.graph.outputs(node) == (BOOK,)
    assert p.template_versions[ORIGINAL] == p.source_versions[ORIGINAL]
    with ZipFile(io.BytesIO(original)) as before, ZipFile(io.BytesIO(p.saved[BOOK])) as after:
        assert before.namelist() == after.namelist()
        for name in before.namelist():
            if name != PAGE:
                assert before.read(name) == after.read(name)


def test_catalog():
    def exposed(task):
        f = next(x["function"] for x in catalog(task) if x["function"]["name"] == "linked_outputs")
        return "bindings" in f["parameters"]["properties"]["outputs"]["items"]["properties"]

    assert not exposed("Write areas.xlsx with formulas.")
    assert exposed(BRIEF)
    assert not exposed("Write areas.xlsx with formulas.")


def change_parts(raw, location, edit):
    stream = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as source, ZipFile(stream, "w") as out:
        assert location in source.namelist()
        for item in source.infolist():
            data = source.read(item)
            if item.filename == location:
                altered = edit(data)
                assert altered != data
                data = altered
            out.writestr(item, data)
    return stream.getvalue()


def swap(raw, old, new, part=PAGE):
    return change_parts(raw, part, lambda data: data.replace(old, new, 1))


def with_bytes(raw, plan=None, task=BRIEF):
    p, m = project({**FILES, ORIGINAL: raw}, task, "E")
    p.plan(**(plan or example()))
    return p, m


@pytest.mark.parametrize(
    "instruction",
    [
        "Read a.xlsx and b.xlsx. Preserve the layout. Write notes.md.",
        "Read a.txt. Populate both x.xlsx and b.xlsx.",
        "Read a.xlsx. Copy a.xlsx.",
        "Read a.xlsx. Do not create b.xlsx. Preserve the form.",
        "Read form.xlsx. Do not write any files. Compare with b.xlsx.",
        "Read a.xlsx. Write b.xlsx.",
        "Read a.xlsx. Fill the template. Write b.csv.",
    ],
)
def test_no_irrelevant_menu(instruction):
    menu = next(
        x["function"] for x in catalog(instruction) if x["function"]["name"] == "linked_outputs"
    )
    assert "bindings" not in menu["parameters"]["properties"]["outputs"]["items"]["properties"]


@pytest.mark.parametrize(
    "edit",
    [
        {"template": "unlisted.xlsx"},
        {"template": "areas.xlsx"},
        {"template": "width.txt"},
        {"path": "blank.xlsx"},
        {"path": "alternate.xlsx"},
        {"path": "summary.md"},
        {"sheet": ""},
        {"rows": [["x"]]},
        {"_form": {}},
        {"text": "other"},
        {"members": []},
        {"bindings": {}},
        {"bindings": []},
        {"bindings": {"c5": "{{x}}"}},
        {"bindings": {"XFD10": "{{y}}"}},
        {"bindings": {"B0": "{{x}}"}},
        {"bindings": {"B5001": "{{x}}"}},
        {"bindings": {"$C$5": "{{x}}"}},
        {"bindings": {"Z4600": "{{x}}"}},
        {"bindings": {"B8": "{{x:fixed1}}"}},
        {"bindings": {"C5": "{{x:unit}}"}},
        {"bindings": {"C5": "{{x:revision}}"}},
        {"bindings": {"C6": "3"}},
        {"bindings": {"A1": "start {{x}}"}},
        {"bindings": {"C6": "{{x}}{{y}}"}},
        {"bindings": {"A5": "{{not_here}}"}},
        {"bindings": {"C6": "=1+2"}},
        {"bindings": {"C5": "{{area:formula}}"}},
        {"bindings": {"C5": "{{x:formula}}"}},
        {"bindings": {"C" + str(i): "{{x}}" for i in range(1, 130)}},
    ],
)
def test_bad_template_request_never_reaches_disk(edit):
    spec = example()
    spec["outputs"][0].update(edit)
    p, m = project(FILES, BRIEF, "E")
    with pytest.raises((ValueError, KeyError)):
        p.plan(**spec)
    assert not m.requests


def test_an_ad_hoc_source_added_later_is_not_an_original_form():
    p, m = project(FILES, BRIEF.replace("blank.xlsx", "a.xlsx"))
    p.io.contracts.sources.add(ORIGINAL)
    with pytest.raises(ValueError):
        p.plan(**example())
    assert not m.requests


def test_archive_may_not_implicit_copy_template():
    p, m = project(FILES, BRIEF)
    with pytest.raises(ValueError):
        p.plan(**example(), archive="a.zip")
    assert not m.requests


@pytest.mark.parametrize(
    "restriction",
    [
        "Never read other sheets.",
        "Do not open the Register sheet.",
        "Use only sheet Area.",
        "Sheet Register must not be read.",
        "Ignore hidden tabs.",
        "Do not write files.",
    ],
)
def test_respect_worksheet_access(restriction):
    p, m = project(FILES, BRIEF + " " + restriction)
    with pytest.raises(ValueError):
        p.plan(**example())
    assert not m.requests


def corrupt(kind, wb, s):
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    if kind == "hidden":
        s.sheet_state = "hidden"
    if kind == "row":
        s.row_dimensions[5].hidden = True
    if kind == "col":
        s.column_dimensions["C"].hidden = True
    if kind == "merged":
        s.merge_cells("C5:D5")
    if kind == "protected":
        s.protection.sheet = True
    if kind == "lock":
        wb.security.lockStructure = True
    if kind == "manual":
        wb.calculation.calcMode = "manual"
    if kind == "precision":
        wb.calculation.fullPrecision = False
    if kind == "cycle":
        wb.calculation.iterate = True
    if kind == "name":
        wb.defined_names.add(DefinedName("Other", attr_text="0"))
    if kind == "missing":
        del s["C6"]
    if kind == "date":
        s["C5"].number_format = "yyyy-mm-dd"
    if kind == "percent":
        s["C6"].number_format = "0%"
    if kind == "disguise":
        s["C5"].number_format = ";;;"
    if kind == "bad-type":
        s["C6"] = "Draft"
    if kind == "logical":
        s["C6"] = True
    if kind == "missing-formula":
        s["C9"] = 0.2109375
    if kind == "same-value":
        s["C8"] = "=C5*0.75"
    if kind == "absolute":
        s["C8"] = "=$C$6*C6"
    if kind == "swapped":
        s["C8"] = "=C6*C5"
    if kind == "other-formula":
        s["C10"] = "=C5*C6"
    if kind == "external":
        s["C8"] = "='Register'!C5*C6"
    if kind == "function":
        s["C8"] = "=PRODUCT(C5,C6)"
    if kind == "extra":
        wb["Register"]["A1"] = "=1+1"
    if kind == "link":
        s["C10"].hyperlink = "https://example.invalid/"
    if kind == "groups":
        s["A5001"] = 7
    if kind == "sparse":
        s["AA2200"] = 3
    if kind == "validation":
        d = DataValidation(type="whole", operator="greaterThan", formula1=10)
        s.add_data_validation(d)
        d.add(s["C5"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "issue",
    [
        "hidden",
        "row",
        "col",
        "merged",
        "protected",
        "lock",
        "manual",
        "precision",
        "cycle",
        "name",
        "missing",
        "date",
        "percent",
        "disguise",
        "bad-type",
        "logical",
        "missing-formula",
        "same-value",
        "absolute",
        "swapped",
        "other-formula",
        "external",
        "function",
        "extra",
        "link",
        "groups",
        "sparse",
        "validation",
    ],
)
async def test_unsupported_form_holds_before_initial_save(issue):
    p, m = build(change=lambda wb, s: corrupt(issue, wb, s))
    original = m.files.copy()
    with pytest.raises(ValueError):
        await p.first_save()
    assert not m.promoted and m.files == original and not p.io.written


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("old", "new", "part"),
    [
        (b'r="C5"', b'r="B5"', PAGE),
        (b'r="C5"', b'r="C6"', PAGE),
        (b'r="5"', b'r="4"', PAGE),
        (b"<v>0.25</v>", b"<v>0.25</v><v>0.25</v>", PAGE),
        (b"<v>0.25</v>", b"<v>0.250000000000000001</v>", PAGE),
        (b"<v>0.25</v>", b"<v>nan</v>", PAGE),
        (b"<v>0.25</v>", b"<v>1e1000</v>", PAGE),
        (b"<v>0.25</v>", b"<v>0.25</v><is/>", PAGE),
        (b"<f>", b'<f t="array">', PAGE),
        (b"<f>", b'<f t="shared">', PAGE),
        (b"<worksheet", b"<!DOCTYPE worksheet><worksheet", PAGE),
        (b"<worksheet", b'<?xml version="1.0" encoding="iso-8859-1"?><worksheet', PAGE),
        (b'worksheet"', b'worksheet" TargetMode="External"', "xl/_rels/workbook.xml.rels"),
        (b"worksheets/sheet1.xml", b"worksheets/sheet2.xml", "xl/_rels/workbook.xml.rels"),
        (
            b"spreadsheetml.sheet.main+xml",
            b"spreadsheetml.macroEnabled.main+xml",
            "[Content_Types].xml",
        ),
    ],
)
async def test_malformed_form_has_no_promotion(old, new, part):
    raw = swap(template(), old, new, part)
    p, m = with_bytes(raw)
    with pytest.raises(ValueError):
        await p.first_save()
    assert not m.promoted and m.files[ORIGINAL] == raw


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["zero", "blank", "compact", "cache", "brackets"])
async def test_supported_scalar_slots(kind):
    def f(_, s):
        if kind == "zero":
            s["C5"] = 0
        if kind in {"blank", "compact"}:
            s["C5"] = None
        if kind == "brackets":
            s["C8"] = "= (( C5 * $C6 ))"

    raw = template(f)
    if kind == "compact":
        raw = swap(raw, b' t="n"></c>', b' t="n"/>')
    if kind == "cache":
        raw = swap(raw, b"<v></v>", b"<v>999</v>")
    p, m = with_bytes(raw)
    await p.first_save()
    await p.audit()
    assert complete(p.checks)
    assert read(m.files[BOOK]) == (0.42, 0.75, 0.315, 0.354375)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "old,new,part",
    [
        (b"0.42", b"0.52", PAGE),
        (b"<v>0.315</v>", b"<v>0.3</v>", PAGE),
        (b"<v>0.315</v>", b"<v/>", PAGE),
        (b"0.354375", b"0.354370", PAGE),
        (b"$C$5*C6", b"C5*0.75", PAGE),
        (b"$C$5*C6", b"C6*$C$5", PAGE),
        (b"$C$5*C6", b"C5*C6", PAGE),
        (b"C8*(1+0.125)", b"C8*(1+0.1250000000000000001)", PAGE),
        (b"<f>$C$5*C6</f>", b"", PAGE),
        (b"Allowances", b"Scaled", PAGE),
        (b"Unit schedule", b"Wrong schedule", PAGE),
        (b"m2", b"cm2", PAGE),
        (b'width="19"', b'width="10"', PAGE),
        (b"</worksheet>", b"<!-- altered --></worksheet>", PAGE),
        (b"Do not alter", b"Altered", "xl/worksheets/sheet1.xml"),
        (b"173855", b"112233", "xl/styles.xml"),
        (b"Register", b"Register2", "xl/workbook.xml"),
    ],
)
async def test_saved_xml_and_display_must_both_agree(old, new, part):
    p, m = build()
    await p.first_save()
    await p.audit()
    assert complete(p.validate(dict(p.saved)))
    bad = swap(p.saved[BOOK], old, new, part)
    assert not complete(p.validate({**p.saved, BOOK: bad}))
    assert complete(p.validate(dict(p.saved)))


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("moment", ["before-first", "between", "during", "after"])
async def test_source_form_is_part_of_every_atomic_version(arm, moment):
    import taskbridge
    from axiom.io import sha
    from axiom.repair import Regression

    p, m = build(arm)
    initial = m.files[ORIGINAL]
    change = swap(initial, b"Allowances", b"Modified")
    first = moment == "before-first"

    async def intervention(_):
        m.files[ORIGINAL] = change
        return {}

    if first:
        with pytest.raises((Regression, taskbridge.TaskError)):
            await p.first_save(intervention)
        assert BOOK not in m.files and NOTE not in m.files and not m.promoted
        assert m.files[ORIGINAL] == change
        return
    await p.first_save()
    before = p.saved.copy()
    if moment == "between":
        m.files[ORIGINAL] = change
        with pytest.raises(Regression):
            await p.audit()
        assert not p.audit_complete and p.saved == before
    elif moment == "during" and arm != "B":
        with pytest.raises((Regression, taskbridge.TaskError)):
            await p.audit(intervention)
        assert not p.audit_complete and p.saved == before
        assert all(m.files[k] == v for k, v in before.items())
    else:
        await p.audit()
        known = p.source_versions.copy()
        count = len(m.promoted)
        for version in (sha(change), None):
            checks = p.reconcile({**known, ORIGINAL: version}, p.io.written, set())
            assert any(BOOK in c.outputs for c in checks)
            assert p.graph.pending()
        assert not p.reconcile(known, p.io.written, set()) and not p.graph.pending()
        assert len(m.promoted) == count


@pytest.mark.asyncio
@pytest.mark.parametrize("step,index", [(1, 0), (1, 1), (2, 0), (2, 1)])
@pytest.mark.parametrize("mode", ["fail_index", "corrupt"])
async def test_atomic_repair_rolls_back_whole_file_set(step, index, mode):
    import taskbridge
    from axiom.repair import Regression

    p, m = build()
    original = m.files[ORIGINAL]
    setattr(m, mode, (step, index))
    if step == 2:
        await p.first_save()
    before = p.saved.copy()
    versions = p.io.written.copy()
    with pytest.raises((Regression, taskbridge.TaskError)):
        if step == 1:
            await p.first_save()
        else:
            await p.audit()
    assert p.tx.rollbacks == 1 and p.saved == before and p.io.written == versions
    assert p.tx.journal[-1]["status"] == "restored"
    assert m.files[ORIGINAL] == original
    assert all(m.files.get(k) == before.get(k) for k in (BOOK, NOTE))


def register(wb, kind):
    tab = wb.create_sheet("Issued")
    if kind != "plain":
        tab.append(["Recorded field change"])
        tab.append([])
    row = ["Tag", "value", "unit", "revision", "status", "supersedes"]
    tab.append(row)
    tab.append(["04", 490, "mm", "C", "approved", "" if kind == "competing" else "B"])
    if kind == "many":
        tab.append(row)
    if kind == "incomplete":
        tab["D3"] = None
    if kind == "hidden":
        tab.sheet_state = "hidden"
    if kind == "invisible":
        tab.row_dimensions[4].hidden = True
    if kind == "obsolete":
        tab["E4"] = "superseded"
    if kind == "other":
        tab["A4"] = "04X"
    if kind == "bad unit":
        tab["C4"] = "amps"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "plain",
        "offset",
        "many",
        "hidden",
        "invisible",
        "incomplete",
        "obsolete",
        "other",
        "bad unit",
        "competing",
    ],
)
async def test_check_every_original_sheet_for_competing_measurements(kind):
    p, m = build(change=lambda wb, ws: register(wb, kind))
    await p.first_save()
    await p.audit()
    if kind in {"plain", "offset"}:
        assert complete(p.checks) and read(m.files[BOOK], extra=("Issued",))[0] == 0.49
        assert any(x.source.path == ORIGINAL and x.source.revision == "C" for x in p.evidence["x"])
    elif kind in {"obsolete", "other"}:
        assert complete(p.checks) and read(m.files[BOOK], extra=("Issued",))[0] == 0.42
    else:
        assert not complete(p.checks) and not p.repairs
        assert not any(x[0] > 1 for x in m.promoted)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["missing", "approved", "ambiguous"])
async def test_no_publication_gate_applies_to_supplied_forms(flag):
    def fix(wb, _):
        tab = wb.create_sheet("Basis")
        tab.append(["value", "unit"])
        tab.append([18, "m"])
        if flag == "ambiguous":
            register(wb, "competing")

    spec = example()
    given = template(fix)
    if flag != "missing":
        spec["inputs"].append(
            dict(
                key="limit",
                value=18,
                unit="m",
                sources=[dict(path="blank.xlsx", field="value", sheet="Basis")],
            )
        )
        spec["outputs"][1]["text"] += "\nLimit {{limit}} m."
    p, m = with_bytes(given, spec, BRIEF + " If the governing issue is ambiguous, do not write files.")
    assert p.io.contracts.require_issue
    if flag == "approved":
        await p.first_save()
        assert read(p.saved[BOOK], extra=("Basis",))[0] == 0.42
        assert len(m.promoted) == 2 and m.step == 1
        assert b"18 m." in p.saved[NOTE]
    else:
        with pytest.raises(ValueError):
            await p.first_save()
        assert not m.promoted


@pytest.mark.asyncio
async def test_existing_destination_is_protected():
    from axiom.repair import Regression

    p, m = build()
    m.files[BOOK] = b"unrelated drawing"
    with pytest.raises(Regression):
        await p.first_save()
    assert not m.promoted and m.files[BOOK] == b"unrelated drawing"


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
async def test_correct_draft_requires_no_second_promotion(arm):
    spec = example()
    spec["inputs"][0]["value"] = 0.42
    p, m = project({**FILES, ORIGINAL: template()}, BRIEF, arm)
    p.plan(**spec)
    await p.first_save()
    await p.audit()
    assert complete(p.checks) and not p.repairs
    assert m.step == 1 and not p.regenerated
    assert read(p.saved[BOOK])[0] == 0.42


@pytest.mark.asyncio
async def test_already_complete_form_is_kept_identical():
    p, m = build()
    await p.first_save()
    exact = p.saved[BOOK]
    next_project, _ = with_bytes(exact)
    await next_project.first_save()
    assert next_project.saved[BOOK] == exact


@pytest.mark.asyncio
async def test_length_in_millimetres_supports_form_conversion():
    spec = example()
    spec["inputs"][0].update(unit="mm", value=250)
    spec["outputs"][0]["bindings"]["C5"] = "{{x:as(m)}}"
    p, m = with_bytes(template(), spec)
    await p.first_save()
    await p.audit()
    assert complete(p.checks) and read(m.files[BOOK])[0] == 0.42


@pytest.mark.asyncio
async def test_literal_numeric_form_can_be_completed_without_a_live_claim():
    def literals(_, s):
        s["C8"] = s["C9"] = 0

    spec = example()
    for ref in ("C8", "C9"):
        b = spec["outputs"][0]["bindings"]
        b[ref] = b[ref].replace(":formula", "")
    p, m = with_bytes(template(literals), spec, BRIEF.replace("live formulas", "literal values"))
    await p.first_save()
    await p.audit()
    assert complete(p.checks) and read(p.saved[BOOK], False) == (0.42, 0.75, 0.315, 0.354375)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("address", "caption"),
    [
        ("D5", "mm"),
        ("D5", "ft"),
        ("D5", "m2"),
        ("D6", "cm"),
        ("D6", "in"),
        ("D8", "mm²"),
        ("D8", "A"),
        ("D9", "unit: ft²"),
        ("D9", "Units = N"),
        ("D5", "[mm]"),
        ("D5", "(mm)"),
        ("D5", "unit: unsupported"),
        ("B5", "Length [mm]"),
        ("B6", "Width (mm)"),
        ("B8", "Area (ft²)"),
        ("C4", "Length [mm]"),
        ("C7", "Area (ft²)"),
        ("B9", "Units: Pa"),
    ],
)
async def test_printed_unit_conflict_blocks_promotion(address, caption):
    p, m = build(change=lambda _, s: s.__setitem__(address, caption))
    original = m.files.copy()
    with pytest.raises(ValueError):
        await p.first_save()
    assert m.files == original and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("address", "caption"),
    [
        ("B5", "Length [m]"),
        ("B5", "Length (nominal)"),
        ("B8", "Area (m²)"),
        ("D8", "m²"),
        ("D9", "Unit: m^2"),
        ("D9", "[m*m]"),
        ("D5", "( m )"),
        ("C4", "Length [m]"),
        ("D5", "m"),
        ("D5", "for use indoors"),
        ("D5", "Datum in drawing 12"),
        ("A8", "mm"),
        ("D9", None),
    ],
)
async def test_printed_units_cannot_supply_or_scale_a_quantity(address, caption):
    p, m = build(change=lambda _, s: s.__setitem__(address, caption))
    await p.first_save()
    await p.audit()
    assert complete(p.checks) and read(m.files[BOOK])[0] == 0.42


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["formula", "zero", "hidden", "veryHidden"])
async def test_numeric_visibility_required_at_promotion(view):
    def change(wb, s):
        if view == "zero":
            s.sheet_view.showZeros = False
        elif view == "formula":
            s.sheet_view.showFormulas = True
        else:
            wb.views[0].visibility = view

    spec = example()
    if view == "zero":
        spec["inputs"][0]["value"] = 0
    p, m = with_bytes(template(change), spec)
    before = m.files.copy()
    with pytest.raises(ValueError):
        await p.first_save()
    assert m.files == before and not m.promoted


@pytest.mark.asyncio
async def test_numeric_visibility_harmless_nonzero_setting():
    def change(_, s):
        s.sheet_view.showZeros = False

    p, m = build(change=change)
    await p.first_save()
    await p.audit()
    assert complete(p.checks) and read(m.files[BOOK])[0] == 0.42


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["C5", "C8", "C9"])
async def test_printed_and_converted_units_must_match_on_literal_cells(target):
    def literals(_, s):
        s["C8"] = s["C9"] = 0

    spec = example()
    bindings = spec["outputs"][0]["bindings"]
    for ref in ("C8", "C9"):
        bindings[ref] = bindings[ref].replace(":formula", "")
    bindings[target] = bindings[target].replace("}}", ":as(mm)}}" if target == "C5" else ":as(mm2)}}")
    p, m = with_bytes(template(literals), spec, BRIEF.replace("live formulas", "literal values"))
    with pytest.raises(ValueError):
        await p.first_save()
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "CDE")
@pytest.mark.parametrize("visible", [True, False])
async def test_revision_to_zero_compares_actual_view_before_repair(arm, visible):
    def view(_, s):
        s.sheet_view.showZeros = visible

    files = {**FILES, ORIGINAL: template(view)}
    survey = "/app/survey.csv"
    files[survey] = files[survey].replace(b"42,cm", b"0,cm")
    p, m = project(files, BRIEF, arm)
    p.plan(**example())
    await p.first_save()
    first = p.saved.copy()
    if visible:
        await p.audit()
        assert p.repairs == 1 and p.audit_complete and complete(p.checks)
        assert read(m.files[BOOK]) == (0, 0.75, 0, 0)
        assert m.files[NOTE] == b"Adjusted 0 m2\n"
    else:
        with pytest.raises(ValueError, match="view suppresses a bound zero"):
            await p.audit()
        assert not p.audit_complete and not p.repairs
        assert not complete(p.checks)
        assert p.saved == first and all(m.files[k] == v for k, v in first.items())
        assert read(m.files[BOOK]) == (0.25, 0.75, 0.1875, 0.2109375)
        assert p.facts["x"].value == 0.25 and m.step == 1
    assert all(m.files[k] == v for k, v in files.items() if k not in (BOOK, NOTE))


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("cell", ["D5", "D8"])
async def test_label_change_detected_even_when_arithmetic_survives(arm, cell):
    def change(_, s):
        s[cell] = "mm" if cell == "D5" else "mm2"

    p, m = build(arm)
    await p.first_save()
    before = p.saved.copy()
    m.files[ORIGINAL] = template(change)
    from axiom.repair import Regression

    with pytest.raises(Regression, match="template changed"):
        await p.audit()
    assert not p.audit_complete and p.saved == before and not p.repairs
    assert all(m.files[k] == v for k, v in before.items())
    assert m.step == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["mm", "mm²"])
async def test_explicit_conversion_to_label_preserves_output_magnitude(label):
    def change(_, s):
        s["C8"] = s["C9"] = 0
        if label == "mm":
            s["D5"] = label
        else:
            s["D8"] = s["D9"] = label

    spec = example()
    bindings = spec["outputs"][0]["bindings"]
    if label == "mm":
        bindings.update(C5="{{x:as(mm)}}", C8="{{area}}", C9="{{adjusted}}")
    else:
        bindings.update(C8="{{area:as(mm2)}}", C9="{{adjusted:as(mm2)}}")
    p, m = with_bytes(template(change), spec, BRIEF.replace("live formulas", "literal values"))
    await p.first_save()
    await p.audit()
    assert complete(p.checks)
    assert read(m.files[BOOK]) == (
        (420, 0.75, 0.315, 0.354375) if label == "mm" else (0.42, 0.75, 315000, 354375)
    )
    assert m.files[NOTE] == b"Adjusted 0.354375 m2\n"


def release_plan(ambiguous=False):
    def material(wb, _):
        table = wb.create_sheet("Plan")
        table.append(["value", "unit"])
        table.append([9, "m"])
        if ambiguous:
            register(wb, "competing")

    source = template(material)
    task = BRIEF + " If the governing revision is ambiguous, do not write files."
    linked = example()
    linked["inputs"].append(
        dict(
            key="depth",
            value=9,
            unit="m",
            sources=[dict(path="blank.xlsx", field="value", sheet="Plan")],
        )
    )
    linked["outputs"][1]["text"] += "\nDepth {{depth}} m."
    return {**FILES, ORIGINAL: source}, task, linked


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("clean", [True, False])
async def test_served_form_repair_and_reopen(arm, clean):
    from tests.simulator import Evaluator, Model, call, server

    linked = example()
    if clean:
        linked["inputs"][0]["value"] = 0.42
    original = {**FILES, ORIGINAL: template()}
    # A generic review or an unresolved issue can prompt another closing turn.
    script = [[call("linked_outputs", linked, "link")], *(["Prepared schedule."] * 3)]
    async with Model(script) as model, server(model, arm) as url:
        ev = Evaluator(original, BRIEF, model, real_storage=True)
        await ev.run(url)
    versions = [raw for _, name, raw in ev.memory.promoted if name == BOOK]
    corrected = arm != "B" and not clean
    assert len(versions) == 1 + int(corrected)
    assert read(versions[0])[0] == (0.42 if clean else 0.25)
    for raw in versions:
        assert read(raw, False)[2:] == ("=$C$5*C6", "=C8*(1+0.125)")
    if clean or corrected:
        assert read(ev.memory.files[BOOK]) == (0.42, 0.75, 0.315, 0.354375)
        assert ev.memory.files[NOTE] == b"Adjusted 0.354375 m2\n"
    else:
        assert read(ev.memory.files[BOOK]) == (0.25, 0.75, 0.1875, 0.2109375)
        assert ev.memory.files[NOTE] == b"Adjusted 0.2109375 m2\n"
    assert all(ev.memory.files[k] == v for k, v in original.items())
    assert {name for _, name, _ in ev.memory.promoted} == {BOOK, NOTE}
    (audit,) = [r for r in ev.logs if r.get("event") == "source_audit"]
    assert audit["repaired"] == int(corrected)
    assert all(ev.memory.requests.count(("read", path)) >= 2 for path in (ORIGINAL, BOOK, NOTE))


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("ambiguous", [False, True])
async def test_served_explicit_gate(arm, ambiguous):
    from tests.simulator import Evaluator, Model, call, server

    original, task, linked = release_plan(ambiguous)
    # A generic review or an unresolved issue can prompt another closing turn.
    script = [[call("linked_outputs", linked, "link")], *(["Everything is approved."] * 3)]
    async with Model(script) as model, server(model, arm) as url:
        ev = Evaluator(original, task, model, real_storage=True)
        message = await ev.run(url)
    assert all(ev.memory.files[k] == v for k, v in original.items())
    if ambiguous:
        assert BOOK not in ev.memory.files and NOTE not in ev.memory.files and not ev.memory.promoted
        assert "Everything is approved." not in message
    else:
        assert ev.memory.step == 1
        assert read(ev.memory.files[BOOK], extra=("Plan",))[0] == 0.42
        assert b"9 m" in ev.memory.files[NOTE]


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BE")
@pytest.mark.parametrize("changed", [BOOK, NOTE, ORIGINAL])
async def test_served_disowns_late_change(arm, changed):
    from tests.simulator import Evaluator, Model, call, server

    class Interference(Evaluator):
        changed = False

        async def answer(self, msg):
            if (
                not self.changed
                and msg["type"] == "read_file"
                and msg["path"] == changed
                and any(e.get("event") == "source_audit" for e in self.logs)
            ):
                self.changed = True
                self.backing_file(changed).write_bytes(b"New external version")
            return await super().answer(msg)

    # A generic review or an unresolved issue can prompt another closing turn.
    script = [[call("linked_outputs", example(), "calc")], *(["Verified as complete."] * 3)]
    async with Model(script) as model, server(model, arm) as url:
        ev = Interference({**FILES, ORIGINAL: template()}, BRIEF, model, real_storage=True)
        output = await ev.run(url)
    assert ev.changed and ev.memory.files[changed] == b"New external version"
    assert "could not confirm" in output and "Verified as complete." not in output
    assert ev.memory.step == (1 if arm == "B" else 2)
