"""A familiar write name never relaxes the application proof or path."""

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_measurement import BASE, DEST, Register


def typed(path="height.txt", text="1.52", tag="file"):
    return call("write_file", {"path": path, "content": text}, tag)


MORE = call("show_tools", {}, "more")
ACCEPT = call("save_measurement", {}, "approve")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("actions", "expected"),
    [
        ([[typed()]], b"1.52"),
        ([[typed(DEST, "1.52000\n")]], b"1.52000\n"),
        ([[typed()], [typed(tag="again")]], b"1.52"),
        ([[typed()], [ACCEPT]], b"1.52"),
        ([[typed(text="1520")]], None),
        ([[typed(text="1.52 m")]], None),
        ([[typed(text="1.52\n1520")]], None),
        ([[typed("height.csv")]], None),
        ([[typed("/tmp/height.txt")]], None),
        ([[typed(path="retain.bin")]], None),
        ([[typed(), ACCEPT]], None),
        ([[typed(), MORE]], None),
        ([[MORE, typed()]], None),
        ([[ACCEPT, typed()]], None),
        ([[call("save_measurement", {"content": "1.52"}, "wrong")]], None),
        ([[call("write_file", {"content": "1.52"}, "partial")]], None),
        ([[typed(text="1520")], [ACCEPT]], b"1.52"),
    ],
)
async def test_focused_write_is_checked_and_single(actions, expected):
    app = Register(["1520"])
    script = [[call("sensor_reference", {}, "input")], *actions, "done", "done"]
    async with (
        Model(script) as model,
        server(model, "E", injected={"AXIOM_INTERFACE": "guided"}) as url,
    ):
        ev = Evaluator({"/app/retain.bin": b"prior"}, BASE, model, apps=app, real_storage=True)
        await ev.run(url)
    assert app.reads == 1 and ev.memory.files["/app/retain.bin"] == b"prior"
    assert ev.memory.files.get(DEST) == expected
    assert len(ev.memory.promoted) == int(expected is not None)
    summary = ev.logs[-1]
    assert summary["measurement_bound"]
    assert summary["measurement_saved"] == (expected is not None)
    assert summary["measurement_verified"] == (expected is not None)
    if len(actions[0]) == 1:
        assert summary["measurement_first_write"] == (actions[0][0]["name"] == "write_file")
    else:
        assert not summary["measurement_first_write"] and not summary["measurement_first_approval"]
    if expected:
        commit = next(i for i, m in enumerate(ev.frames) if m["type"] == "exec")
        assert any(m["type"] == "read_file" and m["path"] == DEST for m in ev.frames[commit + 1 :])
