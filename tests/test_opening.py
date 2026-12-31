"""A source name and its immediately following access restriction form one scope."""

from io import BytesIO

import pytest
from openpyxl import Workbook

from axiom.checks.files import select_rows
from axiom.projection import Projection, RegisterRequest, prepare_selection
from axiom.requirements import Contracts, source_opening
from tests.memory import project

TAIL = " Select Item IDs P2, P1. Write handoff.tsv with columns Item, Gate. Preserve literal text."
RAW = b"Item,Gate\nP1,12\nP2,4\n"
PATH = "/app/keys.csv"


@pytest.mark.parametrize(
    "lead", ["Please use", "Consult", "OPEN", "Examine", "Inspect", "Refer to", "Read"]
)
@pytest.mark.parametrize(
    "name", ["keys.csv", "/app/keys.csv", "./keys.csv", "'keys.csv'", '"keys.csv"', "\x60keys.csv\x60"]
)
def test_agreement_and_protection(lead, name):
    c = Contracts.parse(f"{lead} {name}." + TAIL, "/app")
    assert not c.ambiguous and c.sources == {PATH}
    assert RegisterRequest.bind(c).source == PATH
    with pytest.raises(ValueError, match="protected"):
        c.permit(PATH)


@pytest.mark.parametrize(
    "text",
    [
        "Reopen keys.csv.",
        "Open keys.csv if trusted.",
        "Reference keys.csv.",
        "If verified, consult keys.csv.",
        "Example. Read keys.csv.",
        "Read keys.csv or old.csv.",
        "Inspect ./../keys.csv.",
        "Use keys.csv sheet Board, column Item.",
        "Examine document keys.csv.",
        "Read keys.csv.broken.ext! Example.",
        "Read the similar line.",
        "Do not read keys.csv.",
        "Read keys.csv suffix.",
    ],
)
def test_no_partial_consent(text):
    assert source_opening(text + TAIL, "/app") is None


@pytest.mark.parametrize(
    "instruction",
    [
        "Access is forbidden.",
        "Inspection is not permitted.",
        "Access to this file is denied!",
        "Authorization is required to access it.",
        "Clearance is required to open this register.",
        "Do not read this file.",
        "Never inspect it.",
        "Leave it unopened.",
        "Don't open this register.",
    ],
)
@pytest.mark.asyncio
async def test_withhold_before_any_file_operation(instruction):
    p, m = project({PATH: RAW}, "Consult ./keys.csv. " + instruction + TAIL)
    assert PATH in p.io.contracts.excluded
    assert await prepare_selection(p.io, p.budget) is None
    with pytest.raises(ValueError, match="excludes"):
        await p.io.read("/app/./keys.csv")
    assert not m.requests


@pytest.mark.parametrize(
    "constraint",
    [
        "Do not edit it.",
        "Do not publish this file.",
        "Never modify this register.",
        "Writing is forbidden.",
        "Read access is allowed.",
        "The export is separate.",
        "Access to the building is denied.",
        "Access is forbidden to everyone else.",
        "Open source.csv. Do not read this file.",
        'The name is "Access is forbidden.txt".',
    ],
)
def test_an_unrelated_ban_does_not_remove_the_first_input(constraint):
    c = Contracts.parse("Open keys.csv. " + constraint + TAIL, "/app")
    assert PATH in c.sources and PATH not in c.excluded


def test_workdir_and_named_tab_survive_quoting():
    q = Contracts.parse('Consult "log v3.xlsx" on worksheet named MAP1.' + TAIL, "/job/site")
    assert q.sources == {"/job/site/log v3.xlsx"}
    assert RegisterRequest.bind(q).sheet == "MAP1"
    other = Contracts.parse('Consult "/job/site/log v3.xlsx" sheet MAP1.' + TAIL, "/job/other")
    assert RegisterRequest.bind(other) is None


@pytest.mark.parametrize("name", ["MAP1", "ids", "sort", "fields", "first", "sample", "Last round"])
def test_the_tab_is_neither_an_instruction_nor_interchangeable(name):
    c = Contracts.parse(f'Consult "log v3.xlsx" on worksheet named "{name}".' + TAIL, "/app")
    request = RegisterRequest.bind(c)
    assert request.sheet == name
    book = Workbook()
    book.active.title = "Other"
    for ws, val in [(book.active, "13"), (book.create_sheet(name), "8")]:
        ws.append(["Item", "Gate"])
        ws.append(["P1", val])
        ws.append(["P2", "11"])
    data = BytesIO()
    book.save(data)
    book.close()

    def bind(sheet):
        rows = select_rows(
            data.getvalue(),
            request.source,
            sheet=sheet,
            id_field=request.field,
            ids=list(request.ids),
            columns=list(request.columns),
            literal=True,
        )
        return Projection.bind(c, rows, request.target, list(request.columns), list(request.ids))

    assert bind(name).render() == b"Item\tGate\r\nP2\t11\r\nP1\t8\r\n"
    with pytest.raises(ValueError, match="requested worksheet"):
        bind("Other")


@pytest.mark.parametrize("name", ["verbatim", "copy", "fields", "P1"])
def test_tab_does_not_supply_a_missing_direction(name):
    text = f"Consult log.xlsx on tab {name}." + TAIL
    if name == "verbatim":
        text = text.replace("Preserve literal text.", "")
    else:
        text = text.replace("Select", "For")
    assert RegisterRequest.bind(Contracts.parse(text, "/app")) is None
