"""Follow-up conflicts at the boundaries between plans, audits and file publication."""

import copy
import secrets
from decimal import Decimal

import pytest
import pytest_asyncio

from axiom.checks import State
from axiom.checks.sources import read_primary
from axiom.evidence import evaluate
from axiom.render import material
from axiom.repair import Regression
from harness import Worker
from taskbridge import TaskError
from tests.fixtures import beam
from tests.memory import Memory, project


@pytest_asyncio.fixture
async def worker(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_NAME", "test-deployment")
    monkeypatch.setenv("AXIOM_POLICY", "E")
    files, text, _ = beam()
    mem = Memory(files)
    mem.workdir = "/app"
    mem.instruction = text
    mem.mcp_servers = []
    mem.time_left = lambda: 60

    async def ignore(message):
        return None

    mem.log = ignore
    instance = Worker(mem)
    try:
        yield instance
    finally:
        await instance.gateway.close()


@pytest.mark.asyncio
async def test_linked_after_unlinked_does_not_erase_existing_checks(worker):
    """A change of production tool must not reduce protections."""
    await worker.dispatch("write_file", dict(path="memo.md", content="Protected survey note"))
    await worker.dispatch("verify_file", dict(path="memo.md", required=["Protected survey note"]))
    with pytest.raises(Regression):
        await worker.dispatch("linked_outputs", beam()[2])
    assert worker.session.files["/app/memo.md"] == b"Protected survey note"
    assert len(worker.io.written) == 1


@pytest.mark.asyncio
async def test_first_linked_delivery_must_respect_prior_requirements(worker):
    await worker.dispatch("verify_file", {"path": "memo.md", "required": ["Required reference"]})
    with pytest.raises(Regression, match="retained file"):
        await worker.dispatch("linked_outputs", beam()[2])
    assert not worker.io.written and not worker.projects


@pytest.mark.asyncio
async def test_late_review_preserves_existing_requirements(worker):
    plan = beam()[2]
    plan["inputs"][0]["sources"] = []
    await worker.dispatch("linked_outputs", plan)
    await worker.dispatch("verify_file", {"path": "memo.md", "required": ["48 kN"]})
    old = worker.session.files.copy()
    with pytest.raises(Regression, match="retained file"):
        await worker.dispatch(
            "review_inputs",
            {
                "path": "memo.md",
                "changes": [
                    {
                        "key": "L",
                        "value": 6.5,
                        "unit": "m",
                        "sources": [{"path": "a.csv", "field": "value", "match": {"id": "bay"}}],
                    }
                ],
            },
        )
    assert worker.session.files == old and worker.repairs == 0
    assert (await worker.audit())[0]["state"] == State.UNKNOWN


@pytest.mark.asyncio
async def test_failed_plan_does_not_poison_next_attempt():
    files, _, plan = beam()
    obj, mem = project(files, "Return a numerical result.")
    contracts = copy.deepcopy(obj.io.contracts)
    plan["outputs"] = plan["outputs"][:1]
    plan["outputs"][0]["rows"][1][1] = "{{unknown_variable}}"
    with pytest.raises(ValueError, match="unknown output"):
        obj.plan(**plan)
    assert obj.io.contracts == contracts
    assert not mem.requests


@pytest.mark.asyncio
async def test_first_save_failure_does_not_install_unconfirmed_contracts():
    files, _, plan = beam()
    obj, mem = project(files, "Return a numerical result.")
    contracts = copy.deepcopy(obj.io.contracts)
    plan["outputs"] = plan["outputs"][:1]
    mem.fail_index = (1, 0)
    obj.plan(**plan)
    with pytest.raises(TaskError, match="command failed"):
        await obj.first_save()
    assert obj.io.contracts == contracts
    assert not obj.io.written


@pytest.mark.asyncio
async def test_linked_work_with_open_ended_filenames():
    files, _, plan = beam()
    obj, mem = project(files, "Create a calculation, a report and supporting tables.")
    out = await obj.run(**plan)
    assert out["repairs"] == 1 and not out["unresolved"] and len(out["files"]) == 4
    assert sorted(obj.io.contracts.outputs) == out["files"]
    assert b"52 kN" in mem.files["/app/memo.md"]


@pytest.mark.asyncio
async def test_failed_verification_probe_is_not_a_path_grant(worker):
    await worker.dispatch("verify_file", {"path": "unexpected.md"})
    assert "/app/unexpected.md" not in worker.contracts.outputs
    with pytest.raises(ValueError):
        await worker.dispatch("write_file", dict(path="unexpected.md", content="do not deliver"))


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["replace", "remove"])
async def test_governing_evidence_must_remain_unchanged(worker, action):
    await worker.dispatch("linked_outputs", beam()[2])
    assert not await worker.audit()
    before = worker.session.files["/app/memo.md"]
    path = "/app/a.csv"
    if action == "replace":
        worker.session.files[path] = worker.session.files[path].replace(b"6500", b"6800")
    else:
        del worker.session.files[path]
    issues = await worker.audit()
    assert any(item["key"].startswith("evidence/") and item["state"] != State.PASS for item in issues)
    assert worker.session.files["/app/memo.md"] == before


@pytest.mark.parametrize("u", ["N", "m", "kg"])
def test_disagreeing_printed_units_are_not_inferred(u):
    raw = f"id,force [kN],unit\nP,50,{u}\n".encode()
    with pytest.raises(ValueError, match="unit"):
        read_primary(raw, {"path": "values.csv", "field": "force [kN]", "match": {"id": "P"}})


def test_equivalent_printed_units_remain_valid():
    raw = "id,area [m²],unit\nA,19,m2\n".encode()
    result = read_primary(raw, {"path": "values.csv", "field": "area [m²]", "match": {"id": "A"}})
    assert result.value == 19


def test_decimal_literals_do_not_round_through_binary_float():
    assert evaluate("1.0000000000000001 - 1", {}, "1") == Decimal("0.0000000000000001")


@pytest.mark.asyncio
@pytest.mark.parametrize("clean", [True, False])
async def test_quarter_unit_dimensions_reconcile_across_reopened_files(clean):
    from tools.experiment import actual

    files, text, plan = beam(old=13.25, span=14.75, load=3, clean=clean)
    obj, mem = project(files, text, "E")
    await obj.run(**plan)
    initial = {p: x for i, p, x in mem.promoted if i == 1}
    assert actual(initial, 14.75 if clean else 13.25, 3)
    assert actual(mem.files, 14.75, 3)
    rendered = material({"path": "figure.md", "text": "{{L:1}}, {{L:fixed1}}, {{L:3}}"}, obj.facts)
    assert rendered == "14.75, 14.8, 14.750"
