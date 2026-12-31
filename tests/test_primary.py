"""Defects a worker can introduce before the verifier sees any claims."""

from copy import deepcopy

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import read_primary
from axiom.io import sha
from tests.fixtures import beam
from tests.memory import project


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["approved", "superseded"])
async def test_omitted_successor_requires_exact_asset_and_explicit_precedence(status):
    files, text, plan = beam()
    files["/app/z.csv"] = files["/app/z.csv"].replace(b"superseded", status.encode())
    plan["inputs"][0]["sources"].pop()
    obj, mem = project(files, text, "E")
    report = await obj.run(**plan)
    assert report["repairs"] == 1 and b"52 kN" in mem.files["/app/memo.md"]
    assert len(obj.evidence["L"]) == 2 and not report["unresolved"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["other", "unapproved", "unlinked", "no_id", "fork"])
async def test_no_guessing_successor_by_filename(scenario):
    files, text, plan = beam()
    locs = plan["inputs"][0]["sources"]
    locs.pop()
    if scenario == "other":
        files["/app/a.csv"] = files["/app/a.csv"].replace(b"bay", b"other")
    elif scenario == "unapproved":
        files["/app/a.csv"] = files["/app/a.csv"].replace(b"approved", b"draft")
    elif scenario == "unlinked":
        files["/app/a.csv"] = files["/app/a.csv"].replace(b",R1\n", b",K7\n")
    elif scenario == "no_id":
        del locs[0]["match"]
    else:
        text = "Read another.csv. " + text
        files["/app/another.csv"] = files["/app/a.csv"].replace(b"R2", b"R3").replace(b"6500", b"7000")
    obj, mem = project(files, text, "E")
    result = await obj.run(**plan)
    assert not result["repairs"] and result["unresolved"]
    assert b"48 kN" in mem.files["/app/memo.md"]


@pytest.mark.asyncio
async def test_revision_chain_and_independent_claim():
    files, text, plan = beam()
    text = "Read following.csv. " + text
    files["/app/following.csv"] = (
        files["/app/a.csv"].replace(b"R2,approved,R1", b"R3,approved,R2").replace(b"6500", b"7200")
    )
    files["/app/report.md"] = b"result: 7.2 m\n"
    locs = plan["inputs"][0]["sources"][:1]
    plan["inputs"][0]["sources"] = locs
    obj, mem = project(files, text)
    c = await audit_claim(
        obj.io,
        inputs=[dict(key="L", unit="m", sources=deepcopy(locs))],
        formula="L",
        output={"path": "report.md", "field": "result"},
        unit_label="m",
    )
    assert c.check.state == State.PASS
    report = await obj.run(**plan)
    assert not report["unresolved"] and b"57.6 kN" in mem.files["/app/memo.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["scratch", "written", "declared_output"])
async def test_generated_files_cannot_certify_new_project_inputs(category):
    files, text, plan = beam()
    obj, mem = project(files, text)
    p = "/app/saved.csv"
    if category == "scratch":
        p = obj.io.scratch + "/copy.csv"
    elif category == "written":
        obj.io.written[p] = sha(files["/app/a.csv"])
    else:
        obj.io.contracts.declare(p, "deliver copy")
    mem.files[p] = files["/app/a.csv"]
    plan["inputs"][0]["sources"][1]["path"] = p
    with pytest.raises(ValueError, match="primary"):
        obj.plan(**plan)


@pytest.mark.parametrize(
    "key", ["Status", "REVISION", "Value", "Magnitude_unit", "FRAME", "lineage", "supersedes"]
)
def test_selector_must_not_filter_on_conclusions(key):
    raw = f"id,value,unit,{key}\nB,7,N,x\nB,6,N,y\n".encode()
    args = dict(path="input.csv", field="value", match={key: "x"})
    if key == "Magnitude_unit":
        args["unit_field"] = key
    with pytest.raises(ValueError, match="selector"):
        read_primary(raw, args)


@pytest.mark.asyncio
async def test_conflicting_duplicate_on_additional_link_blocks_repair():
    files, text, plan = beam()
    text = "Read contradiction.csv. " + text
    extra = files["/app/a.csv"]
    files["/app/contradiction.csv"] = extra + extra.splitlines(True)[1].replace(b"6500", b"8000")
    obj, mem = project(files, text)
    outcome = await obj.run(**plan)
    assert outcome["unresolved"] and not outcome["repairs"]
    assert b"48 kN" in mem.files["/app/memo.md"]
