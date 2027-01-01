"""Source identity, challenge points and live dispatch for a single operating interval."""

from copy import deepcopy
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.interval import bind_interval
from axiom.project import complete
from axiom.repair import Regression, RejectedMethod
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_constant_rate import NAMES, OUT, TRIALS, proposal, record
from tests.test_quantity_contract import accept, offer


@pytest.mark.parametrize("r", TRIALS, ids=NAMES)
@pytest.mark.parametrize("name", ["x", "result", "net"])
def test_changing_worker_symbols_cannot_hide_a_false_method(r, name):
    question, files = record(r)
    task, storage = project(files, question, "E")
    plan = proposal(r, files, "p*d*2")
    plan["calculations"][0]["key"] = name
    plan["outputs"][0]["text"] = "{{" + name + "}}"
    with pytest.raises(RejectedMethod) as exc:
        task.plan(**plan)
    assert exc.value.check.key == "physical/" + name
    assert exc.value.check.state is State.FAIL
    assert not storage.promoted


@pytest.mark.parametrize("r", TRIALS, ids=NAMES)
@pytest.mark.parametrize("method", ["p*d*0", "p*d/2", "p*d"])
def test_zero_start_has_a_nonzero_challenge(r, method):
    question, files = record(r)
    task, storage = project(files, question, "E")
    plan = proposal(r, files, method)
    plan["inputs"][0]["value"] = 0
    if method == "p*d":
        task.plan(**plan)
        assert complete(task.physical(probe=True)) and task.facts[r.quantity].magnitude == 0
    else:
        with pytest.raises(RejectedMethod) as exc:
            task.plan(**plan)
        assert "nonzero rate" in exc.value.check.reason
    assert not storage.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction",
    [
        "The flow rate remains constant over the full interval. Calculate the total volume.",
        "At constant flow rate throughout the run, find the volume.",
        "Use a constant flow rate for the entire duration. Determine the volume.",
        "Assume constant volumetric flow over the recorded interval. Compute volume.",
    ],
)
async def test_reviewer_sees_original_labels_and_unchanged_values(instruction):
    text = f"Read work.md. {instruction} Write only the number in litres to total.txt."
    files = {"/app/work.md": b"elapsed time: 1 min 30 s\nvolume flow: 1.4 L/s\n"}
    q, m = await offer(text, files)
    assert q and q.expected == b"126\n"
    assert q.fields["duration"]["label"] == "elapsed time"
    assert q.fields["rate"]["label"] == "volume flow"
    assert "1 min 30 s" in q.preview() and "constant" in q.preview()
    assert q.verify(b"63\n").state is State.FAIL
    for edit in ["unit", "value", "label", "field"]:
        fields = deepcopy(q.fields)
        fields["rate"][edit] = "0.7" if edit == "value" else "g"
        assert replace(q, fields=fields).verify(q.expected).state is not State.PASS
    await accept(q)
    assert m.files[OUT] == b"126\n" and q.receipt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "The flow rate never was constant throughout the interval. Write the volume in L to total.txt as a number only.",
        "The flow rate was constant throughout the interval. Write the pressure in kPa to total.txt as a number only.",
        "Assume constant flow over the interval. Write the result in L to total.txt as a number only.",
        "The flow rate was constant throughout the interval. Calculate energy. Write the volume in L to total.txt as a number only.",
        "The flow rate was constant throughout the interval. Write the volume in kg to total.txt as a number only.",
        "The flow rate was constant throughout the interval. Write the volume in L to total.txt unless rejected.",
        "The flow rate was constant throughout the interval. Write the volume in L to total.txt as a number only. The valve leaked.",
        "Use a constant flow for the full interval. Compute mass. Write only the number in L to total.txt.",
        "The flow rate was constant throughout the interval. Compute volume. Write the answer in an unexpected unit to total.txt.",
        "The flow rate varied. Assume constant flow throughout the interval. Write the volume in L to total.txt as a number only.",
    ],
)
async def test_incomplete_or_inconsistent_request_does_not_install_a_law(text):
    r = TRIALS[0]
    _, files = record(r)
    task = "Read meter.md. " + text
    q, m = await offer(task, files)
    assert q is None and not m.promoted
    worker, _ = project(files, task, "E")
    worker.plan(**proposal(r, files, "p*d"))
    assert not worker.relations


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replace_from,replace_with",
    [
        (b"flow:", b"peak flow:"),
        (b"flow:", b"not flow:"),
        (b"elapsed:", b"start time:"),
        (b"300", b"-300"),
        (b"300", b"30,0"),
        (b"12 min 40 s", b"0 s"),
        (b"12 min 40 s", b"-8 s"),
        (b"L/min", b"g/s"),
        (b"flow:", b"flow: 400 L/min\nflow:"),
        (b"flow:", b"revision: R2\nstatus: draft\nflow:"),
        (b"flow:", b"rate limit: 2 L/min\nflow:"),
    ],
)
async def test_ambiguous_or_nonphysical_evidence_blocks_preview(replace_from, replace_with):
    task, files = record(TRIALS[0])
    changed = {k: v.replace(replace_from, replace_with) for k, v in files.items()}
    assert changed != files
    q, m = await offer(task, changed)
    assert not q and not m.promoted


