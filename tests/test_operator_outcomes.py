"""Keep the pinned runner's measurements, attempt paths and grader retries distinct."""

import pytest

from tests.test_analysis import POP
from tests.test_operator_exports import synthetic_export as synthetic_export
from tools import analysis


@pytest.mark.parametrize(
    "kind,has_trial,cause",
    [
        ("not run", False, "unrun"),
        ("image", False, "infrastructure or judge"),
        ("harbor failed", False, "infrastructure or judge"),
        ("no trial", False, "infrastructure or judge"),
        ("no trial", True, "infrastructure or judge"),  # unreadable trial result
        ("not started", True, "unclear cause"),
        ("task error", True, "infrastructure or judge"),
        ("grader failed", True, "infrastructure or judge"),
        ("checks failed", True, "infrastructure or judge"),
        ("no reward", True, "infrastructure or judge"),
        ("evaluator", True, "infrastructure or judge"),
    ],
)
def test_unmeasured_is_never_a_measured_zero(example, kind, has_trial, cause):
    path = example.row["trial"] if has_trial else ""
    example.row.update(
        kind=kind,
        status=kind,
        trial=path,
        measured=False,
        score=0,
        reward=None,
        tokens=None,
        seconds=None,
    )
    example.claim.update(ended=kind, trial=path or None, measured=False, reward=None)
    example.data.update(score=0, complete=False, unmeasured=[example.row["id"]])
    row = example.ingest(with_manifest=False)
    assert row["attempted"] is has_trial
    assert row["primary_failure"] == cause and row["missing_reason"] == kind
    assert row["normalized_score"] is None and not row["usable_output"]
    counts = analysis.summarize(POP, [row])
    assert counts["measured"] == counts["zero_scores"] == 0
    assert counts["unmeasured_attempts"] == int(has_trial)
    assert counts["measured_only_mean"] is None
    assert counts["zero_filled_mean"] == (0 if has_trial else None)


@pytest.mark.parametrize("regraded", [False, True])
def test_agent_timeout_can_receive_a_real_zero_even_after_automatic_replay(example, regraded):
    status = "harness: AgentTimeoutError"
    if regraded:
        status += "; graded again from its deliverables"
        example.row["graded_by"] = "attempt1-regrade2/jobs/dev/fake-1__judge"
    example.row.update(kind="ok" if regraded else "harness", status=status, score=0.0, reward=0.0)
    example.claim.update(ended=status, reward=0.0)
    example.entry.update(ended=status, reward=0.0)
    example.data["score"] = 0.0
    row = example.ingest()
    assert row["attempted"] and row["usable_output"]
    assert row["primary_failure"] == "timeout"
    assert row["regraded"] is regraded and row["generation_trial"] == "fake-1__unit"
    counts = analysis.summarize(POP, [row])
    assert counts["zero_scores"] == counts["measured"] == 1
    assert counts["measured_only_mean"] == 0.0


@pytest.mark.parametrize(
    "replay",
    [
        "20261220-154500-regrade1/jobs/dev/fake-1__unit",
        "attempt2-regrade1/jobs/dev/fake-1__unit",
        "attempt1-regrade1/jobs/dev/fake-2__unit",
        "attempt1-regrade4/jobs/dev/fake-1__unit",
        "../other/attempt1-regrade1/jobs/dev/fake-1__unit",
    ],
)
def test_manual_or_mixed_regrade_cannot_inherit_generation_source(example, replay):
    example.row["graded_by"] = replay
    with pytest.raises(ValueError, match="regrade"):
        example.ingest()


def test_artifact_replay_is_not_a_new_generation_even_if_row_flag_is_empty(example):
    example.data["artifacts"] = "synthetic"
    with pytest.raises(ValueError, match="artifact"):
        example.ingest()


def test_unrecognized_outcome_is_not_an_attempt_with_zero_reward(example):
    example.row.update(measured=False, score=0, reward=None, kind="unknown")
    example.data.update(complete=False, score=0, unmeasured=[example.row["id"]])
    example.claim.update(measured=False, reward=None)
    with pytest.raises(ValueError, match="outcome"):
        example.ingest(with_manifest=False)


@pytest.mark.parametrize(
    "path",
    [
        "attempt1/jobs/dev/fake-2__unit",
        "/other/attempt1/jobs/dev/fake-1__unit",
        "attempt1/../jobs/dev/fake-1__unit",
        "attempt0/jobs/dev/fake-1__unit",
    ],
)
def test_matching_claims_cannot_certify_a_foreign_trial(example, path):
    example.row["trial"] = example.claim["trial"] = path
    example.entry["trial"] = path.split("/")[-1]
    with pytest.raises(ValueError, match="selected trial"):
        example.ingest()


def test_harbor_truncates_long_names_before_adding_its_suffix():
    from tools import records

    records._check_trial(
        dict(
            id="x" * 31 + "-truncated",
            trial="attempt12/jobs/dev/" + "x" * 31 + "__sample1",
            graded_by="attempt12-regrade3/jobs/dev/" + "x" * 31 + "__sample2",
        )
    )


@pytest.mark.parametrize("planned", [1, True, 2.0, 0, -1, None])
def test_all_files_cannot_agree_on_a_retry_outside_the_plan(example, planned):
    example.design["attempts"] = planned
    example.row["trial"] = example.claim["trial"] = "attempt2/jobs/dev/fake-1__unit"
    with pytest.raises(ValueError, match="attempt"):
        example.ingest()


@pytest.mark.parametrize("no_export", [False, True])
def test_last_permitted_retry_and_automatic_regrade_match_plan(example, no_export):
    example.design.update(attempts=2, no_export=no_export)
    example.data["no_export"] = no_export
    example.row["trial"] = example.claim["trial"] = "attempt2/jobs/dev/fake-1__unit"
    example.row["graded_by"] = "attempt2-regrade3/jobs/dev/fake-1__judge"
    status = "ok; graded again from its deliverables"
    example.row["status"] = example.claim["ended"] = example.entry["ended"] = status
    row = example.ingest()
    assert row["usable_output"] and row["regraded"]


@pytest.mark.parametrize("observed", [False, 1, None, "true"])
def test_entry_copy_policy_must_agree_with_the_frozen_design(example, observed):
    example.design["no_export"] = True
    example.data["no_export"] = observed
    with pytest.raises(ValueError, match="no_export"):
        example.ingest()


def test_no_export_still_requires_the_runner_checkpoint(example):
    example.design["no_export"] = example.data["no_export"] = True
    del example.export["rows"]
    with pytest.raises(ValueError, match="export rows"):
        example.ingest(with_manifest=False)


def test_manual_regrade_is_blocked_even_without_export_evidence(example):
    example.row["graded_by"] = "20261231-100000-regrade1/jobs/dev/fake-1__unit"
    example.row["status"] = "ok; graded again from its deliverables"
    del example.export["rows"]
    with pytest.raises(ValueError, match="regrade"):
        example.ingest(with_manifest=False)
