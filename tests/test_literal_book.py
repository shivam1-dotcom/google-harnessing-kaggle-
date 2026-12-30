"""Cell restrictions are independent of cached display and of the proposed method."""

from io import BytesIO
from zipfile import ZipFile

import openpyxl
import pytest

from axiom.cell_scope import requires_literals
from axiom.checks import State
from axiom.checks.files import inspect_file
from axiom.project import complete
from axiom.repair import Regression
from axiom.requirements import Contracts
from tests import test_delivery
from tests.memory import project
from tests.test_live_workbooks import BOOK, FILES, TASK, request

STATIC = "Read survey.csv and width.txt. Create areas.xlsx and summary.md. No formulas."
DEST = "/app/book.xlsx"
worker = test_delivery.worker


def make(kind):
    b = openpyxl.Workbook()
    b.active.append(["ID", "Length"])
    b.active.append(["X97", 26])
    sheet = b.create_sheet("Measurements")
    sheet.append(["ID", "Length"])
    sheet.append(["X97", 26])
    cell = sheet["B2"]
    if kind in {"hidden", "stale", "blank", "cached"}:
        sheet.sheet_state = "veryHidden"
        sheet.row_dimensions[2].hidden = True
        cell.value = "=13*2"
    elif kind == "string":
        cell.value = "=literal"
        cell.data_type = "s"
    raw = BytesIO()
    b.save(raw)
    b.close()
    if kind not in {"stale", "blank", "cached", "broken"}:
        return raw.getvalue()
    out = BytesIO()
    with ZipFile(raw) as z, ZipFile(out, "w") as new:
        for name in z.namelist():
            data = z.read(name)
            if name == "xl/worksheets/sheet2.xml":
                old = data
                if kind == "stale":
                    data = data.replace(b'ref="A1:B2"', b'ref="A1:A1"')
                elif kind == "blank":
                    data = data.replace(b"<f>13*2</f>", b'<f t="shared" si="1"/>')
                elif kind == "cached":
                    data = data.replace(b"<v></v>", b"<v>26</v>")
                else:
                    data = data[:-4]
                assert data != old
            new.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize("kind", ["string", "numbers", "hidden", "stale", "blank", "cached", "broken"])
def test_check_the_entire_physical_workbook(kind):
    raw = make(kind)
    controls = kind in {"string", "numbers"}
    rows = inspect_file(BOOK, raw, literal_cells=True)
    assert complete(rows) == controls
    if kind != "broken":
        (check,) = [r for r in rows if r.key.endswith("/literal_cells")]
        assert (check.state == State.PASS) == controls


@pytest.mark.parametrize(
    "task",
    [
        STATIC,
        TASK,
        STATIC.replace("No formulas.", "No formulas in the ID column."),
        STATIC.replace("summary.md", "side.xlsx and summary.md"),
    ],
)
def test_only_a_sole_literal_book_gets_the_ban(task):
    c = Contracts.parse(task, "/app")
    assert requires_literals(c, BOOK) == (task == STATIC)
    assert not requires_literals(c, "/app/source.xlsx")
    assert not requires_literals(c, "/app/summary.md")


@pytest.mark.asyncio
async def test_reject_live_cells_before_any_staging_or_read():
    p, m = project(FILES, STATIC, "E")
    with pytest.raises(ValueError, match="literal values"):
        p.plan(**request())
    assert not m.requests and not m.promoted
    p, m = project(FILES, STATIC, "E")
    plan = request()
    row = plan["outputs"][0]["rows"][1]
    row[3:] = ["{{area}}", "{{adjusted}}"]
    await p.run(**plan)
    assert m.promoted and complete(inspect_file(BOOK, m.files[BOOK], literal_cells=True))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["hidden", "cached", "stale", "blank", "broken"])
async def test_publish_retains_previous_good_bytes_and_final_audit_rechecks(worker, kind):
    w = worker
    w.contracts.instruction += "\nNo formulas."
    w.session.instruction = w.contracts.instruction
    temp = w.io.scratch + "/analysis.xlsx"
    params = dict(files={DEST: temp})
    first = make("numbers")
    w.session.files[temp] = first
    await w.dispatch("publish_files", params)
    before = len(w.session.promoted)
    w.session.files[temp] = make(kind)
    with pytest.raises(Regression):
        await w.dispatch("publish_files", params)
    assert w.session.files[DEST] == first and len(w.session.promoted) == before
    w.session.files[DEST] = w.session.files[temp]
    tests = await w.dispatch("verify_file", dict(path=DEST))
    assert any(x["state"] != State.PASS for x in tests)
    failures = await w.audit()
    assert any(t["key"].startswith("file/" + DEST) for t in failures)
    assert ("read", temp) in w.session.requests


@pytest.mark.asyncio
async def test_unknown_book_does_not_use_the_unverified_output_exception(worker, monkeypatch):
    from axiom.checks import sources

    worker.contracts.instruction += "\nNo formulas."
    temp = worker.io.scratch + "/created.xlsx"
    worker.session.files[temp] = make("numbers")
    monkeypatch.setattr(sources, "MAX_CELLS", 5)
    with pytest.raises(Regression):
        await worker.dispatch("publish_files", dict(files={DEST: temp}))
    assert not worker.session.promoted and DEST not in worker.session.files
