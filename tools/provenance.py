"""Require a traceable local check and an explainable route-A model change.

These are consistency checks on a private operator's records, not authentication.
The competition kit still owns the authoritative release decision.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import yaml

from .audit import KIT_SHA, digest

# Only model settings and declared resource ceilings may change between the
# checked self-hosted checkout and the sponsored version. The policy stays fixed.
MODEL_ENV = {
    "REASONING_EFFORT",
    "AXIOM_TIME_CAP",
    "AXIOM_TOKEN_CAP",
    "COMPACT_AT_TOKENS",
    "MAX_OUTPUT_TOKENS",
}
DIMENSIONS = ("code_digest", "policy_digest", "config_digest", "harness_sha", "tree", "worker_model")


def code_digest(files):
    if not isinstance(files, dict) or "submission.yaml" not in files or len(files) < 2:
        raise ValueError("missing list of deployed files")
    if any(
        not isinstance(k, str) or not re.fullmatch(r"100(?:644|755) [0-9a-f]{40}", v)
        for k, v in files.items()
    ):
        raise ValueError("invalid harness file metadata")
    rows = {k: v for k, v in files.items() if k != "submission.yaml"}
    return digest(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode())


def policy_digest(config: bytes):
    settings = yaml.safe_load(config)
    settings.pop("model_base_url", None)
    settings.pop("model_api")
    env = settings.setdefault("env", {})
    for name in MODEL_ENV:
        env.pop(name, None)
    return digest(json.dumps(settings, sort_keys=True, separators=(",", ":")).encode())


def blob_id(data: bytes):
    """Git object name used in the pinned kit's per-file provenance map."""
    return hashlib.sha1(
        b"blob " + str(len(data)).encode() + b"\0" + data, usedforsecurity=False
    ).hexdigest()


def snapshot(art, entries, config: bytes):
    files = art.harness_files(entries)
    fingerprint = code_digest(files)
    if files["submission.yaml"] != "100644 " + blob_id(config):
        raise ValueError("configuration bytes differ from Git HEAD")
    return dict(
        code_digest=fingerprint,
        policy_digest=policy_digest(config),
        config_blob=files["submission.yaml"].split()[1],
    )


def verify_design(design, source):
    files = source.get("files")
    if (
        code_digest(files) != design["code_digest"]
        or files["submission.yaml"] != "100644 " + design["config_blob"]
        or source["name"] != design["entry_name"]
    ):
        raise ValueError("generation files differ from the registered source")


def receipt(check: Path, design):
    """Write only after a real successful check and a second clean-tree check."""
    record = {k: design[k] for k in (*DIMENSIONS, "entry_name", "kit_sha", "arm", "run_id")}
    record["check_sha256"] = digest(check.read_bytes())
    with check.with_name("verification.json").open("x", encoding="utf8") as stream:
        json.dump(record, stream, indent=2)


def release_errors(check, proof, fingerprint, origins, file_digest):
    problems = []
    if (
        proof.get("kit_sha") != KIT_SHA
        or proof.get("entry_name") != "axiomforge-x"
        or check.get("submission") != proof.get("entry_name")
        or proof.get("check_sha256") != file_digest
    ):
        problems.append("kit report and verification receipt do not agree")
    if proof.get("arm") not in {"B", "C", "D", "E"}:
        problems.append("a control checkout cannot certify the candidate")
    for k in ("code_digest", "policy_digest"):
        if not fingerprint.get(k) or proof.get(k) != fingerprint[k]:
            problems.append("unreviewed difference since the development check in " + k)
    if check.get("unready", "") not in {"", "own-model", "artifacts"}:
        problems.append("unresolved kit checkout problem")
    for row in origins:
        if not row.get("usable_output"):
            continue
        if row.get("arm") != proof.get("arm") or any(
            not proof.get(k) or row.get(k) != proof[k] for k in DIMENSIONS
        ):
            problems.append("selected exports differ from the checked generation source")
            break
    return problems
