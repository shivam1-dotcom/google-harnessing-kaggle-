"""The relevant constraint survives menu expansion and a new project proposal."""

import json
import secrets

import pytest
import pytest_asyncio

from axiom.model import state_page
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.simulator import call
from tests.test_amendment import FILES, GOOD, PATH, TEXT, plan, propose, review


@pytest_asyncio.fixture
async def agent(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_NAME", "offline-no-inference")
    monkeypatch.setenv("AXIOM_INTERFACE", "full")
    monkeypatch.setenv("AXIOM_POLICY", "E")
    memory = Memory(dict(FILES))
    memory.instruction = TEXT + " Also create notes.txt."
    memory.workdir = "/app"
    memory.mcp_servers = []
    memory.time_left = lambda: 60
    memory.events = []

    async def capture(message):
        memory.events.append(json.loads(message))

    memory.log = capture
    session = Worker(memory)
    session.is_single_call = True
    try:
        yield session
    finally:
        await session.gateway.close()


async def reject(agent, request=None):
    with pytest.raises(ValueError):
        await agent.dispatch("linked_outputs", request or plan())
    assert sorted(agent.method_holds.pending) == [PATH]
    assert not agent.io.written
    issues = json.loads(state_page(agent.state(), "issues", 0)["json"])
    assert issues[0]["outputs"] == [PATH] and issues[0]["key"].startswith("method/")
    assert PATH in agent.closing("Reviewed.")


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["144 m", "72 m", "NOT COMPUTED"])
async def test_plain_file_does_not_establish_a_valid_method(agent, content):
    await reject(agent)
    agent.expand()
    with pytest.raises(Regression, match="Physical check"):
        await agent.dispatch("write_file", dict(path="result.txt", content=content))
    assert not agent.io.written and PATH not in agent.session.files


@pytest.mark.asyncio
async def test_staging_does_not_lift_the_hold(agent):
    await reject(agent)
    agent.expand()
    scratch = agent.io.scratch + "/renamed.txt"
    agent.session.files[scratch] = b"144 m"
    with pytest.raises(Regression, match="Physical check"):
        await agent.dispatch("publish_files", dict(files={"result.txt": scratch}))
    assert PATH not in agent.io.written and PATH not in agent.session.files


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["renamed", "missing", "other", "uncited", "unused"])
async def test_only_a_revalidated_result_can_discharge_the_check(agent, action):
    await reject(agent)
    agent.expand()
    request = plan(GOOD)
    out = request["outputs"][0]
    if action == "missing":
        request["calculations"].clear()
        out["text"] = "{{duration}} m"
    elif action in {"renamed", "other"}:
        key = "travel" if action == "renamed" else "arbitrary"
        request["calculations"][0]["key"] = key
        out["text"] = "{{" + key + "}} m"
    elif action == "uncited":
        request["inputs"][0].pop("sources")
    else:
        out["text"] = "{{duration}} m"
    if action == "renamed":
        await agent.dispatch("linked_outputs", request)
        assert agent.session.files[PATH].strip() == b"72 m"
        assert not agent.method_holds.pending
        assert agent.projects[0].audit_complete
        assert any(e["event"] == "source_audit" for e in agent.session.events)
    else:
        with pytest.raises(Regression, match="Physical check"):
            await agent.dispatch("linked_outputs", request)
        assert not agent.io.written and PATH in agent.method_holds.pending


@pytest.mark.asyncio
async def test_other_paths_and_repaired_descendants(agent):
    wrong = plan()
    wrong["outputs"].append(dict(path="notes.txt", text="Read for {{duration}} s"))
    await reject(agent, wrong)
    agent.expand()
    await agent.dispatch("write_file", dict(path="notes.txt", content="Read for 6 s"))
    assert agent.session.files["/app/notes.txt"] == b"Read for 6 s"
    await agent.dispatch("linked_outputs", plan(GOOD))
    assert agent.session.files[PATH].strip() == b"72 m"
    assert not agent.method_holds.pending
    with pytest.raises(ValueError, match="protected"):
        await agent.dispatch("write_file", dict(path="result.txt", content="other"))


