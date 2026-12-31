"""Use one read set per closing review, then check all consulted versions again."""

import asyncio
import json
from collections import Counter

import pytest

import axiom.delivery as delivery
from axiom.checks import State
from axiom.delivery import FinalReads
from axiom.io import sha
from tests import test_delivery
from tests.simulator import Evaluator, Model, call, server

worker = test_delivery.worker
REGISTER = "/app/input.csv"
OUTPUT = "/app/tab.csv"
ORIGINAL = b"id,value,unit\nA,5000,N\nB,8000,N\n"
EDITED = ORIGINAL.replace(b"5000", b"9000")
TABLE = b"id,reading,unit\nA,5,kN\nB,8,kN\n"


def claim(k):
    return dict(
        inputs=[dict(key="x", unit="N", sources=[dict(path=REGISTER, field="value", match={"id": k})])],
        formula="x",
        unit_label="kN",
        output=dict(path=OUTPUT, field="reading", match={"id": k}),
    )


@pytest.mark.asyncio
async def test_exhausted_cache_budget_never_weakens_version_check(worker, monkeypatch):
    mem = worker.session
    monkeypatch.setattr(delivery, "MAX_PROJECT", 3)
    mem.files[REGISTER] = ORIGINAL
    view = FinalReads(worker.io)
    assert await view.read(REGISTER) == ORIGINAL
    assert view.used == 0 and not view.blocks
    mem.files[REGISTER] = EDITED
    assert await view.read(REGISTER) == EDITED
    mem.files[REGISTER] = ORIGINAL
    assert await view.finish() == {REGISTER: sha(ORIGINAL)}
    assert REGISTER in view.changed


@pytest.mark.asyncio
async def test_readset_limits_and_isolation(worker):
    mem = worker.session
    paths = [f"/app/e{i}.csv" for i in range(13)]
    view = FinalReads(worker.io)
    for path in paths:
        mem.files[path] = ORIGINAL
        assert await view.read(path) == ORIGINAL
    mem.files[paths[1]] = EDITED
    del mem.files[paths[-1]]
    read = mem.read_result
    active = peak = 0

    async def delayed(path):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0)
            return await read(path)
        finally:
            active -= 1

    mem.read_result = delayed
    stamps = await view.finish()
    assert stamps[paths[-1]] is None and stamps[paths[1]] == sha(EDITED)
    assert view.changed == {paths[1], paths[-1]}
    assert 1 < peak <= 4 and active == 0
    assert not view.parsed and not view.blocks and view.used == 0
    assert await FinalReads(worker.io).read(paths[1]) == EDITED


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["clean", "primary", "output", "short", "absent"])
async def test_claim_freshness_and_actual_evidence_graph(worker, error):
    mem = worker.session
    mem.files[REGISTER] = ORIGINAL
    await worker.save({OUTPUT: TABLE})
    for tag in "AB":
        reply = await worker.dispatch("verify_claim", claim(tag))
        assert reply["checks"][0]["state"] == "PASS"
    counter = Counter()
    read = mem.read_result

    async def interleave(path):
        data = await read(path)
        counter[path] += 1
        if path == REGISTER and counter[path] == 1:
            if error == "primary":
                mem.files[REGISTER] = EDITED
            if error == "output":
                mem.files[OUTPUT] = TABLE.replace(b"A,5", b"A,7")
            if error == "absent":
                del mem.files[REGISTER]
        if error == "short" and path == REGISTER and counter[path] == 2:
            data["truncated"] = True
        return data

    mem.read_result = interleave
    await worker.audit()
    assert counter[REGISTER] == counter[OUTPUT] == 2
    expected = State.PASS if error == "clean" else State.UNKNOWN
    checks = [c for c in worker.checks if c.key.startswith("claim-")]
    assert len(checks) == 2 and all(c.state == expected for c in checks)
    assert all(c.check.state == expected for c in worker.claims.values())
    if error != "clean":
        assert all("during final review" in c.reason for c in checks)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [False, True])
async def test_final_drift_is_visible_over_the_actual_websocket(change):
    class ConcurrentEdit(Evaluator):
        sent = False

        async def answer(self, msg):
            data = await super().answer(msg)
            if (
                change
                and len(self.model.seen) >= 4
                and not self.sent
                and msg["type"] == "read_file"
                and msg["path"] == REGISTER
            ):
                # The first observed bytes belong to an earlier version.
                self.sent = True
                (self.root / "app" / "input.csv").write_bytes(EDITED)
            return data

    script = [
        [call("write_file", dict(path=OUTPUT, content=TABLE.decode()), "w")],
        [call("verify_claim", claim("A"), "one")],
        [call("verify_claim", claim("B"), "two")],
        "Saved.",
        "Recheck required.",
    ]
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = ConcurrentEdit(
            {REGISTER: ORIGINAL}, "Read input.csv. Write tab.csv.", model, real_storage=True
        )
        await ev.run(url)
        assert ev.logs[-1]["tool_calls"] == 3
        assert ev.sent == change and ev.memory.files[OUTPUT] == TABLE
        if change:
            assert len(model.seen) == 5 and "during final review" in json.dumps(
                model.seen[-1]["messages"]
            )
            assert ev.logs[-1]["check_failures"] >= 1
        else:
            assert len(model.seen) == 4 and ev.logs[-1]["check_failures"] == 0
