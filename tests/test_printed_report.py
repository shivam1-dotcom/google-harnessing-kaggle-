"""Independent reads and twins of single-sheet linked PDF reports."""

from __future__ import annotations

import io
from dataclasses import asdict
from fractions import Fraction

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from axiom import paper, report
from axiom.checks import State
from axiom.checks.report import inspect
from axiom.evidence import Quantity, number
from axiom.project import complete
from axiom.tools import catalog
from tests.memory import project
from tests.test_live_workbooks import BOOK, FILES, NOTE, TASK, request, rows

PAPER = "/app/rectangles.pdf"
EXTRA = "/app/width.csv"
LEDGER = "/app/area.csv"
TASKS = TASK + " Write rectangles.pdf. Write width.csv and area.csv."
LINKED = {BOOK, NOTE, LEDGER, PAPER}


def plan(clean=False):
    spec = request()
    if clean:
        spec["inputs"][0]["value"] = 420
    spec["outputs"].extend(
        [
            dict(
                path="rectangles.pdf",
                text=(
                    "Material requirement for panel 04\n"
                    "The panel is {{x}} mm long and {{y}} m wide. Allow 12.5% extra for cuts.\n"
                    "## Material takeoff\n"
                    "The area is {{area}} {{area:unit}}. Order {{adjusted}} {{adjusted:unit}} including the allowance."
                ),
                rows=[
                    ["Area by allowance", "m2"],
                    ["Net area", "{{area}}"],
                    ["With cuts", "{{adjusted}}"],
                ],
                required=["12.5% extra", "Net area"],
            ),
            dict(
                path="area.csv",
                rows=[["Tag", "Area (m2)", "Adjusted (mm2)"], ["04", "{{area}}", "{{adjusted}}"]],
            ),
            dict(path="width.csv", rows=[["Width (m)"], ["{{y}}"]]),
        ]
    )
    return spec


def build(arm="E", linked=None, task=TASKS, files=FILES):
    p, m = project(files, task, arm)
    p.plan(**(linked or plan()))
    return p, m


def read(raw):
    reader = PdfReader(io.BytesIO(raw), strict=True)
    assert len(reader.pages) == 1
    return " ".join(reader.pages[0].extract_text().split())


def aligned(files, current):
    length, area, adjusted = (420, 0.315, 354375) if current else (250, 0.1875, 210937.5)
    assert rows(files[BOOK], cached=True)[1] == ("04", length, 0.75, area, adjusted)
    assert all(cell.startswith("=") for cell in rows(files[BOOK], cached=False)[1][-2:])
    words = read(files[PAPER])
    assert f"{length} mm long" in words and f"{adjusted} mm2" in words
    assert f"Value (m2) Net area {area} With cuts {adjusted / 1000000}" in words
    assert files[NOTE] == f"Adjusted {adjusted} mm2\n".encode()
    assert f"04,{area},{adjusted}" in files[LEDGER].decode()
    assert files[EXTRA].decode().splitlines() == ["Width (m)", "0.75"]


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("clean", [False, True])
async def test_published_files_move_as_one(arm, clean):
    p, m = build(arm, plan(clean))
    await p.first_save()
    assert p.reports.committed.keys() == {PAPER}
    original = p.saved.copy()
    aligned(original, clean)
    await p.audit()
    repair = not clean and arm != "B"
    aligned(p.saved, clean or repair)
    assert p.repairs == int(repair) and p.audit_complete and complete(p.checks)
    assert p.saved[EXTRA] == original[EXTRA]
    assert set(p.changed) == (LINKED if repair else set())
    assert (EXTRA in p.regenerated) == (repair and arm == "C")
    assert complete(p.validate(original)) == (not repair)
    assert not p.reports.proposed
    assert p.graph.outputs("x") == tuple(sorted(LINKED))
    assert p.saved.keys() == LINKED | {EXTRA}
    assert all(m.files[k] == v for k, v in {**FILES, **p.saved}.items())
    assert all(m.requests.count(("read", k)) >= 2 for k in p.saved)
    if arm == "B" and not clean:
        await check_unverified_source()


