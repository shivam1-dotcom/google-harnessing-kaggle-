"""A conversion entered by the worker still requires an inverse check and fresh input."""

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
        "overwrite",
        "cancel",
        "full",
        "duplicate",
        "mismatch",
        "draft",
    ],
)
async def test_one_checked_measurement_or_an_explicit_hold(choice):
    ok = call("write_file", {"path": TO, "content": "-3.25"}, "valid")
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

    def later(request):
        if choice == "edit":
            alter(TO, b"-3.25", b"-3.00")
        else:
            alter(FROM, b"-3251", b"5500")
        return "Done."

    actions = {
        "save": [[show], [ok]],
        "expand": [[show], [write]],
        "wrong": [[show], [change]],
        "extra": [[call("save_field", {"output": TO}, "args")]],
        "batch": [[call("save_field", {}, "unsupported"), show]],
        "decline": [],
        "renamed": [[call("save_measurement", {}, "bad")]],
        "old": [[ok]],
        "swap": [[show], swap],
        "later": [[show], [ok], later],
        "edit": [[show], [ok], later],
        "overwrite": [[show], [ok], [show], [change]],
        "cancel": [[ok]],
        "full": [[write]],
    }.get(choice, [[show], [write]])
    async with (
        Model([*actions, "done", "done", "done"]) as model,
        server(
            model, "E", injected={"AXIOM_INTERFACE": "full" if choice == "full" else "guided"}
        ) as url,
    ):
        ev = Evaluator(dict(files), TASK, model, real_storage=True)
        await ev.run(url, cancel=choice == "cancel")
    assert len(ev.completed) == 1
    written = choice in {"save", "expand", "later", "edit", "overwrite", "full"}
    assert len(ev.memory.promoted) == int(written)
    if choice == "cancel":
        assert TO not in ev.memory.files
        return
    metrics = ev.logs[-1]
    assert metrics["conversion_conflict"] == (choice in lines)
    bound = choice not in {"old", "full", *lines}
    assert metrics["conversion_bound"] == bound
    assert metrics["field_offered"] == metrics["conversion_offered"] == bound
    assert not metrics["conversion_receipt"] and not metrics["conversion_report"]
    assert not metrics["field_saved"]
    assert metrics["field_verified"] == (choice in {"save", "expand"})
    if bound:
        system, user = model.seen[0]["messages"]
        assert "untrusted" in system["content"] and "-3251" not in system["content"]
        assert user["role"] == "user" and "-3251" in user["content"]
        assert "Untrusted field preview" in user["content"]
        assert {t["function"]["name"] for t in model.seen[0]["tools"]} == {"save_field", "show_tools"}
        if written:
            assert "write_file" in {t["function"]["name"] for t in model.seen[1]["tools"]}
    if written:
        expected = b"-3.00" if choice == "edit" else b"-3.25"
        assert ev.memory.files[TO].strip() == expected
        commit = next(i for i, f in enumerate(ev.frames) if f["type"] == "exec")
        assert any(f["type"] == "read_file" and f["path"] == TO for f in ev.frames[commit + 1 :])
    else:
        assert ev.memory.files.get(TO) == files.get(TO)
    assert ev.memory.files["/app/untouched"] == files["/app/untouched"]
    if choice in {"swap", "later", "edit"}:
        assert metrics["check_failures"] > 0
    if choice not in {"swap", "later"}:
        assert ev.memory.files[FROM] == files[FROM]
