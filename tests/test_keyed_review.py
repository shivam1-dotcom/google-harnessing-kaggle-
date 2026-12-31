"""An approved conversion needs an inverse check and a genuine closing read."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_keyed import DATA, FROM, TASK, TO


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice",
    [
        "save",
        "expand",
        "wrong",
        "extra",
        "batch",
        "decline",
        "renamed",
        "old",
        "swap",
        "later",
        "edit",
        "lost",
        "overwrite",
        "manual_overwrite",
        "loop",
        "cancel",
        "full",
        "duplicate",
        "mismatch",
        "draft",
    ],
)
async def test_one_checked_measurement_or_an_explicit_hold(choice):
    ok = call("save_field", {}, "accept")
    show = call("show_tools", {}, "expand")
    write = call("write_file", {"path": TO, "content": "-3.25"}, "manual")
    change = call("write_file", {"path": TO, "content": "-3.26"}, "wrong")
    lines = {
        "duplicate": DATA + b"N_E,4100,current\n",
        "mismatch": DATA.replace(b"mA", b"A"),
        "draft": DATA.replace(b"current", b"draft"),
    }
    files = {FROM: lines.get(choice, DATA), "/app/untouched": b"unchanged"}
    if choice == "old":
        files[TO] = b"existing"

    def alter(name, old, new):
        path = ev.root / "app" / name.removeprefix("/app/")
        before = path.read_bytes()
        assert old in before
        path.write_bytes(before.replace(old, new))

    def swap(request):
        alter(FROM, b"-3251", b"5500")
        return [ok]

    class BetweenReads(Evaluator):
        read_backs = 0

        async def answer(self, msg):
            response = await super().answer(msg)
            if self.memory.promoted and msg["type"] == "read_file" and msg["path"] == TO:
                self.read_backs += 1
                if self.read_backs == 1:
                    if choice == "edit":
                        alter(TO, b"-3.25", b"-3.00")
                    elif choice == "later":
                        alter(FROM, b"-3251", b"5500")
                    elif choice == "lost":
                        (self.root / TO.lstrip("/")).unlink()
            return response

    actions = {
        "save": [[ok]],
        "expand": [[show], [write]],
        "wrong": [[show], [change]],
        "extra": [[call("save_field", {"output": TO}, "args")]],
        "batch": [[call("save_field", {}, "unsupported"), show]],
        "decline": [],
        "renamed": [[call("save_measurement", {}, "bad")]],
        "old": [[ok]],
        "swap": [swap],
        "later": [[ok]],
        "edit": [[ok]],
        "lost": [[ok]],
        "loop": [[ok], [show], [call("show_tools", {}, "again")], [call("show_tools", {}, "repeated")]],
        "overwrite": [[ok], [show], [change]],
        "manual_overwrite": [[show], [write], [change]],
        "cancel": [[ok]],
        "full": [[write]],
    }.get(choice, [[show], [write]])
    async with (
        Model([*actions, "done", "done", "done"]) as model,
        server(
            model, "E", injected={"AXIOM_INTERFACE": "full" if choice == "full" else "guided"}
        ) as url,
    ):
        ev = BetweenReads(dict(files), TASK, model, real_storage=True)
        reply = await ev.run(url, cancel=choice == "cancel")
    assert len(ev.completed) == 1
    written = choice in {
        "save",
        "expand",
        "later",
        "edit",
        "lost",
        "loop",
        "overwrite",
        "manual_overwrite",
        "full",
    }
    assert len(ev.memory.promoted) == int(written)
    if choice == "cancel":
        assert TO not in ev.memory.files
        return
    metrics = ev.logs[-1]
    assert metrics["conversion_conflict"] == (choice in lines)
    bound = choice not in {"old", "full", *lines}
    assert metrics["conversion_bound"] == bound
    assert metrics["field_offered"] == metrics["conversion_offered"] == bound
    assert metrics["field_saved"] == (written and choice not in {"expand", "manual_overwrite", "full"})
    clean_approval = choice in {"save", "overwrite", "loop"}
    assert metrics["field_verified"] == (clean_approval or choice == "expand")
    assert metrics["conversion_receipt"] == clean_approval
    if clean_approval:
        assert metrics["calls"] == 1 and metrics["stop_reason"] == "conversion"
        assert TO in reply and "checked against the source" in reply
        assert ev.read_backs >= 2
    else:
        assert "checked against the source" not in reply
    if bound:
        system, user = model.seen[0]["messages"]
        assert "untrusted" in system["content"] and "-3251" not in system["content"]
        assert user["role"] == "user" and "-3251" in user["content"]
        preview = json.loads(user["content"].split("\nUntrusted field preview\n")[1])
        assert preview["lines"] == ["-3.25"] and preview["match"] == {"Channel": "N_E"}
        assert preview["path"] == TO and preview["operation"] == "convert x from mA to A"
        assert {t["function"]["name"] for t in model.seen[0]["tools"]} == {"save_field", "show_tools"}
    if choice == "lost":
        assert TO not in ev.memory.files and ev.read_backs >= 2
    elif written:
        expected = b"-3.00" if choice == "edit" else b"-3.25"
        assert ev.memory.files[TO].strip() == expected
        commit = next(i for i, f in enumerate(ev.frames) if f["type"] == "exec")
        assert any(f["type"] == "read_file" and f["path"] == TO for f in ev.frames[commit + 1 :])
    else:
        assert ev.memory.files.get(TO) == files.get(TO)
    assert ev.memory.files["/app/untouched"] == files["/app/untouched"]
    if choice in {"swap", "later", "edit", "lost"}:
        assert metrics["check_failures"] > 0
    if choice not in {"swap", "later"}:
        assert ev.memory.files[FROM] == files[FROM]
