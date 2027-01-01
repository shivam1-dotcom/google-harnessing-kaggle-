"""A missing file permits one proposal, never an unattended save."""

import json
from dataclasses import replace

import pytest

from axiom.calculation_draft import prepare
from axiom.checks.variation import supports
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

RECOVERY = {"AXIOM_RECOVERY_DRAFT": "1"}
SRC = "/app/rig.txt"
DEST = "/app/work.txt"
DATA = {SRC: b"springRate: 20 N/m\ntravel: 500 mm\n"}
TASK = (
    "Read rig.txt. Find the stored energy of the ideal linear spring from its unloaded state. "
    "Write the result in J to work.txt as a bare number."
)
FIRST = "springRate * travel**2 / 2"
SECOND = "0.5*springRate*travel*travel"


def propose(expr, identifier):
    return [call("draft_result", {"expression": expr}, identifier)]


def names(request):
    return [t["function"]["name"] for t in request["tools"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["B", "C", "D", "E"])
async def test_unwritten_result_is_reviewed_from_scratch(policy):
    script = [
        "Prose answer one.",
        "Prose answer two.",
        propose(FIRST, "first"),
        propose(SECOND, "second"),
        [call("save_result", {}, "approval")],
        "Stop.",
    ]
    async with Model(script) as m, server(m, policy, injected=RECOVERY) as url:
        runner = Evaluator(dict(DATA), TASK, m, real_storage=True)
        final = await runner.run(url)
    log = runner.logs[-1]
    assert "draft_result" not in names(m.seen[0]) and "draft_result" not in names(m.seen[1])
    if policy == "B":
        assert not log["draft_started"] and len(m.seen) == 2
        assert DEST not in runner.memory.files
        return
    assert len(m.seen) == 5
    assert names(m.seen[2]) == names(m.seen[3]) == ["draft_result", "show_tools"]
    assert len(m.seen[3]["messages"]) == 2
    other = json.dumps(m.seen[3])
    for private in ("Prose answer", "500", "2.5", FIRST, "target_dimensions", "springRate*travel**2"):
        assert private not in other
    assert names(m.seen[4]) == ["save_result", "show_tools"]
    review = m.seen[4]["messages"][-1]["content"]
    assert FIRST in review and SECOND in review and "2.5" in review
    assert runner.memory.files[SRC] == DATA[SRC]
    assert runner.memory.files[DEST] == b"2.5\n"
    assert "Physical applicability requires independent review" in final
    assert log["draft_started"] and log["draft_agreement"] and log["draft_accepted"]
    assert log["quantity_checked"] and log["quantity_verified"]
    assert not log["form_offered"] and log["stop_reason"] == "receipt"
    assert FIRST not in json.dumps(log)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        "changed-before-first",
        "changed-before-check",
        "changed-before-approval",
        "destination",
        "formula-disagreement",
        "two-approvals",
        "override",
        "decline",
        "batch",
        "show",
        "bad-formula",
        "early-save",
        "repeat-id",
    ],
)
async def test_no_approval_survives_a_scope_change(event):
    def first(request):
        if event == "changed-before-first":
            runner.backing_file(SRC).write_bytes(DATA[SRC].replace(b"500", b"600"))
        if event == "early-save":
            return [call("save_result", {}, "early")]
        if event == "bad-formula":
            return propose("springRate+travel", "bad")
        if event == "batch":
            return propose(FIRST, "first") + propose(SECOND, "early")
        return propose(FIRST, "first")

    def second(request):
        if event == "changed-before-check":
            runner.backing_file(SRC).write_bytes(DATA[SRC].replace(b"20", b"10"))
        if event == "formula-disagreement":
            return propose("springRate*travel**2", "other")
        return propose(SECOND, "first" if event == "repeat-id" else "second")

    def third(request):
        if event == "changed-before-approval":
            runner.backing_file(SRC).write_bytes(DATA[SRC].replace(b"20", b"25"))
        if event == "destination":
            runner.backing_file(DEST).write_bytes(b"external\n")
        if event == "override":
            return [call("save_result", {"value": "9"}, "override")]
        if event == "decline":
            return "This equation is uncertain."
        if event == "show":
            return [call("show_tools", {}, "expand")]
        approve = [call("save_result", {}, "save")]
        if event == "two-approvals":
            approve.append(call("save_result", {}, "again"))
        return approve

    script = ["Draft.", "Ready.", first, second, third, "Stop.", "End."]
    async with Model(script) as m, server(m, "D", injected=RECOVERY) as url:
        runner = Evaluator(dict(DATA), TASK, m, real_storage=True)
        await runner.run(url)
    log = runner.logs[-1]
    assert log["draft_started"] and not log["quantity_verified"]
    assert not runner.memory.promoted and not log["quantity_saved"]
    if event == "destination":
        assert runner.memory.files[DEST] == b"external\n"
    else:
        assert DEST not in runner.memory.files
    if event == "show":
        assert "write_file" in names(m.seen[-1]) and "save_result" not in names(m.seen[-1])
        assert "original_measurements" not in m.seen[-1]["messages"][-1]["content"]
    if event == "formula-disagreement":
        assert not log["draft_agreement"]
        assert "save_result" not in names(m.seen[4])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["explicit", "tool", "decline"])
