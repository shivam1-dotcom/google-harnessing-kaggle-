import pytest

from axiom.checks import State
from axiom.checks.sources import spreadsheet
from axiom.repair import Regression
from taskbridge import TaskError
from tests.fixtures import beam
from tests.memory import project


@pytest.mark.asyncio
@pytest.mark.parametrize("metric", [True, False])
async def test_three_engines_correct_shared_error(metric):
    files, instruction, plan = beam(metric=metric)
    obj, mem = project(files, instruction)
    out = await obj.run(**plan)
    assert out["repairs"] == 1 and not out["unresolved"]
    assert [c["key"] for c in out["failed_initially"]] == ["source/L"]
    assert set(out["changed"]) == {"/app/schedule.xlsx", "/app/calculation.csv", "/app/memo.md"}
    assert out["stale"] == [] and "twice" not in out["recomputed"]
    assert spreadsheet(mem.files["/app/schedule.xlsx"])[1][1] == ["S1", 6.5, 52, 26, 26]
    assert b"Span 6.5 m. Total 52 kN. Left 26 kN. Right 26 kN." in mem.files["/app/memo.md"]
    assert b"6.5,8,52,26,26" in mem.files["/app/calculation.csv"]
    assert [raw for _, k, raw in mem.promoted if k.endswith("unrelated.txt")] == [b"Area 10 m2.\n"]
    assert all(mem.files[k] == v for k, v in files.items())
    assert b"48 kN" in next(raw for n, k, raw in mem.promoted if n == 1 and k.endswith("memo.md"))
    assert all(c.state == State.PASS for c in obj.initial if c.key.startswith("identity/"))
    assert len(obj.graph.outputs("L")) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["clean", "ambiguous", "missing"])
async def test_no_unsupported_repairs(scenario):
    files, instruction, plan = beam(ambiguous=scenario == "ambiguous", clean=scenario == "clean")
    if scenario == "missing":
        del files["/app/a.csv"]
    obj, mem = project(files, instruction)
    out = await obj.run(**plan)
    assert out["repairs"] == 0 and mem.step == 1
    assert bool(out["unresolved"]) == (scenario != "clean")
    assert all(c["state"] == "UNKNOWN" for c in out["unresolved"])


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["fail_index", "corrupt"])
async def test_rollback(failure):
    files, instruction, plan = beam()
    obj, mem = project(files, instruction)
    setattr(mem, failure, (2, 1))
    with pytest.raises((TaskError, Regression)):
        await obj.run(**plan)
    assert obj.tx.rollbacks == 1
    assert obj.tx.journal[-1]["status"] == "restored"
    assert all(mem.files[k] == v for k, v in obj.saved.items())
    assert obj.facts["L"].value == 6 and not obj.graph.stale
