"""In-memory metadata and temporary receipts, never shipped benchmark evidence."""

import json
from types import SimpleNamespace

import pytest
import yaml

from tools import audit, pilot, provenance, records

CONFIG = b"""name: axiomforge-x
model_api: openai-compatible/unit-model
model_base_url: https://llm.example.org/v1
serve: run
install: build
env:
  AXIOM_POLICY: "E"
  AXIOM_TOKEN_CAP: "2000000"
"""

FILES = {
    "submission.yaml": "100644 " + provenance.blob_id(CONFIG),
    "harness.py": "100644 " + "a" * 40,
}


def snapshot():
    api = SimpleNamespace(harness_files=lambda entries: entries)
    return provenance.snapshot(api, FILES, CONFIG)


def trial():
    return {
        **snapshot(),
        "tree": "test-tree",
        "run_id": "local-attempt",
        "kit_sha": audit.KIT_SHA,
        "entry_name": "axiomforge-x",
        "worker_model": "openai-compatible/unit-model",
        "config_digest": audit.digest(CONFIG),
        "arm": "E",
        "harness_sha": "a" * 40,
    }


def test_check_digest_rejects_post_check_edit(tmp_path):
    check = tmp_path / "check.json"
    check.write_text(json.dumps({"submission": "axiomforge-x", "unready": "own-model"}))
    generation = trial()
    provenance.receipt(check, generation)
    proof = records.read_json(tmp_path / "verification.json")

    def problems():
        return provenance.release_errors(
            records.read_json(check),
            proof,
            snapshot(),
            [{**generation, "usable_output": True}],
            audit.digest(check.read_bytes()),
        )

    assert not problems()
    with pytest.raises(FileExistsError):
        provenance.receipt(check, generation)
    check.write_text(check.read_text() + "\n")
    assert problems()


@pytest.mark.parametrize("key", [*provenance.DIMENSIONS, "arm"])
def test_no_mixing_alternative_run_sources(key):
    original = trial()
    proof = {**original, "check_sha256": "ok"}
    check = {"submission": "axiomforge-x", "unready": "own-model"}
    assert provenance.release_errors(
        check, proof, snapshot(), [{**original, "usable_output": True, key: "different"}], "ok"
    )


def test_sponsor_switch_preserves_source_and_policy():
    data = yaml.safe_load(CONFIG)
    del data["model_base_url"]
    data["model_api"] = "google-cloud/example"
    data["env"].update(REASONING_EFFORT="xhigh", AXIOM_TOKEN_CAP="100000000")
    before = provenance.policy_digest(CONFIG)
    assert before == provenance.policy_digest(yaml.safe_dump(data).encode())
    for replacement in ({"env": {"AXIOM_POLICY": "D"}}, {"serve": "different"}, {"install": "new"}):
        assert before != provenance.policy_digest(yaml.safe_dump({**data, **replacement}).encode())
    assert provenance.code_digest(FILES) != provenance.code_digest(
        {**FILES, "harness.py": "100644 " + "c" * 40}
    )
    assert provenance.code_digest(FILES) == provenance.code_digest(
        {**FILES, "submission.yaml": "100644 " + "c" * 40}
    )


def test_nonmatching_generation_file_list_rejected():
    ref = trial()
    source = {"files": FILES, "name": "axiomforge-x"}
    provenance.verify_design(ref, source)
    with pytest.raises(ValueError):
        provenance.verify_design(ref, {**source, "files": {**FILES, "extra.py": "100644 " + "d" * 40}})
    with pytest.raises(ValueError):
        provenance.verify_design(
            ref, {**source, "files": {**FILES, "submission.yaml": "100644 " + "b" * 40}}
        )
    api = SimpleNamespace(harness_files=lambda entries: entries)
    with pytest.raises(ValueError):
        provenance.snapshot(api, FILES, CONFIG + b"\n")


@pytest.mark.parametrize("reason", ["uncommitted", "subfolder", "no-git", "surprise"])
def test_nonrelease_repository_never_certifies_candidate(reason):
    data = {
        "stages": [{"name": k, "status": "pass"} for k in pilot.MUST_PASS],
        "requested": ["cancel"],
        "unready": reason,
        "ready": False,
        "untested": [],
    }
    assert not pilot.stage_audit(data)["complete"]
