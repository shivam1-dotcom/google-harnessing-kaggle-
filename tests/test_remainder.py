"""Signed stock and tare checks use measured roles, including a zero deduction."""

import json
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.project import complete
from axiom.repair import RejectedMethod
from tests.memory import project
from tests.test_quantity_contract import accept, offer


@dataclass(frozen=True)
class Record:
    instruction: str
    before: str
    after: str
    unit: str
    small_unit: str
    scale: int


GROSS = Record("net mass from gross mass and tare mass", "gross mass", "tare mass", "kg", "g", 1000)
PACK = Record(
    "mass of the contents from the full and empty masses of the same container",
    "filled",
    "empty",
    "kg",
    "g",
    1000,
)
CASES = [GROSS, PACK] + [
    Record(
        f"remaining {kind} as initial {kind} minus withdrawn {kind}",
        f"initial_{kind}",
        f"withdrawn_{kind}",
        unit,
        label,
        scale,
    )
    for kind, unit, label, scale in [
        ("mass", "kg", "g", 1000),
        ("volume", "L", "mL", 1000),
        ("length", "m", "cm", 100),
        ("energy", "kJ", "J", 1000),
        ("charge", "Ah", "mAh", 1000),
    ]
]
IDS = ["tare", "container", "inventory", "tank", "reel", "store", "battery"]
SOURCE = "/app/records.txt"
TARGET = "/app/result.txt"


def problem(r, first=11, second=3):
    task = f"Read records.txt. Calculate the {r.instruction}. Write the result in {r.unit} to result.txt as a number only."
    data = {
        SOURCE: f"{r.before}: {first} {r.unit}\n{r.after}: {second * r.scale} {r.small_unit}\n".encode()
    }
    return task, data


def proposal(r, formula, first=11, second=3):
    # Variable order and alias names give no information about the roles.
    return dict(
        inputs=[
            dict(
                key="a",
                unit=r.small_unit,
                value=second * r.scale,
                sources=[dict(path="records.txt", field=r.after)],
            ),
            dict(key="z", unit=r.unit, value=first, sources=[dict(path="records.txt", field=r.before)]),
        ],
        calculations=[dict(key="answer", unit=r.unit, expression=formula)],
        outputs=[dict(path="result.txt", text="{{answer}}")],
    )


@pytest.mark.parametrize("r", CASES, ids=IDS)
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize(
    "formula,first,second",
    [("a-z", 11, 3), ("z+a", 11, 3), ("z", 11, 0), ("z-a-a", 11, 0), ("z/2", 12, 6), ("z-z", 0, 0)],
)
def test_rejects_incorrect_balances_including_coincidences(r, policy, formula, first, second):
    task, files = problem(r, first, second)
    worker, memory = project(files, task, policy)
    with pytest.raises(RejectedMethod) as error:
        worker.plan(**proposal(r, formula, first, second))
    finding = error.value.check
    assert finding.state == State.FAIL and finding.outputs == (TARGET,)
    assert finding.key == "physical/answer" and set(finding.evidence) == {"z", "a"}
    assert not memory.requests and memory.files == files
    if second == 0 or formula == "z/2":
        assert "Fails" in finding.reason


@pytest.mark.asyncio
@pytest.mark.parametrize("r", CASES, ids=IDS)
@pytest.mark.parametrize("policy", "BCDE")
@pytest.mark.parametrize("repair", [False, True])
async def test_balance_and_fresh_source_repair(r, policy, repair):
    task, files = problem(r)
    worker, memory = project(files, task, policy)
    plan = proposal(r, "-(a-z)", first=10 if repair else 11)
    out = await worker.run(**plan)
    assert bool(worker.relations) == (policy != "B")
    assert not out["unresolved"] and complete(worker.checks)
    assert out["repairs"] == int(repair and policy != "B")
    assert memory.files[TARGET].strip() == (b"7" if repair and policy == "B" else b"8")
    assert memory.files[SOURCE] == files[SOURCE]
    if policy != "B":
        assert worker.physical(probe=True)[0].state == State.PASS
        assert set(worker.source_versions) == {SOURCE}


