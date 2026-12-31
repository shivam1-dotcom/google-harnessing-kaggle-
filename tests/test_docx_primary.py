"""Word authorities are checked separately from ordinary text previews."""

import io
import zipfile
from itertools import product

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import document, read_primary, resolve
from axiom.checks.word import evidence_lines
from tests.memory import project

WORD = "/app/record.docx"
TEXT = "/app/report.txt"
REGISTER = "/app/detail.csv"
LOC = dict(path=WORD, field="depth", match={"id": "JC-08"})


def pack(doc):
    raw = io.BytesIO()
    doc.save(raw)
    return raw.getvalue()


def body():
    d = Document()
    d.add_paragraph("ID: JC-08")
    d.add_paragraph("Revision: S2")
    return d


def printed():
    d = body()
    line = d.add_paragraph()
    line.add_run("Dep")
    line.add_run("th: ").bold = True
    line.add_run("0.7 m")
    return d


@pytest.mark.parametrize(
    ("part", "status"),
    list(
        product(
            ("header", "footer", "first_page_header", "even_page_footer"),
            ("approved", "obsolete", "withdrawn", "preliminary"),
        )
    ),
)
def test_header_or_footer_can_change_authority_even_when_the_preview_is_identical(part, status):
    doc = printed()
    section = doc.sections[0]
    section.different_first_page_header_footer = True
    doc.settings.odd_and_even_pages_header_footer = True
    getattr(section, part).paragraphs[0].text = "Status: " + status
    raw = pack(doc)
    assert status not in document(raw, WORD)
    r = read_primary(raw, LOC)
    assert r.source.status == status and r.source.revision == "S2"
    assert "word/document.xml" in r.source.locator
    decision = resolve([r], "mm")
    assert decision.state == (State.PASS if status == "approved" else State.UNKNOWN)
    if status == "approved":
        assert decision.value == 700


@pytest.mark.parametrize("part", ["first_page_header", "even_page_footer"])
def test_inactive_references_do_not_override_the_printed_title(part):
    doc = printed()
    getattr(doc.sections[0], part).paragraphs[0].text = "Status: obsolete"
    doc.add_paragraph("Status: approved")
    reading = read_primary(pack(doc), LOC)
    assert resolve([reading], "m").state == State.PASS


@pytest.mark.parametrize("cols", [2, 3])
def test_simple_measurement_table_and_location_in_package(cols):
    d = body()
    t = d.add_table(rows=1, cols=cols)
    t.cell(0, 0).text = "depth"
    t.cell(0, 1).text = "0.7 m" if cols == 2 else "0.7"
    if cols == 3:
        t.cell(0, 2).text = "m"
    d.sections[0].footer.paragraphs[0].text = "Frame: Axis-G"
    reading = read_primary(pack(d), LOC)
    assert "row 1" in reading.source.locator
    assert resolve([reading], "mm", "Axis-G").value == 700
    assert resolve([reading], "mm", "Axis-A").state == State.UNKNOWN


@pytest.mark.parametrize(
    "edit",
    [
        "hidden",
        "strike",
        "inherited",
        "tracked",
        "field",
        "footnote",
        "drawing",
        "comment",
        "nested",
        "conflict",
        "title",
        "asset",
        "multi",
        "second-label",
        "second-table",
        "merged",
    ],
)
def test_unknown_content_requires_review_before_a_conclusion(edit):
    d = printed()
    s = d.sections[0]
    p = d.paragraphs[-1]
    run = p.runs[-1]
    if edit == "hidden":
        run.font.hidden = True
    elif edit == "strike":
        run.font.strike = True
    elif edit == "inherited":
        hidden = d.styles.add_style("Hidden quantity", WD_STYLE_TYPE.CHARACTER)
        hidden.font.hidden = True
        q = d.styles.add_style("Dependent quantity", WD_STYLE_TYPE.CHARACTER)
        q.base_style = hidden
        run.style = q
    elif edit == "comment":
        d.add_comment(run, text="recheck units", author="Review")
    elif edit in {"tracked", "field", "footnote", "drawing"}:
        tag = {
            "tracked": "ins",
            "field": "fldChar",
            "footnote": "footnoteReference",
            "drawing": "drawing",
        }[edit]
        run._r.append(OxmlElement("w:" + tag))
    elif edit == "conflict":
        s.header.paragraphs[0].text = "Status: approved"
        s.footer.paragraphs[0].text = "Status: draft"
    elif edit == "title":
        s.footer.paragraphs[0].text = "Revision: S0"
    elif edit == "asset":
        s.header.paragraphs[0].text = "ID: JC-80"
    elif edit == "second-label":
        s.header.paragraphs[0].text = "Depth: pending"
    else:
        t = d.add_table(rows=1, cols=2)
        t.cell(0, 0).text = "depth"
        t.cell(0, 1).text = "99 m"
        if edit == "multi":
            t.cell(0, 0).text = "other"
            t.cell(0, 0).add_paragraph("depth")
        if edit == "nested":
            t.cell(0, 1).add_table(rows=1, cols=2)
        if edit == "merged":
            t.cell(0, 0).merge(t.cell(0, 1))
    with pytest.raises(ValueError):
        read_primary(pack(d), LOC)


def test_cache_cannot_hide_a_changed_header_or_missing_referenced_part():
    cache = {}
    d = printed()
    s = d.sections[0]
    s.header.paragraphs[0].text = "Status: approved"
    first = pack(d)
    a = evidence_lines(first, cache)
    assert a is evidence_lines(first, cache)
    s.header.paragraphs[0].text = "Status: obsolete"
    second = pack(d)
    assert read_primary(first, LOC, cache=cache).source.status == "approved"
    assert read_primary(second, LOC, cache=cache).source.status == "obsolete"
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(second)) as z, zipfile.ZipFile(buf, "w") as result:
        for info in z.infolist():
            if "word/header" not in info.filename:
                result.writestr(info, z.read(info))
    with pytest.raises(ValueError):
        evidence_lines(buf.getvalue(), cache)


@pytest.mark.parametrize("scenario", ["linked", "contradictory", "unrelated", "withdrawn", "altered"])
@pytest.mark.asyncio
async def test_discover_a_pertinent_document_from_an_identified_register(scenario):
    d = printed()
    s = d.sections[0]
    s.header.paragraphs[0].text = "Status: " + ("withdrawn" if scenario == "withdrawn" else "approved")
    if scenario == "unrelated":
        d.paragraphs[0].text = "ID: JC-12"
    if scenario in {"linked", "altered"}:
        s.footer.paragraphs[0].text = "Supersedes: S1"
    raw = pack(d)
    original = b"id,depth,unit,revision,status\nJC-08,550,mm,S1,approved\n"
    answer = 700 if scenario in {"linked", "altered"} else 550
    files = {WORD: raw, REGISTER: original, TEXT: f"size: {answer} mm\n".encode()}
    p, mem = project(dict(files), "Read detail.csv and record.docx. Write report.txt.")
    sources = [dict(path=REGISTER, field="depth", match={"id": "JC-08"})]
    args = dict(
        inputs=[dict(key="a", unit="mm", sources=sources)],
        formula="a",
        output={"path": TEXT, "field": "size"},
        unit_label="mm",
    )
    expected = State.UNKNOWN if scenario == "contradictory" else State.PASS
    assert (await audit_claim(p.io, **args)).check.state == expected
    if scenario == "altered":
        s.header.paragraphs[0].text = "Status: withdrawn"
        mem.files[WORD] = pack(d)
        assert (await audit_claim(p.io, **args)).check.state == State.FAIL
    assert mem.files[REGISTER] == original and not mem.promoted
