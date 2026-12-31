"""Large previews stay usable while source identity and ambiguous matches stay visible."""

import hashlib
import io
import json

import openpyxl
import pytest

from axiom.archive import pack
from axiom.checks.files import summary
from axiom.checks.preview import BODY
from axiom.upstream import clip
from tests.simulator import Evaluator, Model, call, server
from tests.test_native import pdf_data


def whole(result):
    encoded = json.dumps(result, ensure_ascii=False, default=str)
    assert len(encoded.encode()) <= BODY
    assert json.loads(clip(encoded)) == result
    return result


def views(raw, name, **args):
    observed = []
    while True:
        current = whole(summary(raw, name, **args))
        observed.append(current)
        assert current["sha256"] == hashlib.sha256(raw).hexdigest()
        if current["next"] is None:
            return observed
        assert current["next"] > args.get("start", 1)
        args.update(start=current["next"], sha256=current["sha256"])


@pytest.mark.parametrize("name", ["report.md", "no-extension", "measurements.json", "data.xml"])
def test_page_sequences_exact_even_with_high_escape_overhead(name):
    text = ('Ω上下\\\\"😎\t\u0002 \n' * 3100) + "LAST"
    if name.endswith(".json"):
        text = json.dumps([text], ensure_ascii=False)
    results = views(text.encode(), name)
    assert len(results) > 2
    assert results[0]["tail"].endswith(text[-5:])
    assert "".join(r["text"] for r in results) == text
    for r in results:
        assert r["first_line"] == 1 + text[: r["start"] - 1].count("\n")


@pytest.mark.parametrize("term", ["aaa", "a.a", "[k]", "0.9", "$1", "A?"])
def test_search_is_literal_and_overlaps_across_boundaries(term):
    text = ("aaaa Aaa a.a [k] $1 0.9 A? XkY 089\n" * 44) + "abc"
    results = views(text.encode(), "evidence.txt", find=term)
    actual = [item for r in results for item in r["matches"]]
    assert len(results) >= 2
    assert [hit["position"] for hit in actual] == [
        i + 1 for i in range(len(text)) if text.startswith(term, i)
    ]
    for hit in actual:
        assert hit["line"] == 1 + text.count("\n", 0, hit["position"] - 1)
        assert hit["text"] == text[hit["from"] - 1 : hit["through"]]
    assert summary(b"item C", "file.md", find="c")["matches"] == []


@pytest.mark.parametrize(
    "opts",
    [
        dict(start=False),
        dict(start=0),
        dict(start=7),
        dict(find=""),
        dict(find=7),
        dict(find=" " * 3),
        dict(find="f" * 161),
        dict(sheet="s"),
        dict(page=2),
        dict(sha256="old"),
    ],
)
def test_invalid_navigation_cannot_masquerade_as_complete(opts):
    with pytest.raises(ValueError):
        summary(b"abc", "file.txt", **opts)


def test_tables_retain_missing_cells_duplicate_ids_quoted_lines_and_units():
    raw = b"ID,Stamp,Force (kN)\n\n" + b"".join(
        f'K6,"A\nB",{i}\nQ{i},R2,\n'.encode() for i in range(70)
    )
    matches = views(raw, "sum.csv", find="K6")
    assert [k for r in matches for k in r["row_numbers"]] == list(range(2, 142, 2))
    assert all(r["first_row"] == ["ID", "Stamp", "Force (kN)"] for r in matches)
    assert [row for r in matches for row in r["sample"]] == [["K6", "A\nB", str(i)] for i in range(70)]
    assert sum(len(v["sample"]) for v in views(raw, "sum.csv")) == 141


def test_partial_row_is_explicit_and_does_not_drop_following_match():
    raw = ("ID\tText\n7\t" + "Ω" * 36000 + "needle\n8\tneedle\n").encode()
    first, second = views(raw, "rows.tsv", find="needle")
    assert first["sample"] == [] and first["row_numbers"] == []
    assert first["partial_rows"][0]["column"] == 2
    assert first["partial_rows"][0]["row"] == 2
    assert first["partial_rows"][0]["position"] == 36001
    assert second["sample"] == [["8", "needle"]]


def test_sheet_directory_hidden_values_and_physical_formula_cells():
    book = openpyxl.Workbook()
    book.active.title = "Summary"
    book.active["A1"] = "Intro"
    sheet = book.create_sheet("Revisions")
    sheet.append(["ID", "Length (mm)"])
    sheet.append(["Gr-1", "=1000*5"])
    sheet.append(["Gr-2", 4000])
    sheet.sheet_state = "hidden"
    for i in range(55):
        book.create_sheet("Calc " + str(i))
    data = io.BytesIO()
    book.save(data)
    book.close()
    info = whole(summary(data.getvalue(), "register.xlsx"))
    assert info["sheets"][:2] == ["Summary", "Revisions"] and info["omitted_sheets"] > 0
    hit = whole(summary(data.getvalue(), "register.xlsx", sheet="Revisions", find="Gr-"))
    assert hit["sheet_state"] == "hidden" and hit["formula_cells"] == [[2, 2]]
    assert hit["row_numbers"] == [2, 3] and hit["sample"][0][-1] == "=1000*5"
    assert hit["first_row"][1].endswith("(mm)")


def test_pdf_scope_and_zip_list_continuation():
    page = whole(summary(pdf_data(), "design.pdf", find="Elevation"))
    assert len(page["matches"]) == 1 and page["page"] == page["pages"] == 1
    assert "embedded" in page["extraction"]
    files = {f"project/{i:03d}.txt": b"result" for i in range(125)}
    listing = views(pack(files), "project.zip")
    assert [name for r in listing for name, _ in r["members"]] == sorted(files)
    with pytest.raises(ValueError):
        summary(pack(files), "project.zip", find="result")


@pytest.mark.asyncio
async def test_worker_reports_locations_after_compaction_and_rejects_version_changes():
    raw = b"Name\n" + b"unknown\n" * 4000 + b"Q-17 240 N\nQ-17 280 N\n"
    path = "primary.txt"
    query = dict(path=path, find="Q-17")
    steps = [
        [call("read_file", query, "initial")],
        [call("read_file", dict(query, sha256="e" * 64), "stale")],
        [call("session_state", dict(section="recent_reads", page=0), "review")],
        "Two distinct readings.",
    ]
    async with Model(steps) as model, server(model, "E") as url:
        task = Evaluator({"/app/" + path: raw}, "Review primary.txt for Q-17.", model)
        await task.run(url)

    def body(index):
        return json.loads(model.seen[index]["messages"][-1]["content"].split("\nRemaining")[0])

    assert [m["line"] for m in body(1)["matches"]] == [4002, 4003]
    assert "version changed" in body(2)["detail"]
    (reading,) = json.loads(body(3)["json"])
    assert reading["find"] == "Q-17" and reading["sha256"] == hashlib.sha256(raw).hexdigest()
    assert "240" not in reading.values()
    assert task.logs[-1]["literal_queries"] == 1
    assert task.logs[-1]["pinned_continuations"] == 0
    assert not task.memory.promoted
    files = [frame for frame in task.frames if frame["type"] == "read_file"]
    assert len(files) == 2 and all("offset" not in frame for frame in files)