def q(value, unit="m"):
    return Quantity("a", number(1), unit, unit).with_exact(Fraction(value))


def chart(*values, unit="m", lines=None, required=None):
    spec = {
        "path": "view.pdf",
        "text": lines or "Comparison of routes\nUse the same datum for all stations.",
        "required": required or [],
    }
    facts = {f"v{i}": q(val) for i, val in enumerate(values)}
    if values:
        spec["rows"] = [["Change in elevation", unit]] + [
            [f"Station {i + 1}", "{{" + k + "}}"] for i, k in enumerate(facts)
        ]
    return asdict(report.claims(spec, facts, ()))


@pytest.mark.parametrize(
    "data",
    [
        (),
        (0,),
        (2,),
        (-2,),
        (0, 0, 0),
        (-1, 1),
        (-6, 0, 5),
        (-5, -2, -1),
        (1, 3, 9, 12),
        (0, 7, -3, 5, 1, -2, -4, -6),
        (1, 100),
        (-1, 99),
    ],
)
def test_every_bar_matches_pixels(data):
    sheet = chart(*data)
    raw = paper.draw(sheet)
    review = inspect(raw, sheet)
    assert review["bars"] == [[f"Station {i + 1}", str(value)] for i, value in enumerate(data)]
    assert review["visible"] is True
    assert raw == paper.draw(sheet)


@pytest.mark.parametrize(
    "text",
    [
        "One short page\nPressure (supply) and flow are independent.",
        "Comparisons 20% (initial) (final)\n((1)) Tj ET Q q 0 0 500 600 re f (\\ \\\\%",
        "A long engineering calculation with a title that should extend across two lines\n## Conditions\n"
        "The line across the page represents the axis. Continue checking the longest line in the note.",
        "Metric units\nThe symbol m\u00b2 denotes area. The value is 22 \u00b1 2 \u00b0C.",
        "Review\nCompare 2 \u00d7 6 \u00f7 3 with 4. Use m\u00b3 and \u00b5m.",
    ],
)
def test_exact_text_and_escaping(text):
    sheet = chart(-2, 0, 1, lines=text)
    inspect(paper.draw(sheet), sheet)


def test_exact_scale_and_issue():
    spec = {
        "path": "view.pdf",
        "text": "Reviewed dimension\nRevision {{a:revision}}",
        "rows": [["Offset", "mm"], ["Station 05", "{{a}}"]],
    }
    from dataclasses import replace

    f = {"a": replace(q("0.75"), revisions=("R2",))}
    claims = report.claims(spec, f, ())
    assert claims.amounts == (("Station 05", "750"),) and claims.lines[-1] == "Revision R2"
    for err in (q("0.75", "s"), q("1/3"), q("1000000000000000")):
        with pytest.raises(ValueError):
            report.claims(spec, {"a": replace(err, revisions=("R2",))}, ())


def test_condition_once():
    spec = {"path": "view.pdf", "text": "Reviewed dimension\nWidth {{a}} m"}
    for count in (0, 1, 2):
        case = {**spec, "text": spec["text"] + "\nAssumption. Constant flow." * count}
        if count == 1:
            assert report.claims(case, {"a": q(4)}, ("Constant flow.",))
        else:
            with pytest.raises(ValueError):
                report.claims(case, {"a": q(4)}, ("Constant flow.",))


def exposed(task):
    tool = next(
        item["function"] for item in catalog(task) if item["function"]["name"] == "linked_outputs"
    )
    return tool["description"]


def test_pdf_and_workbook_menus_coexist():
    assert report.HELP in exposed(TASKS) and "live XLSX" in exposed(TASKS)
    assert report.HELP not in exposed(TASK) and "live XLSX" in exposed(TASK)
    assert report.HELP in exposed("Write ANALYSIS.PDF.")
    assert report.HELP not in exposed("Write notes.md.")


@pytest.mark.parametrize(
    "instruction",
    [
        "Read rectangles.pdf. Write answer.txt.",
        "Do not write rectangles.pdf.",
        "Read rectangles.pdf. Do not write any files.",
        "Read rectangles.pdf and rates.csv.",
        "Save a report.",
        "Example: rectangles.pdf.",
        "Do not create files. Write rectangles.pdf.",
    ],
)
def test_no_menu_for_unrequested_pdf(instruction):
    assert report.HELP not in exposed(instruction)


