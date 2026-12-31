"""A claim cannot establish priority by omitting a separate named PDF issue."""

import asyncio
from time import monotonic

import pytest
from fpdf import FPDF

from axiom import parsers
from axiom.checks import State
from axiom.checks.pdf_registers import inspect_issues
from axiom.checks.reading import Reader
from axiom.checks.sources import resolve
from axiom.control import Budget, Scheduler
from tests.memory import project

REGISTER = "/app/issued.csv"
NOTICE = "/app/change.pdf"
INSTRUCTION = "Read issued.csv and change.pdf. Write total.txt."
TABLE = b"ID,span,depth,unit,status,revision\nX-08,5,2,m,approved,C1\nY-08,6,4,m,approved,C1\n"
LOC = {"path": REGISTER, "field": "span", "match": {"ID": "X-08"}}


def bulletin(*, number=7, status="approved", conceal="", frame="", asset="X-08", whole=True):
    d = FPDF()
    d.set_fill_color(255)
    d.set_font("Helvetica", size=13)
    if whole:
        d.add_page()
        d.text(15, 20, "Bulletin for issued tender")
    d.add_page()
    entries = [
        "ID: " + asset,
        "Status: " + status,
        "Revision: C2",
        "Supersedes: C1",
        f"Span: {number} m",
        "Depth: 3000 mm",
    ]
    if frame:
        entries.append("Frame: " + frame)
    for i, row in enumerate(entries):
        y = 20 + 10 * i
        d.text(15, y, row)
        if row.startswith(conceal + ":"):
            d.rect(13, y - 6, 72, 9, "F")
    return bytes(d.output())


def scene(notice, task=INSTRUCTION):
    return project({REGISTER: TABLE, NOTICE: notice}, task, "D")


async def decision(reader, loc=LOC):
    rows, incomplete = await reader.gather([loc], ("/app/total.txt",))
    return resolve(rows, "m", incomplete=incomplete), rows


@pytest.mark.asyncio
async def test_one_blind_register_scan_shared_by_fields_rechecks_identity_and_bytes(monkeypatch):
    obj, m = scene(bulletin())
    other = LOC | {"field": "depth"}
    reader = Reader(obj.io, obj.budget, Scheduler(True))
    reader.plan_pages([LOC, other])
    actual = parsers.isolated
    calls = []

    async def observe(name, path, raw, options, seconds):
        assert name == "pdf_issues" and path == NOTICE and 0 < seconds <= 12
        assert set(options) == {"fields"}
        calls.append(options["fields"])
        return await actual(name, path, raw, options, seconds)

    monkeypatch.setattr(parsers, "isolated", observe)
    first, records = await decision(reader)
    assert first.value == 7
    proof = next(r.source for r in records if r.source.id in first.proven)
    assert proof.path == NOTICE and proof.revision == "C2" and proof.supersedes == "C1"
    assert "page 2" in proof.locator and "visible PDF bounds" in proof.locator
    assert (await decision(reader, other))[0].value == 3
    assert (await decision(reader, LOC | {"match": {"ID": "Y-08"}}))[0].value == 6
    assert calls == [["span", "depth"]]
    assert m.requests.count(("read", NOTICE)) == 1
    assert reader.schedule.done["revision-links"] == 1
    m.files[NOTICE] = bulletin(number=9)
    fresh = Reader(obj.io, obj.budget, pdf_issues=reader.pdf_issues)
    assert (await decision(fresh))[0].value == 9
    assert calls[-1] == ["span"] and len(calls) == 2
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["span", "authority", "missing", "invalid", "timeout", "cancel"])
async def test_parser_failure_or_hidden_authority_never_confirms_a_governing_reading(
    monkeypatch, action
):
    raw = bulletin(
        conceal="Span" if action == "span" else "Supersedes" if action == "authority" else ""
    )
    obj, m = scene(raw)

    async def interrupt(*args, **kwargs):
        if action == "timeout":
            raise TimeoutError()
        if action == "cancel":
            raise asyncio.CancelledError()
        if action == "missing":
            return {}
        results = inspect_issues(raw, ["span"])
        results["fields"]["span"][0][0] = 5
        return results

    if action not in {"span", "authority"}:
        monkeypatch.setattr(parsers, "isolated", interrupt)
    reader = Reader(obj.io, obj.budget)
    if action == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await decision(reader)
        assert not reader.pdf_issues
    else:
        verdict, _ = await decision(reader)
        assert verdict.state == State.UNKNOWN and not verdict.proven
    assert not m.promoted


@pytest.mark.parametrize("conceal", ["Status", "ID", "Span", "Depth", "Supersedes"])
def test_unreadable_authority_is_not_a_different_subject(conceal):
    result = inspect_issues(bulletin(conceal=conceal), ["span", "depth", "pressure"])
    assert result["pages"] == 2 and result["fields"]["pressure"] == []
    for key in ("span", "depth"):
        if conceal in {"Span", "Depth"} and key != conceal.lower():
            assert len(result["fields"][key]) == 1
        else:
            assert result["fields"][key] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["scope", "file", "clock", "cap", "filename"])
async def test_discretionary_review_never_overruns_access_or_spending_limits(scenario, monkeypatch):
    task = INSTRUCTION
    if scenario == "scope":
        task += " Inspect only page 1 of change.pdf."
    if scenario == "filename":
        task += " Review only change.pdf page 1."
    if scenario == "file":
        task = "Read issued.csv. Do not read change.pdf. Write total.txt."
    obj, m = scene(bulletin(), task)
    clock = Budget(120, 200000, started=monotonic() - 114) if scenario == "clock" else obj.budget
    reader = Reader(obj.io, clock, Scheduler(True, family_cap=0 if scenario == "cap" else 8))
    called = []

    async def should_not_run(*args, **kwargs):
        called.append(True)
        raise AssertionError("unavailable peer")

    monkeypatch.setattr(parsers, "isolated", should_not_run)
    verdict, _ = await decision(reader)
    assert not called and ("read", NOTICE) not in m.requests
    if scenario == "file":
        assert verdict.value == 5
    else:
        assert verdict.state == State.UNKNOWN


@pytest.mark.asyncio
async def test_no_borrowing_a_pdf_issue_from_an_unidentified_source():
    obj, m = project(
        {"/app/dimensions.txt": b"Span: 5 m\nStatus: approved\nRevision: C1\n", NOTICE: bulletin()},
        "Read dimensions.txt and change.pdf. Write total.txt.",
        "D",
    )
    reader = Reader(obj.io, obj.budget)
    verdict, rows = await decision(reader, {"path": "/app/dimensions.txt", "field": "span"})
    assert verdict.state == State.PASS and verdict.value == 5 and len(rows) == 1
    assert ("read", NOTICE) not in m.requests
