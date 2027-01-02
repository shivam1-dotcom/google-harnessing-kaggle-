"""An omitted issue notice cannot give the planner stronger evidence than an explicit one."""

import json

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.reading import Reader
from axiom.checks.sources import resolve
from tests.fixtures import beam
from tests.memory import project
from tests.test_registers import REVISION, book


def alert(status, kind="csv", **fields):
    row = dict(REVISION, status=status, **fields)
    if kind == "xlsx":
        return book({"Notices": row})
    if kind == "json":
        return json.dumps({"log": [row]}).encode()
    if kind == "txt":
        return (
            f"id: {row['id']}\nrevision: {row['revision']}\nstatus: {status}\n"
            f"supersedes: {row['supersedes']}\nvalue: {row['value']} {row['unit']}\n"
        ).encode()
    sep = "\t" if kind == "tsv" else ","
    return (sep.join(row) + "\n" + sep.join(map(str, row.values())) + "\n").encode()


def inputs(name, raw, *, include="one", clean=False):
    files, task, plan = beam(clean=clean)
    files["/app/" + name] = raw
    task = task.replace("a.csv,", f"a.csv, {name},")
    refs = plan["inputs"][0]["sources"]
    if include == "one":
        refs.pop()
    if include == "all":
        refs.append(dict(refs[0], path=name))
    return files, task, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("include", ["one", "both", "all"])
@pytest.mark.parametrize("name", ["00.csv", "zz.csv"])
@pytest.mark.parametrize(
    "state",
    [
        "withdrawn",
        "cancelled",
        "obsolete",
        "replaced",
        "superseded",
        "void",
        "draft",
        "unapproved",
        "for review",
    ],
)
async def test_same_revision_conflict_survives_file_order_and_omitted_locators(name, state, include):
    data, text, plan = inputs(name, alert(state), include=include)
    worker, mem = project(data, text, "E")
    reader = Reader(worker.io, worker.budget)
    rows, incomplete = await reader.gather(plan["inputs"][0]["sources"], ("/app/memo.md",))
    verdict = resolve(rows, "m", incomplete=incomplete)
    assert verdict.state == State.UNKNOWN and not verdict.proven
    assert verdict.reason == "conflicting metadata for same revision"
    assert not incomplete
    assert len(rows) == 3 and {r.source.path for r in rows} == {
        "/app/z.csv",
        "/app/a.csv",
        "/app/" + name,
    }
    assert len(mem.requests) == len(set(mem.requests)) and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["csv", "tsv", "json", "txt", "xlsx"])
@pytest.mark.parametrize("clean", [True, False])
async def test_conflicting_register_cannot_authorize_repair_or_certify_current_result(kind, clean):
    name = "status." + kind
    files, task, plan = inputs(name, alert("withdrawn", kind), clean=clean)
    worker, mem = project(files, task, "E")
    result = await worker.run(**plan)
    assert result["unresolved"] and not worker.repairs and not worker.changed
    assert mem.step == 1 and not worker.regenerated
    assert mem.files["/app/calculation.csv"].splitlines()[-1].split(b",")[2] == (
        b"52" if clean else b"48"
    )
    assert (b"52 kN" if clean else b"48 kN") in mem.files["/app/memo.md"]
    assert all(mem.files[k] == v for k, v in files.items())
    (check,) = [c for c in worker.checks if c.key == "source/L"]
    assert check.state == State.UNKNOWN
    assert set(check.outputs) == {"/app/memo.md", "/app/schedule.xlsx", "/app/calculation.csv"}
    seen = {r.source.id for r in worker.evidence["L"] if r.source.revision == "R2"}
    assert len(seen) == 2 and seen <= set(check.evidence)
    first, last = sorted(seen)
    assert (first, "conflicts-with", last) in worker.graph.links
    assert set(worker.graph.compact()["facts"]["L"][-1]) >= seen
    assert all(worker.graph.review_outputs(k) == tuple(sorted(check.outputs)) for k in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("status", ["withdrawn", "superseded", "draft", "cancelled"])
@pytest.mark.parametrize("case", ["different subject", "different revision"])
async def test_keep_valid_repair_when_notice_is_not_a_counterclaim(policy, status, case):
    change = dict(id="annex") if case == "different subject" else dict(revision="X7", supersedes="")
    files, text, plan = inputs("entry.csv", alert(status, **change))
    worker, mem = project(files, text, policy)
    out = await worker.run(**plan)
    assert not out["unresolved"] and worker.repairs == 1
    assert b"52 kN" in mem.files["/app/memo.md"]
    assert "/app/unrelated.txt" not in worker.changed
    assert set(worker.changed) == {"/app/memo.md", "/app/schedule.xlsx", "/app/calculation.csv"}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["draft", "void", "withdrawn", "replaced"])
async def test_no_pass_on_an_independent_claim_against_a_disputed_issue(status):
    files, text, plan = inputs("entry.csv", alert(status))
    files["/app/authored.txt"] = b"length: 6.5 m\n"
    worker, mem = project(files, text, "E")
    claim = await audit_claim(
        worker.io,
        inputs=[dict(key="L", unit="m", sources=plan["inputs"][0]["sources"])],
        formula="L",
        output={"path": "authored.txt", "field": "length"},
        unit_label="m",
    )
    assert claim.check.state == State.UNKNOWN
    assert mem.files == files and not mem.promoted


@pytest.mark.asyncio
async def test_block_intermediate_record_with_two_publication_states():
    data, text, plan = inputs("middle.csv", alert("superseded"))
    data["/app/a.csv"] = alert("approved", revision="R3", supersedes="R2", value=7200)
    data["/app/review.tsv"] = alert("withdrawn", "tsv")
    text = text.replace("middle.csv,", "middle.csv, review.tsv,")
    worker, mem = project(data, text, "D")
    report = await worker.run(**plan)
    assert report["unresolved"] and not worker.repairs
    assert {r.source.status for r in worker.evidence["L"] if r.source.revision == "R2"} == {
        "superseded",
        "withdrawn",
    }
    assert b"48 kN" in mem.files["/app/memo.md"]
