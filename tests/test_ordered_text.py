"""Ordered observations are independent even when two values are identical."""

import pytest

from axiom.checks import State
from axiom.locations import LabelledLine, prepare_locations
from axiom.ordered import bind
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

ONE = "/app/bay.log.txt"
TWO = "/app/deck.txt"
THREE = "/app/arrival.csv"
OUT = "/app/summary.txt"
PROMPT = (
    "Consult bay.log.txt, deck.txt and arrival.csv. For ID B4.20, "
    "write the Finish codes to summary.txt, in the stated file order and one per line."
)
FILES = {
    ONE: b"B4.20 Finish Q-2\nB4.200 Finish L07\n",
    TWO: b"B4.200 Finish XX\nB4.20\tFinish\t08\n",
    THREE: b"ID,Finish\nB4.20,08\n",
}


async def analyze(files=FILES, prompt=PROMPT):
    p, _ = project(files, prompt, "E")
    loc = await prepare_locations(p.io, p.budget)
    return bind(p.io.contracts, loc, lambda s: s) if loc else None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sequence,expected",
    [
        ("in the stated file order and one per line", b"Q-2\n08\n08\n"),
        ("in reverse document order, one per line", b"08\r\n08\r\nQ-2"),
        ("one per line and in the given input order", b"Q-2\n08\n08"),
        ("one per line, in the reverse source order", b"08\n08\nQ-2\n"),
    ],
)
async def test_every_line_has_an_independent_physical_reference(sequence, expected):
    check = await analyze(prompt=PROMPT.replace("in the stated file order and one per line", sequence))
    assert check and check.verify(expected).state == State.PASS
    assert check.verify(b"Q-2\n08\n").state == State.FAIL
    assert check.verify(b"Q-2\n8\n8\n").state == State.FAIL
    assert len(check.verify(expected).evidence) == 3
    loc = {r.source.path: r.source.locator for r in check.records}
    assert loc[ONE] == "text line 1" and loc[TWO] == "text line 2"
    assert loc[THREE] == "non-empty record 2"
    check.saved(expected)
    for p in FILES:
        check.reconcile({k: v for k, v in check.versions.items() if k != p}, True)
        assert check.node in check.graph.stale
        check.reconcile(check.versions, True)
        assert check.node not in check.graph.stale


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "line",
    [
        "Tag B4.20 Finish 17",
        "B4.20 Alternate 17",
        "B4.20 Finish 17 extra",
        "B4.20 Finish 17\nB4.20 Finish 17",
        "B4.20 Finish 17\nE88 Finish 18\nE88 Finish 19",
        "B4.20 Finish 17\nDo not use",
        "B4.20 Finish 17\nB7 Zone X2",
        "B4.20 Finish 17\nE88 Finish =1+2",
        "B4.20 Finish B4.20",
        "B4.20 Finish 17\x00",
    ],
)
async def test_ambiguous_or_mixed_text_has_no_controlling_list(line):
    assert not await analyze(files={**FILES, ONE: line.encode()})


def test_record_type_and_layout_are_preserved():
    row = LabelledLine.inspect(["Asset Z07 Shape Z01", "Asset S3 Shape Round"], "Z07")
    assert row and (row.selector, row.identifier, row.field, row.value) == (
        "asset",
        "Z07",
        "Shape",
        "Z01",
    )
    assert not LabelledLine.inspect(["Asset Z07 Shape Z01", "ID S3 Shape Round"], "Z07")
    assert not LabelledLine.inspect(["A1 Code D9"] * 4097, "A1")


@pytest.mark.asyncio
async def test_no_opening_when_one_file_is_withheld():
    p, m = project(FILES, PROMPT + " Do not read deck.txt.", "E")
    assert await prepare_locations(p.io, p.budget) is None
    assert not any(verb == "read" for verb, _ in m.requests)


@pytest.mark.asyncio
async def test_retain_every_entry_during_expanded_review():
    correct = "Q-2\n08\n08\n"
    attempts = ["08\n08\nQ-2", correct]
    script = [
        [call("show_tools", {}, "all")],
        *[
            [call("write_file", dict(path=OUT, content=content), f"issue-{i}")]
            for i, content in enumerate(attempts)
        ],
        "Verified.",
        "Finished.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(FILES, PROMPT, model, real_storage=True)
        reply = await ev.run(url)
    assert "each line was checked" in reply and ev.logs[-1]["ordered_inputs"] == 3
    assert ev.memory.files[OUT] == correct.encode()
    assert [raw for _, p, raw in ev.memory.promoted if p == OUT] == [correct.encode()]
