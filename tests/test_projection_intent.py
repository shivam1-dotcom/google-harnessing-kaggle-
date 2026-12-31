"""Exercise register intent separately from the spelling of its paths."""

import pytest

from axiom.checks.files import select_rows
from axiom.projection import Projection, RegisterRequest, focus
from axiom.requirements import Contracts

TASK = (
    "Read racks.csv. Copy Bay IDs M1, N2 in that order. "
    "Write sites.tsv with columns Bay, Line. Preserve literal text."
)


def resolve(text):
    return Contracts.parse(text, "/app")


def project(text):
    c = resolve(text)
    columns = ["Bay", "Line"]
    ids = ["M1", "N2"]
    rows = select_rows(
        b"Bay,Line\nN2,004\nM1,009\n",
        next(iter(c.sources)),
        id_field="Bay",
        ids=ids,
        columns=columns,
        literal=True,
    )
    return Projection.bind(c, rows, next(iter(c.outputs)), columns, ids)


@pytest.mark.parametrize(
    "path", ["sites.tsv", "reports/summary.tsv", '"Round 3.tsv"', "IDs.tsv", "fields.tsv", "sum.tsv"]
)
@pytest.mark.parametrize("source", ["racks.csv", "reverse.csv", "round.csv", "latest/columns.csv"])
def test_paths_cannot_suppress_a_requested_copy(source, path):
    text = TASK.replace("racks.csv", source).replace("sites.tsv", path)
    req = RegisterRequest.bind(resolve(text))
    assert req and req.source == "/app/" + source
    assert project(text).render() == b"Bay\tLine\r\nM1\t009\r\nN2\t004\r\n"


@pytest.mark.parametrize(
    "extra",
    [
        "Sort the rows.",
        "Round the readings.",
        "Rename Line.",
        "Apply round.tmp.",
        "No header.",
        "Convert the labels.",
    ],
)
def test_keep_real_directions_and_unrecognized_terms(extra):
    text = TASK.replace("sites.tsv", "summary.tsv") + " " + extra
    assert RegisterRequest.bind(resolve(text)) is None
    with pytest.raises(ValueError, match="transformations"):
        project(text)


@pytest.mark.parametrize(
    "text",
    [
        TASK.replace("racks.csv", "verbatim.csv").replace("Preserve literal text.", ""),
        TASK.replace("racks.csv", "copy.csv").replace("Copy", "For"),
        TASK.replace("sites.tsv", "copy.tsv").replace("Copy", "For"),
        TASK.replace("sites.tsv", "latest.tsv") + " Use the latest revision.",
        TASK.replace("sites.tsv", "skip.tsv") + " Skip the second record.",
        TASK.replace("Read", "Do not read"),
        TASK.replace("Read", "If available, read"),
    ],
)
def test_paths_cannot_supply_consent(text):
    assert RegisterRequest.bind(resolve(text)) is None


@pytest.mark.parametrize(
    "text",
    [
        "Read M1.csv. Copy Bay N2 to a file with Bay and Line. Write sites.tsv.",
        "Read racks.csv. Copy Bay M1 and N2. Write Line.tsv.",
        "Read racks.csv. Copy M1 and N2 with Line. Write Bay.tsv.",
    ],
)
def test_paths_cannot_supply_ids_or_headings(text):
    with pytest.raises(ValueError, match="spell requested"):
        project(text)


def test_no_offer_from_name_without_a_selection():
    assert not focus(resolve("Read records.csv. Write copy.tsv."))
