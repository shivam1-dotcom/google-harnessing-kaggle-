"""Revision statements have to be as current as the values they support."""

from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests.memory import project


def title(rev, n=18, status="approved", replaces=""):
    return f"revision: {rev}\nstatus: {status}\nsupersedes: {replaces}\nlift: {n} mm\n".encode()


def source(name, value=18):
    return dict(key="gap", value=value, unit="mm", sources=[dict(path=name, field="lift")])


def plan():
    return dict(
        inputs=[
            source("check.txt"),
            dict(key="p", value=2, unit="1", sources=[dict(path="constant.txt", field="count")]),
        ],
        calculations=[dict(key="total", expression="gap*p", unit="mm")],
        outputs=[
            dict(path="sheet.xlsx", rows=[["Issue", "Lift (mm)"], ["{{gap:revision}}", "{{total}}"]]),
            dict(path="memo.txt", text="Source {{gap:revision}}\nTotal {{total}} mm\n"),
            dict(path="extra.txt", text="Units {{p}}\n"),
        ],
    )


def case(raw, other=None, policy="E"):
    files = {"/app/check.txt": raw, "/app/constant.txt": b"count: 2 1\n"}
    if other is not None:
        files["/app/next.txt"] = other
    return project(
        files, "Read check.txt and constant.txt. Write sheet.xlsx, memo.txt, extra.txt.", policy
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("next_value", [18, 21])
@pytest.mark.parametrize("policy", ["B", "C", "D", "E"])
async def test_citation_follows_governing_revision_across_review(next_value, policy):
    p, mem = case(title("I-4"), title("I-19", next_value, replaces="I-4"), policy)
    await p.run(**plan())
    assert mem.files["/app/memo.txt"] == b"Source I-4\nTotal 36 mm\n"
    updated = await p.reconsider([source("next.txt", next_value)])
    assert updated.repairs == 1 and not updated.report()["unresolved"]
    assert mem.files["/app/memo.txt"] == f"Source I-19\nTotal {2 * next_value} mm\n".encode()
    book = load_workbook(BytesIO(mem.files["/app/sheet.xlsx"]))
    assert list(book.active.values)[1] == ("I-19", 2 * next_value)
    assert updated.changed == ["/app/memo.txt", "/app/sheet.xlsx"]
    assert len([p for _, p, _ in mem.promoted if p.endswith("extra.txt")]) == 1
    assert not updated.graph.stale


@pytest.mark.asyncio
async def test_issue_only_change_leaves_numeric_only_files_out_of_the_transaction():
    p, mem = case(title("04"), title("06", replaces="04"))
    work = plan()
    work["outputs"].append(dict(path="data.csv", rows=[["Length (mm)"], ["{{total}}"]]))
    p.io.contracts.declare("data.csv", "numeric only")
    await p.run(**work)
    revised = await p.reconsider([source("next.txt")])
    assert revised.regenerated == ["/app/sheet.xlsx", "/app/memo.txt"]
    assert revised.recomputed == []
    assert revised.facts["gap"].revisions == ("06",)
    assert mem.files["/app/data.csv"] == b"Length (mm)\n36\n"
    assert len([p for _, p, _ in mem.promoted if p.endswith("data.csv")]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        title("", 18),
        title("I-7", 21),
        title("=HYPERLINK(1)"),
        title("{{gap}}"),
        title("I-7", status="withdrawn"),
        title("A" * 90),
    ],
)
async def test_unproven_or_unsafe_citations_cannot_be_issued(raw):
    p, mem = case(raw)
    with pytest.raises(ValueError):
        await p.run(**plan())
    assert not mem.promoted and not p.saved


@pytest.mark.asyncio
async def test_citations_cover_distinct_nonconflicting_authorities():
    p, mem = case(title("Z3"), title("A2"))
    work = plan()
    work["inputs"][0]["sources"].extend(source("next.txt")["sources"])
    await p.run(**work)
    assert mem.files["/app/memo.txt"].startswith(b"Source A2, Z3\n")


@pytest.mark.asyncio
async def test_repeated_identical_values_without_a_revision_cannot_displace_a_citation():
    p, mem = case(title("I-4"), title(""))
    await p.run(**plan())
    with pytest.raises((ValueError, RuntimeError)):
        await p.reconsider([source("next.txt")])
    assert mem.step == 1
    assert mem.files["/app/memo.txt"] == b"Source I-4\nTotal 36 mm\n"


@pytest.mark.asyncio
async def test_stale_before_first_promotion_rejected():
    p, mem = case(title("I-4"))

    async def change(_):
        mem.files["/app/check.txt"] = title("I-6", 20)

    p.plan(**plan())
    import taskbridge

    with pytest.raises((taskbridge.TaskError, RuntimeError)):
        await p.first_save(change)
    assert not mem.promoted