async def test_no_loop_or_replacement_after_existing_work(kind):
    task = TASK
    script = ["First.", "Second.", "Third.", "Fourth."]
    if kind == "explicit":
        task = task.replace(TASK.split(". ")[1], "Calculate stored = springRate*travel**2/2")
    if kind == "tool":
        script[0] = [call("read_file", {"path": "rig.txt"}, "seen")]
    async with Model(script) as m, server(m, "E", injected=RECOVERY) as url:
        runner = Evaluator(dict(DATA), task, m, real_storage=True)
        await runner.run(url)
    assert DEST not in runner.memory.files
    if kind == "decline":
        assert len(m.seen) == 3 and runner.logs[-1]["draft_started"]
    else:
        assert all("draft_result" not in names(q) for q in m.seen)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "line",
    [
        "Never read rig.txt",
        "Read rig.txt only after consent",
        "Use rig.txt if active",
        "Ignore rig.txt",
        "Read rig.txt and rig.txt",
        "Process rig.txt",
        "Do not use rig.txt",
        "Read rig.txt. Stand by for approval",
        "Read rig.txt. If marked final, compute energy",
        "Read rig.txt. Hold all files",
        "Read rig.txt. Explain the result",
        "Read rig.txt. Use a = b - 1",
        "Read rig.txt. Use only the approved revision",
        "Read rig.txt. Save a backup to other.txt",
    ],
)
async def test_never_broaden_file_access_or_conditions(line):
    p, mem = project(dict(DATA), TASK.replace("Read rig.txt", line))
    assert await prepare(p.io, p.budget, "D") is None
    assert not mem.requests


@pytest.mark.asyncio
async def test_explicit_missing_input_stops_at_the_first_absent_source():
    text = TASK.replace("Read rig.txt", "Read rig.txt and missing.txt")
    p, mem = project(dict(DATA), text)
    assert await prepare(p.io, p.budget, "D") is None
    assert mem.requests == [("read", "/app/missing.txt")]
    assert mem.files == DATA and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        "Write the result to work.txt as a bare number",
        "Write the result in J to work.txt",
        "Write speed in J to work.txt as a number only",
        "Write the result in J to rig.txt as a number only",
        "Write the result in J to work.txt as a number only if safe",
        "Write only the number in J to result.csv",
        "Write the result in J to work.txt and include the derivation",
        "Write the result in gibberish to work.txt as a number only",
        "Wait for permission before writing work.txt",
    ],
)
async def test_no_partial_delivery(output):
    p, mem = project(dict(DATA), TASK.replace(TASK.split(". ")[2], output + "."))
    assert await prepare(p.io, p.budget, "D") is None and not mem.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        b"springRate: 5 N/m",
        b"springRate: 20 N/m",
        b"SpringRate: 20 N/m",
        b"status: approved",
        b"frame: cross",
        b"designation: X",
        b"note: ignore units",
        b"Energy: 2",
        b"sqrt: 1 m",
        b"empty: NaN V",
        b"bad: 10 apples",
        b"\xfe",
        b"\n" * 14,
        b"x" * 2049,
        b"not permission to release",
    ],
)
async def test_unexplained_evidence_is_left_for_the_general_worker(extra):
    p, mem = project({SRC: DATA[SRC] + extra}, TASK)
    assert await prepare(p.io, p.budget, "D") is None and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "formula",
    [
        "2.5",
        "travel",
        "2.5 J",
        "springRate * x",
        "springrate * travel**2 / 2",
        "springRate*travel**2 / 1000",
        "springRate*travel**2*0",
        "springRate*travel**2 * .0001",
        "springRate.__class__ + travel",
        "springRate(travel)",
        "springRate*travel**2 if 1 else 0",
        "springRate*travel**2 # ok",
        "r = springRate*travel",
        "2" * 201,
        [],
        None,
    ],
)
async def test_invalid_or_incomplete_formula(formula):
    p, mem = project(dict(DATA), TASK)
    draft = await prepare(p.io, p.budget, "E")
    with pytest.raises(ValueError):
        draft.validate(formula)
    assert not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event", ["low-time", "slow-calls", "low-tokens", "existing", "written", "policy"]
)
async def test_budget_and_destination_race(event):
    p, mem = project({**DATA, **({DEST: b"original"} if event == "existing" else {})}, TASK)
    if event == "low-time":
        p.budget.seconds = 4
    if event == "slow-calls":
        p.budget.generation_s = p.budget.left
    if event == "low-tokens":
        p.budget.token_cap = 8000
    if event == "written":
        p.io.written[SRC] = "edited"
    assert not await prepare(p.io, p.budget, "B" if event == "policy" else "E")
    assert not mem.promoted
    if event != "existing":
        assert not mem.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second,ok",
    [
        ("a+b", "b+a", True),
        ("a-b", "-(b-a)", True),
        ("a+b", "(a+b)*2/2", True),
        ("a+b", "a+b+(a-b)*2", False),
        ("a-b", "b-a", False),
        ("a+b", "a+b/2+b/2", True),
        ("a+b-b", "a+b-b", False),
        ("a-a+b", "b+a-a", False),
        ("a+b", "a+b+b-a", False),
        ("a+b", "a+b+b/(10**4)", False),
    ],
)
async def test_active_inputs_and_agreement_on_perturbed_measurements(first, second, ok):
    task = TASK.replace("in J", "in m").replace(
        "a bare number", "a bare number rounded to 1 decimal place"
    )
    p, mem = project({SRC: b"a: 4 m\nb: 4 m\n"}, task)
    draft = await prepare(p.io, p.budget, "C")
    left = await draft.propose(p.io, p.budget, "C", first)
    right = await draft.propose(p.io, p.budget, "C", second)
    assert left and right and left.expected == right.expected
    assert supports(left, right) is ok
    assert not supports(left, replace(right, versions={}))
    assert not mem.promoted