@pytest.mark.asyncio
@pytest.mark.parametrize("r", CASES, ids=IDS)
@pytest.mark.parametrize("first,second", [(11, 3), (3, 3), (0, 0), (9, 0)])
async def test_optional_balance_proposal_checks_the_raw_measurements(monkeypatch, r, first, second):
    task, files = problem(r, first, second)
    monkeypatch.setenv("AXIOM_BALANCE_REVIEW", "1")
    pending, mem = await offer(task, files)
    assert pending is not None and not mem.promoted and mem.files == files
    view = json.loads(pending.preview())
    assert view["expression"] == "whole - deduction" and set(view["sources"]) == {"whole", "deduction"}
    assert "add" in view["basis"].lower()
    assert pending.expected == f"{first - second}\n".encode()
    assert pending.verify(f"{first + second + 1}\n".encode()).state != State.PASS
    await accept(pending)
    assert (
        mem.files[TARGET] == pending.expected and pending.receipt() and complete(pending.project.checks)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("r", CASES, ids=IDS)
@pytest.mark.parametrize("first,second", [(-3, 1), (3, -1), (3, 4)])
async def test_no_implicit_debt_or_negative_tare(monkeypatch, r, first, second):
    monkeypatch.setenv("AXIOM_BALANCE_REVIEW", "1")
    task, files = problem(r, first, second)
    worker, mem = project(files, task)
    with pytest.raises(RejectedMethod) as e:
        worker.plan(**proposal(r, "z-a", first, second))
    assert e.value.check.state == State.FAIL and not mem.promoted
    pending, memory = await offer(task, files)
    assert pending is None and memory.files == files and not memory.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    [
        "adjusted net mass from gross mass and tare mass",
        "net mass from gross mass and tare mass including a second container",
        "net mass from gross mass and tare mass. Compensate for evaporation",
        "net mass, not from gross mass and tare mass",
        "net mass from gross mass and tare mass if the lid is fitted",
        "remaining mass as initial mass minus withdrawn volume",
        "remaining volume as initial volume minus withdrawn mass",
        "tare mass from net mass and gross mass",
        "net mass from gross mass and two tare masses",
    ],
)
async def test_a_qualification_or_different_method_is_not_a_simple_balance(monkeypatch, replacement):
    monkeypatch.setenv("AXIOM_BALANCE_REVIEW", "1")
    task, files = problem(GROSS)
    task = task.replace(GROSS.instruction, replacement)
    worker, _ = project(files, task)
    worker.plan(**proposal(GROSS, "z+a"))
    assert not worker.relations
    pending, memory = await offer(task, files)
    assert pending is None and not memory.requests


@pytest.mark.parametrize(
    "change", ["ambiguous", "field", "other_id", "other_source", "role", "unverified"]
)
def test_do_not_assign_measurement_roles_from_worker_keys(change):
    task, files = problem(GROSS)
    plan = proposal(GROSS, "a-z")
    minus, whole = plan["inputs"]
    locator = minus["sources"][0]
    if change == "ambiguous":
        locator["field"] = GROSS.before
    if change == "field":
        locator["field"] = "instrument tare correction"
    if change == "other_id":
        locator["match"] = {"id": "T01"}
        whole["sources"][0]["match"] = {"id": "T1"}
    if change == "other_source":
        minus["sources"].append({**locator, "field": "adjustment"})
    if change == "role":
        locator["field"] = "tare force (N)"
    if change == "unverified":
        minus["sources"] = []
    worker, _ = project(files, task)
    worker.plan(**plan)
    assert not worker.relations


@pytest.mark.asyncio
async def test_rounding_cannot_shelter_a_small_residual(monkeypatch):
    monkeypatch.setenv("AXIOM_BALANCE_REVIEW", "1")
    task, files = problem(GROSS, Decimal("1.005"), Decimal("1"))
    task = task.replace("number only.", "number only to 2 decimal places.")
    item, mem = await offer(task, files)
    assert item and item.expected == b"0.00\n"
    result = item.project.facts["result"]
    assert result.magnitude == Fraction(1, 200)
    item.project.facts["result"] = result.with_exact(Fraction())
    assert item.project.physical()[0].state == State.FAIL and not mem.promoted
