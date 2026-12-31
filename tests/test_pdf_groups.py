"""Amortize display-list startup without sharing attestations across versions."""

import asyncio
from copy import deepcopy

import pytest
from fpdf import FPDF

from axiom.checks.sources import pdf_series
from axiom.checks.visible import inspect_page
from tests.memory import project

PATH = "/app/record.pdf"


def create(number=24, mist=False):
    doc = FPDF()
    doc.set_font("Helvetica", size=16)
    doc.set_fill_color(255)
    for page in range(2):
        doc.add_page()
        doc.text(20, 15, "ID: P-32")
        doc.text(20, 25, "Status: current")
        for j in range(10):
            doc.text(20, 40 + 15 * j, f"D{j}: {number + j + 10 * page} cm")
        if mist:
            doc.rect(18, 50, 150, 8, "F")
    return bytes(doc.output())


def prepare(raw, n=3):
    p, mem = project({PATH: raw}, "Read record.pdf. Write response.md.", "E")
    entries = {
        f"d{i}": [dict(path=PATH, field=f"D{i}", page=1, match={"id": "P-32"})] for i in range(n)
    }
    entries["other"] = [dict(entries["d0"][0], page=2)]
    p.readings = entries
    return p.primary_reader(list(entries)), mem, [loc[0] for loc in entries.values()]


@pytest.mark.asyncio
async def test_group_is_bounded_and_carries_no_estimates_or_identity(monkeypatch):
    from axiom import parsers

    calls = []
    original = parsers.isolated

    async def observe(kind, path, raw, options, **kwargs):
        calls.append(deepcopy(options))
        return await original(kind, path, raw, options, **kwargs)

    monkeypatch.setattr(parsers, "isolated", observe)
    reader, mem, locs = prepare(create(), 10)
    for i, loc in enumerate(locs):
        (v,) = await reader.read(loc)
        assert v.value == 24 + i and v.unit == "cm"
    assert calls == [
        {"field": "D0", "page": 1, "also": [f"D{i}" for i in range(1, 8)]},
        {"field": "D8", "page": 1, "also": ["D9"]},
        {"field": "D0", "page": 2},
    ]
    assert mem.requests.count(("read", PATH)) == 1
    with pytest.raises(ValueError, match="ID"):
        await reader.read(dict(locs[1], match={"id": "P-23"}))
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_independent_projects_cannot_share_approval_or_rejection():
    async def look(number, mist):
        reader, _, locs = prepare(create(number, mist))
        reading = await reader.read(locs[0])
        assert reading[0].value == number
        if mist:
            with pytest.raises(ValueError):
                await reader.read(locs[1])
        else:
            assert (await reader.read(locs[1]))[0].value == number + 1
        assert (await reader.read(locs[2]))[0].value == number + 2

    await asyncio.gather(look(48, True), look(56, False))


@pytest.mark.asyncio
async def test_entry_cannot_authenticate_a_different_document_or_page():
    src = create(18)
    reader, _, locs = prepare(src)
    await reader.read(locs[0])
    shared = reader.parsed
    assert (await pdf_series(src, locs[2], cache=shared))[0].value == 20
    assert (await pdf_series(src, locs[-1], cache=shared))[0].value == 28
    assert (await pdf_series(create(26), locs[2], cache=shared))[0].value == 28
    with pytest.raises(ValueError):
        await pdf_series(create(18, True), locs[1], cache=shared)


@pytest.mark.asyncio
@pytest.mark.parametrize("issue", ["foreign", "missing", "deadline", "cancel"])
async def test_invalid_or_cancelled_operation_caches_nothing(issue, monkeypatch):
    from axiom import parsers

    async def broken(kind, path, raw, options, **kwargs):
        if issue == "cancel":
            raise asyncio.CancelledError
        if issue == "deadline":
            raise TimeoutError()
        return {"reading": None, "also": {} if issue == "missing" else {"other": None}}

    monkeypatch.setattr(parsers, "isolated", broken)
    reader, _, locs = prepare(create())
    with pytest.raises(asyncio.CancelledError if issue == "cancel" else ValueError):
        await reader.read(locs[0])
    assert reader.parsed == {}


@pytest.mark.parametrize("also", [["D0"], ["q"] * 2, [f"D{i}" for i in range(1, 9)]])
def test_invalid_group_rejected_before_decoding(also):
    with pytest.raises(ValueError, match="group"):
        inspect_page(b"no page", 1, "D0", also=also)
