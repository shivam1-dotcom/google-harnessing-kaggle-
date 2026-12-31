"""Corrections can cancel upstream of a perfectly good deliverable."""

from io import BytesIO
from zipfile import ZipFile

import pytest

import taskbridge
from axiom.checks import State
from axiom.checks.sources import spreadsheet
from axiom.io import sha
from axiom.repair import Regression
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

TASK = (
    "Read calibration.csv and run.txt. Apply the approved instrument calibration. "
    "Write gauges.csv, duty.xlsx, energy.txt and duration.md."
)
GAUGES = "/app/gauges.csv"
DUTY = "/app/duty.xlsx"
ENERGY = "/app/energy.txt"
HOURS = "/app/duration.md"
REGISTER = "/app/calibration.csv"


def stamped(raw):
    # Model variable Office metadata deterministically, without sleeping.
    out = BytesIO(raw)
    with ZipFile(out, "a") as package:
        package.comment = b"second serialization"
    return out.getvalue()


def pump(*, reverse=False, outlet=505):
    # Both gauges were recalibrated with a common offset. Hydraulic power
    # depends on their difference. One file has both a direct and a nested use.
    rows = ["P-019,190,430,R7,approved,", f"P-019,265,{outlet},B2,current,R7"]
    data = [
        "tag,suction [kPa],discharge [kPa],revision,status,supersedes",
        *(reversed(rows) if reverse else rows),
    ]
    files = {
        REGISTER: ("\n".join(data) + "\n").encode(),
        "/app/run.txt": b"flow: 32 L/s\nhours: 5 h\n",
    }

    def gauge(key, value):
        loc = dict(path=REGISTER, field=key + " [kPa]", match={"tag": "P-019"})
        return dict(key=key, unit="kPa", value=value, sources=[loc])

    plan = dict(
        inputs=[
            gauge("suction", 190),
            gauge("discharge", 430),
            dict(key="flow", unit="L/s", value=32, sources=[dict(path="run.txt", field="flow")]),
            dict(key="time", unit="h", value=5, sources=[dict(path="run.txt", field="hours")]),
        ],
        calculations=[
            dict(key="energy", expression="time*power", unit="kWh"),
            dict(key="power", expression="rise*flow", unit="kW"),
            dict(key="midpoint", expression="suction+rise/2", unit="kPa"),
            dict(key="rise", expression="discharge-suction", unit="kPa"),
        ],
        outputs=[
            dict(
                path=GAUGES,
                rows=[["In", "Out", "Mean"], ["{{suction}}", "{{discharge}}", "{{midpoint}}"]],
            ),
            dict(path=DUTY, rows=[["Rise [kPa]", "Power [kW]"], ["{{rise}}", "{{power}}"]]),
            dict(path=ENERGY, text="Energy {{energy}} kWh"),
            dict(path=HOURS, text="Duration {{time}} h"),
        ],
    )
    if reverse:
        for values in plan.values():
            values.reverse()
    return files, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("reverse", [False, True])
async def test_common_offset_preserves_inspected_workbook_and_prunes_only_neutral_branches(
    policy, reverse, monkeypatch
):
    files, plan = pump(reverse=reverse)
    p, mem = project(files, TASK, policy)
    p.plan(**plan)
    await p.first_save()
    saved = dict(p.saved)
    compose = p.compose
    calls = []

    async def track(path, spec, previous):
        calls.append(path)
        raw = await compose(path, spec, previous)
        return stamped(raw) if path == DUTY else raw

    monkeypatch.setattr(p, "compose", track)
    await p.audit()
    assert mem.files[GAUGES] == b"In,Out,Mean\n265,505,385\n"
    assert p.changed == [GAUGES]
    assert all(mem.files[k] == saved[k] for k in (DUTY, ENERGY, HOURS))
    assert spreadsheet(mem.files[DUTY])[1][1] == [240, 7.68]
    assert mem.files[ENERGY] == b"Energy 38.4 kWh\n"
    assert set(p.graph.review_outputs("suction")) == {GAUGES, DUTY, ENERGY}
    assert not p.graph.pending() and all(c.state == State.PASS for c in p.checks)
    assert calls == p.regenerated
    assert set(calls) == (set(p.specs) if policy == "C" else {GAUGES})
    assert set(p.recomputed) == (set(p.calcs) if policy == "C" else {"rise", "midpoint"})
    assert [k for step, k, _ in mem.promoted if step > 1] == [GAUGES]
    assert all(mem.files[k] == v for k, v in files.items())