def test_do_not_infer_authority_from_later_declaration():
    p, _ = project(FILES, TASK, "E")
    p.io.contracts.declare(PAPER, "claimed later")
    with pytest.raises(ValueError):
        p.plan(**plan())


def test_no_archive():
    p, _ = project(FILES, "Write summary.zip.", "E")
    with pytest.raises(ValueError):
        p.plan(**plan(), archive="summary.zip")


def alter(raw, edit):
    writer = PdfWriter()
    page = writer.add_page(PdfReader(io.BytesIO(raw)).pages[0])
    edit(page)
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()


def patch(raw, before, after):
    def update(page):
        content = page.get_contents().get_data()
        assert content.count(before) == 1, before
        stream = DecodedStreamObject()
        stream.set_data(content.replace(before, after))
        page.replace_contents(stream)

    return alter(raw, update)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"(Station 1)", b"(Station 2)"),
        (b"(-1)", b"(1)"),
        (b"(2)", b"(0)"),
        (b"Value \\050m\\051", b"Value \\050mm\\051"),
        (b"(Use the same datum for all stations.)", b"(Use a different datum for all stations.)"),
        (b"(Station 3)", b"(Station 3) Tj 3 Tr (0)"),
        (b"0.72 0.26 0.12 rg", b"0 0.45 0.43 rg"),
        (b"0 0.45 0.43 rg 284.667", b"1 1 1 rg 284.667"),
        (b"153.333 12.000 re", b"105.000 12.000 re"),
        (b"76.667 12.000 re", b"0.667 12.000 re"),
        (b"0.900 94.000 re", b"0.000 94.000 re"),
        (b"1 0 0 1 46.000 731.000", b"1 0 0 1 -96.000 731.000"),
        (b"/F2 25 Tf", b"/F2 0.2 Tf"),
        (b"BT /F2 25 Tf", b"0 0 1 1 re W n BT /F2 25 Tf"),
        (b"/F2 25 Tf", b"/F2 25 Tf 3 Tr"),
        (b"(1 / 1) Tj ET", b"(1 / 1) Tj ET 1 1 1 rg 0 0 590 800 re f"),
        (b"(1 / 1) Tj ET", b"(1 / 1) Tj ET 1 1 1 rg 458 508 96 25 re f"),
    ],
)
def test_adverse_saved_copy(before, after):
    sheet = chart(-1, 0, 2)
    raw = patch(paper.draw(sheet), before, after)
    with pytest.raises(ValueError):
        inspect(raw, sheet)


@pytest.mark.parametrize(
    "kind", ["rotate", "crop", "annot", "javascript", "extension", "font", "trans"]
)
def test_unsafe_structure(kind):
    def change(page):
        if kind == "rotate":
            page.rotate(180)
        if kind == "crop":
            page.cropbox.lower_left = (18, 38)
        if kind == "annot":
            page[NameObject("/Annots")] = ArrayObject([DictionaryObject()])
        if kind == "javascript":
            page[NameObject("/AA")] = DictionaryObject()
        if kind == "extension":
            page[NameObject("/UserUnit")] = NumberObject(2)
        if kind == "font":
            page["/Resources"]["/Font"]["/F2"][NameObject("/BaseFont")] = NameObject("/Courier")
        if kind == "trans":
            page["/Trans"][NameObject("/S")] = NameObject("/Split")

    sheet = chart(4, 1)
    raw = alter(paper.draw(sheet), change)
    with pytest.raises(ValueError):
        inspect(raw, sheet)


def test_review_is_bound_to_actual_published_plan():
    raw = paper.draw(chart(-1, 0, 2))
    for mismatch in (
        chart(1, 0, 2),
        chart(-1, 0, 3),
        chart(-2, 0, 4),
        chart(-1, 0, 2, unit="mm"),
        chart(-1, 0, 2, required=["unobserved"]),
        chart(-1, 0, 2, lines="Another page\nNot the same report."),
    ):
        with pytest.raises(ValueError):
            inspect(raw, mismatch)


