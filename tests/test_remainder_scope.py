"""Changing the approval, source, equation or placement invalidates a stock result."""

from dataclasses import replace

import pytest

import taskbridge
from axiom.checks import State
from axiom.repair import Regression, RejectedMethod
from tests.memory import project
from tests.test_quantity_contract import accept, offer
from tests.test_remainder import CASES, GROSS, IDS, SOURCE, TARGET, problem, proposal


@pytest.mark.parametrize("flag", [None, "0", "yes", "false", "01"])
@pytest.mark.asyncio
async def test_preview_is_explicitly_enabled(monkeypatch, flag):
    if flag is None:
        monkeypatch.delenv("AXIOM_BALANCE_REVIEW", raising=False)
    else:
        monkeypatch.setenv("AXIOM_BALANCE_REVIEW", flag)
    pending, mem = await offer(*problem(GROSS))
    assert pending is None and not mem.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("r", CASES, ids=IDS)
@pytest.mark.parametrize("changed", ["source", "target", "alias", "expression", "value"])
async def test_approval_does_not_survive_a_changed_operand_or_target(monkeypatch, r, changed):
    monkeypatch.setenv("AXIOM_BALANCE_REVIEW", "1")
    pending, mem = await offer(*problem(r))
    assert pending is not None
    if changed == "source":
        mem.files[SOURCE] = problem(r, first=12)[1][SOURCE]
    elif changed == "target":
        mem.files[TARGET] = b"existing\n"
    elif changed == "alias":
        pending.fields["whole"]["label"], pending.fields["deduction"]["label"] = (
            pending.fields["deduction"]["label"],
            pending.fields["whole"]["label"],
        )
    elif changed == "expression":
        pending = replace(pending, spec=replace(pending.spec, formula="whole + deduction"))
    else:
        pending.fields["whole"]["value"] = "111"
    before = dict(mem.files)
    failure = taskbridge.TaskError if changed == "source" else (Regression, ValueError)
    with pytest.raises(failure):
        await accept(pending)
    scratch = pending.project.io.scratch + "/"
    assert {k: v for k, v in mem.files.items() if not k.startswith(scratch)} == before
    assert not mem.promoted and not pending.receipt()
    if changed == "source":
        assert pending.project.tx.rollbacks == 1 and not pending.project.io.recovery_required


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        "other",
        "extra",
        "missing",
        "unit",
        "note",
        "duplicates",
        "issue",
        "blank",
        "malformed",
        "wrong-case",
    ],
)
async def test_ambiguous_or_ineligible_sources_withhold_the_preview(monkeypatch, bad):
    monkeypatch.setenv("AXIOM_BALANCE_REVIEW", "1")
    task, files = problem(GROSS)
    examples = {
        "other": b"gross mass: 5 kg\ntare pressure: 1 Pa\n",
        "extra": files[SOURCE] + b"second tare mass: 5 g\n",
        "missing": b"gross mass: 4 kg\n",
        "unit": b"gross mass: 4 kg\ntare mass: 2 L\n",
        "note": files[SOURCE] + b"Reweigh before release.\n",
        "duplicates": files[SOURCE] + b"gross mass: 8 kg\n",
        "issue": files[SOURCE] + b"status: withdrawn\n",
        "blank": b"",
        "malformed": b"\xff",
        "wrong-case": b"Gross mass: 3 KG\ntare mass: 1 kg\n",
    }
    files[SOURCE] = examples[bad]
    pending, mem = await offer(task, files)
    assert pending is None and not mem.promoted and mem.files == files


@pytest.mark.parametrize("shape", ["wrong", "unpaired", "missing", "two", "injected", "unit", "repeat"])
def test_both_readings_must_refer_to_the_document_and_asset_in_scope(shape):
    task, files = problem(GROSS)
    plan = proposal(GROSS, "a-z")
    minus, whole = [row["sources"][0] for row in plan["inputs"]]
    if shape == "wrong":
        minus["path"] = whole["path"] = "unrelated.txt"
    if shape == "unpaired":
        minus["path"] = "elsewhere.txt"
    if shape == "missing":
        task = task.replace("Read records.txt. ", "")
    if shape == "two":
        task = task.replace("Read records.txt", "Read first.txt and records.txt")
    if shape == "injected":
        task = task.replace("Calculate the net mass", "Compute the net force")
    if shape == "unit":
        whole["field"] = "gross mass [N]"
    if shape == "repeat":
        plan["inputs"][0]["sources"].append(dict(minus, path="duplicate.txt"))
    worker, _ = project(files, task)
    worker.plan(**plan)
    assert not worker.relations


@pytest.mark.asyncio
@pytest.mark.parametrize("r", CASES[2:], ids=IDS[2:])
async def test_word_order_and_unit_conversion_preserve_the_sign(monkeypatch, r):
    monkeypatch.setenv("AXIOM_BALANCE_REVIEW", "1")
    task, files = problem(r)
    kind = r.instruction.split()[1]
    task = task.replace(
        r.instruction, f"remaining {kind} by subtracting the withdrawn {kind} from the initial {kind}"
    )
    task = task.replace("the result in " + r.unit, "the remaining " + kind + " in " + r.small_unit)
    pending, memory = await offer(task, files)
    assert pending and pending.expected == f"{8 * r.scale}\n".encode()
    await accept(pending)
    assert memory.files[TARGET] == pending.expected


@pytest.mark.parametrize("marker", ["same", "other"])
def test_register_binding_compares_the_asset_and_measured_property(marker):
    task, files = problem(GROSS)
    task = task.replace("records.txt", "capture.csv")
    plan = proposal(GROSS, "a-z")
    for row in plan["inputs"]:
        ref = row["sources"][0]
        asset = "R42" if marker == "same" or row["key"] == "z" else "R042"
        ref["match"] = {"asset": asset, "property": ref["field"]}
        ref.update(path="capture.csv", field="reading")
    worker, mem = project(files, task)
    if marker == "same":
        with pytest.raises(RejectedMethod) as caught:
            worker.plan(**plan)
        assert caught.value.check.state == State.FAIL
    else:
        worker.plan(**plan)
        assert not worker.relations
    assert not mem.requests
