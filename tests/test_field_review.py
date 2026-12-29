"""Exercise optional one-click acceptance over the same transactional bridge."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_field_projection import EXPECTED, FROM, PAIR, ROWS, TO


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

    def edit(text):
        return call("write_file", {"path": "amps.txt", "content": text}, "change")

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

    def change_after(request):
        path = TO if action == "altered" else FROM
        change_disk(path)
        return "Checked."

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
        "superseded": [[accept], change_after],
        "altered": [[accept], change_after],
        "existing": [[accept]],
        "replacement": [[accept], [extra], [edit("changed")]],
        "too_early": [[edit(EXPECTED)]],
        "full": [[edit(EXPECTED)]],
    }[action]
    files = {FROM: ROWS}
    if action == "existing":
        files[TO] = b"original"
    mode = "full" if action == "full" else "guided"
    async with (
        Model([*script, "done", "done", "done"]) as model,
        server(model, "E", injected={"AXIOM_INTERFACE": mode}) as url,
    ):
        ev = Evaluator(dict(files), PAIR, model, real_storage=True)
        await ev.run(url)
    written = action in {"yes", "repeat", "expand", "superseded", "altered", "replacement", "full"}
    approved = written and action not in {"expand", "full"}
    assert len(ev.memory.promoted) == int(written)
    metrics = ev.logs[-1]
    assert metrics["field_offered"] == (action not in {"existing", "full"})
    assert metrics["field_saved"] == approved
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
