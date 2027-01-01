"""Direct and linked readings of a rate that is constant for a single interval."""

from dataclasses import dataclass
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.project import complete
from axiom.repair import RejectedMethod
from tests.memory import project
from tests.test_quantity_contract import accept, offer


@dataclass(frozen=True)
class Trial:
    stated: str
    field: str
    rate: str
    units: str
    duration: str
    seconds: int
    quantity: str
    target: str
    expected: int


TRIALS = (
    Trial("flow rate", "flow", "300", "L/min", "12 min 40 s", 760, "volume", "L", 3800),
    Trial("mass flow rate", "mass_flow", "8", "g/s", "1 min 15 s", 75, "mass", "g", 600),
    Trial("power", "power", "1.5", "kW", "0 h 18 min", 1080, "energy", "Wh", 450),
    Trial("speed", "speed", "5", "m/s", "2 min 15 s", 135, "distance", "m", 675),
    Trial("current", "current", "0.4", "A", "2 h 15 min", 8100, "charge", "mAh", 900),
)
NAMES = [r.quantity for r in TRIALS]
OUT = "/app/total.txt"


def record(r, mixed=True):
    path = "meter.md" if mixed else "meter.txt"
    task = (
        f"Read {path}. The {r.stated} was constant throughout the interval. "
        f"Write the {r.quantity} in {r.target} to total.txt as a number only."
    )
    duration = r.duration if mixed else f"{r.seconds} s"
    data = {"/app/" + path: f"{r.field}: {r.rate} {r.units}\nelapsed: {duration}\n".encode()}
    return task, data


def proposal(r, data, method):
    path = next(iter(data))
    return dict(
        inputs=[
            dict(key="p", value=r.rate, unit=r.units, sources=[dict(path=path, field=r.field)]),
            dict(key="d", value=r.seconds, unit="s", sources=[dict(path=path, field="elapsed")]),
        ],
        calculations=[dict(key=r.quantity, expression=method, unit=r.target)],
        outputs=[dict(path=OUT, text="{{" + r.quantity + "}}")],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("r", TRIALS, ids=NAMES)
@pytest.mark.parametrize("mixed", [False, True], ids=["single", "mixed"])
@pytest.mark.parametrize("policy", "BE")
@pytest.mark.parametrize("method", ["p*d", "p*d/2", "p*d*60"], ids=["correct", "triangle", "scale"])
async def test_readback_or_rejection(r, mixed, policy, method):
    task, data = record(r, mixed)
    worker, mem = project(data, task, policy)
    baseline = policy == "B"
    bad = method != "p*d"
    try:
        worker.plan(**proposal(r, data, method))
    except RejectedMethod as exc:
        assert bad and not baseline
        assert exc.check.state is State.FAIL and r.quantity in exc.check.key
        assert OUT in exc.check.outputs and mem.files == data and not mem.promoted
        return
    await worker.first_save()
    await worker.audit()
    expected = Fraction(r.expected)
    if bad and baseline:
        expected *= Fraction(1, 2) if method.endswith("/2") else 60
    assert Fraction(mem.files[OUT].decode()) == expected
    assert all(mem.files[k] == v for k, v in data.items())
    assert [p for _, p, _ in mem.promoted] == [OUT]
    if not baseline:
        assert complete(worker.checks)
        assert not bad, "an invalid plan reached the destination"
    else:
        assert not worker.relations


@pytest.mark.asyncio
@pytest.mark.parametrize("r", TRIALS, ids=NAMES)
@pytest.mark.parametrize("mixed", [False, True], ids=["single", "mixed"])
async def test_explicit_interval_preview(r, mixed):
    task, data = record(r, mixed)
    q, mem = await offer(task, data)
    assert q and not mem.promoted
    assert q.expected == f"{r.expected}\n".encode()
    assert len(q.project.relations) == 1
    await accept(q)
    assert mem.files[OUT] == q.expected and q.receipt() and complete(q.project.checks)


@pytest.mark.asyncio
@pytest.mark.parametrize("r", TRIALS, ids=NAMES)
@pytest.mark.parametrize(
    "change",
    [
        "was not constant throughout the interval",
        "was constant only during startup",
        "fell linearly throughout the interval",
        "was constant for half the interval",
        "was constant throughout the interval except for one interruption",
        "was constant throughout the interval. Deduct 20 percent for losses",
    ],
)
async def test_no_assumed_rectangular_profile(r, change):
    task, data = record(r)
    task = task.replace("was constant throughout the interval", change)
    q, mem = await offer(task, data)
    assert q is None and not mem.promoted
    worker, _ = project(data, task, "E")
    worker.plan(**proposal(r, data, "p*d"))
    assert not worker.relations
