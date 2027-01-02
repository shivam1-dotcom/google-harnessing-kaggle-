"""Recovery authorization is specific to a version and destination."""

from pathlib import Path

import pytest

from tests.test_first_create import assert_versions, invoke
from tests.test_transaction import transaction


@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("issue", ["lost", "changed", "swapped"])
def test_incomplete_ownership_evidence_cannot_authorize_a_rollback(tmp_path, index, issue):
    body = transaction(tmp_path)
    assert invoke(tmp_path, body, "lost").returncode != 0
    record = body["files"][index]
    marker = Path(record["new"] + ".owner")
    assert marker.is_file() and marker.parent == Path(body["root"])
    old = marker.read_bytes()
    if issue == "lost":
        marker.unlink()
    if issue == "changed":
        marker.write_bytes(old + b"x")
    if issue == "swapped":
        marker.write_bytes(Path(body["files"][(index + 1) % 3]["new"] + ".owner").read_bytes())
    body["restore"] = True
    assert invoke(tmp_path, body).returncode != 0
    assert_versions(tmp_path, body, index, Path(record["new"]).read_bytes())
    marker.write_bytes(old)
    assert invoke(tmp_path, body).returncode == 0
    assert_versions(tmp_path, body)
