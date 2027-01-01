"""Directory pages can guide inspection but never authorize an engineering result."""

import json
import os
import shlex

import pytest

from axiom.inventory import PROGRAM
from tests.simulator import Evaluator, Model, call, server
from tests.test_inventory import Directory
from tests.test_quantity_inspection import DST, MORE, READ, SAVE, SRC, TASK, tools

SECOND = "/app/cruise.txt"
REQUEST = TASK.replace("measures.txt.", "measures.txt and cruise.txt.")
INPUTS = {SRC: b"route: 8 km\n", SECOND: b"speed: 16 m/s\n"}


class Survey(Evaluator):
    """Redirect only the fixed, task-side directory reader to the sandbox."""

    async def answer(self, msg):
        if msg["type"] == "exec":
            argv = shlex.split(msg["command"])
            if argv[:4] == ["python3", "-I", "-c", PROGRAM]:
                arg = json.loads(argv[4])
                assert arg["root"] == "/app" and len(argv) == 5
                arg["root"] = str(self.backing_file("/app"))
                self.scans.append(arg["start"])
                return await Directory(arg["root"]).exec(
                    shlex.join([*argv[:4], json.dumps(arg)]), msg["timeout_sec"]
                )
        return await super().answer(msg)


def last_tool(body):
    last = body["messages"][-1]
    assert last["role"] == "tool"
    return json.JSONDecoder().raw_decode(last["content"])[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", ["stable", "source_changed", "new_file", "metadata_only"])
async def test_inspection_across_directory_pages(condition):
    # Read one measurement before looking for the other. The inventory
    # includes both paths, but can't substitute for either file's bytes.
    files = {**INPUTS, **{f"/app/log-{n:03}.csv": b"" for n in range(207)}}

    def fetch_next(body):
        assert "save_result" not in tools(body)
        page = last_tool(body)
        assert page["matching_files"] == len(files)
        assert {p for p, size in page["files"][:2]} == {"./cruise.txt", "./measures.txt"}
        assert page["next"] == 201
        if condition == "source_changed":
            # Preserve length and timestamps. The page is still current
            # by its own definition, but the initial review is stale.
            path = worker.backing_file(SRC)
            prior = path.stat()
            path.write_bytes(b"route: 3 km\n")
            os.utime(path, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        if condition == "new_file":
            worker.backing_file("/app/late.csv").touch()
        return [call("inventory", {"start": page["next"], "sha256": page["sha256"]}, "more_files")]

    def inspect(body):
        assert "save_result" not in tools(body) and not worker.memory.promoted
        page = last_tool(body)
        if condition == "new_file":
            assert "metadata changed" in page["detail"]
            return [call("read_file", {"path": SECOND}, "read_after_change")]
        assert len(page["files"]) == 9 and page["next"] is None
        if condition == "metadata_only":
            return "Did not inspect the second file."
        return [call("read_file", {"path": SECOND}, "view_speed")]

    def decide(body):
        assert not worker.memory.promoted
        if condition == "stable":
            return SAVE if "save_result" in tools(body) else "No review."
        assert "save_result" not in tools(body)
        return "Unresolved."

    script = [
        MORE,
        READ,
        [call("inventory", {}, "list")],
        fetch_next,
        inspect,
        decide,
        "Stop.",
        "Stop.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        worker = Survey(files, REQUEST, model, real_storage=True)
        worker.scans = []
        await worker.run(url)
    assert worker.scans == [1, 201]
    log = worker.logs[-1]
    assert log["quantity_offered"]
    assert log["quantity_revisited"] is (condition == "stable")
    assert log["quantity_verified"] is (condition == "stable")
    if condition == "stable":
        assert worker.memory.files[DST] == b"500\n"
        assert [p for _, p, _ in worker.memory.promoted] == [DST]
        assert any(v["event"] == "source_audit" and v["failed"] == 0 for v in worker.logs)
    else:
        assert not worker.memory.promoted and DST not in worker.memory.files
