"""Invented inputs exercise the operator. No network or exported tasks."""

import json
import sys

import pytest

from tests.test_analysis import POP, document, item
from tools import audit, records, report

REPO = "google/physical-engineerings-last-exam"
FIRST = "a" * 40
SECOND = "f" * 40
OBSERVED = {"tasks_repo": REPO, "tasks_revision": FIRST}


@pytest.fixture
def importer(tmp_path, monkeypatch):
    """Successful origin validation must advance to the separate export check."""
    mock = document()
    mock.update(model="unit", judge_model="local", submission="review")
    design = dict(
        kind="generation",
        kit_sha=audit.KIT_SHA,
        run_id=tmp_path.name,
        worker_model="unit",
        judge_model="local",
        entry_name="review",
        arm="E",
        tasks=["fake-1"],
    )
    monkeypatch.setattr(records, "load_kit", lambda kit: (None, None))
    monkeypatch.setattr(records, "roster", lambda kit: POP)

    def run(source, planned=None, *, suffix="", **design_changes):
        text = json.dumps({**mock, **source})
        (tmp_path / "results.json").write_bytes((text[:-1] + suffix + "}").encode())
        receipt = {**design, "dataset_revision": planned, **design_changes}
        return records.official_records(tmp_path, tmp_path, receipt)

    return run


@pytest.mark.parametrize("planned", [None, FIRST])
def test_valid_source_moves_on_to_check_exports(importer, planned):
    with pytest.raises(FileNotFoundError, match=r"export\.json"):
        importer(OBSERVED, planned)


@pytest.mark.parametrize(
    "source,planned",
    [
        ({}, FIRST),
        ({"tasks_dir": "local"}, FIRST),
        ({"tasks_repo": REPO}, FIRST),
        ({"tasks_revision": FIRST}, None),
        ({"tasks_repo": "other/name", "tasks_revision": FIRST}, None),
        ({**OBSERVED, "tasks_dir": ""}, None),
        ({**OBSERVED, "tasks_dir": None}, FIRST),
        ({**OBSERVED, "tasks_dir": "local/tasks"}, None),
        (OBSERVED, SECOND),
        (OBSERVED, False),
        (OBSERVED, ""),
        (OBSERVED, 0),
        (OBSERVED, ["untrusted"]),
    ],
)
def test_origin_cannot_be_inferred_or_conflicted(importer, source, planned):
    with pytest.raises(ValueError):
        importer(source, planned)


@pytest.mark.parametrize(
    "revision",
    ["", "main", FIRST.upper(), FIRST[:7], FIRST + "0", "0" * 40, FIRST + "\n", None, False, 4, [], {}],
)
def test_invalid_actual_revision(importer, revision):
    with pytest.raises(ValueError):
        importer({**OBSERVED, "tasks_revision": revision}, FIRST)


@pytest.mark.parametrize(
    "source",
    [
        None,
        "",
        "https://huggingface.co/datasets/" + REPO,
        REPO + "/",
        REPO + " ",
        REPO.upper(),
        False,
        {},
        [],
    ],
)
def test_other_repository_in_design(importer, source):
    with pytest.raises(ValueError):
        importer(OBSERVED, FIRST, dataset_repo=source)


@pytest.mark.parametrize(
    "suffix",
    [
        ',"tasks_revision":"' + FIRST + '"',
        ',"tasks_repo":"' + REPO + '"',
        ',"tasks_revision":"' + SECOND + '"',
        ',"nested":{"source":1,"source":2}',
        ',"tasks_\\u0072epo":"' + REPO + '"',
    ],
)
def test_ambiguous_source_record(importer, suffix):
    with pytest.raises(ValueError):
        importer(OBSERVED, suffix=suffix)


def row(task=1, label="one", revision=FIRST, **extra):
    return item(task, None, label, dataset_revision=revision, dataset_repo=REPO, **extra)


@pytest.mark.parametrize(
    "revision", [None, 0, False, [], {}, "", FIRST[:7], FIRST + " ", "0" * 40, FIRST.upper()]
)
def test_invalid_identity_must_not_form_a_matched_group(revision):
    with pytest.raises(ValueError):
        report.groups([row(revision=revision)])


