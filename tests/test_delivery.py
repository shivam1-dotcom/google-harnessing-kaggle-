"""Regression protection for user-requested outputs beyond the linked renderer."""

import secrets

import pytest
import pytest_asyncio

from axiom.archive import unpack
from axiom.checks import State
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.mutations import workbook
from tests.simulator import Evaluator, Model, call, server
from tests.test_multisheet import EXPECTED, INPUT, book


@pytest_asyncio.fixture
async def worker(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_NAME", "offline-no-inference")
    memory = Memory({"/app/input.csv": b"id,value,unit\nA,5000,N\n"})
    memory.instruction = "Read input.csv. Create note.md, tab.csv, book.xlsx and design.zip."
    memory.workdir = "/app"
    memory.mcp_servers = []
    memory.time_left = lambda: 60
    session = Worker(memory)
    try:
        yield session
    finally:
        await session.gateway.close()


@pytest.mark.asyncio
async def test_sticky_ids_survive_a_weaker_file_review(worker):
    good = "ID,Load\nA,5\nB,3\n"
    await worker.dispatch("write_file", {"path": "tab.csv", "content": good})
    await worker.dispatch("verify_file", {"path": "tab.csv", "id_field": "ID", "ids": ["A", "B"]})
    await worker.dispatch("verify_file", {"path": "tab.csv", "headers": ["Load"]})
    await worker.dispatch("verify_file", {"path": "tab.csv"})
    with pytest.raises(Regression):
        await worker.dispatch("write_file", {"path": "tab.csv", "content": "ID,Load\nA,5\n"})
    assert worker.session.files["/app/tab.csv"] == good.encode()
    worker.session.files["/app/tab.csv"] = b"ID,Load\nA,5\n"
    issues = await worker.audit()
    assert any(item["key"].endswith("/IDs") for item in issues)
    assert any(item["key"].startswith("changed/") for item in issues)


@pytest.mark.asyncio
async def test_invalid_numeric_claim_cannot_replace_good_version(worker):
    await worker.dispatch("write_file", dict(path="note.md", content="Result: 5 kN\n"))
    plan = dict(
        inputs=[
            {
                "key": "P",
                "unit": "kN",
                "sources": [dict(path="input.csv", field="value", match={"id": "A"})],
            }
        ],
        formula="P",
        output={"path": "note.md", "field": "Result"},
        unit_label="kN",
    )
    first = await worker.dispatch("verify_claim", plan)
    assert first["checks"][0]["state"] == State.PASS
    for text in ["Result: 5000 kN\n", "Unrelated text\n"]:
        with pytest.raises(Regression):
            await worker.dispatch("write_file", dict(path="note.md", content=text))
    await worker.dispatch(
        "write_file", dict(path="note.md", content="Updated section\nResult: 5000 N\n")
    )
    assert b"5000 N" in worker.session.files["/app/note.md"]


@pytest.mark.asyncio
async def test_scratch_not_an_output_or_first_delivery(worker):
    draft = worker.io.scratch + "/draft.md"
    await worker.dispatch("write_file", dict(path=draft, content="Basis and checks."))
    await worker.dispatch("verify_file", dict(path=draft, required=["checks"]))
    assert draft not in worker.contracts.outputs and worker.budget.first_valid is None
    await worker.dispatch("publish_files", dict(files={"note.md": draft}))
    assert worker.budget.first_valid is not None
    assert worker.session.files["/app/note.md"] == worker.session.files[draft]
    with pytest.raises(ValueError):
        await worker.dispatch("publish_files", dict(files={"note.md": "input.csv"}))


@pytest.mark.asyncio
async def test_scratch_binary_and_archive_are_transactional(worker):
    path = worker.io.scratch + "/analysis.xlsx"
    worker.session.files[path] = workbook()
    await worker.dispatch("publish_files", dict(files={"book.xlsx": path}))
    await worker.dispatch(
        "verify_file", dict(path="book.xlsx", formulas={"B4": {"range": "B2:B3", "value": 17}})
    )
    await worker.dispatch(
        "publish_files", dict(files={"work/analysis.xlsx": path}, archive="design.zip")
    )
    assert (
        unpack(worker.session.files["/app/design.zip"])["work/analysis.xlsx"]
        == worker.session.files[path]
    )
    old = worker.session.files["/app/book.xlsx"]
    worker.session.files[path] = workbook("stale cache")
    with pytest.raises(Regression):
        await worker.dispatch("publish_files", dict(files={"book.xlsx": path}))
    assert worker.session.files["/app/book.xlsx"] == old


@pytest.mark.asyncio
async def test_cross_tab_check_survives_a_weaker_probe_and_rejects_a_cached_replacement(worker):
    temp = worker.io.scratch + "/bill.xlsx"
    publish = dict(files={"book.xlsx": temp})
    old = book()
    worker.session.files[temp] = old
    await worker.dispatch("publish_files", publish)
    await worker.dispatch("verify_file", dict(path="book.xlsx", sheet="Bill", formulas=EXPECTED))
    await worker.dispatch("verify_file", dict(path="book.xlsx"))
    worker.session.files[temp] = book(changes={(INPUT, "B3"): 200}, cached=True)
    with pytest.raises(Regression):
        await worker.dispatch("publish_files", publish)
    assert worker.session.files["/app/book.xlsx"] == old
    worker.session.files[temp] = book(extra=True)
    await worker.dispatch("publish_files", publish)
    assert worker.session.files["/app/book.xlsx"] == worker.session.files[temp]


@pytest.mark.asyncio
async def test_unknown_format_is_never_a_verified_delivery(worker):
    p = worker.io.scratch + "/raw.dwg"
    worker.session.files[p] = b"unparsed drawing"
    worker.contracts.declare("plan.dwg", "requested drawing")
    response = await worker.dispatch("publish_files", dict(files={"plan.dwg": p}))
    assert response["unverified_formats"] == ["/app/plan.dwg"] and worker.budget.first_valid is None
    worker.session.files[p] = b"different"
    with pytest.raises(Regression):
        await worker.dispatch("publish_files", dict(files={"plan.dwg": p}))


@pytest.mark.asyncio
async def test_explicit_temporary_to_real_file_over_protocol():
    import json

    holder = {}

    def create(req):
        config = json.loads(req["messages"][0]["content"].split("\n")[-1])
        holder["draft"] = config["scratch"] + "/draft.csv"
        return [call("write_file", dict(path=holder["draft"], content="ID,Metres\nA,7\n"), "draft")]

    def publish(req):
        return [call("publish_files", dict(files={"data.csv": holder["draft"]}), "publish")]

    verify = [call("verify_file", dict(path="data.csv", ids=["A"], id_field="ID"), "check")]
    async with Model([create, publish, verify, "Delivered."]) as model, server(model, "E") as url:
        ev = Evaluator({}, "Save data.csv with all row identifiers.", model, real_storage=True)
        final = await ev.run(url)
        assert "Unresolved" not in final and holder["draft"] not in final
        assert ev.memory.files["/app/data.csv"] == b"ID,Metres\nA,7\n"
        assert ev.logs[-1]["check_failures"] == 0 and ev.logs[-1]["first_file_s"] is not None
