import io

import pytest

from axiom.checks import State, result
from axiom.checks.files import inspect_file
from tests import mutations
from tests.fixtures import beam
from tests.memory import project
from tests.mutations import Pair, measure, workbook


def test_paired_negative_controls():
    result = measure()
    assert result["paired_cases"] >= 55
    assert result["detected"] == result["paired_cases"] and not result["missed"]
    assert len({(r["family"], r["mutation"]) for r in result["rows"]}) == result["paired_cases"]
    assert result["false_alarms"] == 0
    failures = [r for r in result["rows"] if not r["clean_pass"] or not r["detected"]]
    assert not failures, failures


def test_unrelated_error_does_not_count_as_detection():
    case = Pair("physics", "moved", list, list, "LC3/moment")
    misses = [
        result("file/schedule.xlsx/parse", State.FAIL),
        result("LC4/moment", State.FAIL),
        result("otherLC3/moment", State.FAIL),
        result("LC3/moment", State.UNKNOWN),
        result("LC3/moment", State.PASS),
    ]
    assert not case.detected(misses)
    assert case.detected([*misses, result("model/LC3/moment", State.FAIL)])
    cad = Pair("cad", "moved", list, list, "cad/x.dxf/setback/")
    assert not cad.detected([result("cad/x.dxf/setback", State.FAIL)])
    assert cad.detected([result("cad/x.dxf/setback/A0/B1", State.FAIL)])


def test_old_cached_value_not_authoritative():
    from openpyxl import load_workbook

    raw = workbook("stale cache")
    assert load_workbook(io.BytesIO(raw), data_only=True).active["B4"].value == 17
    assert load_workbook(io.BytesIO(raw), data_only=False).active["B4"].value == "=SUM(B2:B2)"
    assert any(
        c.state == State.FAIL
        for c in inspect_file("out.xlsx", raw, formulas={"B4": {"range": "B2:B3", "value": 17}})
    )


def test_changed_header_with_stale_mapping_is_unresolved():
    from tests.test_accumulation import TIME, audit

    stale = audit(TIME.replace(b"[kW]", b"[W]"))
    assert [c.state for c in stale] == [State.UNKNOWN]
    assert not Pair("series", "missing rate", list, list, "delta/p1").detected(stale)


@pytest.mark.parametrize(
    ("n", "ok", "found", "status"), [(0, 0, 0, 1), (2, 1, 2, 1), (2, 2, 1, 1), (2, 2, 2, 0)]
)
def test_mutation_command_fails_on_empty_or_incomplete_verification(monkeypatch, n, ok, found, status):
    monkeypatch.setattr(
        mutations, "measure", lambda: dict(paired_cases=n, clean_passes=ok, detected=found)
    )
    assert mutations.main() == status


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
