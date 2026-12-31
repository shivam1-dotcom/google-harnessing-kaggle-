"""Do not let a worker select a convenient issue, row, or entity."""

import json

import pytest

from axiom.checks import State
from axiom.checks.sources import read_primary, read_series, resolve
from tests.fixtures import beam
from tests.memory import project


def listed(rev, status, value, unit, replaces=""):
    return dict(station="P", value=value, unit=unit, revision=rev, status=status, supersedes=replaces)


LOCATION = {"path": "survey.json", "match": {"station": "P"}, "field": "value"}


@pytest.mark.parametrize("reverse", [False, True])
def test_supersession_history_has_real_rows_and_one_lineage(reverse):
    rows = [
        listed("V", "approved", 5, "m"),
        listed("A", "approved", 6200, "mm", "V"),
        listed("K", "current", 7, "m", "A"),
    ]
    raw = json.dumps(rows[::-1] if reverse else rows).encode()
    found = read_series(raw, LOCATION)
    assert len({r.source.id for r in found}) == 3
    assert all("record" in r.source.locator for r in found)
    value = resolve(found, "mm")
    assert value.state == State.PASS and value.value == 7000 and value.independent_count == 1
    assert len(value.proven) == 1
    with pytest.raises(ValueError):
        read_primary(raw, LOCATION)


@pytest.mark.parametrize(
    "bad", ["duplicate", "no_id", "space", "missing_revision", "no_status", "excess"]
)
def test_unknown_ambiguity_in_history(bad):
    rows = [listed("V", "approved", 5, "m"), listed("A", "approved", 6200, "mm", "V")]
    loc = LOCATION.copy()
    if bad == "duplicate":
        rows.append(rows[1])
    if bad == "no_id":
        loc.pop("match")
    if bad == "space":
        rows[1]["revision"] = "   "
    if bad == "missing_revision":
        del rows[0]["revision"]
    if bad == "no_status":
        del rows[0]["status"]
    if bad == "excess":
        rows.extend(listed(str(i), "approved", 3, "m") for i in range(16))
    with pytest.raises(ValueError):
        read_series(json.dumps(rows).encode(), loc)


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_history_updates_every_rendered_result(reverse):
    f, s, plan = beam()
    cols, old = f["/app/z.csv"].splitlines()
    old = old.replace(b"superseded", b"approved")
    new = f["/app/a.csv"].splitlines()[1]
    f["/app/z.csv"] = b"\n".join([cols, *([new, old] if reverse else [old, new])]) + b"\n"
    f.pop("/app/a.csv")
    plan["inputs"][0]["sources"].pop()
    obj, mem = project(f, s.replace("a.csv, ", ""), "E")
    out = await obj.run(**plan)
    assert not out["unresolved"] and obj.repairs == 1
    assert b"52 kN" in mem.files["/app/memo.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["competing", "equivalent", "irrelevant", "draft"])
async def test_a_second_named_source_can_disprove_uncontested_status(flag):
    f, s, plan = beam(ambiguous=True)
    plan["inputs"][0]["sources"].pop()
    if flag == "equivalent":
        f["/app/a.csv"] = f["/app/a.csv"].replace(b"6500", b"6000")
    if flag == "irrelevant":
        f["/app/a.csv"] = f["/app/a.csv"].replace(b"bay", b"other")
    if flag == "draft":
        f["/app/a.csv"] = f["/app/a.csv"].replace(b"approved", b"draft")
    obj, mem = project(f, s, "E")
    out = await obj.run(**plan)
    assert bool(out["unresolved"]) == (flag == "competing")
    assert not out["repairs"] and mem.step == 1