@pytest.mark.asyncio
async def test_distinct_offset_continues_through_each_descendant():
    files, plan = pump(reverse=True, outlet=509)
    p, mem = project(files, TASK, "E")
    report = await p.run(**plan)
    assert set(report["regenerated"]) == set(report["changed"]) == {GAUGES, DUTY, ENERGY}
    assert spreadsheet(mem.files[DUTY])[1][1] == [244, 7.808]
    assert mem.files[ENERGY] == b"Energy 39.04 kWh\n"
    assert not report["unresolved"] and not report["stale"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [DUTY, ENERGY, REGISTER])
async def test_unchanged_result_and_inputs_are_still_transaction_dependencies(path):
    files, plan = pump()
    p, mem = project(files, TASK, "E")
    p.plan(**plan)
    await p.first_save()
    saved = p.saved.copy()

    async def race(candidate):
        assert candidate[DUTY] == saved[DUTY] and candidate[ENERGY] == saved[ENERGY]
        mem.files[path] = b"later version"

    with pytest.raises(taskbridge.TaskError):
        await p.audit(race)
    assert mem.files[path] == b"later version"
    assert p.saved == saved and mem.files[GAUGES] == saved[GAUGES]
    assert p.io.written == {k: sha(raw) for k, raw in saved.items()}
    assert p.facts["suction"].value == 190 and not p.repairs and not p.audit_complete


@pytest.mark.asyncio
async def test_equal_decimal_view_does_not_prune_an_exact_change():
    files = {"/app/gain.txt": b"gain: 1.0000000000000000000000000000000000000003 1\n"}
    p, mem = project(files, "Read gain.txt. Write error.txt.", "E")
    p.plan(
        inputs=[dict(key="g", unit="1", value=1, sources=[dict(path="gain.txt", field="gain")])],
        calculations=[
            dict(key="part", expression="g/3", unit="1"),
            dict(key="residual", expression="(part-1/3)*1e40", unit="1"),
        ],
        outputs=[dict(path="error.txt", text="Deviation {{residual}}")],
    )
    await p.first_save()
    initial = p.facts["part"]
    await p.audit()
    assert p.facts["part"].value == initial.value and p.facts["part"].magnitude != initial.magnitude
    assert mem.files["/app/error.txt"] == b"Deviation 1\n"
    assert p.recomputed == ["part", "residual"] and not p.graph.pending()