@pytest.mark.asyncio
async def test_indirect_and_direct_dependencies_are_distinct(agent):
    bad = plan()
    bad["calculations"].append(dict(key="twice", expression="2*displacement", unit="m"))
    bad["outputs"].append(dict(path="notes.txt", text="{{twice}} m"))
    with pytest.raises(ValueError):
        await agent.dispatch("linked_outputs", bad)
    assert set(agent.method_holds.pending) == {PATH, "/app/notes.txt"}
    agent.expand()
    await agent.dispatch("linked_outputs", plan(GOOD))
    assert set(agent.method_holds.pending) == {"/app/notes.txt"}
    with pytest.raises(Regression):
        await agent.dispatch("write_file", dict(path="notes.txt", content="288 m"))


@pytest.mark.asyncio
async def test_no_time_for_recovery_cannot_authorize_a_write(agent):
    agent.budget.started -= agent.budget.seconds
    await reject(agent)
    assert agent.pending_method is None
    assert not agent.session.promoted


@pytest.mark.asyncio
async def test_session_commands_resume_only_after_last_physical_hold(agent):
    calls = []

    async def diagnostic(**kwargs):
        calls.append(kwargs["command"])
        return {"exit_code": 0}

    agent.io.command = diagnostic
    await agent.dispatch("bash", dict(command="before"))
    bad = plan()
    bad["outputs"].append(dict(path="notes.txt", text="Travel {{displacement}} m"))
    with pytest.raises(ValueError):
        await agent.dispatch("linked_outputs", bad)
    agent.expand()
    with pytest.raises(ValueError, match="linked_outputs"):
        await agent.dispatch("bash", dict(command="during"))
    await agent.dispatch("linked_outputs", plan(GOOD))
    assert set(agent.method_holds.pending) == {"/app/notes.txt"}
    with pytest.raises(ValueError, match="notes.txt"):
        await agent.dispatch("bash", dict(command="partial"))
    final = plan(GOOD)
    final["outputs"][0]["path"] = "notes.txt"
    await agent.dispatch("linked_outputs", final)
    await agent.dispatch("bash", dict(command="after"))
    assert calls == ["before", "after"]
    assert not agent.method_holds.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
async def test_no_general_command_relay_during_method_hold(policy):
    # The local evaluator handles pwd as a fixed observation without a shell.
    steps = [
        propose(),
        [call("show_tools", {}, "expand")],
        [call("bash", {"command": "pwd"}, "pending")],
    ]
    ev, seen, log = await review(steps, policy=policy)
    assert len(seen) >= 3 and log["held_methods"] == 1
    assert not any(f["type"] == "exec" and f.get("command") == "pwd" for f in ev.frames)
    assert PATH not in ev.memory.files and not ev.memory.promoted


@pytest.mark.asyncio
async def test_failed_promotion_does_not_drop_a_hold(agent):
    await reject(agent)
    agent.session.files[PATH] = b"preserve"
    with pytest.raises(Regression):
        await agent.dispatch("revise_formula", dict(expression=GOOD))
    assert agent.session.files[PATH] == b"preserve"
    assert PATH in agent.method_holds.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
async def test_rejected_project_cannot_be_downgraded_to_raw_file(policy):
    steps = [
        propose(),
        [call("show_tools", {}, "menu")],
        [call("write_file", dict(path="result.txt", content="144 m"), "write")],
    ]
    ev, seen, log = await review(steps, policy=policy)
    assert len(seen) >= 3 and not ev.memory.promoted and PATH not in ev.memory.files
    assert log["held_methods"] == 1 and log["method_rejections"] == 1
    assert not log["confirmed_relations"]
