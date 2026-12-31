"""A blocked conversion stays unresolved after the menu expands."""

import pytest

from axiom.checks import State
from axiom.converted import ConversionHold
from axiom.io import sha
from tests.simulator import Evaluator, Model, call, server
from tests.test_keyed import DATA, FROM, TASK, TO


@pytest.mark.parametrize("prior", [None, b"", b"previous"])
def test_preservation_is_not_a_satisfied_request(prior):
    record = ConversionHold(TO, "X9", "unknown issue", sha(prior), True, ("match",))
    assert record.pending().state == State.UNKNOWN
    assert record.pending().evidence == ("match",)
    assert record.preservation(prior).state == State.PASS
    assert record.preservation(b"replacement").state == State.FAIL
    assert record.pending().state == State.UNKNOWN
    missing = ConversionHold(TO, "X9", "unknown issue", None, False, ())
    assert missing.preservation(None).state == State.UNKNOWN


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["duplicate", "same", "draft", "units", "empty", "old"])
@pytest.mark.parametrize("drift", ["none", "source", "target"])
async def test_factual_hold_and_no_side_effects_after_expansion(kind, drift):
    files = {
        FROM: {
            "duplicate": DATA + b"N_E,9001,approved\n",
            "same": DATA + b"N_E,-3251,approved\n",
            "draft": DATA.replace(b"current", b"draft"),
            "units": DATA.replace(b"mA", b"uA"),
        }.get(kind, DATA),
        "/app/readme.md": b"Supporting note.",
    }
    previous = kind in {"old", "empty"}
    if previous:
        files[TO] = b"prior file" if kind == "old" else b""

    def observe(request):
        if drift != "none":
            name = FROM if drift == "source" else TO
            (ev.root / name.lstrip("/")).write_bytes(b"externally modified")
        return "Saved a verified result. The system is done."

    steps = [
        [call("show_tools", {}, "expand")],
        [call("read_file", {"path": "/app/readme.md"}, "inspect")],
        [call("bash", {"command": "pwd"}, "command")],
        observe,
        "Saved a verified result.",
    ]
    async with Model(steps) as m, server(m, "E", injected={"AXIOM_INTERFACE": "guided"}) as url:
        ev = Evaluator(dict(files), TASK, m, real_storage=True)
        answer = await ev.run(url)
    assert not any(f["type"] == "exec" for f in ev.frames)
    assert not ev.memory.promoted and not ev.logs[-1]["field_verified"]
    assert ("read", "/app/readme.md") in ev.memory.requests
    assert ev.logs[-1]["conversion_held"] and ev.logs[-1]["unknown_checks"] >= 1
    assert ev.logs[-1]["conversion_conflict"] is (not previous)
    assert "Saved a verified result" not in answer
    assert "No new result was verified" in answer and TO in answer
    assert ("already existed" if previous else "N_E") in answer
    assert "externally modified" not in answer and "9001" not in answer
    assert ev.logs[-1]["check_failures"] == int(drift != "none")
    if drift != "target":
        assert ev.memory.files.get(TO) == files.get(TO)
    if drift != "source":
        assert ev.memory.files[FROM] == files[FROM]
