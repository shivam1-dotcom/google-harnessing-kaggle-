"""Synthetic export metadata. No kit checkout, official tasks, credentials or receipts."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests.test_analysis import POP, document
from tests.test_provenance import FILES, trial
from tools import __main__, audit, dataset, provenance, records

TASK = "fake-1"
ROSTER = "d" * 64
FILE = "sample/out.csv"
MESSAGE = b"synthetic message"
DELETED = "/sample/old.csv"


def blob(text, mode="100644"):
    return SimpleNamespace(sha=provenance.blob_id(text), mode=mode)


@pytest.fixture(name="example")
def synthetic_export(tmp_path, monkeypatch):
    """Keep the kit's two review modes distinct, including its missing-message blind spot."""
    design = dict(
        trial(),
        kind="generation",
        run_id=tmp_path.name,
        tasks=[TASK],
        judge_model="unit",
        repeat=1,
        concurrency=1,
        utc_started="synthetic",
        time_cap_s=60,
        token_cap=1000,
        effort_requested=None,
    )
    source = dict(
        files=FILES,
        name=design["entry_name"],
        model_api=design["worker_model"],
        dirty=False,
        commit=design["harness_sha"],
        tree=design["tree"],
    )
    data = dict(
        document(),
        model=design["worker_model"],
        judge_model=design["judge_model"],
        submission=design["entry_name"],
        tasks_repo=dataset.REPO,
        tasks_revision="a" * 40,
    )
    row = data["tasks"][0]
    row.update(trial="attempt1/jobs/dev/fake-1__unit", graded_by="")
    claim = dict(
        task=TASK, trial=row["trial"], measured=True, ended="ok", reward=0.5, run=tmp_path.name
    )
    export = dict(rows=[claim], harness=source, dev_set=ROSTER)
    task = SimpleNamespace(
        files={"/" + FILE: blob(b"synthetic,1\n")},
        message=blob(MESSAGE),
        deleted=blob((DELETED + "\n").encode()),
        edited=False,
    )
    entry = dict(
        run=tmp_path.name,
        trial="fake-1__unit",
        tree=source["tree"],
        dev_set=ROSTER,
        ended="ok",
        reward=0.5,
        files={FILE: task.files["/" + FILE].sha},
        final_message=task.message.sha,
        deleted=[DELETED],
        skipped=[],
    )
    manifest = dict(format=1, dev_set=ROSTER, harness=source.copy(), tasks={TASK: entry})
    review = SimpleNamespace(
        unreadable=False,
        accepted=True,
        usable=[TASK],
        tasks={TASK: task},
        provenance={"manifest": "ok", "dev_set": "same", "edited": []},
    )
    calls = []

    def review_directory(run, *, harness=True):
        assert run == tmp_path
        calls.append(harness)
        return review

    kit = SimpleNamespace(
        FORMAT=1, DEV_SET_FILE=None, dev_set_digest=lambda _: ROSTER, review_directory=review_directory
    )
    monkeypatch.setattr(records, "load_kit", lambda _: (kit, None))
    monkeypatch.setattr(records, "roster", lambda _: POP)

    def ingest(*, with_manifest=True):
        (tmp_path / "results.json").write_text(json.dumps(data))
        (tmp_path / "export.json").write_text(json.dumps(export))
        if with_manifest:
            (tmp_path / "artifacts").mkdir(exist_ok=True)
            (tmp_path / "artifacts/manifest.json").write_text(json.dumps(manifest))
        (result,) = records.official_records(tmp_path, tmp_path, design)
        return result

    return SimpleNamespace(
        design=design,
        ingest=ingest,
        calls=calls,
        task=task,
        entry=entry,
        manifest=manifest,
        review=review,
        export=export,
        claim=claim,
        row=row,
        data=data,
        kit=kit,
        header=manifest["harness"],
        provenance=review.provenance,
    )


def test_hash_review_and_release_bind_the_same_payload(example):
    row = example.ingest()
    assert example.calls == [True]
    assert row["usable_output"] and row["normalized_score"] == 0.5
    saved = row["artifact_provenance"]
    assert len(saved["payload_sha256"]) == 64
    assert FILE not in json.dumps(saved) and DELETED not in json.dumps(saved)

    def committed():
        return provenance.verified_exports(example.kit, example.review, example.manifest, ROSTER)

    assert not audit.origin_errors(committed(), [row])
    # An entry merge can omit an ungraded trajectory or compact the header.
    example.entry["skipped"].append({"path": "trajectory.json", "reason": "synthetic"})
    example.manifest["harness"]["files"] = None
    assert not audit.origin_errors(committed(), [row])
    # A different file and a matching new manifest still have the old run labels.
    replacement = blob(b"synthetic,2\n")
    example.task.files["/" + FILE] = replacement
    example.entry["files"][FILE] = replacement.sha
    assert audit.origin_errors(committed(), [row])


@pytest.mark.parametrize("change", ["message", "deleted", "mode", "ended", "legacy"])
def test_release_detects_substitution_or_missing_ledger_digest(example, change):
    row = example.ingest()
    if change == "message":
        example.task.message = blob(b"other")
        example.entry["final_message"] = example.task.message.sha
    elif change == "deleted":
        example.task.deleted = None
        example.entry["deleted"] = []
    elif change == "mode":
        example.task.files["/" + FILE].mode = "100755"
    elif change == "ended":
        example.entry["ended"] = "different"
    else:
        row["artifact_provenance"].pop("payload_sha256")
    current = provenance.verified_exports(example.kit, example.review, example.manifest, ROSTER)
    assert audit.origin_errors(current, [row])


