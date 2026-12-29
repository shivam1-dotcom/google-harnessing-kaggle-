"""One complete evidence decision can span many separately named files."""

from collections import Counter
from time import monotonic

import pytest

import taskbridge
from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.reading import Reader
from axiom.checks.sources import resolve
from axiom.control import Budget, Exhausted, Scheduler
from tests.memory import project

HEADER = b"id,length (m),revision,status,supersedes\n"
FRESH = HEADER + b"BX5,7,X2,approved,X1\n"
ANCHOR = dict(path="survey.csv", match={"id": "BX5"}, field="length (m)")


def site(n=19, *, first=False, mode="approved"):
    files = {"/app/survey.csv": HEADER + b"BX5,6,X1,approved,\n"}
    peers = [f"/app/levels/f{j:03d}.csv" for j in range(n)]
    for j, path in enumerate(peers):
        files[path] = HEADER + f"BQ{j},9,Y1,approved,\n".encode()
    files[peers[0] if first else peers[-1]] = FRESH
    if mode == "competing":
        files[peers[n // 2]] = HEADER + b"BX5,8,X3,approved,X1\n"
    if mode == "broken":
        files[peers[n // 2]] = b"\xff"
    task = "Read " + ", ".join(files) + ". Write summary.txt."
    return project(files, task)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [False, True])
@pytest.mark.parametrize("mode", ["approved", "competing", "broken"])
@pytest.mark.parametrize("n", [8, 9, 37, 101])
@pytest.mark.parametrize("required", [False, True])
async def test_all_or_unknown_even_on_late_disagreement(first, mode, n, required):
    obj, m = site(n, first=first, mode=mode)
    names = frozenset(m.files) if required else frozenset()
    reader = Reader(obj.io, obj.budget, required_paths=names)
    readings, partial = await reader.gather([ANCHOR], ("summary.txt",))
    res = resolve(readings, "m", incomplete=partial)
    if mode == "approved":
        assert res.state == State.PASS and res.value == 7
    else:
        assert res.state == State.UNKNOWN
    assert Counter(path for _, path in m.requests) == Counter(m.files.keys())
    assert reader.schedule.done["revision-links"] == int(not required)
    assert reader.schedule.done["revision-required"] == int(required)


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["family", "forecast", "reserve"])
async def test_discretionary_work_is_not_started_without_room_for_every_peer(cause):
    obj, m = site(30, first=True)
    scheduler = Scheduler(True, family_cap=0 if cause == "family" else 1)
    if cause == "forecast":
        obj.budget = Budget(120, 200_000, started=monotonic() - 103)
        assert 0 < obj.budget.left - obj.budget.reserve < 4.5
    if cause == "reserve":
        obj.budget = Budget(120, 200_000, started=monotonic() - 112)
    reader = Reader(obj.io, obj.budget, scheduler)
    rows, partial = await reader.gather([ANCHOR], ())
    assert partial and resolve(rows, "m", incomplete=partial).state == State.UNKNOWN
    assert m.requests == [("read", "/app/survey.csv")]


@pytest.mark.asyncio
async def test_required_siblings_do_not_exhaust_the_discretionary_family():
    obj, m = site(21)
    scheduler = Scheduler(True, family_cap=1)
    subset = frozenset(list(m.files)[1:-2])
    reader = Reader(obj.io, obj.budget, scheduler, required_paths=subset)
    rows, partial = await reader.gather([ANCHOR], ())
    assert not partial and resolve(rows, "m").value == 7
    assert [a["mandatory"] for a in scheduler.log] == [True, False]
    assert len(m.requests) == len(m.files)


@pytest.mark.asyncio
async def test_time_expires_after_seeing_an_apparent_winner():
    obj, m = site(24, first=True, mode="competing")
    original = obj.io.read

    async def delayed(path):
        data = await original(path)
        if path.endswith("f000.csv"):
            obj.budget.started = monotonic() - 54
        return data

    obj.io.read = delayed
    reader = Reader(obj.io, obj.budget)
    rows, partial = await reader.gather([ANCHOR], ())
    assert partial and resolve(rows, "m", incomplete=partial).state == State.UNKNOWN
    assert len(m.requests) == 2 and reader.schedule.done["revision-links"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [Exhausted, taskbridge.Cancelled])
async def test_interrupts_are_not_downgraded_to_missing_sources(stop):
    obj, m = site()
    original = obj.io.read

    async def limited(path):
        if path.endswith("f002.csv"):
            raise stop("interrupt")
        return await original(path)

    obj.io.read = limited
    reader = Reader(obj.io, obj.budget)
    with pytest.raises(stop):
        await reader.gather([ANCHOR], ())
    assert reader.schedule.done["revision-links"] == 1
    assert not m.promoted


@pytest.mark.asyncio
async def test_byte_limit_applies_to_entire_group(monkeypatch):
    obj, m = site(24, first=True)
    monkeypatch.setattr("axiom.checks.reading.MAX_PROJECT", 180)
    reader = Reader(obj.io, obj.budget)
    rows, partial = await reader.gather([ANCHOR], ())
    assert partial and resolve(rows, "m", incomplete=partial).state == State.UNKNOWN
    assert sum(map(len, reader.blocks.values())) <= 180 and reader.failed


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_claim_uses_all_explicit_source_paths_at_the_deadline(reverse):
    files = {
        "/app/survey.csv": HEADER + b"BX5,6,X1,approved,\n",
        "/app/cross.csv": FRESH + b"C12,3,Y1,approved,\n",
        "/app/summary.txt": b"combined: 9 m\n",
    }
    # The locators themselves require both sources. The second register
    # updates the first. Checking only the first gives a false pass.
    obj, m = project(files, "Write summary.txt.")
    inputs = [
        dict(key="b", unit="m", sources=[ANCHOR]),
        dict(key="c", unit="m", sources=[{**ANCHOR, "path": "cross.csv", "match": {"id": "C12"}}]),
    ]
    if reverse:
        inputs.reverse()
    result = await audit_claim(
        obj.io,
        inputs,
        "b+c",
        dict(path="summary.txt", field="combined"),
        "m",
        budget=Budget(120, 200000, started=monotonic() - 112),
    )
    assert result.check.state == State.FAIL
    assert Counter(path for _, path in m.requests) == Counter(files.keys())


@pytest.mark.asyncio
async def test_claim_does_not_spend_reserved_time_on_optional_files():
    obj, m = site()
    m.files["/app/summary.txt"] = b"result: 6 m\n"
    audit = await audit_claim(
        obj.io,
        [dict(key="b", unit="m", sources=[ANCHOR])],
        "b",
        dict(path="summary.txt", field="result"),
        "m",
        budget=Budget(120, 200000, started=monotonic() - 112),
    )
    assert audit.check.state == State.UNKNOWN
    assert m.requests == [("read", "/app/survey.csv")]


@pytest.mark.asyncio
async def test_missing_register_is_not_retried_within_the_same_snapshot():
    obj, m = site(12)
    path = "/app/levels/f011.csv"
    del m.files[path]
    reader = Reader(obj.io, obj.budget)
    _, incomplete = await reader.gather([ANCHOR], ())
    assert incomplete and path in reader.failed
    m.files[path] = FRESH
    _, incomplete = await reader.gather([ANCHOR], ())
    assert incomplete and m.requests.count(("read", path)) == 1
    rows, incomplete = await Reader(obj.io, obj.budget).gather([ANCHOR], ())
    assert not incomplete and resolve(rows, "m").value == 7
    assert m.requests.count(("read", path)) == 2