def test_missing_proof_never_passes_a_fresh_project():
    p, _ = build()
    other, _ = build()
    spec = p.specs[PAPER]
    raw = paper.draw(asdict(report.claims(spec, p.facts, ())))
    assert p.reports.verify(spec, p.facts, (), None)[0].state == State.FAIL
    assert other.reports.verify(spec, p.facts, (), raw)[0].state == State.UNKNOWN


@pytest.mark.parametrize(
    "kind", ["missing", "hash", "output", "timeout", "missing-proof", "malformed", "declined"]
)
@pytest.mark.asyncio
async def test_child_failure_preserves_every_version(monkeypatch, kind):
    async def fake(*a, **kw):
        import base64
        import hashlib

        if kind == "timeout":
            raise TimeoutError
        if kind == "missing":
            return {}
        if kind == "declined":
            return {"reason": "refused"}
        raw = b"%PDF-1.5\n"
        if kind == "malformed":
            raw = b"not a PDF"
        data = {
            "file": base64.b64encode(raw).decode(),
            "reviewed_sha256": hashlib.sha256(raw).hexdigest(),
        }
        if kind == "hash":
            data["reviewed_sha256"] = "0" * 64
        if kind != "missing-proof":
            data["inspection"] = {"pages": 2, "visible": False}
        return data

    monkeypatch.setattr(report, "isolated", fake)
    p, m = build()
    with pytest.raises(ValueError):
        await p.first_save()
    assert not m.promoted and not p.saved and m.files == FILES
    assert not p.reports.committed


@pytest.mark.parametrize(
    "data",
    [
        {"rows": []},
        {"rows": [["Header", "m"]]},
        {"rows": [["Header", "s"], ["a", "{{x}}"]]},
        {"rows": [["Header", "m"], ["a", "x"]]},
        {"rows": [["Header", "m"], ["a", "{{x:2}}"]]},
        {"rows": [["Header", "m"], ["a", "{{x:fixed1}}"]]},
        {"rows": [["Header", "m"], ["a", "{{x}}"], ["A", "{{y}}"]]},
        {"rows": [["Header", "m"], ["{{x}}", "{{y}}"]]},
        {"rows": [["Header", "m"], ["bad\nlabel", "{{y}}"]]},
        {"rows": [["Header", "m"], ["extra ", "{{y}}"]]},
        {"rows": [["Header", "m"], ["a", 1]]},
        {"rows": [["Header", "m"], "a"]},
        {"rows": [["Header", "m"], *[[str(i), "{{x}}"] for i in range(9)]]},
        {"text": None},
        {"text": "# Header"},
        {"text": "Title\n## Dangling"},
        {"text": "Title\n## A\n## B\ntext"},
        {"text": "Title\n\ttext"},
        {"text": "Title\nin\u200bvisible"},
        {"text": "Title\nfield\rsection"},
        {"text": "Title\nfield\x00section"},
        {"text": "Title\n{{x:formula}}"},
        {"text": "Title\n" + "x" * 750},
        {"sheet": "foo"},
        {"required": "ok"},
        {"required": [" ", "yes"]},
        {"ids": ["foo"]},
        {"_proof": "success"},
    ],
)
def test_invalid_declaration(data):
    p, _ = build()
    spec = {**p.specs[PAPER], **data}
    with pytest.raises(ValueError):
        report.claims(spec, p.facts, ())


@pytest.mark.parametrize(
    "kind", ["no-room", "long-word", "long-title", "tiny-bar", "caption", "long-label"]
)
def test_no_silent_truncation(kind):
    with pytest.raises(ValueError):
        if kind == "no-room":
            paper.draw(chart(*range(8), lines="Offsets\n" + ("Another line of text\n" * 20)))
        elif kind == "long-word":
            paper.draw(chart(lines="Title\n" + "A" * 115))
        elif kind == "long-title":
            paper.draw(chart(lines="WWW " * 30 + "\nThe result."))
        elif kind == "tiny-bar":
            paper.draw(chart(1, -999))
        else:
            sheet = chart(1, 2)
            if kind == "caption":
                sheet["title"] = "W" * 40
            else:
                sheet["amounts"] = [["W" * 35, "1"]]
            paper.draw(sheet)


