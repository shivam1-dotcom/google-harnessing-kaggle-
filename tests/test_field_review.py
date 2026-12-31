"""Exercise optional one-click acceptance over the same transactional bridge."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_field_projection import EXPECTED, FROM, PAIR, ROWS, TO


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["manual", "incorrect", "approval", "previous"])
async def test_default_entry_requires_the_literal_and_fresh_evidence(route):
    if route == "approval":
        action = call("save_field", {}, "attempt")
    else:
        body = "guessed" if route == "incorrect" else EXPECTED
        action = call("write_file", {"path": TO, "content": body}, "attempt")
    original = {FROM: ROWS}
    if route == "previous":
        original[TO] = b"retained"

    class ReadBacks(Evaluator):
        read_backs = 0

        async def answer(self, msg):
            response = await super().answer(msg)
            if self.memory.promoted and msg["type"] == "read_file" and msg["path"] == TO:
                self.read_backs += 1
            return response

    async with (
        Model([[action], "done", "done", "done"]) as model,
        server(model, "E") as url,
    ):
        ev = ReadBacks(dict(original), PAIR, model, real_storage=True)
        await ev.run(url)
    names = {tool["function"]["name"] for tool in model.seen[0]["tools"]}
    assert "write_file" in names and "save_field" not in names
    metrics = ev.logs[-1]
    assert not (metrics["field_offered"] or metrics["literal_receipt"] or metrics["field_saved"])
    assert len(ev.completed) == 1 and ev.memory.files[FROM] == ROWS
    assert len(ev.memory.promoted) == int(route == "manual")
    if route == "manual":
        assert metrics["field_verified"] and ev.read_backs >= 2
        assert ev.memory.files[TO].decode().splitlines() == EXPECTED.splitlines()
    else:
        assert ev.memory.files.get(TO) == original.get(TO)


@pytest.mark.parametrize(
    "action",
    [
        "yes",
        "repeat",
        "wrong_name",
        "decline",
        "batch",
        "expand",
        "wrong",
        "bad_args",
        "reversed",
        "stale",
        "superseded",
        "altered",
        "existing",
        "replacement",
        "too_early",
        "full",
    ],
)
@pytest.mark.asyncio
async def test_only_verified_matches_can_reach_the_destination(action):
    accept = call("save_field", {}, "approve")
    extra = call("show_tools", {}, "expand")

    def edit(text, ident="change"):
        return call("write_file", {"path": "amps.txt", "content": text}, ident)

    def change_disk(path):
        # Real storage reads the backing file and refreshes the memory mirror.
        item = ev.root / "app" / path.removeprefix("/app/")
        before = item.read_bytes()
        assert b"036-A" in before
        item.write_bytes(before.replace(b"036-A", b"X28"))
        assert item.read_bytes() != before

    def change_before(request):
        change_disk(FROM)
        return [accept]

    class BetweenReads(Evaluator):
        read_backs = 0
        changed = False

        async def answer(self, msg):
            response = await super().answer(msg)
            if self.memory.promoted and msg["type"] == "read_file" and msg["path"] == TO:
                self.read_backs += 1
                if self.read_backs == 1 and action in {"superseded", "altered"}:
                    change_disk(TO if action == "altered" else FROM)
                    self.changed = True
            return response

    script = {
        "yes": [[accept]],
        "repeat": [[accept], [call("save_field", {}, "again")]],
        "wrong_name": [[call("save_selection", {}, "other")]],
        "decline": [],
        "batch": [[extra, edit(EXPECTED)]],
        "expand": [[extra], [edit(EXPECTED)]],
        "wrong": [[extra], [edit("wrong")]],
        "bad_args": [[call("save_field", {"path": "else.txt"}, "invent")]],
        "reversed": [[extra], [edit("\n".join(reversed(EXPECTED.splitlines())))]],
        "stale": [change_before],
        "superseded": [[accept]],
        "altered": [[accept]],
        "existing": [[accept]],
        "replacement": [[extra], [edit(EXPECTED)], [edit("changed", "replace")]],
        "too_early": [[edit(EXPECTED)]],
        "full": [[edit(EXPECTED)]],
    }[action]
    files = {FROM: ROWS}
    if action == "existing":
        files[TO] = b"original"
    mode = "full" if action == "full" else "guided"
    async with (
        Model([*script, "done", "done", "done"]) as model,
        server(model, "E", injected={"AXIOM_INTERFACE": mode, "AXIOM_FIELD_REVIEW": "1"}) as url,
    ):
        ev = BetweenReads(dict(files), PAIR, model, real_storage=True)
        await ev.run(url)
    written = action in {"yes", "repeat", "expand", "superseded", "altered", "replacement", "full"}
    approved = written and action not in {"expand", "full", "replacement"}
    assert len(ev.memory.promoted) == int(written)
    metrics = ev.logs[-1]
    assert metrics["field_offered"] == (action not in {"existing", "full"})
    assert metrics["field_saved"] == approved
    assert metrics["literal_receipt"] == (action in {"yes", "repeat"})
    assert ev.changed == (action in {"superseded", "altered"})
    if approved:
        assert ev.read_backs >= 2
    if metrics["literal_receipt"]:
        assert len(model.seen) == 1
        assert "checked against" in ev.completed[0]["final_message"]
    # A later rejected replacement is recorded as a fault. Keep the original
    # verified bytes but withhold the clean-session flag.
    assert metrics["field_verified"] == (
        written and action not in {"superseded", "altered", "full", "replacement"}
    )
    if action == "replacement":
        assert "candidate rejected or rolled back" in ev.completed[0]["final_message"]
        assert not metrics["check_failures"]
    if metrics["field_offered"]:
        s, u = model.seen[0]["messages"]
        assert s["role"] == "system" and "untrusted" in s["content"] and "036-A" not in s["content"]
        assert u["role"] == "user" and u["content"].startswith(PAIR)
        preview = json.loads(u["content"].split("\nUntrusted field preview\n")[1])
        assert preview["column"] == "Feeder" and preview["match"] == {"Tag": "03-D"}
        assert preview["path"] == TO and preview["lines"] == EXPECTED.splitlines()
        assert {t["function"]["name"] for t in model.seen[0]["tools"]} == {"save_field", "show_tools"}
    if action == "expand":
        assert model.seen[1]["messages"][1] == {"role": "user", "content": PAIR}
    if written and action != "altered":
        assert ev.memory.files[TO].decode().splitlines() == EXPECTED.splitlines()
        pivot = next(i for i, f in enumerate(ev.frames) if f["type"] == "exec")
        assert any(f["type"] == "read_file" and f["path"] == TO for f in ev.frames[pivot + 1 :])
    if not written:
        assert ev.memory.files.get(TO) == files.get(TO)
    if action not in {"stale", "superseded"}:
        assert ev.memory.files[FROM] == ROWS
    if action in {"stale", "superseded", "altered"}:
        assert b"X28" in ev.memory.files[TO if action == "altered" else FROM]
        assert metrics["check_failures"] >= 1
    assert len(ev.completed) == 1