@pytest.mark.parametrize("name", [None, "", "other/collection", REPO + " ", REPO.upper()])
def test_bad_repo_in_ledger_must_not_form_group(name):
    with pytest.raises(ValueError):
        report.groups([{**row(), "dataset_repo": name}])


def test_one_run_with_two_revisions():
    with pytest.raises(ValueError):
        report.groups([row(), row(2, revision=SECOND)])


def test_repeat_with_two_revisions():
    observations = [
        row(),
        row(label="two", revision=SECOND, arm="one", repeat=2),
        row(label="ref"),
        row(label="ref2", arm="ref", repeat=2),
    ]
    with pytest.raises(ValueError, match="configuration changed"):
        report.contrast(POP, observations, ["one", "two"], ["ref", "ref2"])


def test_contrast_rejects_mixed_revisions_but_summary_separates_them():
    observations = [row(), row(label="two", revision=SECOND)]
    with pytest.raises(ValueError, match="dataset"):
        report.contrast(POP, observations, ["one"], ["two"])
    data = report.aggregates(POP, observations, ["one", "two"])
    assert set(data["runs"]) == {"one", "two"} and not data["control_comparisons"]
    table = report.table(data)
    assert FIRST in table and SECOND in table and REPO in table


def test_publishable_pair_identifies_the_compared_revision():
    result = report.contrast(POP, [row(), row(label="two")], ["one"], ["two"])
    assert result["dataset_repo"] == REPO and result["dataset_revision"] == FIRST


def links(ids):
    exports = {}
    observations = []
    for i, revision in enumerate(ids, 1):
        info = row(i, label=f"run-{i}", revision=revision)
        link = {"run": info["run_id"], "trial": "unit", "tree": "example", "dev_set": "dev"}
        info.update(usable_output=True, artifact_provenance=link)
        observations.append(info)
        exports[info["task_id"]] = {**link, "reward": None}
    return exports, observations


def test_reject_mixed_revisions_even_if_export_ids_match():
    assert audit.origin_errors(*links([FIRST, SECOND]))
    assert not audit.origin_errors(*links([FIRST, FIRST]))


def test_unusable_record_cannot_contaminate_release_set():
    exports, inputs = links([FIRST])
    assert not audit.origin_errors(exports, inputs + [row(2, "excluded", SECOND)])


@pytest.mark.parametrize(
    "k,bad", [("dataset_revision", None), ("dataset_repo", ""), ("dataset_revision", "main")]
)
def test_bad_identity_prevents_ledger_writes(tmp_path, k, bad):
    path = tmp_path / "temporary.jsonl"
    with pytest.raises(ValueError):
        records.append(path, [{**row(), k: bad}])
    assert not path.exists() and not path.with_suffix(".importing").exists()


def test_mixed_run_blocked_before_writing(tmp_path):
    path = tmp_path / "temporary.jsonl"
    with pytest.raises(ValueError):
        records.append(path, [row(), row(2, revision=SECOND)])
    assert not path.exists()


@pytest.mark.parametrize("problem", ["other", "missing", "duplicate", "revision", "mixed"])
def test_untrusted_rows_cannot_silently_enter_from_disk(tmp_path, problem):
    data = row()
    if problem == "other":
        data["dataset_repo"] = "unrelated"
    if problem == "missing":
        del data["dataset_revision"]
    if problem == "revision":
        data["dataset_revision"] = ""
    first = json.dumps(data)
    if problem == "duplicate":
        first = first[:-1] + ',"dataset_revision":"' + FIRST + '"}'
    if problem == "mixed":
        first += "\n" + json.dumps(row(2, revision=SECOND))
    path = tmp_path / "temporary.jsonl"
    path.write_text(first + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        records.ledger_rows(path)


def test_dependency_on_expected_revision_is_explicit_in_cli(monkeypatch):
    from tools.__main__ import arguments

    base = ["tools", "pilot"]
    monkeypatch.setattr(sys, "argv", base)
    assert arguments().expect_dataset_revision is None
    monkeypatch.setattr(sys, "argv", base + ["--expect-dataset-revision", FIRST])
    assert arguments().expect_dataset_revision == FIRST