@pytest.mark.parametrize(
    ("point", "label"),
    [
        ("title", "Area (mm2)"),
        ("title", "Area [in2]"),
        ("title", "Area (ft²)"),
        ("title", "Area (mm²) per item"),
        ("label", "Net area (cm²)"),
        ("label", "Net area [m]"),
        ("label", "Gross (N)"),
        ("label", "units: mm"),
        ("body", "Width {{x}} m"),
        ("body", "Width {{x}}cm"),
        ("body", "Adjusted area {{adjusted}} m²"),
        ("body", "Adjusted area {{adjusted}} [mm]"),
        ("body", "Width {{x:fixed1}} (ft)"),
        ("body", "Width {{x}} {{y:unit}}."),
        ("body", "Length {{x}} {{area:unit}}"),
        ("body", "Width {{x}} s."),
        ("body", "Length {{x}} mm²"),
        ("body", "Width (cm) = {{x}}"),
        ("body", "Width [m] = {{x}} mm"),
        ("body", "Margin {{x}}%."),
    ],
)
def test_explicit_wrong_scales_block_approval(point, label):
    p, _ = build()
    spec = p.specs[PAPER]
    if point == "body":
        spec["text"] = "Inspection\n" + label
    else:
        spec["rows"][int(point == "label")][0] = label
    with pytest.raises(ValueError):
        report.claims(spec, p.facts, ())


@pytest.mark.parametrize(
    ("point", "label"),
    [
        ("title", "Area (m²)"),
        ("title", "Useful area [m2]"),
        ("title", "Area in the test"),
        ("label", "Panel (left)"),
        ("label", "Assembly (2)"),
        ("label", "Base (m^2)"),
        ("label", "Route 1"),
        ("label", "Net (without cuts)"),
        ("body", "Width {{x}} mm"),
        ("body", "Width {{x}}mm"),
        ("body", "Adjusted area {{adjusted}} mm²."),
        ("body", "Area {{area}} {{area:unit}}."),
        ("body", "Width (mm) = {{x}}"),
        ("body", "Width {{x:2}} mm. Width {{y}} m."),
        ("body", "The panel is {{x}} mm in length."),
        ("body", "Area {{area}} (m²)."),
        ("body", "The width in mm is {{x}} in the cited issue."),
    ],
)
def test_nonconflicting_labels(point, label):
    p, _ = build()
    spec = p.specs[PAPER]
    if point == "body":
        spec["text"] = "Inspection\n" + label
    else:
        spec["rows"][int(point == "label")][0] = label
    assert report.claims(spec, p.facts, ()).amounts[0][1] == "0.1875"


@pytest.mark.parametrize(
    "problem",
    ["zero", "less", "more", "opposite", "short", "empty-row", "wrong-y", "white", "wrong-size"],
)
def test_raster_check_independent_of_vector_instructions(problem):
    import pypdfium2 as pdfium
    from PIL import ImageDraw

    from axiom.checks.report import pixels

    raw = paper.draw(chart(-1, 0, 2))
    # The fixed example has three baselines at 611, 577, 543 points.
    with pdfium.PdfDocument(raw) as document:
        view = document[0]
        bitmap = view.render(scale=2, draw_annots=True)
        try:
            img = bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
            view.close()
    zero = 208 + 230 / 3
    trace = [(615, zero, 208), (581, zero, zero), (547, zero, 438)]
    pixels(img, trace)
    draw = ImageDraw.Draw(img)
    y = 2 * (842 - 547)
    if problem == "zero":
        draw.rectangle((566, 410, 573, 638), fill="white")
    elif problem == "less":
        draw.rectangle((720, y - 10, 874, y + 10), fill=(237, 242, 245))
    elif problem == "more":
        draw.rectangle((425, y - 10, 565, y + 10), fill=(0, 115, 110))
    elif problem == "opposite":
        draw.rectangle((600, y - 10, 870, y + 10), fill=(184, 66, 31))
    elif problem == "short":
        draw.rectangle((600, y + 4, 850, y + 10), fill="white")
    elif problem == "empty-row":
        draw.rectangle((601, y - 72, 730, y - 61), fill=(0, 115, 110))
    elif problem == "wrong-y":
        trace.reverse()
        trace[1] = (560, zero, zero)
    elif problem == "white":
        draw.rectangle((0, 0, 1190, 1684), fill="white")
    elif problem == "wrong-size":
        img = img.crop((0, 0, 1170, 1600))
    with pytest.raises(ValueError):
        pixels(img, trace)


