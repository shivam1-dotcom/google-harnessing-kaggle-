"""All rows are hypothetical and in memory or test scratch only."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from tools import analysis, audit, dataset, pilot, records, report

POP = {
    f"fake-{i}": dict(domain=f"domain-{i % 4}", grading="checks", deliverables=["out.csv"])
    for i in range(29)
}


def item(index, score, run="alpha", repeat=1, **extra):
    row = dict.fromkeys(report.SINGLE_FIELDS, "test")
    row.update(
        kind="official",
        dataset_repo=dataset.REPO,
        dataset_revision="a" * 40,
        arm=run,
        run_id=run,
        task_id=f"fake-{index}",
        normalized_score=score,
        repeat=repeat,
        attempted=True,
        usable_output=score is not None,
        missing_reason="no reward" if score is None else None,
        cost_basis="unknown",
        primary_failure="no observed defect" if score == 1 else "unclear cause",
        requests=2,
        wall_s=10,
        first_valid_s=3,
        input_total=30,
        output_total=4,
        cache_read=25,
    )
    return {**row, **extra}


def document():
    row = dict(
        id="fake-1",
        reward=25,
        score=0.5,
        measured=True,
        status="ok",
        kind="ok",
        seconds=20,
        trial="jobs/selected",
        graded_by="regrade/current",
        claimed=None,
        tokens={"input": 1000000, "cache": 800000, "output": 50000},
    )
    return dict(score=0.5, complete=True, unmeasured=[], tasks=[row])


def test_requested_example_and_true_zero():
    rows = [item(1, 1), item(2, 0.5)]
    data = analysis.summarize(POP, rows)
    assert data["zero_filled_mean"] == 1.5 / 29 and data["measured_only_mean"] == 0.75
    assert data["measured"] == data["attempted"] == data["usable_exports"] == 2
    rows.extend([item(3, None), item(4, 0)])
    data = analysis.summarize(POP, rows)
    assert data["zero_filled_mean"] == 1.5 / 29 and data["measured_only_mean"] == 0.5
    assert data["zero_scores"] == 1 and data["unmeasured_attempts"] == 1 and data["unattempted"] == 25
    assert sum(data["primary_failure"].values()) == 29
    assert sum(g["total"] for g in data["groups"]["discipline"].values()) == 29


def test_no_points_and_no_mean_without_run():
    data = report.aggregates(POP, [], [])
    assert data["empty"]["zero_filled_mean"] is None
    assert data["empty"]["primary_failure"]["unrun"] == 29
    assert not any(data["points"].values())
    assert "0/29" in report.table(data)
    with pytest.raises(ValueError):
        report.aggregates(POP, [dict(kind="synthetic", run_id="mock")], ["mock"])


def test_regrade_uses_normalized_reward_and_inclusive_cache_only():
    doc = document()
    (row,) = records.selected(doc, POP)
    assert row["score"] == 0.5 and row["reward"] == 25 and row["graded_by"]
    tokens = records.usage(row)
    assert tokens.total == 1_050_000
    assert str(tokens.estimated_usd("google-cloud/gemini-4-neon")) == "1.47"
    assert tokens.estimated_usd("unknown") is None
    row["tokens"] = None
    assert records.usage(row) is None
    row["tokens"] = {"output": 2}
    assert records.usage(row).total == 2


@pytest.mark.parametrize(
    "case", ["duplicate", "unknown", "nan", "score", "mean", "flag", "replay", "cache", "unmeasured"]
)
def test_invalid_selected_attempts(case):
    doc = document()
    row = doc["tasks"][0]
    if case == "duplicate":
        doc["tasks"].append(deepcopy(row))
    if case == "unknown":
        row["id"] = "other"
    if case == "nan":
        row["score"] = float("nan")
    if case == "score":
        row["score"] = 25
    if case == "mean":
        doc["score"] = 0.7
    if case == "flag":
        doc["complete"] = False
    if case == "replay":
        row["artifact"] = "ok"
    if case == "cache":
        row["tokens"]["cache"] += 1_000_000
    if case == "unmeasured":
        row["measured"] = False
    with pytest.raises(ValueError):
        records.selected(doc, POP)


def test_provenance_correlates_with_chosen_trial_and_flags_retained_old_export():
    row = document()["tasks"][0]
    raw = {"rows": [dict(task=row["id"], trial=row["trial"], reward=0.5, measured=True, run="new")]}
    ent = dict(trial="selected", run="new", tree="source", dev_set="dev", reward=0.5)
    manifest = {"tasks": {row["id"]: ent}}

    def confirm():
        return records.confirm_export(row, raw, manifest, [row["id"]], "new", "source", "dev")

    origin = confirm()
    chosen = [item(1, 0.5, artifact_provenance=origin)]
    assert audit.origin_errors(manifest["tasks"], chosen) == []
    assert audit.origin_errors(manifest["tasks"], chosen * 2)
    ent["run"] = "old"
    with pytest.raises(ValueError, match="stale"):
        confirm()
    assert audit.origin_errors(manifest["tasks"], chosen)


def test_ledger_no_duplicate_generations_and_no_verbose_log_copy(tmp_path):
    ledger = tmp_path / "trials.jsonl"
    ledger.write_text('{"kind":"synthetic_summary"}\n')
    rows = [item(1, 0.5)]
    records.append(ledger, rows)
    with pytest.raises(ValueError, match="already imported"):
        records.append(ledger, rows)
    assert records.ledger_rows(ledger) == rows
    log = tmp_path / "session" / "agent"
    log.mkdir(parents=True)
    event = {"event": "usage_summary", "calls": 5, "first_file_s": 0.25, "other": "PRIVATE"}
    (log / "serve.txt").write_text("untrusted\nharness: " + json.dumps(event) + "\n", encoding="utf8")
    assert records.telemetry(tmp_path, "session") == dict(calls=5, first_file_s=0.25)
    assert not records.telemetry(tmp_path, "../session")


def test_paired_effects_include_misses_but_do_not_invent_compute():
    left = [item(1, 0.3), item(2, 1), item(3, 0.5), item(4, 0)]
    right = [
        item(1, 0.5, "beta", requests=1),
        item(2, None, "beta", requests=None),
        item(3, 0.5 + 1e-10, "beta"),
        item(4, 0, "beta"),
    ]
    data = report.contrast(POP, left + right, ["alpha"], ["beta"])
    full = data["inclusive"]
    assert full["n"] == 4 and full["interval"] is None and full["mean"] == pytest.approx(-0.2)
    assert (full["wins"], full["ties"], full["losses"]) == (1, 2, 1)
    assert data["both_measured"]["n"] == 3 and data["lost_exports"] == ["fake-2"]
    assert data["metrics"]["requests"] == {"n": 3, "mean_delta": -1 / 3}
    assert data["metrics"]["estimated_worker_usd"] == {"n": 0, "mean_delta": None}
    published = report.aggregates(POP, left + right, ["alpha", "beta"])
    assert "fake-2" not in json.dumps(published)


def test_clustered_generation_repeats_and_seeded_interval():
    rows = [
        item(i, (0.3 if r == 1 else 0.4) + delta, arm + str(r), repeat=r, arm=arm)
        for i in range(15)
        for r in [1, 2]
        for arm, delta in [("A", 0), ("B", 0.2)]
    ]
    data = report.contrast(POP, rows, ["A1", "A2"], ["B2", "B1"])
    assert data["both_measured"]["n"] == 15
    assert data["inclusive"]["interval"]["low"] == pytest.approx(0.2)
    assert analysis.bootstrap(list(range(15))) == analysis.bootstrap(list(range(15)))
    rows[0]["judge_model"] = "other"
    with pytest.raises(ValueError):
        report.contrast(POP, rows, ["A1", "A2"], ["B1", "B2"])


def test_frontier_requires_same_accounting_and_population():
    points = [
        dict(id=k, score=s, cost=c, basis=b, population=p)
        for k, s, c, b, p in [
            ("low", 0.25, 1, "usd", "a"),
            ("bad", 0.2, 2, "usd", "a"),
            ("tie", 0.25, 1, "usd", "a"),
            ("better", 0.4, 2, "usd", "a"),
            ("missing", 0.7, None, "usd", "a"),
            ("different", 0.1, 2, "tokens", "a"),
            ("other", 0.01, 30, "usd", "b"),
        ]
    ]
    front = {p["id"]: p["dominated_by"] for p in analysis.frontier(points)}
    assert "missing" not in front and set(front["bad"]) == {"low", "tie", "better"}
    assert all(not dominators for ident, dominators in front.items() if ident != "bad")
    data = report.aggregates(POP, [item(1, 0.5)], ["alpha"])
    assert data["points"]["tokens"][0]["cost"] == 34
    assert not data["points"]["estimated_worker_usd"]


def test_capacity_estimate_requires_real_positive_slot_and_duration():
    assert analysis.plan_time(29, 0, durations=[60]) is None
    assert analysis.plan_time(29, 1) is None
    assert analysis.plan_time(29, 1, durations=[25, 60])["minutes"] == 36.25 * 60
    assert analysis.plan_time(29, 1, durations=[60], daily_tasks=1)["minutes"] == 29 * 1440


def test_stage_policy_detects_skip_or_mcp_warning_even_when_exit_successful():
    check = {
        "stages": [dict(name=k, status="pass") for k in pilot.MUST_PASS],
        "requested": ["cancel"],
        "untested": [],
        "ready": False,
        "unready": "artifacts",
    }
    approved = pilot.stage_audit(check)
    assert approved["complete"] and not approved["kit_ready"]
    check["stages"][-2]["status"] = "warn"
    assert not pilot.stage_audit(check)["complete"]
    check["stages"][-1]["status"] = "skip"
    assert "cancel" in pilot.stage_audit(check)["failed_or_skipped"]


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example/v1",
        "http://127.0.0.1/v1",
        "http://localhost:8090/v1?a=b",
        "http://usr@localhost:8080/v1",
        "http://user:pass@localhost:8090/v1",
    ],
)
def test_launcher_no_cloud_or_url_credentials(url):
    with pytest.raises(ValueError):
        pilot.local_address(url)
    assert pilot.local_address("http://localhost:8090/v1")


def test_release_guard_checks_blobs_and_paths():
    files = {k: b"a\n" for k in audit.REQUIRED}

    def check():
        entries = [SimpleNamespace(path=k, mode="100644", size=len(v)) for k, v in files.items()]
        return audit.inspect_entries(entries, files.get)[0]

    assert not check()
    files.update(
        {
            "notice": b"a\r\n",
            "bad.env": b"x",
            "test": b"version https://git-lfs.github.com/spec/v1\n",
            "secrets": b"ghp_" + b"x" * 30,
        }
    )
    warnings = "\n".join(check())
    for expected in ["collision", "LF", "private path", "LFS pointer", "possible secret"]:
        assert expected in warnings
