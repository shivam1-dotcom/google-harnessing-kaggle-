"""A disk-backed evaluator must observe the current object, even when absent."""

import base64

import pytest

from tests.simulator import Evaluator

NAME = "/app/sub/data.txt"
READ = dict(type="read_file", path=NAME)
WRITE = dict(type="write_file", path=NAME, content_b64="YWJj")


def temporary(tmp_path):
    ev = Evaluator({NAME: b"old"}, "Read data.txt.", None, real_storage=True)
    ev.root = tmp_path.resolve()
    target = ev.root / "app/sub/data.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"current")
    return ev, target


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["remove", "move", "directory"])
async def test_missing_local_file_never_served_from_memory(tmp_path, what):
    ev, target = temporary(tmp_path)
    assert base64.b64decode((await ev.answer(READ))["content_b64"]) == b"current"
    if what == "move":
        target.rename(target.with_name("moved"))
    else:
        target.unlink()
    if what == "directory":
        target.mkdir()
    reply = await ev.answer(READ)
    assert reply["ok"] is False and "content_b64" not in reply
    assert NAME not in ev.memory.files
    if what == "directory":
        assert "no such" not in reply["error"]
        assert not (await ev.answer(WRITE))["ok"]
        assert target.is_dir()
        target.rmdir()
    target.write_bytes(b"")
    assert (await ev.answer(READ))["content_b64"] == ""
    assert ev.memory.files[NAME] == b""


@pytest.mark.asyncio
@pytest.mark.parametrize("new", [None, b"", b"change\x00"])
@pytest.mark.parametrize("append", [True, False])
async def test_interrupted_write_respects_current_bytes(tmp_path, new, append):
    ev, target = temporary(tmp_path)
    if new is None:
        target.unlink()
    else:
        target.write_bytes(new)
    result = await ev.answer(dict(WRITE, append=append))
    expected = ((new or b"") if append else b"") + b"abc"
    assert result == {"ok": True, "size": len(expected)}
    assert ev.memory.files[NAME] == target.read_bytes() == expected
    assert ev.memory.requests.count(("write", NAME)) == 1


@pytest.mark.asyncio
async def test_memory_only_is_independent_of_local_paths():
    ev = Evaluator({NAME: b"old"}, "Read data.txt.", None, real_storage=False)
    await ev.answer(dict(WRITE, append=True))
    assert base64.b64decode((await ev.answer(READ))["content_b64"]) == b"oldabc"
