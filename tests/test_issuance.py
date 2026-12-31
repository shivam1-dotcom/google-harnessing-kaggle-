"""A task can explicitly forbid even a provisional output at the requested path."""

import pytest

import taskbridge
from axiom.requirements import Contracts
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

SRC = "/app/rates.csv"
DST = "/app/area.md"
HOLD = "If the applicable issue is unclear, write no files."
TEXT = "Read rates.csv. Save area.md. " + HOLD
HEADER = b"Part,Height,Unit,Revision,Status,Supersedes\n"
ROW = b"A7,1,m,R1,approved,\n"
CHANGED = b"A7,1500,mm,R2,approved,R1\n"
CONFLICT = b"A7,4500,mm,R3,current,\n"


def plan():
    return dict(
        inputs=[
            dict(
                key="side",
                value=1,
                unit="m",
                sources=[dict(path="rates.csv", match={"Part": "A7"}, field="Height")],
            )
        ],
        calculations=[dict(key="area", expression="side**2", unit="m2")],
        outputs=[dict(path="area.md", text="Area {{area}} m2.")],
    )


@pytest.mark.parametrize(
    "gate",
    [
        HOLD,
        "Unless the issue is reviewed, do not alter this source.",
        "WHEN THE CONTROLLING REVISION CANNOT BE VERIFIED, THEN SAVE NO FILE.",
        "Do not produce outputs until the authoritative issue is confirmed.",
        "If the governing issue is unknown, never publish any files and report the conflict.",
    ],
)
def test_an_explicit_issued_file_gate(gate):
    expected = "alter" not in gate
    c = Contracts.parse("Read facts.csv. Save size.tsv.\n" + gate, "/app")
    assert c.require_issue == expected
    assert ("before_publication" in c.brief()) == expected


@pytest.mark.parametrize(
    "clause",
    [
        "Do not write any files to the input directory.",
        "If the applicable issue is unclear, write a discrepancy file.",
        "Use a provisional draft when the governing issue is unknown.",
        "Do not save any files unless the approved budget is available.",
        "For example, if the governing revision is unresolved, write no output.",
        "If the governing revision is unresolved, write no file except a status report.",
        'Refer to "When the applicable issue is unclear, write no files.txt".',
        "If the governing revision is unresolved, do not modify files.",
        "If the current revision is unresolved, do not write the archive.",
    ],
)
def test_other_obligations_do_not_disable_drafts(clause):
    assert not Contracts.parse("Read rates.csv. Save area.md. " + clause, "/app").require_issue


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "BCDE")
@pytest.mark.parametrize("order", [ROW + CHANGED, CHANGED + ROW])
async def test_skip_stale_publication_and_validate_at_the_first_destination(policy, order):
    p, m = project({SRC: HEADER + order}, TEXT, policy)
    out = await p.run(**plan())
    assert not out["unresolved"]
    assert [raw for _, k, raw in m.promoted if k == DST] == [b"Area 2.25 m2.\n"]
    assert m.files[SRC] == HEADER + order and p.saved[DST] == m.files[DST]
    assert "area" in p.recomputed and not p.graph.stale


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows",
    [
        ROW + CONFLICT,
        ROW.replace(b"approved", b"pending"),
        ROW.replace(b"R1", b""),
        ROW.replace(b"approved", b""),
        ROW.replace(b"R1,approved", b","),
        ROW.replace(b"A7", b"A70"),
        ROW.replace(b"approved", b"draft"),
        ROW + CONFLICT.replace(b"4500", b"1000"),
        b"",
    ],
)
async def test_insufficient_or_tied_revision_keeps_the_destination_absent(rows):
    p, m = project({SRC: HEADER + rows}, TEXT, "E")
    with pytest.raises(ValueError, match="withheld"):
        await p.run(**plan())
    assert m.files == {SRC: HEADER + rows} and not m.promoted


@pytest.mark.asyncio
async def test_unrelated_issued_measurement_cannot_launder_an_assumption():
    p, m = project({SRC: HEADER + ROW}, TEXT, "E")
    request = plan()
    request["inputs"] = [dict(key="side", value=1, unit="m"), {**request["inputs"][0], "key": "unused"}]
    with pytest.raises(ValueError, match="withheld"):
        await p.run(**request)
    assert not m.promoted and DST not in m.files


@pytest.mark.asyncio
async def test_freeform_command_cannot_bypass_the_issue_gate():
    p, m = project({SRC: HEADER + ROW}, TEXT, "C")
    with pytest.raises(ValueError, match="governing revision"):
        await p.io.command("pwd")
    assert not m.requests


@pytest.mark.asyncio
async def test_changed_version_rejected_before_commit():
    p, m = project({SRC: HEADER + ROW}, TEXT, "E")

    async def guard(_):
        m.files[SRC] = HEADER + ROW + CONFLICT
        return {}

    p.plan(**plan())
    with pytest.raises(taskbridge.TaskError, match="command failed"):
        await p.first_save(guard)
    assert not m.promoted and DST not in m.files
    assert m.files[SRC] == HEADER + ROW + CONFLICT


@pytest.mark.asyncio
async def test_bridge_no_early_write_after_conflict_or_worker_fallback():
    steps = [
        [call("linked_outputs", plan(), "a")],
        [call("write_file", dict(path="area.md", content="Area 1 m2."), "b")],
        "Done.",
        "Done.",
        "Done.",
    ]
    async with Model(steps) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        e = Evaluator({SRC: HEADER + ROW + CONFLICT}, TEXT, model, real_storage=True)
        final = await e.run(url)
    assert not e.memory.promoted and DST not in e.memory.files
    assert "governing revision" in final and not final.startswith("Done.")


@pytest.mark.asyncio
async def test_unconditional_work_keeps_the_provisional_save_and_repair():
    p, m = project({SRC: HEADER + ROW + CHANGED}, TEXT.replace(HOLD, ""), "E")
    out = await p.run(**plan())
    assert not out["unresolved"] and out["repairs"] == 1
    assert [v for _, k, v in m.promoted if k == DST] == [b"Area 1 m2.\n", b"Area 2.25 m2.\n"]
