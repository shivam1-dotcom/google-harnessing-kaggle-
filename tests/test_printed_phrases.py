"""A mandatory string must be supported by the exact reopened file and page."""

import asyncio
import io
from hashlib import sha256
from zipfile import ZipFile

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.shared import RGBColor

from axiom.checks import State
from axiom.checks.files import inspect_file
from axiom.checks.printed import PrintedPhrases
from axiom.checks.sources import document
from axiom.checks.visible import inspect_phrases
from tests.test_printed_pdf import sheet

PATH = "/app/note.pdf"
LOAD = "Line load: 14 kN/m"
STATUS = "Status: approved"


def last(path, data, phrase, **options):
    return inspect_file(path, data, required=[phrase], **options)[-1]


@pytest.mark.parametrize("event", ["digit", "units", "quantity", "white", "invisible"])
def test_masked_digit_or_unit_cannot_pass_alongside_a_real_section(event):
    data = sheet(event)
    assert LOAD in document(data, PATH)
    proof = inspect_phrases(data, 1, [STATUS, LOAD, "Line load", "approved"])
    assert proof["verified"] == [True, False, False, True]
    assert proof["digest"] == sha256(data).hexdigest()


@pytest.mark.parametrize(
    "mode", ["hidden", "strike", "white", "inherited", "style-white", "ordinary", "split", "table"]
)
def test_word_obligations_are_local_to_their_supported_body_blocks(mode):
    doc = Document()
    doc.add_paragraph("Summary")
    if mode == "table":
        row = doc.add_table(rows=1, cols=2).rows[0]
        row.cells[0].text, row.cells[1].text = "Review", "Exceptions"
    else:
        p = doc.add_paragraph()
        r = p.add_run("Exceptions" if mode != "split" else "Except")
        if mode == "split":
            p.add_run("ions").bold = True
        if mode in ("hidden", "strike"):
            setattr(r.font, mode, True)
        if mode == "white":
            r.font.color.rgb = RGBColor(255, 255, 255)
        if mode in ("inherited", "style-white"):
            parent = doc.styles.add_style("Unusable", WD_STYLE_TYPE.CHARACTER)
            if mode == "inherited":
                parent.font.hidden = True
            else:
                parent.font.color.rgb = RGBColor(255, 255, 255)
            child = doc.styles.add_style("Part", WD_STYLE_TYPE.CHARACTER)
            child.base_style = parent
            r.style = child
    stream = io.BytesIO()
    doc.save(stream)
    raw = stream.getvalue()
    assert "Exceptions" in document(raw, "note.docx")
    expected = State.PASS if mode in ("split", "ordinary", "table") else State.UNKNOWN
    checks = inspect_file("note.docx", raw, required=["SUMMARY", "exceptions", "irrelevant"])
    assert [v.state for v in checks[-3:]] == [State.PASS, expected, State.FAIL]


@pytest.mark.asyncio
async def test_page_phrase_and_digest_change_require_new_rendering(monkeypatch):
    from axiom import parsers

    data = sheet()
    calls = []

    async def fake(op, path, raw, options, seconds):
        assert op == "printed_phrases" and 0 < seconds <= 12
        calls.append((sha256(raw).hexdigest(), options["page"], options["phrases"]))
        return dict(
            verified=[raw == data] * len(options["phrases"]),
            page=options["page"],
            digest=sha256(raw).hexdigest(),
        )

    monkeypatch.setattr(parsers, "isolated", fake)
    p = PrintedPhrases()
    assert last(PATH, data, LOAD).state == State.UNKNOWN
    args = {"page": 1, "required": [LOAD]}
    await p.prepare(PATH, data, args, 0)
    assert not calls
    await p.prepare(PATH, data, args, 60)
    await p.prepare(PATH, data, args, 60)
    assert len(calls) == 1
    assert last(PATH, data, LOAD, _printed=p).state == State.PASS
    assert last(PATH, data, STATUS, _printed=p).state == State.UNKNOWN
    assert not p.verified(data, 2, [LOAD])
    changed = sheet("digit")
    assert last(PATH, changed, LOAD, _printed=p).state == State.UNKNOWN
    await p.prepare(PATH, changed, args, 60)
    await p.prepare(PATH, data, {"page": 2, "required": [LOAD]}, 60)
    await p.prepare(PATH, data, {"page": 1, "required": [STATUS]}, 60)
    assert len(calls) == 4
    assert last(PATH, changed, LOAD, _printed=p).state == State.UNKNOWN
    assert last(PATH, data, STATUS, _printed=p).state == State.PASS


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["digest", "page", "flags", "length", "timeout", "cancel"])
async def test_no_positive_receipt_from_faulty_parser(monkeypatch, mode):
    from axiom import parsers

    data = sheet()

    async def damaged(*a, **kwargs):
        if mode == "timeout":
            raise TimeoutError()
        if mode == "cancel":
            raise asyncio.CancelledError()
        return dict(
            digest="other" if mode == "digest" else sha256(data).hexdigest(),
            page=2 if mode == "page" else 1,
            verified=["yes"] if mode == "flags" else [] if mode == "length" else [True],
        )

    monkeypatch.setattr(parsers, "isolated", damaged)
    p = PrintedPhrases()
    task = p.prepare(PATH, data, {"required": [LOAD]}, 5)
    if mode == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    assert last(PATH, data, LOAD, _printed=p).state == State.UNKNOWN
    assert last(PATH, data, "no such section", _printed=p).state == State.FAIL


@pytest.mark.asyncio
async def test_real_parser_with_two_members_rechecks_the_changed_one():
    p = PrintedPhrases()

    def package(alt):
        out = io.BytesIO()
        with ZipFile(out, "w") as z:
            z.writestr("a.pdf", sheet())
            z.writestr("b.pdf", alt)
        return out.getvalue()

    args = {"members": {k: {"required": [LOAD]} for k in ("a.pdf", "b.pdf")}}
    raw = package(sheet("units"))
    await p.prepare("notes.zip", raw, args, 20)
    checks = inspect_file("notes.zip", raw, **args, _printed=p)
    assert [c.state for c in checks if "/required/" in c.key] == [State.PASS, State.UNKNOWN]
    assert all(c.state != State.FAIL for c in checks)
