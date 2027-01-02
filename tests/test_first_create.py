"""Real-file races at the last publication step and before receipt recovery."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_transaction import PROMOTE, sha, transaction

RACE = r"""import json,os,pathlib,sys,errno
cfg=json.loads(sys.argv[1])
event=sys.argv[2]
record=cfg["files"][int(sys.argv[3])]
target=pathlib.Path(record["path"])
replacement=target.parent/"separate"
real_link,real_replace=os.link,os.replace
def install(call,src,dst,*args,**kwargs):
    if pathlib.Path(dst)!=target:
        return call(src,dst,*args,**kwargs)
    if event=="no-link" and call is real_link:
        raise OSError(errno.EPERM,"no hard links on this mount")
    if event in ("competing","identical","empty"):
        value={"competing":b"other draft","identical":pathlib.Path(record["new"]).read_bytes(),"empty":b""}[event]
        with target.open("xb") as other:
            other.write(value)
    value=call(src,dst,*args,**kwargs)
    if event in ("superseded","replaced"):
        replacement.write_bytes(target.read_bytes())
        real_replace(replacement,target)
    if event=="superseded":
        raise BrokenPipeError("new author after promotion")
    return value
os.link=lambda src,dst,*a,**kw:install(real_link,src,dst,*a,**kw)
os.replace=lambda src,dst,*a,**kw:install(real_replace,src,dst,*a,**kw)
if event=="lost":
    def print(*args):
        raise BrokenPipeError("acknowledgment lost")
"""


def invoke(root, body, kind="ok", position=1):
    return subprocess.run(
        [sys.executable, "-I", "-c", RACE + PROMOTE, json.dumps(body), kind, str(position)],
        cwd=root,
        capture_output=True,
        timeout=12,
        check=False,
    )


def assert_versions(root, body, exception=None, retained=None):
    for i, row in enumerate(body["files"]):
        path = Path(row["path"])
        observed = path.read_bytes() if path.exists() else None
        if i == exception:
            assert observed == retained
        else:
            assert sha(observed) == row["before"]
    assert not list(root.rglob(".axiom-*"))


@pytest.mark.parametrize("kind", ["competing", "empty", "identical", "no-link"])
@pytest.mark.parametrize("position", [0, 1, 2])
def test_exclusive_creation_does_not_clobber_the_intervening_file(tmp_path, kind, position):
    body = transaction(tmp_path)
    series = body["files"]
    series[1], series[position] = series[position], series[1]
    record = series[position]
    assert record["before"] is None
    planned = Path(record["new"]).read_bytes()
    should_remain = {"competing": b"other draft", "identical": planned, "empty": b"", "no-link": None}[
        kind
    ]
    result = invoke(tmp_path, body, kind, position)
    assert result.returncode != 0
    assert_versions(tmp_path, body, position, should_remain)
    # A client which missed the refusal still asks for broad recovery.
    body["restore"] = True
    for _ in range(2):
        restored = invoke(tmp_path, body)
        assert (restored.returncode == 0) == (kind == "no-link")
        assert_versions(tmp_path, body, position, should_remain)


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("kind", ["superseded", "replaced"])
def test_equal_content_in_a_new_file_is_not_ours(tmp_path, position, kind):
    body = transaction(tmp_path)
    planned = Path(body["files"][position]["new"]).read_bytes()
    failure = invoke(tmp_path, body, kind, position)
    assert failure.returncode != 0
    assert_versions(tmp_path, body, position, planned)
    body["restore"] = True
    assert invoke(tmp_path, body).returncode != 0
    assert_versions(tmp_path, body, position, planned)


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("ack", ["ok", "lost"])
def test_recovery_identifies_the_installed_file_not_just_its_digest(tmp_path, position, ack):
    body = transaction(tmp_path)
    row = body["files"][position]
    dest = Path(row["path"])
    saved = invoke(tmp_path, body, ack)
    assert (saved.returncode == 0) == (ack == "ok")
    raw = dest.read_bytes()
    same = tmp_path / "revised"
    same.write_bytes(raw)
    assert not os.path.samefile(same, dest)
    os.replace(same, dest)
    body["restore"] = True
    assert invoke(tmp_path, body).returncode != 0
    assert_versions(tmp_path, body, position, raw)


@pytest.mark.parametrize("ack", ["ok", "lost"])
def test_recovery_without_the_original_staged_files_remains_possible(tmp_path, ack):
    body = transaction(tmp_path)
    saved = invoke(tmp_path, body, ack)
    assert (saved.returncode == 0) == (ack == "ok")
    for row in body["files"]:
        dest = Path(row["path"])
        assert sha(dest.read_bytes()) == row["after"]
        assert dest.stat().st_nlink == 1
        Path(row["new"]).unlink()
    body["restore"] = True
    assert invoke(tmp_path, body).returncode == 0
    assert_versions(tmp_path, body)
