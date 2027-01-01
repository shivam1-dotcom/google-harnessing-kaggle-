"""No change to approved dependencies may pass through the table compiler."""

from dataclasses import replace

import pytest

from axiom.checks import State
from axiom.repair import Regression
from tests.test_live_schedules import DEST, PROMPT
from tests.test_schedules import UPDATES, build

TABLE = "/app/values.csv"


async def planned(policy="E"):
    p, m, schedule = await build(PROMPT)
    p.policy = policy
    offered = schedule.proposal(p.io, p.budget, policy)
    assert offered
    p.plan(**schedule.compile(offered.restore(schedule)))
    await p.bind_citations(dict(schedule.versions))
    files = {path: await p.compose(path, spec) for path, spec in p.specs.items()}
    return p, m, schedule, offered, files


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", list("CDE"))
async def test_unchanged_result_needs_the_same_sources_and_exact_delivery(policy):
    p, m, f, offer, files = await planned(policy)
    receipt = offer.delivery(f, p, files)
    versions = dict(f.versions)
    hashes = dict(receipt.outputs)
    task = p.io.contracts.instruction
    assert receipt.require(files) == versions
    assert receipt.require({TABLE: files[TABLE]}) == versions
    assert not receipt.require({"/app/unrelated.txt": b"data"})
    assert receipt.check(task, versions, hashes).state == State.PASS
    assert receipt.check(task + " Revised.", versions, hashes).state == State.UNKNOWN
    for name in versions:
        wrong = {**versions, name: "0" * 64}
        assert receipt.check(task, wrong, hashes).state == State.UNKNOWN
        assert (
            receipt.check(task, {k: v for k, v in versions.items() if k != name}, hashes).state
            == State.UNKNOWN
        )
        with pytest.raises(Regression):
            receipt.require({name: b"new observation"})
    for name in files:
        assert receipt.check(task, versions, {**hashes, name: None}).state == State.UNKNOWN
        with pytest.raises(Regression):
            receipt.require({name: files[name] + b" "})
    # Changing caller-owned maps must not change the approved content.
    versions.clear()
    hashes.clear()
    files.clear()
    assert len(receipt.sources) == 2 and len(receipt.outputs) == 3
    assert m.promoted == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "observations",
        "fact",
        "expression",
        "format",
        "worksheet",
        "cache",
        "issue",
        "target",
        "order",
        "relations",
        "proof",
        "plan",
        "instruction",
        "stale",
        "unconfirmed",
        "role",
        "dependency",
        "source",
    ],
)
async def test_recompiled_project_must_match_the_preview_and_the_evidence(change):
    p, m, f, offer, files = await planned()
    key = "row1_power"
    if change == "observations":
        p.readings.clear()
    if change == "fact":
        p.facts[key] = p.facts["row0_power"]
    if change == "expression":
        p.calcs[key]["expression"] += "*1"
    if change == "format":
        p.specs[TABLE]["rows"][0][1] = "Power (kW)"
    if change == "worksheet":
        link = p.specs[DEST]["_links"]["C3"]
        p.specs[DEST]["_links"]["C3"] = replace(link, formula="=3.6")
    if change == "issue":
        operand = next(iter(p.readings))
        p.facts[operand] = replace(p.facts[operand], revisions=("another",))
        p.graph.nodes[operand] = p.facts[operand]
    if change == "cache":
        p.graph.nodes.pop(key)
    if change == "target":
        files.pop(DEST)
    if change == "order":
        p.specs[DEST]["rows"].reverse()
    if change == "relations":
        p.relations = p.relations[1:]
    if change == "proof":
        p.graph.checked[key] = {"unrelated"}
    if change == "plan":
        offer = replace(offer, plan="0" * 64)
    if change == "instruction":
        p.io.contracts.instruction += " Use a new issue."
    if change == "stale":
        p.graph.stale.add(key)
    if change == "unconfirmed":
        p.graph.unconfirmed.add(key)
    if change == "role":
        f.forms[0].symbols.clear()
    if change == "dependency":
        p.graph.upstream.clear()
    if change == "source":
        f.versions[UPDATES] = "0" * 64
    with pytest.raises(ValueError):
        offer.delivery(f, p, files)
    assert not p.saved and not m.promoted