@pytest.mark.parametrize(
    "damage",
    ["edited", "missing sha", "file", "extra", "message", "missing message", "deletions", "no list"],
)
def test_unverified_bytes_never_count_as_an_export(example, damage):
    task = example.task
    if damage == "edited":
        task.edited = True
    if damage == "missing sha":
        task.files["/" + FILE].sha = None
    if damage == "file":
        task.files["/" + FILE] = blob(b"changed")
    if damage == "extra":
        task.files["/extra.csv"] = blob(b"unlisted")
    if damage == "message":
        task.message = blob(b"changed")
    if damage == "missing message":
        task.message = None
    if damage == "deletions":
        task.deleted = blob(b"/different\n")
    if damage == "no list":
        task.deleted = None
    row = example.ingest()
    assert row["normalized_score"] == 0.5
    assert not row["usable_output"] and row["artifact_provenance"] is None


@pytest.mark.parametrize("state", ["absent", "empty", "refused"])
def test_measurement_is_independent_of_an_export_gap(example, state):
    if state == "empty":
        example.review.usable = []
    if state == "refused":
        example.review.accepted = False
    row = example.ingest(with_manifest=state != "absent")
    assert row["normalized_score"] == 0.5 and not row["usable_output"]


@pytest.mark.parametrize(
    "part,field,value",
    [
        ("header", "commit", "f" * 40),
        ("header", "dirty", True),
        ("header", "files", {}),
        ("manifest", "dev_set", "f" * 64),
        ("manifest", "format", True),
        ("provenance", "manifest", "invalid"),
        ("provenance", "dev_set", "other"),
        ("claim", "trial", "attempt2/jobs/dev/fake-1__other"),
        ("claim", "run", "other"),
        ("claim", "ended", "other"),
        ("claim", "measured", 1),
        ("claim", "reward", 25),  # raw reward, not the normalized score
        ("entry", "ended", "other"),
        ("entry", "trial", "fake-1__other"),
        ("entry", "tree", "another tree"),
    ],
)
def test_cannot_mix_run_files_or_choose_another_attempt(example, part, field, value):
    getattr(example, part)[field] = value
    with pytest.raises(ValueError):
        example.ingest()


@pytest.mark.parametrize("extra", [None, TASK, "fake-2"])
def test_all_selected_rows_are_required_exactly_once_even_without_artifacts(example, extra):
    if extra is None:
        example.export["rows"].clear()
    else:
        example.export["rows"].append(dict(example.claim, task=extra))
    with pytest.raises(ValueError, match="export rows"):
        example.ingest(with_manifest=False)


@pytest.mark.parametrize("part", ["claim", "entry"])
def test_true_is_not_a_normalized_score(example, part):
    example.row["score"] = example.data["score"] = example.claim["reward"] = example.entry["reward"] = 1
    getattr(example, part)["reward"] = True
    with pytest.raises(ValueError):
        example.ingest()


@pytest.mark.parametrize("path", ["export.json", "artifacts/manifest.json"])
def test_changed_export_record_during_import_is_blocked(example, tmp_path, monkeypatch, path):
    def replace(*_):
        (tmp_path / path).write_text("{}")
        return {}

    monkeypatch.setattr(records, "telemetry", replace)
    with pytest.raises(ValueError, match="changed during import"):
        example.ingest()


def test_source_only_review_does_not_require_or_read_a_private_ledger(tmp_path, monkeypatch, capsys):
    ledger = tmp_path / "partial.jsonl"
    ledger.write_text("{")
    args = SimpleNamespace(command="release-check", source_only=True, ledger=ledger, kit=tmp_path)
    info = dict(source_problems=[], artifact_problems=["no usable official task export"])
    monkeypatch.setattr(audit, "committed", lambda kit: (info, {}))
    assert __main__.execute(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["requested"] == "source" and result["artifact_problems"]


@pytest.mark.parametrize(
    "problem",
    ["different results", "missing digest", "duplicate", "legacy", "moved", "false flag", "bad digest"],
)
def test_ledger_cannot_mix_snapshots_or_relabel_a_verified_export(example, tmp_path, problem):
    first = example.ingest()
    second = dict(first, task_id="fake-2", usable_output=False, artifact_provenance=None)
    if problem == "different results":
        second["source_digest"] = "b" * 64
    elif problem == "missing digest":
        del second["source_digest"]
    elif problem == "duplicate":
        second = first
    elif problem == "legacy":
        first["artifact_provenance"].pop("payload_sha256")
    elif problem == "false flag":
        first["usable_output"] = False
    elif problem == "bad digest":
        first["artifact_provenance"]["payload_sha256"] = True
    else:
        first["artifact_provenance"]["trial"] = "other"
    path = tmp_path / "scratch.jsonl"
    with pytest.raises(ValueError):
        records.append(path, [first, second])
    assert not path.exists() and not path.with_suffix(".importing").exists()
    path.write_text("".join(json.dumps(item) + "\n" for item in [first, second]))
    with pytest.raises(ValueError):
        records.ledger_rows(path)


def test_ledger_keeps_distinct_runs_and_multiple_tasks_from_one_snapshot(example, tmp_path):
    first = example.ingest(with_manifest=False)
    path = tmp_path / "scratch.jsonl"
    records.append(path, [first, dict(first, task_id="fake-2")])
    records.append(
        path, [dict(first, run_id="another", source_digest="f" * 64, dataset_revision="e" * 40)]
    )
    assert len(records.ledger_rows(path)) == 3