@pytest.mark.parametrize(
    "mutation", ["entity", "role", "alias", "duplicate", "units", "unprinted", "header", "marker", None]
)
def test_row_identity_required_independently_of_aliases(mutation):
    instruction, _ = record(TRIALS[0])
    data = {
        "q": dict(unit="L/min", sources=[dict(field="flow [L/min]", match={"tag": "A01"})]),
        "t": dict(unit="s", sources=[dict(field="elapsed", match={"tag": "A01"})]),
    }
    aliases = {"rate": "q", "duration": "t"}
    source = data["q"]["sources"][0]
    if mutation == "entity":
        source["match"]["tag"] = "A1"
    if mutation == "role":
        source["field"] = "elapsed"
    if mutation == "alias":
        aliases["rate"] = "t"
    if mutation == "duplicate":
        aliases["other"] = "q"
    if mutation == "units":
        data["t"]["unit"] = "m"
    if mutation == "unprinted":
        source["field"] = "signal"
    if mutation == "header":
        source["field"] = "flow [m/s]"
    if mutation == "marker":
        source["match"] = None
    relations = bind_interval(instruction, data, aliases, {"volume": ("volume", "m3")})
    assert len(relations) == int(mutation is None)
    if relations:
        assert relations[0].factors == (("rate", "q"), ("duration", "t"))


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", ["s", "min"])
async def test_input_correction_rechecks_the_physical_relation(unit):
    r = TRIALS[0]
    task, files = record(r)
    worker, m = project(files, task, "E")
    plan = proposal(r, files, "p*d")
    plan["inputs"][1].update(value=600 if unit == "s" else 10, unit=unit)
    worker.plan(**plan)
    await worker.first_save()
    assert m.files[OUT] == b"3000\n"
    await worker.audit()
    assert complete(worker.checks) and worker.facts["volume"].magnitude == Fraction(3800)
    assert m.files[OUT] == b"3800\n" and set(worker.changed) == {OUT}


@pytest.mark.asyncio
async def test_a_correction_outside_the_domain_cannot_be_confirmed():
    r = TRIALS[0]
    task, files = record(r)
    files = {p: raw.replace(b"12 min 40 s", b"-8 s") for p, raw in files.items()}
    worker, m = project(files, task, "E")
    worker.plan(**proposal(r, files, "p*d"))
    await worker.first_save()
    saved = dict(m.files)
    with pytest.raises(Regression):
        await worker.audit()
    assert m.files == saved and not worker.repairs


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["accept", "changed", "hold"])
async def test_websocket_dispatch_needs_approval_and_fresh_evidence(event):
    brief, files = record(TRIALS[0])

    def decide(req):
        assert "3800" in req["messages"][-1]["content"]
        if event == "hold":
            return "No action."
        if event == "changed":
            runner.backing_file("/app/meter.md").write_bytes(
                files["/app/meter.md"].replace(b"300", b"500")
            )
        return [call("save_result", {}, "confirm")]

    async with Model([decide, "Stop.", "Stop.", "Stop."]) as model, server(model, "E") as url:
        runner = Evaluator(files, brief, model, real_storage=True)
        await runner.run(url)
    assert runner.logs[-1]["quantity_offered"]
    assert runner.logs[-1]["quantity_verified"] is (event == "accept")
    if event == "accept":
        assert runner.memory.files[OUT] == b"3800\n"
        assert [p for _, p, _ in runner.memory.promoted] == [OUT]
    else:
        assert OUT not in runner.memory.files and not runner.memory.promoted
