"""No network or real evaluator. Exercise design to import with scratch data."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests.test_analysis import POP, document
from tests.test_dataset import FIRST, REPO, SECOND
from tests.test_provenance import CONFIG, FILES
from tools import audit, pilot, records


@pytest.fixture
def operator(monkeypatch, tmp_path):
    kit, entry = tmp_path / "kit", tmp_path / "private"
    entry.mkdir()
    (entry / "submission.yaml").write_bytes(CONFIG)
    run = tmp_path / "run"
    design = tmp_path / "run.design.json"
    model = SimpleNamespace(api="openai-compatible/unit-model", name="unit-model")
    sub = SimpleNamespace(env={}, name="axiomforge-x", model=model)
    schedule = dict(time_cap_s=21600, token_cap=2_000_000, attempts=1)
    art = SimpleNamespace(
        DEV_SET_FILE=None,
        dev_set_digest=lambda _: "roster",
        from_ls_tree=lambda _: FILES,
        harness_files=lambda f: f,
        harness_tree=lambda _: "test-tree",
    )
    args = SimpleNamespace(
        kit=kit,
        entry=entry,
        output=run,
        split=None,
        arm="E",
        selection="first",
        repeat=1,
        no_export=False,
        env_file=tmp_path / "unused",
        url="http://localhost:8080/v1",
        check_first=False,
        run_local=True,
        expect_dataset_revision=None,
    )
    calls = []

    def capture(command, **kw):
        assert command[:3] == ["uv", "run", "python"]
        assert command[3] == "eval/run.py" and kw["cwd"] == kit
        assert "--tasks-dir" not in command and FIRST not in command and SECOND not in command
        calls.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(pilot, "subprocess", SimpleNamespace(run=capture))
    monkeypatch.setattr(pilot, "prepared", lambda *a: (sub, schedule, ["fake-1"], []))
    monkeypatch.setattr(pilot, "private_settings", lambda *a: None)
    monkeypatch.setattr(pilot, "head", lambda _: "b" * 40)
    monkeypatch.setattr(pilot, "is_clean", lambda _: True)
    monkeypatch.setattr(pilot, "git", lambda *a: b"")
    for mod in (pilot, records):
        monkeypatch.setattr(mod, "load_kit", lambda _: (art, None))
    monkeypatch.setattr(records, "roster", lambda _: POP)
    source = dict(
        files=FILES, name=sub.name, model_api=model.api, dirty=False, commit="b" * 40, tree="test-tree"
    )
    sample = dict(
        document(),
        model=model.api,
        judge_model=model.name,
        submission=sub.name,
        tasks_repo=REPO,
        tasks_revision=FIRST,
    )

    def result(path):
        assert path == run / "results.json"
        return sample

    def export(path):
        assert path == run / "export.json"
        return {"harness": source, "dev_set": "roster"}

    monkeypatch.setattr(pilot, "read_json", result)
    monkeypatch.setattr(records, "read_json", export)
    original = records._metadata

    def bytes_for(path):
        if path == run / "results.json":
            return json.dumps(sample).encode()
        return original(path)

    monkeypatch.setattr(records, "_metadata", bytes_for)

    def read_design():
        return json.loads(design.read_bytes())

    def ingest():
        return records.official_records(kit, run, read_design())

    return args, read_design, calls, sample, ingest


@pytest.mark.parametrize("prediction", [None, FIRST])
def test_observation_and_hash_survive_import(operator, prediction):
    args, design, calls, data, ingest = operator
    args.expect_dataset_revision = prediction
    status, result = pilot.launch(args)
    assert status == 0 and len(calls) == 1
    assert design()["dataset_repo"] == REPO and design()["dataset_revision"] == prediction
    assert result["dataset_revision"] == FIRST and result["dataset_repo"] == REPO
    (row,) = ingest()
    assert row["dataset_revision"] == FIRST and row["dataset_repo"] == REPO
    assert row["source_digest"] == audit.digest(json.dumps(data).encode())
    assert not row["usable_output"] and row["artifact_provenance"] is None
    assert not args.output.exists()


@pytest.mark.parametrize(
    "key,value",
    [
        ("tasks_revision", None),
        ("tasks_revision", SECOND),
        ("tasks_repo", "another/repo"),
        ("tasks_dir", "private"),
    ],
)
def test_wrong_input_blocks_both_launch_report_and_replay(operator, key, value):
    args, design, calls, data, ingest = operator
    args.expect_dataset_revision = FIRST
    data[key] = value
    with pytest.raises(ValueError):
        pilot.launch(args)
    assert len(calls) == 1 and design()["dataset_revision"] == FIRST
    with pytest.raises(ValueError):
        ingest()


@pytest.mark.parametrize("invalid", ["main", "", FIRST.upper(), FIRST[:7], 0, False, None])
def test_expected_id_checked_before_start(operator, invalid):
    args, _, calls, _, _ = operator
    if invalid is None:
        args.run_local = False
        code, info = pilot.launch(args)
        assert code == 2 and info["scope"] == "no launch"
    else:
        args.expect_dataset_revision = invalid
        with pytest.raises(ValueError):
            pilot.launch(args)
    assert not calls


def test_reject_file_changed_during_import(operator, monkeypatch):
    args, _, _, data, ingest = operator
    pilot.launch(args)

    def mutate(*a):
        data["tasks_revision"] = SECOND
        return {}

    monkeypatch.setattr(records, "telemetry", mutate)
    with pytest.raises(ValueError, match="changed during import"):
        ingest()
