"""A plausible hidden text layer cannot govern an automatic repair."""

from __future__ import annotations

import asyncio
import hashlib
import io
from decimal import Decimal

import pytest
from fpdf import FPDF
from fpdf.enums import TextMode

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import document, pdf_series, read_primary
from tests.fixtures import beam
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server


def sheet(mode="plain", value="14 kN/m"):
    pdf = FPDF(format=(148, 210))
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    pdf.text(15, 20, "Status: approved")
    pdf.text(15, 30, "Revision: Q2")
    pdf.text(15, 40, "ID: A-08")
    if mode == "white":
        pdf.set_text_color(255)
    if mode == "invisible":
        pdf.text_mode = TextMode.INVISIBLE
    pdf.text(15, 50, f"Line load: {value}")
    pdf.set_fill_color(255)
    if mode in {"status", "id", "quantity", "revision"}:
        y = {"status": 20, "revision": 30, "id": 40, "quantity": 50}[mode]
        pdf.rect(13, y - 5, 100, 7, "F")
    if mode == "duplicate":
        pdf.text(15, 65, f"Line load: {value}")
    if mode == "digit":
        left = 15 + pdf.get_string_width("Line load: ")
        pdf.rect(left - 0.15, 45, pdf.get_string_width("1") + 0.3, 7, "F")
    if mode == "units":
        left = 15 + pdf.get_string_width("Line load: 14 ")
        pdf.rect(left - 0.15, 45, 14, 7, "F")
    return bytes(pdf.output())


LOC = dict(path="/app/load.pdf", page=1, field="line load", match={"id": "A-08"})


@pytest.mark.parametrize(
    "mode",
    ["status", "quantity", "revision", "id", "invisible", "white", "duplicate", "digit", "units"],
)
def test_text_alone_cannot_authorize_a_change(mode):
    raw = sheet(mode)
    assert "Line load: 14 kN/m" in document(raw, LOC["path"])
    with pytest.raises(ValueError):
        read_primary(raw, LOC)


def test_digest_change_new_proof_and_match_rechecked(monkeypatch):
    from axiom import parsers

    called = []
    original = parsers.isolated

    async def counter(name, path, raw, options, seconds):
        called.append((name, options))
        return await original(name, path, raw, options, seconds)

    monkeypatch.setattr(parsers, "isolated", counter)
    raw = sheet()
    cache = {}
    a = read_primary(raw, LOC, cache=cache)
    assert dict(a.entity) == {"id": "A-08"} and a.source.lineage == hashlib.sha256(raw).hexdigest()
    assert "visible PDF bounds" in a.source.locator
    assert a == read_primary(raw, LOC, cache=cache)
    with pytest.raises(ValueError, match="ID"):
        read_primary(raw, dict(LOC, match={"id": "A-09"}), cache=cache)
    with pytest.raises(ValueError):
        read_primary(sheet("id"), LOC, cache=cache)
    assert called == [("visible", {"page": 1, "field": "line load"})] * 2


@pytest.mark.parametrize("value", [False, 0, 1.2, -1, 10001])
def test_invalid_location(value):
    with pytest.raises(ValueError):
        read_primary(sheet(), dict(LOC, page=value))


@pytest.mark.asyncio
async def test_repeated_page_and_parallel_independent_tasks():
    cache = {}
    pages = [sheet(value="14000 N/m"), sheet(value="12.70 kN/m")]
    first, second = await asyncio.gather(*(pdf_series(raw, LOC, cache=cache) for raw in pages))
    assert first[0].value == 14000 and first[0].unit == "N/m"
    assert second[0].value == Decimal("12.70") and second[0].unit == "kN/m"
    assert len(cache) == 2 and first[0].source.lineage != second[0].source.lineage
    with pytest.raises(ValueError):
        await pdf_series(pages[0], dict(LOC, page=2), cache=cache)
    with pytest.raises(ValueError):
        await pdf_series(sheet(), LOC, cache=cache, seconds=0)


@pytest.mark.asyncio
async def test_cancel_during_inspection_releases_parser_and_keeps_cache_empty(monkeypatch):
    from axiom import parsers

    started = asyncio.Event()
    stopped = asyncio.Event()

    async def pending(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(parsers, "isolated", pending)
    cache = {}
    running = asyncio.create_task(pdf_series(sheet(), LOC, cache=cache))
    await asyncio.wait_for(started.wait(), 1)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert stopped.is_set() and not cache


@pytest.mark.parametrize("mode", ["plain", "quantity"])
@pytest.mark.asyncio
async def test_pdf_repair_propagates_only_on_verified_source(mode):
    from openpyxl import load_workbook

    files, instruction, plan = beam(clean=True)
    del files["/app/load.txt"]
    files[LOC["path"]] = sheet(mode)
    instruction = instruction.replace("load.txt", "load.pdf")
    plan["inputs"][1]["sources"] = [LOC]
    script = [[call("linked_outputs", plan, "first")], "Complete.", "Review evidence."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(dict(files), instruction, model, real_storage=True)
        msg = await ev.run(url)
    actual = ev.memory.files
    count = 1 if mode == "plain" else 0
    total = 91 if count else 52
    assert f"Total {total} kN".encode() in actual["/app/memo.md"]
    assert f",{total},".encode() in actual["/app/calculation.csv"]
    book = load_workbook(io.BytesIO(actual["/app/schedule.xlsx"]))
    assert Decimal(str(book["Loads"]["C2"].value)) == total
    book.close()
    assert actual["/app/unrelated.txt"] == b"Area 10 m2.\n"
    assert all(actual[k] == v for k, v in files.items())
    assert ("source/w UNKNOWN" in msg) == (not count)
    assert len([1 for _, p, _ in ev.memory.promoted if p == "/app/unrelated.txt"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["plain", "white"])
async def test_visible_claim_on_an_externally_prepared_pdf(mode):
    files = {"/app/line.txt": b"Status: approved\nLine load: 14 kN/m\n", LOC["path"]: sheet(mode)}
    p, _ = project(dict(files), "Read line.txt and write load.pdf.")
    checked = await audit_claim(
        p.io,
        [dict(key="w", unit="kN/m", sources=[dict(path="line.txt", field="Line load")])],
        "w",
        LOC,
        "kN/m",
    )
    assert checked.check.state == (State.PASS if mode == "plain" else State.UNKNOWN)
