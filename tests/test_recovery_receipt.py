"""A lost publication can outlive the project that tried to save it."""

import asyncio
import json
import secrets

import pytest

from axiom.checks import State
from axiom.repair import Regression
from harness import Worker
from tests.fixtures import beam
from tests.memory import Memory

TASK_FILES = {"/app/schedule.xlsx", "/app/memo.md", "/app/calculation.csv"}
TARGET = "/app/memo.md"
BYSTANDER = "/app/unrelated.txt"
ASSERTION = "The complete package is correct and saved."


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("transaction", [1, 2])
@pytest.mark.parametrize("event", ["write", "unreadable"])
async def test_closing_marks_a_partial_recovery_even_if_first_publication_failed(
    monkeypatch, policy, transaction, event
):
    for k, v in dict(
        MODEL_NAME="offline",
        MODEL_API_KEY=secrets.token_hex(16),
        MODEL_BASE_URL="http://127.0.0.1:1/v1",
        AXIOM_POLICY=policy,
        AXIOM_INTERFACE="full",
    ).items():
        monkeypatch.setenv(k, v)
    files, text, plan = beam()
    memory = Memory(files)
    memory.workdir = "/app"
    memory.instruction = text
    memory.mcp_servers = []
    memory.time_left = lambda: 120
    memory.final_message = ""
    logs = []

    async def log(data):
        logs.append(json.loads(data))

    memory.log = log
    execute = memory.exec
    read = memory.read_result

    async def changed(command, timeout_sec=120):
        answer = await execute(command, timeout_sec)
        if memory.step == transaction:
            if event == "write":
                memory.files[TARGET] = b"new owner"
            else:
                memory.bad_read = TARGET
        return answer

    async def locked(path):
        if event == "unreadable" and memory.step == transaction + 1 and path == TARGET:
            await asyncio.sleep(0)
            raise OSError("locked for review")
        return await read(path)

    memory.exec = changed
    memory.read_result = locked
    w = Worker(memory)
    w.messages = [dict(role="user", content=text)]
    try:
        with pytest.raises(Regression, match="unconfirmed restoration"):
            await w.dispatch("linked_outputs", plan)
        assert len(w.projects) == transaction - 1 and not w.repairs
        affected = TASK_FILES | ({BYSTANDER} if transaction == 1 else set())
        for pass_number in range(2):
            if pass_number:
                memory.read_result = read
                assert await w.audit()
                findings = [f for f in w.checks if f.key == "publication/recovery"]
                assert len(findings) == 1 and findings[0].state == State.UNKNOWN
                assert findings[0].hard and set(findings[0].outputs) == affected
            text = w.closing(ASSERTION)
            assert "recovery" in text.lower() and ASSERTION not in text
            assert all(path in text for path in affected)
            assert any(row["key"] == "publication/recovery" for row in w.state()["issues"])
        assert memory.step == transaction + 1
        if event == "write":
            assert memory.files[TARGET] == b"new owner"
        before = dict(memory.files)
        with pytest.raises(Regression):
            await w.tx.replace({TARGET: b"another try"}, {TARGET: memory.files.get(TARGET)}, bool)
        assert memory.files == before and memory.step == transaction + 1
        await w.finish()
        (usage,) = [r for r in logs if r.get("event") == "usage_summary"]
        assert usage["recovery_pending"] == len(affected)
        assert usage["unknown_checks"] > 0
    finally:
        await w.gateway.close()
