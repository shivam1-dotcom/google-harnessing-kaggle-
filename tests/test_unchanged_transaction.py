"""A file set already on disk still needs a current, read-only decision."""

import asyncio
from collections import Counter
from math import ceil

import pytest

from axiom.io import sha
from axiom.repair import Regression
from taskbridge import TaskError
from tests.memory import project


def batch(n_inputs, n_outputs):
    sources = {f"/app/read{i}.csv": f"x\n{i}\n".encode() for i in range(n_inputs)}
    files = {f"/app/out{i}.txt": f"{i}\n".encode() for i in range(n_outputs)}
    instruction = "Write " + ", ".join(k[5:] for k in files) + "."
    if sources:
        instruction = "Read " + ", ".join(k[5:] for k in sources) + ". " + instruction
    p, mem = project({**sources, **files}, instruction)
    return p, mem, files, {k: sha(v) for k, v in sources.items()}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "n,m", [(0, 1), (1, 1), (2, 3), (0, 4), (3, 5), (5, 8), (12, 12), (9, 18), (16, 40)]
)
async def test_no_writes_and_bounded_read_waves(n, m):
    p, mem, files, deps = batch(n, m)
    active = set()
    waves = []
    reader = mem.read_result

    async def record(path):
        if not active:
            waves.append([])
        active.add(path)
        waves[-1].append(path)
        assert len(active) <= 4
        try:
            await asyncio.sleep(0)
            return await reader(path)
        finally:
            active.remove(path)

    mem.read_result = record
    actual = await p.tx.replace(files, dict(files), bool, dependencies=deps)
    assert actual == files and not mem.promoted and not mem.step
    assert not p.tx.journal and not p.io.written and p.budget.first_valid is None
    assert Counter(mem.requests) == Counter(("read", key) for key in (*deps, *files))
    assert not active and len(waves) == ceil(n / 4) + ceil(m / 4)
    assert all(set(w) <= files.keys() or set(w) <= deps.keys() for w in waves)


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["dependency", "target"])
@pytest.mark.parametrize("fault", ["changed", "missing", "truncated", "cancel", "error", "revoked"])
async def test_failed_check_never_returns_a_confirmation(site, fault):
    p, mem, files, deps = batch(6, 6)
    target = list(deps if site == "dependency" else files)[2]
    original = dict(mem.files)
    active = set()
    reader = mem.read_result
    approved = True

    async def inject(path):
        nonlocal approved
        active.add(path)
        try:
            await asyncio.sleep(0)
            if path == target:
                if fault == "revoked":
                    approved = False
                elif fault == "error":
                    raise OSError("unreadable")
                elif fault == "cancel":
                    raise asyncio.CancelledError()
                elif fault == "truncated":
                    return {"ok": True, "truncated": True}
                elif fault == "missing":
                    mem.files.pop(path)
                    original.pop(path)
                else:
                    mem.files[path] = original[path] = b"edited elsewhere"
            return await reader(path)
        finally:
            active.remove(path)

    mem.read_result = inject
    error = {"error": OSError, "cancel": asyncio.CancelledError, "truncated": TaskError}.get(
        fault, Regression
    )
    with pytest.raises(error):
        await p.tx.replace(files, dict(files), lambda data: approved, dependencies=deps)
    assert not active and mem.files == original and not mem.step and not p.tx.journal
    if site == "dependency" and fault != "revoked":
        assert all(path not in files for _, path in mem.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [1, 2, 3])
@pytest.mark.parametrize("operation", ["swap", "omit", "extra"])
async def test_validator_may_veto_but_cannot_modify_the_accepted_bytes(tick, operation):
    p, mem, old, deps = batch(0, 1)
    path = next(iter(old))
    candidate = {path: b"revised\n"}
    calls = 0

    def validator(data):
        nonlocal calls
        calls += 1
        if calls == tick:
            if operation == "swap":
                data[path] = b"replacement\n"
            elif operation == "omit":
                del data[path]
            else:
                data["/app/extra.txt"] = b"no"
        return True

    with pytest.raises(Regression):
        await p.tx.replace(candidate, old, validator, dependencies=deps)
    assert candidate == {path: b"revised\n"} and calls == tick
    assert mem.files[path] == old[path] and "/app/extra.txt" not in mem.files
    assert not p.io.written and p.budget.first_valid is None
    if tick == 3:
        assert p.tx.rollbacks == 1 and p.tx.journal[-1]["status"] == "restored"
    else:
        assert not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("part", ["candidate", "previous", "dependencies"])
async def test_callers_cannot_redirect_an_inflight_snapshot(part):
    p, mem, files, deps = batch(1, 1)
    path = next(iter(files))
    original = dict(files)
    prior = dict(files)
    reader = mem.read_result

    async def modify(source):
        if source in deps:
            if part == "candidate":
                files[path] = b"replacement"
            elif part == "previous":
                prior.clear()
            else:
                deps.clear()
        return await reader(source)

    mem.read_result = modify
    actual = await p.tx.replace(files, prior, bool, dependencies=deps)
    assert actual == original and mem.files[path] == original[path]
    assert actual is not files and not mem.promoted and not mem.step
