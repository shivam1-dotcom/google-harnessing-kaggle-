"""Optimistic rollback must leave a newer work product in the author's hands.

Inject edits at reproducible points in the actual task-local helper. All
paths live inside a fresh temporary directory. No timers or shared state.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_transaction import PROMOTE, sha, transaction

UPDATE = b"independently revised"
RACE = r"""import os, json, pathlib, sys, shutil
events=json.loads(sys.argv[1])["files"]
kind=sys.argv[2]
index=int(sys.argv[3])
target=pathlib.Path(events[index]["path"])
real_copy=shutil.copyfileobj
real_replace,real_link=os.replace,os.link
def copying(source, output, *args, **kwargs):
    answer=real_copy(source,output,*args,**kwargs)
    current=events[index]
    if (kind=="copy" and source.name==current["new"] or
            kind=="restore-copy" and source.name==current["old"]):
        target.write_bytes(b"independently revised")
    return answer
def publishing(src,dst,operation):
    current=pathlib.Path(dst)
    if kind=="stop" and str(current)==events[-1]["path"]:
        target.write_bytes(b"independently revised")
        raise InterruptedError()
    operation(src,dst)
    if current==target:
        if kind=="after":
            target.write_bytes(b"independently revised")
        if kind=="remove":
            target.unlink(missing_ok=True)
    if kind=="drift" and str(current)==events[-1]["path"]:
        target.write_bytes(b"independently revised")
        pathlib.Path(next(iter(json.loads(sys.argv[1])["dependencies"]))).write_bytes(b"new input")
os.replace=lambda a,b:publishing(a,b,real_replace)
os.link=lambda a,b:publishing(a,b,real_link)
shutil.copyfileobj=copying
"""


def run(tmp_path, body, signal="none", index=0):
    return subprocess.run(
        [sys.executable, "-I", "-c", RACE + PROMOTE, json.dumps(body), signal, str(index)],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=10,
    )


def data(path):
    p = Path(path)
    return p.read_bytes() if p.exists() else None


def check_group(tmp_path, body, index=None, newer=UPDATE, unconfirmed=None):
    for i, member in enumerate(body["files"]):
        raw = data(member["path"])
        if i == index:
            assert raw == newer, "lost newer bytes"
        elif i == unconfirmed:
            assert sha(raw) == member["after"], "restored from unverified backup"
        else:
            assert sha(raw) == member["before"], "lost an unrelated original"
    assert not list(tmp_path.rglob(".axiom-*"))


@pytest.mark.parametrize("event", ["after", "copy", "drift", "stop", "remove"])
@pytest.mark.parametrize("position", [0, 1, 2])
def test_edited_during_publication(tmp_path, event, position):
    # Index 1 was absent. Deleting it returns it to the pre-save state.
    body = transaction(tmp_path)
    result = run(tmp_path, body, event, position)
    check_group(tmp_path, body, position, newer=None if event == "remove" else UPDATE)
    assert result.returncode != 0, "helper acknowledged a changed file"
    assert (tmp_path / "source").read_bytes() == (
        b"new input" if event == "drift" else b"first observation"
    )


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("acknowledged", [True, False])
def test_intervening_edits_survive_recovery(tmp_path, position, acknowledged):
    body = transaction(tmp_path)
    assert run(tmp_path, body).returncode == 0
    target = Path(body["files"][position]["path"])
    target.write_bytes(UPDATE)
    # Exercise even a previous worker's broad restore request. The helper
    # must never treat an acknowledgment as permission to overwrite an edit.
    body.update(restore=True, damaged=acknowledged)
    for _ in range(2):
        assert run(tmp_path, body).returncode != 0
        check_group(tmp_path, body, position)


@pytest.mark.parametrize("position", [0, 2])
@pytest.mark.parametrize("event", ["restore-copy", "lost", "changed", "deleted"])
def test_restore_each_available_original_independently(tmp_path, event, position):
    body = transaction(tmp_path)
    assert run(tmp_path, body).returncode == 0
    member = body["files"][position]
    if event == "changed":
        Path(member["old"]).write_bytes(b"wrong backup")
    elif event == "lost":
        Path(member["old"]).unlink()
    elif event == "deleted":
        Path(member["path"]).unlink()
    body.update(restore=True)
    result = run(tmp_path, body, event, position)
    if event in {"changed", "lost"}:
        check_group(tmp_path, body, unconfirmed=position)
    else:
        check_group(tmp_path, body, position, newer=None if event == "deleted" else UPDATE)
    assert result.returncode != 0


@pytest.mark.parametrize("acknowledged", [False, True])
def test_restore_uncontested_set_is_idempotent(tmp_path, acknowledged):
    body = transaction(tmp_path)
    assert run(tmp_path, body).returncode == 0
    for row in body["files"]:
        assert sha(data(row["path"])) == row["after"]
    body.update(restore=True, damaged=acknowledged)
    for _ in range(2):
        assert run(tmp_path, body).returncode == 0
        check_group(tmp_path, body)
