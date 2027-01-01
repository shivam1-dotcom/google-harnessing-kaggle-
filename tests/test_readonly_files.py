"""Reading an unknown file cannot turn it into a delivered or writable artifact."""

import asyncio
import secrets

import pytest

from axiom.checks import State
from axiom.requirements import Contracts
from harness import Worker
from tests.memory import Memory, project
from tests.test_live_workbooks import FILES, TASK, request


@pytest.mark.parametrize(
    "rule",
    [
        "No files may be written.",
        "Please do not create any output files!",
        "Do not edit or create files.",
        "Never write, update or create any new files.",
        "You must not change, edit, or save files.",
        "Do not generate or modify any files.",
        "Don't save files.",
        "Write no files.",
        "Do not produce a file.",
        "No output file shall be created.",
        "Never create any files!",
        "Keep all files unchanged.",
        "Leave all files untouched.",
        "Please leave every file unmodified.",
        "All files must remain unchanged.",
        "Every file shall remain untouched.",
        "No file writes allowed.",
        "No file writes are permitted!",
        "No file writes.",
        "File writes are prohibited.",
        "All file writes are forbidden.",
        "File creation is not permitted.",
        "File writes not allowed.",
    ],
)
def test_complete_file_prohibition_wins_even_over_conflicting_delivery_or_scratch(rule):
    c = Contracts.parse("Write basis.md. " + rule, "/app")
    assert c.no_file_writes and c.brief()["file_writes"] == "prohibited"
    assert "/app/basis.md" in c.outputs
    for path in ["basis.md", "/app/new.txt", "/tmp/worker/note.md"]:
        with pytest.raises(ValueError, match="prohibits file creation"):
            c.permit(path, scratch="/tmp/worker", explicit_update=True)


@pytest.mark.parametrize(
    "rule",
    [
        "Do not edit input files.",
        "Do not overwrite any supplied files.",
        "Do not create any other files.",
        "Do not create files in the notes folder.",
        "Do not save files without the survey.",
        "If any input is missing, do not write files.",
        'Include the literal label "Never write any files!"',
        "The placard reads “Do not create files.”",
        "Do not write draft.md.",
        "Write no files until the revision is confirmed.",
        "Keep all input files unchanged.",
        "Leave all existing files untouched.",
        "All originals must remain unchanged.",
        "All files must remain unchanged in the archive.",
        "Keep every file in the input folder untouched.",
        "No file writes to the inputs.",
        "No file writes outside the results folder.",
        "File writes are prohibited except for the report.",
        "File creation is not permitted under sources.",
        'Include the literal text "No file writes allowed."',
        "If approval is missing, keep all files unchanged.",
    ],
)
def test_local_example_and_conditional_restrictions_do_not_become_global(rule):
    task = "Read pump.txt. " + rule + " Create basis.md."
    c = Contracts.parse(task, "/app")
    assert not c.no_file_writes
    assert c.permit("basis.md") == "/app/basis.md"
    with pytest.raises(ValueError):
        c.permit("pump.txt")


def test_linked_outputs_cannot_publish_in_a_read_only_task():
    p, memory = project(FILES, TASK + " Do not edit or create files.", "E")
    with pytest.raises(ValueError, match="prohibits file creation"):
        p.plan(**request())
    assert not memory.requests and not memory.promoted
    assert memory.files == FILES


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Check", "Review", "Inspect", "Audit"])
async def test_unspecified_original_cannot_earn_a_delivery_time_or_dilute_a_finding(monkeypatch, name):
    monkeypatch.setenv("MODEL_NAME", "offline")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    path = "/app/plate.txt"
    raw = b"Stamp: R2\n"
    m = Memory({path: raw})
    m.instruction = f"{name} plate.txt for an R2 stamp. Do not create files."
    m.workdir = "/app"
    m.mcp_servers = []
    m.time_left = lambda: 120
    m.log = lambda *a, **kw: asyncio.sleep(0)
    w = Worker(m)
    try:
        await w.dispatch("verify_file", {"path": path, "required": ["R2"]})
        await w.dispatch("verify_file", {"path": path})
        assert len(w.review_specs) == 2 and not w.probes and not w.contracts.outputs
        assert w.budget.first_valid is None
        for proposed in ("/app/review.txt", w.io.scratch + "/draft.txt"):
            with pytest.raises(ValueError):
                await w.dispatch("write_file", {"path": proposed, "content": "approved"})
        assert not m.promoted and m.files == {path: raw}
        m.files[path] = b"Stamp: R1\n"
        await w.audit()
        assert any(c.key.endswith("/required/R2") and c.state == State.FAIL for c in w.checks)
        assert "All clear" not in w.closing("All clear")
        assert not w.contracts.outputs and not w.io.written
        assert w.budget.first_valid is None
    finally:
        await w.gateway.close()