@pytest.mark.parametrize("attack", ["axis", "overprint", "label", "alpha", "value", "invert"])
def test_every_character_must_contribute_to_pixels(attack):
    import pypdfium2 as pdfium

    from axiom.checks.visible import _visible

    raw = paper.draw(chart(-1, 0, 2))
    if attack == "axis":
        # The Value (m) heading disappears but extraction still reports it.
        edit = b"1 1 1 rg 486 641 66 21 re f"
    elif attack == "overprint":
        edit = b"1 1 1 rg 40 540 520 28 re f"
    elif attack == "label":
        edit = b"1 1 1 rg 81 605 12 20 re f"
    elif attack == "alpha":
        edit = b"1 1 1 rg 46 715 504 51 re f"
    elif attack == "value":
        edit = b"1 1 1 rg 535 604 19 27 re f"
    else:
        edit = b"1 1 1 rg 45 540 97 110 re f"
    marker = b"(1 / 1) Tj ET"
    changed = patch(raw, marker, marker + b"\n" + edit)
    assert read(raw) == read(changed)
    with pdfium.PdfDocument(changed) as doc:
        view = doc[0]
        tp = view.get_textpage()
        try:
            text = tp.get_text_range()
            with pytest.raises(ValueError, match="insufficient visible evidence"):
                _visible(view, tp, text, None, range(len(text)))
        finally:
            tp.close()
            view.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("conflict", [True, False])
async def test_issue_before_first_release(arm, conflict):
    files, task = restricted(conflict)
    p, m = build(arm, task=task, files=files)
    assert p.io.contracts.require_issue
    if conflict:
        with pytest.raises(ValueError):
            await p.first_save()
        assert m.files == files and not m.promoted and not m.step
        assert not p.reports.committed
        return
    await p.first_save()
    aligned(m.files, True)
    await p.audit()
    assert m.step == 1 and not p.repairs and complete(p.checks)


def restricted(conflict):
    files = FILES.copy()
    if conflict:
        files["/app/survey.csv"] += b"04,340,mm,C,approved,A\n"
    task = TASKS + " If the governing revision is ambiguous, do not write files."
    return files, task


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [PAPER, BOOK, NOTE, EXTRA, LEDGER])
async def test_existing_output_untouched(target):
    from axiom.repair import Regression

    supplied = {**FILES, target: b"Preserve original file"}
    p, m = build(files=supplied)
    with pytest.raises(Regression):
        await p.first_save()
    assert m.files == supplied and not m.step


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [PAPER, BOOK, NOTE, EXTRA, LEDGER])
async def test_external_edit_after_first_save(target):
    p, m = build()
    await p.first_save()
    m.files[target] = b"Changed after the first save"
    retained = m.files.copy()
    await p.audit()
    assert not complete(p.checks) and m.step == 1 and not p.changed
    assert not complete(p.validate(m.files))
    assert m.files == retained and not p.repairs
    assert complete(p.validate(p.saved))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step,index", [(1, 0), (1, 1), (1, 2), (1, 3), (1, 4), (2, 0), (2, 1), (2, 2), (2, 3)]
)
@pytest.mark.parametrize("fault", ["fail_index", "corrupt"])
async def test_interrupted_promotion_recovers_valid_receipt(step, index, fault):
    import taskbridge
    from axiom.repair import Regression

    p, m = build()
    setattr(m, fault, (step, index))
    if step == 2:
        await p.first_save()
    written = p.io.written.copy()
    original = p.saved.copy()
    proofs = p.reports.committed.copy()
    with pytest.raises((Regression, taskbridge.TaskError)):
        if step == 1:
            await p.first_save()
        else:
            await p.audit()
    assert p.tx.rollbacks == 1 and p.tx.journal[-1]["status"] == "restored"
    assert p.io.written == written and p.saved == original and not p.repairs
    assert p.reports.committed == proofs
    if step == 2:
        assert complete(p.validate(original)) and not p.audit_complete
        aligned(m.files, False)
    assert all(m.files.get(k) == original.get(k) for k in LINKED | {EXTRA})
    assert all(m.files[k] == data for k, data in FILES.items())


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "CDE")
async def test_corrected_amount_cannot_fit_preserve_prior_output(arm):
    files = {
        **FILES,
        "/app/survey.csv": FILES["/app/survey.csv"].replace(b"42,cm", b"42.000000000000001,cm"),
    }
    p, m = build(arm, files=files)
    await p.first_save()
    old = m.files.copy()
    with pytest.raises(ValueError, match="too wide"):
        await p.audit()
    assert not p.audit_complete and complete(p.validate(p.saved))
    assert m.files == old and not p.repairs and m.step == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("moving", ["/app/survey.csv", "/app/width.txt", PAPER, EXTRA])
