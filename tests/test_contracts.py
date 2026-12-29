"""Do not convert examples, sources or package members into loose outputs."""

import pytest

from axiom.archive import pack
from axiom.requirements import Contracts
from tests.simulator import Evaluator, Model, call, server
from tests.test_apps import App


def test_words_in_a_filename_never_change_the_next_role():
    c = Contracts.parse(
        "Use output.xlsx and send.csv. Write input.txt and memo.txt. Never edit or overwrite base.dxf.",
        "/app",
    )
    assert c.sources == {"/app/output.xlsx", "/app/send.csv"}
    assert set(c.outputs) == {"/app/input.txt", "/app/memo.txt"}
    assert not c.apps
    with pytest.raises(ValueError):
        c.permit("base.dxf")


def test_negative_clause_cannot_suppress_a_later_file():
    c = Contracts.parse("Do not edit notes.txt, instead create updated.txt.", "/app")
    assert c.denied == {"/app/notes.txt"} and set(c.outputs) == {"/app/updated.txt"}


def test_file_role_not_changed_by_keywords_inside_directory():
    c = Contracts.parse('Export "source files/table.csv" and totals.csv.', "/app")
    assert set(c.outputs) == {"/app/source files/table.csv", "/app/totals.csv"}


@pytest.mark.parametrize("verb", ["modify", "overwrite", "update", "edit", "replace", "change"])
def test_protection_takes_precedence(verb):
    c = Contracts.parse(f"Use drawings.dxf. Do not {verb} drawings.dxf. Save plan.dxf.", "/app")
    assert c.sources == {"/app/drawings.dxf"}
    assert set(c.outputs) == {"/app/plan.dxf"}
    with pytest.raises(ValueError):
        c.permit("drawings.dxf")


@pytest.mark.parametrize("marker", ["1. ", "2) ", "- ", "* ", "• "])
def test_numbered_markdown_and_inputs(marker):
    text = (
        "## Inputs:\n- tables/feed.csv\n- photo.png\n\n"
        "Required deliverables:\n"
        + marker
        + "notes.txt\n"
        + marker
        + "reports/final.pdf\n"
        + marker
        + '"Approval record.md"\n'
    )
    c = Contracts.parse(text, "/app")
    assert c.sources == {"/app/tables/feed.csv", "/app/photo.png"}
    assert set(c.outputs) == {"/app/notes.txt", "/app/reports/final.pdf", "/app/Approval record.md"}
    assert not c.ambiguous


def test_later_reopening_does_not_confuse_the_original_output_with_an_input():
    c = Contracts.parse(
        "Use input.csv to write report.txt. Reopen report.txt for checks. Never create extra.txt.",
        "/app",
    )
    assert c.sources == {"/app/input.csv"} and set(c.outputs) == {"/app/report.txt"}
    assert c.permit("report.txt") == "/app/report.txt"
    with pytest.raises(ValueError):
        c.permit("extra.txt")
    assert not c.ambiguous


def test_examples_cannot_become_new_obligations_or_override_real_destinations():
    c = Contracts.parse("Create summary.pdf (for example sample.pdf). Also provide notes.md.", "/app")
    assert set(c.outputs) == {"/app/summary.pdf", "/app/notes.md"}


def test_soft_then_hard_requirement_does_not_stay_optional():
    c = Contracts.parse("Optionally provide a.csv. You must include a.csv and b.csv.", "/app")
    assert set(c.outputs) == {"/app/a.csv", "/app/b.csv"}
    assert all(r.strength == "hard" for r in c.outputs.values())


@pytest.mark.parametrize("lead", ["containing", "that includes", "with the following files:"])
def test_members_are_relative_to_the_archive(lead):
    text = f"Only submit packet.zip {lead} memo.md and tables/loads.csv."
    c = Contracts.parse(text, "/app")
    assert set(c.outputs) == {"/app/packet.zip"}
    assert set(c.members["/app/packet.zip"]) == {"memo.md", "tables/loads.csv"}


def test_archive_list_stops_at_a_separate_instruction():
    c = Contracts.parse(
        "Deliver packet.zip containing:\n- notes.txt\n- tab.csv\nSeparately create index.md.", "/app"
    )
    assert set(c.outputs) == {"/app/packet.zip", "/app/index.md"}
    assert set(c.members["/app/packet.zip"]) == {"notes.txt", "tab.csv"}


def test_reply_word_and_negative_requests_are_not_work_orders():
    c = Contracts.parse("Do not send the draft. Reply with the word done and stop.", "/app")
    assert not c.apps
    c = Contracts.parse("Send the approved report to the site manager.", "/app")
    assert len(c.apps) == 1


@pytest.mark.asyncio
async def test_optional_file_missing_does_not_spoil_valid_output():
    script = [
        [call("write_file", {"path": "memo.txt", "content": "Ready for review."}, "only")],
        "done",
        "extra",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(
            {}, "Write memo.txt and optionally diagram.png. Reply with the word done.", model
        )
        assert await ev.run(url) == "done"
        assert len(model.seen) == 2


@pytest.mark.asyncio
async def test_required_app_action_cannot_disappear_into_an_answer():
    script = ["Completed successfully.", "No action recorded."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({}, "Close the case A77 in the desk app.", model, apps=App(delay=False))
        final = await ev.run(url)
        assert len(model.seen) == 2
        assert "Unresolved" in final and "action/" in final
        assert not ev.apps.changes


@pytest.mark.asyncio
@pytest.mark.parametrize("valid", [True, False])
async def test_archive_members_checked_against_original_brief_even_without_model_probe(valid):
    data = {"notes.txt": b"Draft\n"}
    if valid:
        data["totals.csv"] = b"row,amount\nA,13\n"
    script = ["done", "unresolved"]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(
            {"/app/delivery.zip": pack(data)},
            "Deliver delivery.zip containing notes.txt and totals.csv. Reply with the word done.",
            model,
        )
        answer = await ev.run(url)
        if valid:
            assert answer == "done" and len(model.seen) == 1
        else:
            assert "Unresolved" in answer and "members" in answer and len(model.seen) == 2
