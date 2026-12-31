"""Issue status survives document line conventions and malformed duplicate measurements."""

from decimal import Decimal

import pytest

from axiom.checks import State
from axiom.checks.sources import read_primary, resolve
from tests.fixtures import beam
from tests.memory import project


def parse(text):
    return read_primary(text.encode("utf8"), {"path": "schedule.txt", "field": "height"})


@pytest.mark.parametrize("sep", ["\n", "\r\n", "\r", "\u2028"])
@pytest.mark.parametrize("status", ["draft", "superseded", "approved"])
def test_document_authority_remains_attached_to_measurement(sep, status):
    raw = sep.join(
        [
            "status: " + status,
            "revision: P3",
            "supersedes: P1",
            "height: 2000 mm",
            "frame: Local-A",
            "lineage: survey-1",
            "",
        ]
    )
    row = parse(raw)
    source = row.source
    assert source.status == status
    assert source.revision == "P3" and source.supersedes == "P1"
    assert source.frame == "Local-A" and source.lineage == "survey-1"
    choice = resolve([row], "m", "Local-A")
    assert choice.state == (State.PASS if status == "approved" else State.UNKNOWN)
    assert choice.value == (2 if status == "approved" else None)


@pytest.mark.parametrize(
    "text",
    ["", "?", "42", "5.1 pending issue", "2.5 m to be verified", "not issued", "5,2 m", "2 m +/- 1 mm"],
)
@pytest.mark.parametrize("order", [True, False])
def test_non_numeric_duplicate_is_still_a_duplicate(text, order):
    lines = ["height: 1 m", "Height = " + text]
    with pytest.raises(ValueError):
        parse("\r\n".join(lines if order else lines[::-1]))


@pytest.mark.parametrize(
    "line", ["status: draft", "status:", "revision: P2", "frame: local-B", "lineage: second"]
)
def test_conflicting_title_block_with_windows_line_endings(line):
    with pytest.raises(ValueError):
        parse(
            "height: 1 m\r\nstatus: approved\r\nrevision: P1\r\nframe: local-A\r\nlineage: first\r\n"
            + line
            + "\r\n"
        )


@pytest.mark.parametrize(
    "v,expected", [(".515", ".515"), ("-.20", "-.2"), ("+.001e3", "1"), ("2.45e-2", ".0245")]
)
def test_valid_decimal_readings(v, expected):
    assert parse("height: " + v + " m\n").value == Decimal(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad", ["status: draft", "status: superseded", "line load: unknown", "line load = 3600"]
)
async def test_draft_or_duplicate_does_not_rewrite_correlated_outputs(bad):
    files, text, plan = beam(clean=True)
    files["/app/load.txt"] = ("line load: 14 kN/m\r\nrevision: Q1\r\n" + bad + "\r\n").encode()
    instance, mem = project(files, text, "E")
    await instance.run(**plan)
    assert instance.repairs == 0
    assert instance.facts["w"].value == 8
    assert any(c.key == "source/w" and c.state == State.UNKNOWN for c in instance.checks)
    assert all(mem.files[p] == raw for p, raw in files.items())


@pytest.mark.asyncio
async def test_windows_document_governs_all_linked_outputs():
    files, text, plan = beam(clean=True)
    files["/app/load.txt"] = b"line load: 14 kN/m\r\nrevision: Q1\r\nstatus: approved\r\n"
    instance, mem = project(files, text, "E")
    await instance.run(**plan)
    assert instance.repairs == 1
    assert instance.facts["w"].value == 14
    assert instance.facts["total"].value == 91
    assert instance.facts["left"].value == Decimal("45.5")
    assert all(c.state == State.PASS for c in instance.checks)
    assert set(instance.regenerated) == {"/app/memo.md", "/app/schedule.xlsx", "/app/calculation.csv"}
    assert mem.files["/app/unrelated.txt"] == b"Area 10 m2.\n"