async def test_interference_between_check_and_promotion(moving):
    import taskbridge
    from axiom.repair import Regression

    p, m = build()
    await p.first_save()
    old = m.files.copy()

    async def guard(data):
        assert PAPER in data
        m.files[moving] = b"Concurrent version"

    # Each replaced file has its own preflight. Retained evidence and
    # unchanged outputs are compared inside the promotion helper.
    if moving == PAPER:
        with pytest.raises(Regression, match="stale snapshot"):
            await p.audit(guard)
        assert m.step == 1 and p.tx.rollbacks == 0
    else:
        with pytest.raises(taskbridge.TaskError, match="command failed, exit=1"):
            await p.audit(guard)
        assert m.step == 3 and p.tx.rollbacks == 1
        assert p.tx.journal[-1]["status"] == "restored"
    assert all(step == 1 for step, _, _ in m.promoted)
    assert not p.audit_complete and not p.repairs
    assert complete(p.validate(p.saved))
    assert m.files[moving] == b"Concurrent version"
    assert all(m.files.get(k) == old[k] for k in LINKED | {EXTRA} if k != moving)


@pytest.mark.asyncio
async def test_proof_bound_to_exact_magnitude_even_if_text_rounds():
    spec = plan()
    spec["outputs"] = [dict(path="rectangles.pdf", text="Width\n{{x:fixed0}} mm")]
    p, m = build(linked=spec)
    await p.first_save()
    assert complete(p.validate(p.saved))
    p.facts["x"] = p.facts["x"].with_exact(Fraction("250.1"))
    assert not complete(p.validate(p.saved))


@pytest.mark.asyncio
async def test_zero_budget_means_no_child(monkeypatch):
    async def unreachable(*a, **kw):
        raise AssertionError("no time for native review")

    monkeypatch.setattr(report, "isolated", unreachable)
    p, _ = build()
    with pytest.raises(ValueError, match="insufficient time"):
        await p.reports.compose(p.specs[PAPER], p.facts, (), 0)


@pytest.mark.asyncio
async def test_no_chart_required_and_no_missing_phrases():
    spec = plan()
    spec["outputs"] = [
        dict(
            path="rectangles.pdf", text="Width\nApproved {{x}} {{x:unit}}.", required=["Approved", "mm"]
        )
    ]
    p, m = build(linked=spec)
    await p.first_save()
    start = p.saved.copy()
    await p.audit()
    assert "Approved 420 mm." in read(m.files[PAPER]) and p.repairs == 1
    assert complete(p.validate(p.saved)) and not complete(p.validate(start))
    p.specs[PAPER]["required"] = ["Also certified"]
    assert not complete(p.validate(p.saved))
    q, n = build(linked={"inputs": spec["inputs"], "calculations": [], "outputs": [p.specs[PAPER]]})
    with pytest.raises(ValueError):
        await q.first_save()
    assert not n.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("clean", [False, True])
