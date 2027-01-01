"""Whole-table rate review on five quantities and two distinct time bases."""

import json
from dataclasses import dataclass

import pytest

from axiom.checks import State
from axiom.project import complete
from tests.test_quantity_contract import accept, offer


@dataclass(frozen=True)
class Trial:
    field: str
    symbol: str
    total: str
    unit: str
    step: int
    linear: int


CASES = (
    Trial("Power", "kW", "energy", "Wh", 2800, 1900),
    Trial("Flow rate", "L/min", "volume", "L", 168, 114),
    Trial("Mass flow rate", "kg/h", "mass", "g", 2800, 1900),
    Trial("Speed", "km/h", "distance", "m", 2800, 1900),
    Trial("Current", "A", "charge", "mAh", 2800, 1900),
)
NAMES = [c.total for c in CASES]
OUT = "/app/used.txt"


def schedule(r=CASES[0], linear=False, tsv=False):
    """The initial timestamp is intentionally nonzero. Intervals have unequal widths."""
    law = (
        "varies linearly between consecutive samples" if linear else "is constant during each interval"
    )
    title = "Time" if linear else "Duration"
    src = "run.tsv" if tsv else "run.csv"
    header = f"ID,{title} [min],{r.field} [{r.symbol}]"
    rows = "S2,5,2\nS1,11,6\nS01,29,4" if linear else "S2,6,2\nS1,18,6\nS01,12,4"
    contents = header + "\n" + rows + "\n"
    if tsv:
        contents = contents.replace(",", "\t")
    task = (
        f"Read {src}. {r.field} {law}. Write total {r.total} in {r.unit} to used.txt as a bare number."
    )
    return task, {"/app/" + src: contents.encode()}


@pytest.mark.parametrize("r", CASES, ids=NAMES)
@pytest.mark.parametrize("linear", [False, True], ids=["durations", "samples"])
@pytest.mark.parametrize("tsv", [False, True], ids=["csv", "tsv"])
@pytest.mark.asyncio
async def test_whole_table(r, linear, tsv):
    task, files = schedule(r, linear, tsv)
    q, mem = await offer(task, files)
    assert q and not mem.promoted
    expected = f"{r.linear if linear else r.step}\n".encode()
    assert q.expected == expected
    assert len(q.project.readings) == 6 and len(q.project.relations) == 1
    assert len(json.loads(q.preview())["sources"]) == 6
    assert q.verify(b"2000\n").state == State.FAIL
    assert q.verify(expected).state == State.PASS
    await accept(q)
    assert {k: v for k, v in mem.files.items() if k.startswith("/app/")} == {**files, OUT: expected}
    assert [p for _, p, _ in mem.promoted] == [OUT]
    assert q.receipt() and complete(q.project.checks)


@pytest.mark.parametrize("r", CASES, ids=NAMES)
@pytest.mark.parametrize("linear", [False, True], ids=["durations", "samples"])
@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "time basis",
        "condition",
        "incomplete",
        "wrong dimension",
        "one row",
        "partial",
        "missing law",
    ],
)
@pytest.mark.asyncio
async def test_unresolved_series(r, linear, fault):
    task, files = schedule(r, linear)
    ((src, raw),) = files.items()
    if fault == "duplicate":
        raw = raw.replace(b"S01,", b"S1,")
    elif fault == "time basis":
        raw = raw.replace(b"Time" if linear else b"Duration", b"Duration" if linear else b"Time")
    elif fault == "condition":
        task = task.replace(". Write", ". Omit the first row. Write")
    elif fault == "incomplete":
        raw = raw.replace(b",6\n", b",\n")
    elif fault == "wrong dimension":
        raw = raw.replace(b"[min]", b"[m]")
    elif fault == "one row":
        raw = b"\n".join(raw.splitlines()[:2]) + b"\n"
    elif fault == "partial":
        task = task.replace(". Write", ". Use only S2. Write")
    else:
        task = task.split(". ")[0] + ". " + task.split(". ")[-1]
    q, mem = await offer(task, {src: raw})
    assert q is None and not mem.promoted
