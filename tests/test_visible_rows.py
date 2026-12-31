"""Only a table with a corroborated presentation can drive an optional field offer."""

from io import BytesIO

import pytest

from axiom.fields import field_offer
from axiom.locations import prepare_locations
from tests.memory import project

ROWS = (("ID", "Part"), ("Q-31", "214-A"), ("Q-3", "014-A"))
SUFFIX = {"docx": "", "pdf": ", page 1", "xlsx": ", sheet Markers"}


def record(kind, fault):
    buf = BytesIO()
    if kind == "pdf":
        from fpdf import FPDF

        doc = FPDF()
        doc.set_font("Helvetica", size=13)
        doc.add_page()
        for j, row in enumerate(ROWS):
            doc.text(20, 24 + 12 * j, " ".join(row))
        doc.set_fill_color(255)
        if fault in {"match", "other", "heading"}:
            doc.rect(18, {"match": 43, "other": 31, "heading": 19}[fault], 70, 7, "F")
        return bytes(doc.output())
    if kind == "xlsx":
        from openpyxl import Workbook

        book = Workbook()
        page = book.active
        page.title = "Markers"
        for row in ROWS:
            page.append(row)
        if fault == "column":
            page.column_dimensions["B"].hidden = True
        if fault in {"match", "other", "heading"}:
            page.row_dimensions[{"match": 3, "other": 2, "heading": 1}[fault]].hidden = True
        book.save(buf)
        book.close()
    else:
        from docx import Document

        doc = Document()
        for i, row in enumerate(ROWS):
            run = doc.add_paragraph().add_run(" ".join(row))
            if i == {"heading": 0, "match": 2}.get(fault):
                run.font.hidden = True
            if i == 2 and fault == "struck":
                run.font.strike = True
        doc.save(buf)
    return buf.getvalue()


async def proposal(kind, fault):
    source = "revision." + kind
    path = "/app/" + source
    request = "Inspect " + source + SUFFIX[kind] + ". For ID Q-3, copy the Part code into code.txt."
    data = {path: record(kind, fault)}
    p, m = project(data.copy(), request, "E")
    found = await prepare_locations(p.io, p.budget)
    assert m.files == data and m.requests == [("read", path)]
    return field_offer(p.io.contracts, found, str) if found else None


@pytest.mark.parametrize("kind", sorted(SUFFIX))
@pytest.mark.parametrize("fault", ["heading", "match", "clean"])
@pytest.mark.asyncio
async def test_visible_only(kind, fault):
    offer = await proposal(kind, fault)
    if fault == "clean":
        assert offer and offer.render() == b"014-A\n"
    else:
        assert offer is None


@pytest.mark.asyncio
async def test_unrelated_row_does_not_supply_or_block_a_candidate():
    for kind in ("xlsx", "pdf"):
        offer = await proposal(kind, "other")
        assert offer and offer.render() == b"014-A\n"
    assert not await proposal("xlsx", "column")
    assert not await proposal("docx", "struck")


@pytest.mark.asyncio
async def test_unavailable_independent_parser_never_unlocks_the_reading(monkeypatch):
    import axiom.parsers

    async def broken(*args, **kwargs):
        raise TimeoutError("slow page")

    monkeypatch.setattr(axiom.parsers, "isolated", broken)
    assert not await proposal("pdf", "clean")
