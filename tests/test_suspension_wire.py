"""Reopen source and destination files before acknowledging a paused delivery."""

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_delivery_stop import FILES, PAUSE, REPORT, SECOND, SHEET, SOURCE, STOP, TEXT


def accept():
    return [call("confirm_no_change", {}, "hold")]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule,word", [(PAUSE, "WAIT"), (STOP, "CHECK_AGAIN")])
@pytest.mark.parametrize(
    "reply",
    [
        "tool",
        "literal",
        "other",
        "mixed",
        "edit",
        "changed",
        "concurrent",
        "prior",
        "superseded",
        "withdrawn",
    ],
)
async def test_only_a_complete_decision_on_unchanged_bytes_may_replace_a_delivery(rule, word, reply):
    files = {**FILES, REPORT: b"original report"}
    if reply == "prior":
        files[SHEET] = b"prior worksheet"

    def decide(_):
        if reply in {"changed", "superseded", "withdrawn"}:
            raw = FILES[SECOND]
            if reply == "changed":
                raw = raw.replace(b"2420", b"2420.0")
            elif reply == "superseded":
                raw = raw.replace(b"approved\t\n", b"approved\tJ\n")
            else:
                raw = raw.replace(b"approved", b"withdrawn")
            e.backing_file(SECOND).write_bytes(raw)
        if reply == "concurrent":
            e.backing_file(SHEET).write_bytes(b"other author")
        return {
            "literal": word,
            "other": "Saved successfully.",
            "mixed": accept() + [call("read_file", {"path": SOURCE}, "second")],
            "edit": [call("write_file", {"path": REPORT, "content": "outside edit"}, "write")],
        }.get(reply, accept())

    async with (
        Model([decide, "Uncertain.", "Stop.", "No further action."]) as model,
        server(model, "E") as url,
    ):
        e = Evaluator(files, TEXT + "\n" + rule, model, real_storage=True)
        final = await e.run(url)
    tools = [item["function"]["name"] for item in model.seen[0]["tools"]]
    assert tools == ["confirm_no_change", "read_file"]
    assert not any(msg["type"] in {"exec", "write_file"} for msg in e.frames)
    assert not e.memory.promoted
    assert e.memory.files[REPORT] == files[REPORT]
    if reply in {"tool", "literal", "prior"}:
        assert final == word and e.memory.files == files
        for path in (*FILES, SHEET, REPORT):
            assert sum(msg["type"] == "read_file" and msg["path"] == path for msg in e.frames) >= 2
        assert e.logs[-1]["status_verified"]
    else:
        assert final != word and "Saved successfully" not in final
        if reply in {"changed", "concurrent", "superseded", "withdrawn"}:
            assert not e.logs[-1]["status_verified"]
        if reply == "concurrent":
            assert e.memory.files[SHEET] == b"other author"


@pytest.mark.asyncio
async def test_disagreement_is_an_observation_while_bad_units_are_not():
    files = {**FILES, SECOND: FILES[SECOND].replace(b"(mm)", b"(kg)")}
    async with Model(["CHECK_AGAIN", "CHECK_AGAIN", "Stop."]) as model, server(model, "E") as url:
        e = Evaluator(files, TEXT + "\n" + STOP, model, real_storage=True)
        final = await e.run(url)
    assert final != "CHECK_AGAIN"
    assert "confirm_no_change" not in {t["function"]["name"] for t in model.seen[0]["tools"]}
    assert e.memory.files == files and not e.memory.promoted
