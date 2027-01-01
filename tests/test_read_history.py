"""Measure pure read loops without recording instructions or document contents."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_calculation_draft import DATA, DEST, RECOVERY, SRC, TASK, names

ARM = "/app/arm.txt"
TWO = TASK.replace("rig.txt", "rig.txt and arm.txt")
BOTH = {SRC: b"springRate: 20 N/m\n", ARM: b"travel: 500 mm\n"}


def read(path=SRC, ident="one", **opts):
    return [call("read_file", dict(path=path, **opts), ident)]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy,interface", [("B", "guided"), ("C", "full"), ("E", "full")])
async def test_no_intervention_changes_the_control(policy, interface):
    steps = [read(), read("rig.txt", "two")]
    async with (
        Model(steps) as m,
        server(m, policy, injected={**RECOVERY, "AXIOM_INTERFACE": interface}) as url,
    ):
        runner = Evaluator(DATA, TASK, m)
        await runner.run(url)
    log = runner.logs[-1]
    assert log["read_loop"] and log["stop_reason"] == "stalled"
    assert not log["draft_started"] and len(m.seen) == 2 and not runner.memory.promoted
    assert all("draft_result" not in names(req) for req in m.seen)
    for secret in (SRC, DATA[SRC].decode().strip(), "500 mm"):
        assert secret not in json.dumps(log)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "variant",
    [
        "one unseen",
        "partial",
        "literal",
        "batch",
        "failed",
        "interrupted",
        "changed",
        "existing",
        "hold",
        "mixed",
    ],
)
async def test_no_recovery_after_incomplete_or_ineligible_prefix(variant):
    data = dict(DATA)
    task = TASK
    script = []
    read_opts = {}
    if variant == "one unseen":
        data, task = dict(BOTH), TWO
    if variant == "partial":
        read_opts = {"start": 2}
    if variant == "literal":
        read_opts = {"find": "springRate"}
    if variant == "batch":
        script = [[call("read_file", {"path": SRC}, "a"), call("read_file", {"path": SRC}, "b")]]
    if variant == "failed":
        script = [read("/app/no-such-input.txt", "failed")]
    if variant == "mixed":
        script = [[call("session_state", {}, "state")]]
    if variant == "interrupted":
        script = ["A missing calculation."]
    if variant == "changed":

        def change(req):
            runner.memory.files[SRC] = data[SRC].replace(b"500", b"600")
            return read(ident="different")

        script = [read(ident="old"), change]
    if variant == "existing":
        data[DEST] = b"prior"
    if variant == "hold":
        task = TASK.replace("Find", "Only if authorized, find")
    script.extend([read(ident=str(i), **read_opts) for i in range(4)])
    script += ["HOLD."] * 3
    async with Model(script) as model, server(model, "E", injected=RECOVERY) as url:
        runner = Evaluator(data, task, model)
        await runner.run(url)
    log = runner.logs[-1]
    assert not log["draft_started"] and not runner.memory.promoted
    assert all("draft_result" not in names(r) for r in model.seen)
    assert runner.memory.files.get(DEST) == data.get(DEST)
    if variant not in {"existing", "hold"}:
        assert not log["read_loop"]
