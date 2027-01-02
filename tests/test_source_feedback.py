"""Outcomes may change the next source read but not the required scope or verdict."""

from dataclasses import replace

import pytest

from axiom.checks import State
from axiom.control import Action, ReviewHistory, Scheduler
from tests.memory import project


def tasks():
    return [
        Action(str(i), "measurement", ("schedule",), 0.7 if i < 5 else 0.1, 1, 1) for i in range(10)
    ]


@pytest.mark.parametrize("disputed", [True, False, None])
@pytest.mark.parametrize("adaptive", [False, True])
def test_feedback_respects_the_unseen_output_and_hard_budget(adaptive, disputed):
    scheduler = Scheduler(adaptive)
    actions = tasks()
    history = ReviewHistory()
    for i in range(4):
        history.record(actions[i], disputed=disputed, witnesses={i})
        scheduler.observe(actions[i], 1)
    next_ = scheduler.choose(actions[4:], 6, 1, history=history)
    assert next_ == actions[5 if adaptive and disputed is False else 4]
    if adaptive:
        assert scheduler.log[-1]["observations"] == (4 if disputed else 0)
    new = replace(actions[4], key="critical", outputs=("plan",))
    assert scheduler.choose([new, *actions[5:]], 6, 1, history=history) == new
    mandate = replace(actions[7], mandatory=True, seconds=100, tokens=999, spend=99)
    assert scheduler.choose([new, *actions[5:], mandate], 0, 0, 0, history=history) == mandate
    assert scheduler.choose([new, *actions[5:]], 0, 0, 0, history=history) is None


def test_update_requires_fresh_evidence_and_cannot_leave_one_visit():
    history = ReviewHistory()
    a = tasks()[0]
    for _ in range(5):
        history.record(a, disputed=False, witnesses={"same"})
        history.record(a, disputed=True, witnesses=set())
        history.record(a, disputed=None, witnesses={"uncertain"})
    assert history.weight(a) == pytest.approx(1.7 / 4)
    for other in [replace(a, family="other"), replace(a, mandatory=True)]:
        assert history.weight(other) == other.uncertainty
    assert history.weight(replace(a, uncertainty=0)) == 0
    assert ReviewHistory().weight(a) == a.uncertainty
    with pytest.raises(ValueError):
        history.record(a, disputed=1, witnesses={"fresh"})
    assert history.seen == {"same"}


def arrangement(against=False):
    files = {}
    entries = []
    for i in range(10):
        key = f"member{i}"
        reading = i + 5
        high = i < 5
        line = f"distance: {reading} m\n".encode()
        refs = []
        for j in range(2 if high else 1):
            name = f"scan{i}_{j}.txt"
            files["/app/" + name] = line
            refs.append(dict(path=name, field="distance"))
        entries.append(dict(key=key, unit="m", value=reading - int(high != against), sources=refs))
    task = "Read the measurement files. Save takeoff.csv with the ten distances in metres."
    rows = [["Tag", "Distance"]] + [[e["key"], "{{" + e["key"] + "}}"] for e in entries]
    return (
        files,
        task,
        dict(inputs=entries, calculations=[], outputs=[dict(path="takeoff.csv", rows=rows)]),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("against", [False, True])
async def test_observations_change_order_but_not_content_or_required_checks(policy, against):
    files, task, plan = arrangement(against)
    worker, mem = project(files, task, policy)
    outcome = await worker.run(**plan)
    assert not outcome["unresolved"] and worker.repairs == 1
    assert all(mem.files[k] == v for k, v in files.items())
    assert mem.files["/app/takeoff.csv"].splitlines()[1:] == [
        f"member{i},{i + 5}".encode() for i in range(10)
    ]
    actions = [a for a in worker.schedule.log if a["action"].startswith("member")]
    assert len(actions) == len({a["action"] for a in actions}) == 10 and all(
        a["mandatory"] for a in actions
    )
    assert set(worker.source_versions) == set(files)
    findings = [c for c in worker.initial if c.key.startswith("source/")]
    assert [c.key for c in findings] == [f"source/member{i}" for i in range(10)]
    assert sum(c.state == State.FAIL for c in findings) == 5
    if policy == "D":
        assert actions[0]["prior"] == actions[0]["weight"]
        assert actions[1]["observations"] == 1
        assert actions[2]["action"] == ("member5" if against else "member2")
    else:
        assert [a["action"] for a in actions] == [f"member{i}" for i in range(10)]


@pytest.mark.parametrize("weight", [-1e-5, 1.01, float("nan"), float("inf")])
def test_ranking_override_requires_a_bounded_number(weight):
    with pytest.raises(ValueError, match="uncertainty weight"):
        tasks()[0].priority(20, 1000, weight=weight)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["missing", "conflicting", "unusable"])
async def test_unresolved_sources_do_not_train_the_next_priority(reason):
    files, task, plan = arrangement(against=True)
    for i in range(4):
        path = f"/app/scan{i}_1.txt"
        if reason == "missing":
            del files[path]
        elif reason == "conflicting":
            files[path] = b"distance: 203 m\n"
        else:
            files[path] = b"distance: 42 s\n"
    worker, mem = project(files, task)
    worker.plan(**plan)
    checks, decisions = await worker.scan()
    assert all(check.state == State.UNKNOWN for check in checks[:4])
    assert all(not decisions[c["key"]].proven for c in plan["inputs"][:4])
    selected = worker.schedule.log[:5]
    assert [a["action"] for a in selected] == [f"member{i}" for i in range(5)]
    assert all(a["observations"] == 0 and a["weight"] == a["prior"] for a in selected)
    assert not mem.promoted and mem.files == files


@pytest.mark.asyncio
async def test_cloned_measurement_is_one_observation_and_revisit_starts_clean():
    files, task, plan = arrangement(against=True)
    for i in range(5):
        plan["inputs"][i]["value"] = 5
        for j in range(2):
            files[f"/app/scan{i}_{j}.txt"] = b"distance: 5 m\n"
    worker, mem = project(files, task)
    worker.plan(**plan)
    for value, expected in [(5, State.PASS), (17, State.FAIL)]:
        for name in files:
            if int(name.split("scan")[1].split("_")[0]) < 5:
                mem.files[name] = f"distance: {value} m\n".encode()
        start = len(worker.schedule.log)
        checks, decisions = await worker.scan()
        selected = worker.schedule.log[start : start + 5]
        assert [a["observations"] for a in selected] == [0, 1, 1, 1, 1]
        assert all(c.state == expected for c in checks[:5])
        assert all(decisions[e["key"]].exact == value for e in plan["inputs"][:5])
        assert all(a["action"] == f"member{i}" for i, a in enumerate(selected))
    assert not mem.promoted
