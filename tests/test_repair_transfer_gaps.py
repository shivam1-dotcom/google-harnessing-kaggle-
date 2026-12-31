"""Don't mix a fresh instrument calibration with an unverified second gauge."""

import pytest

from axiom.checks import State
from axiom.checks.sources import spreadsheet
from axiom.repair import Regression
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_repair_transfer_selective import DUTY, ENERGY, GAUGES, REGISTER, TASK, pump

TRAVEL = "/app/travel.txt"
FORCE = "/app/thrust.txt"


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("missing", ["suction", "discharge"])
async def test_missing_calibration_holds_linked_corrections_only(policy, missing):
    files, plan = pump(reverse=missing == "discharge")
    files[REGISTER] = files[REGISTER].replace(
        b",265,505,", b",,505," if missing == "suction" else b",265,,"
    )
    files["/app/run.txt"] += b"speed: 2 km/h\nface: 600 mm2\n"
    for key, unit, draft in [("speed", "km/h", 3), ("face", "mm2", 610)]:
        plan["inputs"].append(
            dict(key=key, unit=unit, value=draft, sources=[dict(path="run.txt", field=key)])
        )
    other = "discharge" if missing == "suction" else "suction"
    # The thrust uses only the readable gauge. Its correction still depends
    # on that gauge being free to change. Travel shares a confirmed time with
    # the energy calculation, but is independent of the failed calibration.
    plan["calculations"].extend(
        [
            dict(key="force", expression=other + "*face", unit="N"),
            dict(key="distance", expression="speed*time", unit="km"),
        ]
    )
    plan["outputs"].extend(
        [dict(path=FORCE, text="Force {{force}} N"), dict(path=TRAVEL, text="Travel {{distance}} km")]
    )
    p, mem = project(files, TASK + " Save thrust.txt and travel.txt.", policy)
    p.plan(**plan)
    await p.first_save()
    initial = dict(p.saved)
    await p.audit()
    assert p.changed == [TRAVEL] and mem.files[TRAVEL] == b"Travel 10 km\n"
    assert all(mem.files[path] == initial[path] for path in (GAUGES, DUTY, ENERGY, FORCE))
    assert spreadsheet(mem.files[DUTY])[1][1] == [240, 7.68]
    assert mem.files[ENERGY] == b"Energy 38.4 kWh\n"
    assert {c.key: c.state for c in p.checks if c.state != State.PASS} == {
        "source/" + missing: State.UNKNOWN,
        "source/" + other: State.FAIL,
        "source/face": State.FAIL,
    }
    assert not p.graph.pending()
    if policy != "C":
        assert p.regenerated == [TRAVEL] and p.recomputed == ["distance"]


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat_known", [False, True])
async def test_review_requires_a_complete_pair_before_replacing_any_results(repeat_known):
    files, plan = pump()
    suction, discharge = plan["inputs"][:2]
    pair = [{**suction, "value": 265}, {**discharge, "value": 505}]
    suction["sources"] = []
    p, mem = project(files, TASK, "E")
    await p.run(**plan)
    assert p.report()["unresolved"] and not p.repairs
    with pytest.raises(Regression):
        await p.reconsider(pair[1:])
    assert mem.step == 1
    # It is enough to supply just the missing reference when the other
    # correction still has exactly its original governing proof.
    revised = await p.reconsider(pair if repeat_known else pair[:1])
    assert revised.changed == [GAUGES] and not revised.report()["unresolved"]
    assert mem.files[GAUGES] == b"In,Out,Mean\n265,505,385\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["B2", ""])
async def test_review_cannot_replace_or_lose_the_proof_for_another_held_input(link):
    files, plan = pump()
    suction = plan["inputs"][0]
    suction["sources"] = []
    files["/app/response.csv"] = (
        files[REGISTER].splitlines(keepends=True)[0] + f"P-019,265,519,F8,current,{link}\n".encode()
    )
    p, mem = project(files, TASK, "E")
    await p.run(**plan)
    extra = dict(path="response.csv", field="suction [kPa]", match={"tag": "P-019"})
    with pytest.raises(Regression):
        await p.reconsider([{**suction, "value": 265, "sources": [extra]}])
    assert mem.step == 1 and p.facts["discharge"].value == 430 and not p.repairs


@pytest.mark.asyncio
async def test_manual_proposal_cannot_ignore_a_known_gap_in_the_same_calculation():
    files, plan = pump()
    suction, discharge = plan["inputs"][:2]
    pair = [{**suction, "value": 265}, {**discharge, "value": 505}]
    suction["sources"] = []
    p, mem = project(files, TASK, "B")
    await p.run(**plan)
    assert not p.evidence
    with pytest.raises(Regression):
        await p.reconsider(pair[1:])
    assert mem.step == 1 and mem.files[ENERGY] == b"Energy 38.4 kWh\n"
    revised = await p.reconsider(pair)
    assert revised.changed == [GAUGES] and set(revised.evidence) == {"suction", "discharge"}


@pytest.mark.asyncio
@pytest.mark.parametrize("supply_missing", [False, True])
async def test_worker_review_releases_only_the_verified_calibration(supply_missing):
    files, plan = pump()
    suction, discharge = plan["inputs"][:2]
    change = {**suction, "value": 265} if supply_missing else {**discharge, "value": 505}
    suction["sources"] = []
    steps = [
        [call("linked_outputs", plan, "pump")],
        [call("review_inputs", dict(path=GAUGES, changes=[change]), "resolve")],
        "Ready.",
        "Reviewed.",
    ]
    async with Model(steps) as script, server(script, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator(files, TASK, script, real_storage=True)
        await ev.run(url)
    audit = next(row for row in ev.logs if row["event"] == "source_audit")
    assert audit["repaired"] == audit["regenerated"] == 0
    assert [k for step, k, _ in ev.memory.promoted if step > 1] == ([GAUGES] if supply_missing else [])
    assert ev.memory.files[ENERGY] == b"Energy 38.4 kWh\n"
    assert ev.logs[-1]["repairs"] == int(supply_missing)
    assert ev.logs[-1]["unknown_checks"] == ev.logs[-1]["check_failures"] == int(not supply_missing)