@pytest.mark.asyncio
@pytest.mark.parametrize("outlet,rebuilt", [(505, {GAUGES}), (509, {GAUGES, DUTY, ENERGY})])
async def test_repair_scope_at_the_disk_boundary(outlet, rebuilt):
    files, plan = pump(outlet=outlet, reverse=True)
    steps = [[call("linked_outputs", plan, "gauges")], "Ready.", "Reviewed.", "Finished."]
    async with Model(steps) as script, server(script, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator(files, TASK, script, real_storage=True)
        await ev.run(url)
    first = {p: raw for step, p, raw in ev.memory.promoted if step == 1}
    assert {p for step, p, _ in ev.memory.promoted if step > 1} == rebuilt
    assert all(ev.memory.files[p] == first[p] for p in first.keys() - rebuilt)
    assert spreadsheet(ev.memory.files[DUTY])[1][1] == [outlet - 265, (outlet - 265) * 32 / 1000]
    audit = next(row for row in ev.logs if row["event"] == "source_audit")
    assert audit["regenerated"] == len(rebuilt) and audit["repaired"] == 1
    assert ev.logs[-1]["check_failures"] == ev.logs[-1]["unknown_checks"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("guarded", [False, True])
async def test_validate_each_transaction_boundary_once_and_keep_the_final_checks(monkeypatch, guarded):
    files, plan = pump(outlet=509)
    p, mem = project(files, TASK, "E")
    p.plan(**plan)
    validate = p.validate
    events = []

    def observe(data):
        checks = validate(data)
        events.append((mem.step, data[DUTY], checks))
        return checks

    async def guard(data):
        # This external check separates two distinct candidate validations.
        assert data[DUTY] == events[-1][1]
        events.append(("guard", data[DUTY], []))

    monkeypatch.setattr(p, "validate", observe)
    await p.first_save()
    original = p.saved[DUTY]
    first = events.copy()
    events.clear()
    await p.audit(guard if guarded else None)
    # Proposed, staged and reopened bytes must each pass before publication.
    assert [step for step, _, _ in first] == [0, 0, 1]
    assert [step for step, _, _ in events] == ([1, 1, "guard", 1, 1, 2] if guarded else [1, 1, 1, 2])
    assert events[0][1] == original != mem.files[DUTY]
    assert all(raw == mem.files[DUTY] for _, raw, _ in events[1:])
    final = events[-1][2]
    assert p.checks[: len(final)] == final and all(c.state == State.PASS for c in p.checks)


@pytest.mark.asyncio
@pytest.mark.parametrize("outlet,visible", [("505.04", False), ("505.4", True)])
@pytest.mark.parametrize("policy", "CE")
async def test_rounded_office_files_keep_their_bytes_until_the_printed_result_changes(
    monkeypatch, outlet, visible, policy
):
    files, plan = pump(outlet=outlet)
    memo = "/app/power.docx"
    plan["outputs"][1]["rows"][1] = ["{{rise:fixed0}}", "{{power:fixed2}}"]
    plan["outputs"].append(dict(path=memo, text="Duty {{power:fixed2}} {{power:unit}}"))
    p, mem = project(files, TASK + " Save power.docx.", policy)
    p.plan(**plan)
    await p.first_save()
    original = p.saved.copy()
    compose = p.compose

    async def track(path, spec, previous):
        raw = await compose(path, spec, previous)
        return stamped(raw) if path in {DUTY, memo} else raw

    monkeypatch.setattr(p, "compose", track)
    await p.audit()
    # Rounding is local to the two Office files. Propagation uses exact values.
    expected = {GAUGES, ENERGY} | ({DUTY, memo} if visible else set())
    assert set(p.changed) == expected
    assert set(p.regenerated) == (set(p.specs) if policy == "C" else expected)
    assert all(mem.files[path] == original[path] for path in original.keys() - expected)
    assert spreadsheet(mem.files[DUTY])[1][1] == [240, 7.69 if visible else 7.68]
    assert mem.files[ENERGY] == (b"Energy 38.464 kWh\n" if visible else b"Energy 38.4064 kWh\n")
    assert not p.graph.pending() and all(c.state == State.PASS for c in p.checks)


@pytest.mark.asyncio
async def test_candidate_checks_cannot_survive_a_guard_change():
    files, plan = pump(outlet=509)
    p, mem = project(files, TASK, "E")
    p.plan(**plan)
    await p.first_save()
    original = p.saved.copy()

    async def replace_workbook(proposed):
        assert proposed[DUTY] != original[DUTY]
        proposed[DUTY] = original[DUTY]

    with pytest.raises(Regression, match="before staging"):
        await p.audit(replace_workbook)
    assert mem.step == 1 and not p.audit_complete and not p.repairs
    assert p.saved == original and all(mem.files[k] == v for k, v in original.items())
    assert any(c.state == State.FAIL for c in p.checks)
