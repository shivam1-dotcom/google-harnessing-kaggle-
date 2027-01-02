"""Test the actual promotion program in a private temporary filesystem."""

import json
import subprocess
import sys

import pytest

from axiom.io import PROMOTE, sha
from axiom.repair import Regression
from taskbridge import TaskError
from tests.fixtures import beam
from tests.memory import project


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["/app/a.csv", "/app/unrelated.txt"])
async def test_evidence_and_protected_siblings_checked_at_promotion(changed):
    files, text, plan = beam()
    p, memory = project(files, text, "E")
    p.plan(**plan)
    await p.first_save()
    before = dict(p.saved)
    execute = memory.exec

    async def inserted(command, timeout_sec=120):
        if memory.step == 1:
            memory.files[changed] = b"later writer"
        return await execute(command, timeout_sec)

    memory.exec = inserted
    with pytest.raises((TaskError, Regression)):
        await p.audit()
    assert p.repairs == 0 and p.saved == before
    assert memory.files[changed] == b"later writer"
    assert all(memory.files[path] == content for path, content in before.items() if path != changed)
    assert p.facts["L"].value == 6 and not p.graph.stale


def transaction(tmp_path):
    root = tmp_path / "stage"
    root.mkdir()
    source = tmp_path / "source"
    source.write_bytes(b"first observation")
    payload = {
        "root": str(root),
        "files": [],
        "restore": False,
        "dependencies": {str(source): sha(source.read_bytes())},
    }
    for i in range(3):
        dest = tmp_path / f"real {i}'s item"
        new = root / f"{i}.next"
        old = root / f"{i}.prev" if i != 1 else None
        if old:
            old.write_bytes(b"first" + bytes([i]))
            dest.write_bytes(old.read_bytes())
        new.write_bytes(b"change" + bytes([i]))
        payload["files"].append(
            dict(
                path=str(dest),
                new=str(new),
                old=str(old) if old else None,
                before=sha(old.read_bytes()) if old else None,
                after=sha(new.read_bytes()),
            )
        )
    return payload


INJECT = r"""import os, sys, json
real,real_link = os.replace,os.link
cfg = json.loads(sys.argv[1])
replacements = 0
def observed(src, dst, operation):
    global replacements
    replacements += 1
    if replacements == 2 and sys.argv[2] == "partial":
        raise InterruptedError("interrupted while promoting the second file")
    operation(src, dst)
    if replacements == 1 and sys.argv[2] == "drift":
        with open(next(iter(cfg["dependencies"])), "wb") as f:
            f.write(b"later observation")
os.replace = lambda a,b: observed(a,b,real)
os.link = lambda a,b: observed(a,b,real_link)
if sys.argv[2]=="lost acknowledgment":
    def print(*args):
        raise BrokenPipeError("interrupted after promotion")
"""


def execute(tmp_path, payload, action):
    return subprocess.run(
        [sys.executable, "-I", "-c", INJECT + PROMOTE, json.dumps(payload), action],
        cwd=tmp_path,
        capture_output=True,
        timeout=10,
        check=False,
    )


@pytest.mark.parametrize("action", ["partial", "prior", "drift", "unrelated", "staged", "complete"])
def test_real_group_failure_and_interruption(tmp_path, action):
    from pathlib import Path

    payload = transaction(tmp_path)
    if action == "prior":
        (tmp_path / "source").write_bytes(b"later observation")
    if action == "unrelated":
        Path(payload["files"][2]["path"]).write_bytes(b"unrelated change")
    if action == "staged":
        Path(payload["files"][2]["new"]).write_bytes(b"lost staging")
    code = execute(tmp_path, payload, action)
    assert (code.returncode == 0) == (action == "complete")
    if action == "complete":
        assert code.stdout.strip() == b"committed"
    for i, record in enumerate(payload["files"]):
        file = Path(record["path"])
        if action == "unrelated" and i == 2:
            assert file.read_bytes() == b"unrelated change"
        else:
            actual = sha(file.read_bytes()) if file.exists() else None
            assert actual == record["after" if action == "complete" else "before"]
    if action in ("prior", "drift"):
        assert (tmp_path / "source").read_bytes() == b"later observation"
    assert not list(tmp_path.glob(".axiom-*"))


def test_restore_does_not_depend_on_discarded_working_copy(tmp_path):
    from pathlib import Path

    payload = transaction(tmp_path)
    assert execute(tmp_path, payload, "complete").returncode == 0
    Path(payload["files"][1]["new"]).unlink()
    payload["restore"] = True
    restored = execute(tmp_path, payload, "complete")
    assert restored.returncode == 0, restored.stderr
    assert execute(tmp_path, payload, "complete").returncode == 0
    for record in payload["files"]:
        path = Path(record["path"])
        assert (sha(path.read_bytes()) if path.exists() else None) == record["before"]


@pytest.mark.parametrize("condition", ["normal", "damage", "interrupted", "lost acknowledgment"])
def test_task_side_backup_verification_and_reuse(tmp_path, condition):
    from pathlib import Path

    payload = transaction(tmp_path)
    originals = [Path(r["old"]) for r in payload["files"] if r["old"]]
    for dest in originals:
        dest.unlink()
    if condition == "damage":
        originals[-1].write_bytes(b"unrelated file")
    result = execute(tmp_path, payload, "partial" if condition == "interrupted" else condition)
    if condition in ("normal", "lost acknowledgment"):
        assert (result.returncode == 0) == (condition == "normal")
        for r in payload["files"]:
            assert sha(Path(r["path"]).read_bytes()) == r["after"]
            if r["old"]:
                assert sha(Path(r["old"]).read_bytes()) == r["before"]
        payload["restore"] = True
        assert execute(tmp_path, payload, "complete").returncode == 0
    else:
        assert result.returncode != 0
        if condition == "damage":
            assert originals[-1].read_bytes() == b"unrelated file"
    for r in payload["files"]:
        path = Path(r["path"])
        assert (sha(path.read_bytes()) if path.exists() else None) == r["before"]


@pytest.mark.asyncio
async def test_backup_created_inside_task_without_transmitting_original():
    inputs, text, plan = beam()
    p, mem = project(inputs, text, "E")
    await p.run(**plan)
    backups = [r["old"] for r in p.tx.journal[-1]["files"]]
    assert len(backups) == 3
    assert all(b in mem.files for b in backups)
    assert all(k not in backups for method, k in mem.requests if method == "write")
