"""Discovery joins by explicit selectors and printed authority, across file formats."""

import io
import json

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.registers import discover
from axiom.checks.sources import NoMatch
from tests.fixtures import beam
from tests.memory import project

ANCHOR = {"field": "value", "match": {"id": "bay"}, "path": "issue.csv"}
REVISION = dict(id="bay", value=6500, unit="mm", revision="R2", status="approved", supersedes="R1")


def book(rows):
    xlsx = openpyxl.Workbook()
    xlsx.remove(xlsx.active)
    for name, row in rows.items():
        sheet = xlsx.create_sheet(name)
        sheet.append(list(row))
        sheet.append(list(row.values()))
    buf = io.BytesIO()
    xlsx.save(buf)
    xlsx.close()
    return buf.getvalue()


def source_file(raw, name):
    files, text, plan = beam()
    files["/app/z.csv"] = files["/app/z.csv"].replace(b"superseded", b"approved")
    del files["/app/a.csv"]
    text = text.replace("a.csv", name)
    files["/app/" + name] = raw
    plan["inputs"][0]["sources"].pop()
    return files, text, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("ext", ["tsv", "json", "xlsx"])
async def test_recover_omitted_source_via_matching_record_and_issue(ext):
    row = dict(REVISION)
    row["value [mm]"] = row.pop("value")
    if ext == "tsv":
        raw = ("\t".join(row) + "\n" + "\t".join(map(str, row.values())) + "\n").encode()
    elif ext == "json":
        raw = json.dumps({"register": {"lengths": [row]}}).encode()
    else:
        raw = book({"Other": dict(id="bay", count=5), "Issued": row})
    files, text, plan = source_file(raw, "authority." + ext)
    obj, mem = project(files, text, "E")
    out = await obj.run(**plan)
    assert not out["unresolved"] and obj.repairs == 1
    assert len(obj.evidence["L"]) == 2
    assert b"52 kN" in mem.files["/app/memo.md"]
    assert all(mem.files[k] == v for k, v in files.items())
    assert obj.evidence["L"][1].source.path == "/app/authority." + ext
    if ext == "xlsx":
        assert "Issued" in obj.evidence["L"][1].source.locator


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["unlinked", "frame", "fork", "metadata", "unit", "duplicate"])
async def test_disagreement_prevents_unsupported_edits(conflict):
    row = dict(REVISION)
    tables = {"first": row}
    if conflict == "unlinked":
        row.pop("supersedes")
    elif conflict == "frame":
        row["frame"] = "survey-2"
    elif conflict == "fork":
        tables["second"] = dict(REVISION, revision="R3", value=6600)
    elif conflict == "metadata":
        row["revision"] = ""
    elif conflict == "unit":
        row["value [cm]"] = row.pop("value")
    elif conflict == "duplicate":
        row["value [mm]"] = row["value"]
    files, text, plan = source_file(book(tables), "current.xlsx")
    if conflict == "frame":
        # The worker cannot evade a frame check by omitting its own frame.
        assert not plan["inputs"][0].get("frame")
    obj, mem = project(files, text, "E")
    out = await obj.run(**plan)
    assert out["unresolved"] and not obj.repairs
    assert b"48 kN" in mem.files["/app/memo.md"]


@pytest.mark.parametrize(
    "row",
    [
        {"id": "bay", "height": 5},
        {"id": "Bay", "value": 5, "unit": "m"},
        {"storey": "bay", "value": 12, "unit": "m"},
    ],
)
def test_same_data_type_or_same_name_alone_is_insufficient(row):
    with pytest.raises(NoMatch):
        discover(json.dumps([row]).encode(), "other.json", ANCHOR, cache={})


@pytest.mark.parametrize(
    "path, raw",
    [
        ("extra.json", b'{"a":1,"a":2}'),
        ("extra.json", b'[{"id":"bay","nested":[]}]'),
        ("extra.json", json.dumps([REVISION, REVISION]).encode()),
        ("extra.xlsx", book({str(i): REVISION for i in range(9)})),
        ("extra.tsv", b"id\tvalue\nbay\t2\tmm\n"),
        ("extra.xlsx", book({"Sheet": dict(REVISION, value="=3000+3500")})),
    ],
)
def test_invalid_or_oversized_register_cannot_clear(path, raw):
    with pytest.raises(ValueError) as failure:
        discover(raw, path, ANCHOR, cache={})
    assert not isinstance(failure.value, NoMatch)


@pytest.mark.asyncio
async def test_reread_independent_claim_with_nested_successor():
    raw = json.dumps({"changes": [REVISION]}).encode()
    files, text, plan = source_file(raw, "extra.json")
    files["/app/authored.txt"] = b"length: 6 m\n"
    obj, mem = project(files, text)
    check = await audit_claim(
        obj.io,
        inputs=[dict(key="L", unit="m", sources=plan["inputs"][0]["sources"])],
        formula="L",
        output={"path": "authored.txt", "field": "length"},
        unit_label="m",
    )
    assert check.check.state == State.FAIL
    assert mem.files["/app/authored.txt"] == b"length: 6 m\n"
