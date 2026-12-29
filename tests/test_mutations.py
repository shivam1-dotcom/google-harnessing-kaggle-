import io

import pytest

from axiom.checks import State
from axiom.checks.files import inspect_file
from tests.fixtures import beam
from tests.memory import project
from tests.mutations import measure, workbook


def test_paired_negative_controls():
    result = measure()
    assert result["paired_cases"] >= 30
    assert result["false_alarms"] == 0
    failures = [r for r in result["rows"] if not r["clean_pass"] or not r["detected"]]
    assert not failures, failures


def test_old_cached_value_not_authoritative():
    from openpyxl import load_workbook

    raw = workbook("stale cache")
    assert load_workbook(io.BytesIO(raw), data_only=True).active["B4"].value == 17
    assert load_workbook(io.BytesIO(raw), data_only=False).active["B4"].value == "=SUM(B2:B2)"
    assert any(
        c.state == State.FAIL
        for c in inspect_file("out.xlsx", raw, formulas={"B4": {"range": "B2:B3", "value": 17}})
    )


def test_missing_invalid_or_unsupported_never_pass():
    for c in [
        inspect_file("x.other", b"hi"),
        inspect_file("x.md", None),
        inspect_file("x.csv", b"header", truncated=True),
    ]:
        assert c[0].state == State.UNKNOWN
    assert inspect_file("x.md", None, missing=True)[0].state == State.FAIL


@pytest.mark.asyncio
async def test_mutation_after_worker_success():
    files, instruction, plan = beam(clean=True)
    obj, mem = project(files, instruction)
    obj.plan(**plan)
    await obj.first_save()
    mem.files["/app/memo.md"] = mem.files["/app/memo.md"].replace(b"52 kN", b"25 kN")
    await obj.audit()
    assert obj.repairs == 0
    assert any("memo.md" in c.key and c.state == State.FAIL for c in obj.checks)
    assert b"25 kN" in mem.files["/app/memo.md"]


@pytest.mark.asyncio
async def test_negative_control_fails_with_disconnected_verification(monkeypatch):
    from axiom.project import Project

    files, instruction, plan = beam()

    async def disconnected(_):
        return None

    monkeypatch.setattr(Project, "audit", disconnected)
    obj, mem = project(files, instruction)
    await obj.run(**plan)
    assert b"48 kN" in mem.files["/app/memo.md"] and not obj.repairs
    assert b"52 kN" not in mem.files["/app/memo.md"]