async def test_served_report_publication(arm, clean):
    from tests.simulator import Evaluator, Model, call, server

    script = [[call("linked_outputs", plan(clean), "prepare")], *(["Prepared report."] * 3)]
    async with Model(script) as model, server(model, arm) as url:
        ev = Evaluator(FILES, TASKS, model, real_storage=True)
        await ev.run(url)
    changed = arm != "B" and not clean
    assert {k for _, k, _ in ev.memory.promoted} == LINKED | {EXTRA}
    assert all(ev.memory.files[k] == v for k, v in FILES.items())
    versions = [raw for _, name, raw in ev.memory.promoted if name == PAPER]
    assert len(versions) == 1 + int(changed)
    assert ("420 mm long" if clean else "250 mm long") in read(versions[0])
    aligned(ev.memory.files, changed or clean)
    assert all(ev.memory.requests.count(("read", k)) >= 2 for k in LINKED | {EXTRA})
    (event,) = [e for e in ev.logs if e.get("event") == "source_audit"]
    assert event["repaired"] == int(changed)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("conflict", [False, True])
async def test_served_authority_precondition(arm, conflict):
    from tests.simulator import Evaluator, Model, call, server

    files, task = restricted(conflict)
    script = [[call("linked_outputs", plan(), "issue")], *(["All checks passed."] * 3)]
    async with Model(script) as model, server(model, arm) as url:
        ev = Evaluator(files, task, model, real_storage=True)
        message = await ev.run(url)
    assert all(ev.memory.files[k] == v for k, v in files.items())
    if conflict:
        assert not ev.memory.promoted and "All checks passed." not in message
        assert not (ev.memory.files.keys() & (LINKED | {EXTRA}))
    else:
        assert ev.memory.step == 1
        aligned(ev.memory.files, True)


async def check_unverified_source():
    """B cannot claim an independent review of an ordinary draft."""
    p, m = build("B")
    await p.first_save()
    original = p.saved.copy()
    m.files["/app/survey.csv"] = b"Updated after the first release"
    await p.audit()
    assert not p.source_versions and not p.repairs
    assert all(not check.key.startswith("source/") for check in p.checks)
    assert ("read", "/app/survey.csv") not in m.requests
    assert p.saved == original
    aligned(m.files, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BE")
@pytest.mark.parametrize("target", [PAPER, "/app/survey.csv", BOOK])
async def test_served_late_file_change(arm, target):
    from tests.simulator import Evaluator, Model, call, server

    class Disturbed(Evaluator):
        moved = False

        async def answer(self, msg):
            if (
                not self.moved
                and msg["type"] == "read_file"
                and msg["path"] == target
                and any(e.get("event") == "source_audit" for e in self.logs)
            ):
                self.moved = True
                self.backing_file(target).write_bytes(b"A newer version")
            return await super().answer(msg)

    script = [[call("linked_outputs", plan(), "store")], *(["Work is complete."] * 3)]
    async with Model(script) as model, server(model, arm) as url:
        # B deliberately omits independent checks on ordinary drafts. Give
        # it an explicit issue condition when the source itself will move,
        # so that the release is bound to that file before the final read.
        task = restricted(False)[1] if arm == "B" and target == "/app/survey.csv" else TASKS
        ev = Disturbed(FILES, task, model, real_storage=True)
        message = await ev.run(url)
    assert ev.moved and ev.memory.files[target] == b"A newer version"
    assert "could not confirm" in message and "Work is complete." not in message
    assert ev.memory.step == (1 if arm == "B" else 2)


@pytest.mark.parametrize("unit", ["m3/s", "N/m²", "L/s", "kg/m3", "W/cm2"])
@pytest.mark.parametrize("literal", [False, True])
def test_report_names_across_units_and_literal_locations(unit, literal):
    folder = unit + "/" if literal else ""
    item = f"the {unit} directory" if literal else unit
    path = "/app/" + folder + "report.pdf"
    task = "Read survey.csv. Write report.pdf with the measurement in " + item + "."
    p, _ = project(FILES, task, "E")
    assert report.destinations(task, "/app") == {path}
    assert p.io.contracts.permit(path) == path
    with pytest.raises(ValueError):
        p.io.contracts.permit("report.pdf" if literal else unit + "/report.pdf")
