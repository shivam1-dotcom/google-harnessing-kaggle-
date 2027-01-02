"""A plausible magnitude is not permission to save, even for an exact identity."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

import taskbridge
from axiom.checks import State
from axiom.io import sha
from tests.simulator import Evaluator, Model, call, server
from tests.test_mean_review import ASK, FILES, FLAGS, PATH, PRIMARY, SECOND, SOURCE
from tests.test_quantity_contract import accept, offer
from tests.test_quantity_review import names


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "quantity,unit,record",
    [
        ("average speed", "m/s", b"distance: 0 m\nduration: 2 s"),
        ("energy", "kWh", b"mean power: 0 kW\nduration: 15 min"),
        ("average density", "kg/m3", b"mass: 0 g\nvolume: 15 L"),
        ("current", "mA", b"mean current density: 0 A/m2\ncross section: 4 mm2"),
    ],
)
@pytest.mark.parametrize("factor", [0, 1, 2])
async def test_zero_is_not_evidence_of_a_valid_method(monkeypatch, quantity, unit, record, factor):
    monkeypatch.setenv(FLAGS, "1")
    question = ASK.replace("average speed", quantity).replace("m/s", unit)
    q, mem = await offer(question, {PRIMARY: record})
    assert q and q.expected == f"0 {unit}\n".encode()
    project = q.project
    entry = project.calcs["result"]
    entry["expression"] = "(" + entry["expression"] + ")*" + str(factor)
    (observed,) = project.physical()
    (tested,) = project.physical(probe=True)
    assert observed.state == State.PASS
    if factor == 1:
        assert tested.state == State.PASS
    else:
        assert tested.state == State.FAIL and "nonzero" in tested.reason
    assert not mem.promoted and mem.files[PRIMARY] == record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action", ["allow", "decline", "plain", "argument", "stale", "substitute", "lost", "late", "batch"]
)
async def test_mean_worker_observes_the_displayed_snapshot_and_approval(action):
    def decide(request):
        assert names(request) == ["save_result", "show_tools"]
        assert "average speed" in json.dumps(request["messages"])
        if action == "stale":
            # Equal distance in different units. This is still a new record.
            runner.backing_file(PRIMARY).write_bytes(SOURCE.replace(b"2.1 km", b"2100 m"))
        elif action == "late":
            runner.backing_file(PATH).write_bytes(b"preserve")
        elif action == "lost":
            runner.backing_file(PRIMARY).unlink()
        elif action == "plain":
            return "Approved."
        elif action in ("decline", "substitute"):
            return [call("show_tools", {}, "edit")]
        elif action == "argument":
            return [call("save_result", {"unit": "mph"}, "a")]
        elif action == "batch":
            return [call("save_result", {}, "a"), call("save_result", {}, "b")]
        return [call("save_result", {}, "accept")]

    def again(request):
        if action == "substitute":
            return [call("write_file", dict(path="result.txt", content="7 km/h\n"), "other")]
        return "Stop."

    async with (
        Model([decide, again, "Stop.", "Stop."]) as m,
        server(m, "E", injected={FLAGS: "1"}) as url,
    ):
        runner = Evaluator(dict(FILES), ASK, m, real_storage=True)
        await runner.run(url)
    assert runner.logs[-1]["quantity_offered"]
    assert runner.logs[-1]["quantity_verified"] == (action == "allow")
    if action == "allow":
        assert runner.memory.files[PATH] == b"7 m/s\n"
        assert runner.memory.files[PRIMARY] == SOURCE
        assert [p for _, p, _ in runner.memory.promoted] == [PATH]
    else:
        assert not runner.memory.promoted
        assert runner.memory.files.get(PATH) == (b"preserve" if action == "late" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy,flag,interface", [("B", "1", "guided"), ("E", "0", "guided"), ("E", "1", "full")]
)
async def test_opt_in_has_no_effect_on_other_controls(policy, flag, interface):
    async with (
        Model(["Stop."] * 5) as m,
        server(m, policy, injected={FLAGS: flag, "AXIOM_INTERFACE": interface}) as url,
    ):
        runner = Evaluator(dict(FILES), ASK, m, real_storage=True)
        await runner.run(url)
    assert "save_result" not in names(m.seen[0])
    assert not runner.logs[-1]["quantity_offered"] and not runner.memory.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("part", [PRIMARY, SECOND, None])
async def test_original_split_record_guards_a_rounded_value(monkeypatch, part):
    monkeypatch.setenv(FLAGS, "1")
    data = {PRIMARY: b"mass: 500 g\n", SECOND: b"volume: 3 L\n"}
    text = (
        "Read record.txt and other.md. Find the average density. "
        "Write the result in kg/m3 to result.txt as a number only rounded to two decimal places."
    )
    q, mem = await offer(text, data)
    assert q and q.expected == b"166.67\n"
    assert q.project.facts["result"].magnitude == Fraction(500, 3)
    assert q.verify(b"166.670\n").state == State.FAIL
    assert q.verify(b"166.66\n").state == State.FAIL
    if part is None:
        await accept(q)
        assert q.receipt() and mem.files[PATH] == b"166.67\n"
        return
    assert q.current(part, sha(data[part])).state == State.PASS
    assert q.current(part, sha(b"same conclusion")).state == State.UNKNOWN
    mem.files[part] += b"\n"
    with pytest.raises(taskbridge.TaskError, match="command failed, exit=1"):
        await accept(q)
    assert not mem.promoted and PATH not in mem.files and not q.receipt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["formula", "label", "measurement", "caption", "units", "links", "answer"]
)
async def test_reopening_the_same_value_cannot_excuse_a_changed_basis(monkeypatch, change):
    monkeypatch.setenv(FLAGS, "1")
    q, _ = await offer(ASK, FILES)
    assert q
    project = q.project
    if change == "formula":
        project.calcs["result"]["expression"] = "7"
    elif change == "label":
        q.fields["total"]["label"] = "displacement"
    elif change == "measurement":
        q.fields["total"]["value"] = "2.10e1"
    elif change == "caption":
        (rel,) = project.relations
        project.relations = (replace(rel, caption="Different basis"),)
    elif change == "units":
        q.fields["extent"]["unit"] = "h"
    elif change == "links":
        project.readings.clear()
    else:
        project.facts["result"] = project.facts["result"].with_exact(Fraction(70000001, 10000000))
    assert q.verify(q.expected).state != State.PASS
