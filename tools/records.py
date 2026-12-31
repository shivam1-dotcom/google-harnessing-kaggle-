"""Private import of the pinned evaluator's results.json. Do not import this in serve."""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

from axiom.control import Usage, count

from . import dataset
from .analysis import FAILURES, average
from .audit import KIT_SHA, digest, load_kit, private_path, roster, unique_fields
from .provenance import verified_exports, verify_design

# Machine-readable outcomes in the pinned eval/run.py. A failed checks
# verifier is different from a completed verifier returning zero.
EVALUATOR_FAILURES = {
    "evaluator",
    "image",
    "no trial",
    "task error",
    "harbor failed",
    "grader failed",
    "checks failed",
    "no reward",
}
WITHOUT_TRIAL_PATH = {"not run", "image", "harbor failed"}


def _metadata(path: Path):
    if path.is_symlink() or path.stat().st_size > 16 << 20:
        raise ValueError("unsafe metadata file")
    with path.open("rb") as handle:
        body = handle.read((16 << 20) + 1)
    if len(body) > 16 << 20:
        raise ValueError("unsafe metadata file")
    return body


def read_json(path: Path):
    return json.loads(_metadata(path), object_pairs_hook=unique_fields)


def finite(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid number")
    return value


def selected(document, population):
    """Use the chosen attempt, never pick the best reward from raw Harbor logs."""
    if "artifacts" in document:
        raise ValueError("artifact regrading is not a generation trial")
    rows = document["tasks"]
    if not rows:
        raise ValueError("missing result rows")
    ids = set()
    missing = []
    for row in rows:
        key = row["id"]
        if key in ids or key not in population:
            raise ValueError("duplicate or unknown result")
        ids.add(key)
        if type(row["measured"]) is not bool or not all(
            isinstance(row.get(k), str) for k in ("kind", "status", "trial", "graded_by")
        ):
            raise ValueError("invalid measurement flags")
        if row.get("artifact") or row.get("claimed") is not None:
            raise ValueError("artifact regrading is not a generation trial")
        # A later --regrade can use different task folders and retain the
        # original dataset revision. Its timestamp is evidence even if the
        # export checkpoint is missing.
        if re.match(r"[0-9]{8}-[0-9]{6}-regrade", row["graded_by"]):
            raise ValueError("manual regrade needs separate dataset verification")
        if not 0 <= finite(row["score"]) <= 1:
            raise ValueError("expected evaluator-normalized score")
        if row["measured"]:
            finite(row["reward"])
            if row["kind"] not in {"ok", "harness"} or not row["trial"]:
                raise ValueError("missing selected measurement")
        else:
            kind = row["kind"]
            if kind not in EVALUATOR_FAILURES | {"not run", "not started"} or row["graded_by"]:
                raise ValueError("invalid unmeasured outcome")
            # "no trial" can also mean a selected trial had unreadable result.json.
            expects_trial = kind not in WITHOUT_TRIAL_PATH
            if kind != "no trial" and bool(row["trial"]) != expects_trial:
                raise ValueError("trial path conflicts with runner outcome")
            missing.append(key)
            if row["score"] != 0 or row["reward"] is not None:
                raise ValueError("expected a zero placeholder only when unmeasured")
        if row["seconds"] is not None and finite(row["seconds"]) < 0:
            raise ValueError("negative time")
        if row["tokens"] is not None:
            usage(row)
    if document["complete"] is not (not missing) or sorted(document["unmeasured"]) != sorted(missing):
        raise ValueError("inconsistent measurement summary")
    # Both score and mean were independently rounded to 6 decimals by write_results.
    if abs(finite(document["score"]) - average(row["score"] for row in rows)) > 1.000001e-6:
        raise ValueError("mean disagrees with task list")
    return rows


def usage(row):
    data = row["tokens"]
    if data is None:
        return None
    if not isinstance(data, dict) or not data or set(data) - {"input", "cache", "output"}:
        raise ValueError("invalid pinned token schema")
    return Usage(data.get("input", 0), data.get("cache", 0), data.get("output", 0))


def failure(row):
    kind = row["kind"]
    if kind == "not run":
        return "unrun"
    if kind in EVALUATOR_FAILURES:
        return "infrastructure or judge"
    # On automatic regrading kind describes the replay. The original harness
    # ending is retained at the start of status by regrade_by_replay().
    ending = row["status"].partition(";")[0].lower()
    if kind == "harness" or (row["graded_by"] and ending.startswith("harness:")):
        if "timeout" in ending or "timed out" in ending:
            return "timeout"
        return "unclear cause"
    if row["measured"] and row["score"] == 1 and kind == "ok":
        return "no observed defect"
    return "unclear cause"


def telemetry(run: Path, trial: str):
    """Read only allowlisted telemetry from a selected trial. Never store console text."""
    folder = (run / trial / "agent").resolve()
    if not trial or not folder.is_relative_to(run.resolve()):
        return {}
    seen = []
    for path in folder.glob("*.txt"):
        if path.is_symlink() or path.stat().st_size > 5 << 20:
            continue
        with path.open(encoding="utf8", errors="replace") as log:
            for line in log:
                if not line.startswith("harness: {") or len(line) > 8192:
                    continue
                try:
                    event = json.loads(line.removeprefix("harness: "))
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("event") == "usage_summary":
                    seen.append(event)
    if len(seen) != 1:
        return {}
    result = {}
    for k in (
        "calls",
        "tool_calls",
        "repairs",
        "rollbacks",
        "truncated",
        "timeouts",
        "missing_usage_bound",
        "check_failures",
        "unknown_checks",
    ):
        if k in seen[0]:
            result[k] = count(seen[0][k])
    if seen[0].get("first_file_s") is not None:
        first = finite(seen[0]["first_file_s"])
        if first >= 0:
            result["first_file_s"] = first
    effort = seen[0].get("observed_effort")
    if effort in {"none", "minimal", "low", "medium", "high", "xhigh"}:
        result["observed_effort"] = effort
    return result


def _check_trial(row, attempts=None):
    """Tie an automatic verifier replay to its original task and attempt."""
    if not row["trial"]:
        return
    # Harbor 0.20.0 truncates the task name before adding its random suffix.
    task = re.escape(row["id"][:32].rstrip("_-"))
    suffix = rf"jobs/dev/{task}__[A-Za-z0-9]{{4,}}"
    match = re.fullmatch(rf"attempt([1-9][0-9]*)/{suffix}", row["trial"])
    if not match:
        raise ValueError("selected trial does not match the task or run layout")
    if attempts is not None and int(match[1]) > attempts:
        raise ValueError("selected trial exceeds planned attempts")
    if row["graded_by"] and not re.fullmatch(
        rf"attempt{match[1]}-regrade[1-3]/{suffix}", row["graded_by"]
    ):
        raise ValueError("mismatched regrade needs separate dataset verification")


def _check_export_rows(results, claims, run_id, attempts):
    """The runner checkpoints results.json and export.json separately."""
    pending = {row["id"]: row for row in results}
    if not isinstance(claims, list):
        raise ValueError("missing export rows")
    for claim in claims:
        row = pending.pop(claim.get("task"), None) if isinstance(claim, dict) else None
        if (
            row is None
            or claim.get("run") != run_id
            or "trial" not in claim
            or "reward" not in claim
            or claim["trial"] != (row["trial"] or None)
            or claim.get("measured") is not row["measured"]
            or claim.get("ended") != row["status"]
            or claim.get("reward") != (row["score"] if row["measured"] else None)
            or isinstance(claim.get("reward"), bool)
        ):
            raise ValueError("stale or inconsistent export rows")
        _check_trial(row, attempts)
    if pending:
        raise ValueError("missing export rows")


def confirm_export(row, raw, manifest, approved, run_id, tree, dev_digest):
    if not row["measured"] or row["id"] not in approved:
        return None
    key = row["id"]
    record = [item for item in raw["rows"] if item["task"] == key]
    entry = manifest["tasks"].get(key, {})
    if len(record) != 1:
        raise ValueError("ambiguous export row")
    claim = record[0]
    if not (
        claim["trial"] == row["trial"]
        and claim["measured"] is True
        and claim["reward"] == row["score"] == entry.get("reward")
        and claim["run"] == run_id == entry.get("run")
        and entry.get("trial") == Path(row["trial"]).name
        and entry.get("tree") == tree
        and entry.get("dev_set") == dev_digest
        and entry.get("ended") == claim.get("ended")
    ):
        raise ValueError("stale or inconsistent export")
    return {k: entry[k] for k in ("run", "trial", "tree", "dev_set")}


def official_records(kit: Path, run: Path, design: dict):
    """Read real run files from their original directories on the authorized Linux machine."""
    run = private_path(run)
    art, _ = load_kit(kit)
    population = roster(kit)
    original = _metadata(run / "results.json")
    data = json.loads(original, object_pairs_hook=unique_fields)
    source_digest = digest(original)
    results = selected(data, population)
    if (
        design["kind"] != "generation"
        or design["kit_sha"] != KIT_SHA
        or design["run_id"] != run.name
        or design["worker_model"] != data["model"]
        or design["judge_model"] != data["judge_model"]
        or design["entry_name"] != data["submission"]
        or not design["worker_model"]
        or design["arm"] not in {"A", "A-custom", "B", "C", "D", "E"}
    ):
        raise ValueError("run differs from frozen design")
    if sorted(row["id"] for row in results) != sorted(design["tasks"]):
        raise ValueError("selected task population changed")
    revision = dataset.observed(data, design)
    raw = read_json(run / "export.json")
    source = raw["harness"]
    verify_design(design, source)
    dev_digest = art.dev_set_digest(art.DEV_SET_FILE)
    if (
        source.get("dirty") is not False
        or source["commit"] != design["harness_sha"]
        or source["tree"] != design["tree"]
        or source["model_api"] != data["model"]
        or raw["dev_set"] != dev_digest
    ):
        raise ValueError("harness or roster provenance changed")
    manifest_path = run / "artifacts/manifest.json"
    manifest = None
    approved = {}
    # Source metadata alone may preserve a measurement, never a verified export.
    has_manifest = manifest_path.is_file()
    attempts = design.get("attempts")
    if "attempts" in design and (type(attempts) is not int or attempts < 1):
        raise ValueError("invalid planned attempts")
    # --no-export only disables the entry copy. The runner still checkpoints
    # its own rows, independent of whether a manifest was successfully written.
    if "rows" in raw or has_manifest or "no_export" in data:
        if "no_export" in design and (
            type(design["no_export"]) is not bool or data.get("no_export") is not design["no_export"]
        ):
            raise ValueError("no_export setting differs from frozen design")
        _check_export_rows(results, raw.get("rows"), run.name, attempts)
    if has_manifest:
        manifest = read_json(manifest_path)
        # harness=False also suppresses artifact blob IDs in this kit. In that
        # mode TaskReview.edited cannot rule out changed deliverables.
        reviewed = art.review_directory(run, harness=True)
        if reviewed.unreadable:
            raise ValueError("unreadable run export")
        approved = verified_exports(art, reviewed, manifest, dev_digest, source)
        if approved.keys() - {row["id"] for row in results if row["measured"]}:
            raise ValueError("run export includes an unmeasured or unselected task")
    common = {
        k: design[k]
        for k in (
            "run_id",
            "utc_started",
            "kit_sha",
            "harness_sha",
            "config_digest",
            "code_digest",
            "policy_digest",
            "tree",
            "arm",
            "repeat",
            "worker_model",
            "judge_model",
            "time_cap_s",
            "token_cap",
            "effort_requested",
            "concurrency",
        )
    }
    items = []
    for row in results:
        key = row["id"]
        t = population[key]
        trace = telemetry(run, row["trial"])
        u = usage(row)
        estimate = u.estimated_usd(data["model"]) if u else None
        if trace.get("missing_usage_bound"):
            estimate = None
        origin = confirm_export(row, raw, manifest, approved, run.name, source["tree"], dev_digest)
        if origin:
            origin["payload_sha256"] = approved[key]["payload_sha256"]
        kind = row["kind"]
        items.append(
            {
                **common,
                "kind": "official",
                "dataset_repo": dataset.REPO,
                "dataset_revision": revision,
                "task_id": key,
                "discipline": t["domain"],
                "grader_type": t["grading"],
                "status": kind,
                "attempted": bool(row["trial"]),
                "usable_output": bool(origin),
                "normalized_score": row["score"] if row["measured"] else None,
                "missing_reason": None if row["measured"] else kind,
                "first_valid_s": trace.get("first_file_s"),
                "wall_s": row["seconds"],
                "requests": trace.get("calls"),
                "input_total": u.inclusive if u else None,
                "cache_read": u.cached if u else None,
                "output_total": u.output if u else None,
                "tool_calls": trace.get("tool_calls"),
                "effort_observed": trace.get("observed_effort"),
                "cost_basis": "provisional Neon estimate per observed usage"
                if estimate is not None
                else "unknown",
                "estimated_worker_usd": float(estimate) if estimate is not None else None,
                "judge_usd": None,
                "check_failures": trace.get("check_failures"),
                "unknown_checks": trace.get("unknown_checks"),
                "repair_count": trace.get("repairs"),
                "rollback_count": trace.get("rollbacks"),
                "truncations": trace.get("truncated"),
                "timeouts": trace.get("timeouts"),
                "missing_usage_bound": trace.get("missing_usage_bound"),
                "primary_failure": failure(row),
                "artifact_provenance": origin,
                "regraded": bool(row["graded_by"]),
                "generation_trial": Path(row["trial"]).name,
                "selected_trial": digest(row["trial"].encode()),
                "source_digest": source_digest,
            }
        )
    if _metadata(run / "results.json") != original:
        raise ValueError("results changed during import, inspect the completed run")
    if (
        read_json(run / "export.json") != raw
        or has_manifest != manifest_path.is_file()
        or (has_manifest and read_json(manifest_path) != manifest)
    ):
        raise ValueError("export changed during import, inspect the completed run")
    return items


def _valid_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _check_ledger(rows):
    """One run ID names one results.json snapshot, even across partial imports."""
    dataset.check_runs(rows)
    if len({(r["run_id"], r["task_id"]) for r in rows}) != len(rows):
        raise ValueError("duplicate task within run")
    sources = {}
    for row in rows:
        source = row.get("source_digest")
        if sources.setdefault(row["run_id"], source) != source:
            raise ValueError("mixed results.json snapshots within run")
        if "source_digest" not in row and "artifact_provenance" not in row:
            continue  # aggregate-only rows have no export evidence to check
        if not _valid_digest(source):
            raise ValueError("invalid results.json digest")
        link = row.get("artifact_provenance")
        if row.get("usable_output") is not (link is not None):
            raise ValueError("export flag disagrees with recorded provenance")
        if link is not None and (
            not isinstance(link, dict)
            or not _valid_digest(link.get("payload_sha256"))
            or link.get("run") != row["run_id"]
            or link.get("tree") != row["tree"]
            or link.get("trial") != row["generation_trial"]
        ):
            raise ValueError("unverified export link, re-import original runs into a fresh ledger")


def ledger_rows(path: Path):
    if not path.is_file():
        return []
    rows = []
    with path.open(encoding="utf8") as stream:
        for line in stream:
            item = json.loads(line, object_pairs_hook=unique_fields)
            if item.get("kind") == "official":
                if item["primary_failure"] not in FAILURES:
                    raise ValueError("invalid failure category")
                rows.append(item)
    _check_ledger(rows)
    return rows


def append(path: Path, rows):
    """A single local operator writes the append-only ledger. Lock out concurrent imports."""
    path = private_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        raise ValueError("empty import")
    _check_ledger(rows)
    lock = path.with_suffix(".importing")
    with lock.open("x") as handle:
        handle.write(str(os.getpid()))
    try:
        prior = ledger_rows(path)
        if {r["run_id"] for r in rows} & {r["run_id"] for r in prior}:
            raise ValueError("run already imported, do not count a regrade as a new generation")
        with path.open("a", encoding="utf8", newline="\n") as out:
            out.write("".join(json.dumps(r, allow_nan=False) + "\n" for r in rows))
            out.flush()
            os.fsync(out.fileno())
    finally:
        lock.unlink()
