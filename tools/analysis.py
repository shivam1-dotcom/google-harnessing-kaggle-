"""Aggregate only evaluator-selected attempts. Keep null and measured zero distinct."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from statistics import fmean, median

TIE = 1e-8
SEED = 20261229
METRICS = (
    "wall_s",
    "requests",
    "tokens",
    "estimated_worker_usd",
    "judge_usd",
    "first_valid_s",
    "tool_calls",
    "repair_count",
    "rollback_count",
    "check_failures",
    "unknown_checks",
    "truncations",
    "timeouts",
    "missing_usage_bound",
)
FAILURES = (
    "input/revision",
    "units",
    "method",
    "hard feasibility",
    "app/tool use",
    "file format",
    "incomplete output",
    "timeout",
    "infrastructure or judge",
    "unclear cause",
    "no observed defect",
    "unrun",
)


def average(values):
    valid = [n for n in values if n is not None]
    return fmean(valid) if valid else None


def score(row):
    if not row or row.get("normalized_score") is None:
        return None
    value = row["normalized_score"]
    if type(value) not in (float, int) or not 0 <= value <= 1:
        raise ValueError("invalid normalized score")
    return value


def value(row, metric):
    if not row:
        return None
    if metric == "tokens":
        if row.get("input_total") is None or row.get("output_total") is None:
            return None
        return row["input_total"] + row["output_total"]
    return row.get(metric)


def index(rows, population):
    by_id = {}
    for row in rows:
        key = row["task_id"]
        if key not in population or key in by_id:
            raise ValueError("unknown or duplicate task in one generation trial")
        by_id[key] = row
    return by_id


def coverage(population, by_id):
    selected = [by_id.get(key) for key in population]
    measured = [score(r) for r in selected if score(r) is not None]
    attempted = sum(bool(r and r["attempted"]) for r in selected)
    outputs = sum(bool(r and r["usable_output"]) for r in selected)
    if len(measured) > attempted or outputs > attempted or not selected:
        raise ValueError("incoherent coverage")
    return {
        "total": len(selected),
        "attempted": attempted,
        "measured": len(measured),
        "usable_exports": outputs,
        "zero_scores": measured.count(0),
        "full_credit": measured.count(1),
        "partial_credit": sum(0 < s < 1 for s in measured),
        "unmeasured_attempts": attempted - len(measured),
        "unattempted": len(selected) - attempted,
        "measured_only_mean": average(measured),
        # With no run this is the arithmetic convention only. No benchmark result exists.
        "zero_filled_mean": math.fsum(measured) / len(selected) if attempted else None,
    }


def summarize(population, rows):
    by_id = index(rows, population)
    output = coverage(population, by_id)
    output["primary_failure"] = dict.fromkeys(FAILURES, 0)
    missing = Counter()
    groups = defaultdict(lambda: defaultdict(list))
    for key, task in population.items():
        row = by_id.get(key)
        cause = row["primary_failure"] if row else "unrun"
        if cause not in FAILURES:
            raise ValueError("unknown primary cause")
        output["primary_failure"][cause] += 1
        if score(row) is None:
            missing[(row or {}).get("missing_reason") or "unrun"] += 1
        groups["discipline"][task["domain"]].append(key)
        groups["grader"][task["grading"]].append(key)
        groups["artifact_type"][artifact_group(task)].append(key)
    output["missing_reasons"] = dict(missing)
    output["groups"] = {
        g: {k: coverage(ids, by_id) for k, ids in bins.items()} for g, bins in groups.items()
    }
    output["metrics"] = {}
    for m in METRICS:
        values = [value(row, m) for row in rows if row.get("attempted")]
        known = [v for v in values if v is not None]
        output["metrics"][m] = {
            "known": len(known),
            "mean": average(known),
            "median": median(known) if known else None,
            "total": math.fsum(known) if known and len(known) == len(values) else None,
        }
        if m in {
            "repair_count",
            "check_failures",
            "rollback_count",
            "truncations",
            "timeouts",
            "unknown_checks",
        }:
            events = sum(n > 0 for n in known)
            output["metrics"][m].update(
                affected_attempts=events if known else None,
                rate_observed=events / len(known) if known else None,
            )
    output["verified_regrades"] = sum(bool(r.get("regraded")) for r in rows)
    return output


def artifact_group(task):
    from pathlib import PurePosixPath

    types = {PurePosixPath(d).suffix.lower() or "directory" for d in task.get("deliverables", [])}
    if task.get("final_message"):
        types.add("message")
    return "+".join(sorted(types)) or "unspecified"


def bootstrap(deltas, *, draws=5000):
    """Paired percentile interval. Each element is already collapsed by task."""
    if len(deltas) < 10:
        return None
    rng = random.Random(SEED)
    data = sorted(fmean(rng.choices(deltas, k=len(deltas))) for _ in range(draws))
    return {
        "seed": SEED,
        "draws": draws,
        "level": 0.95,
        "low": data[int(0.025 * draws)],
        "high": data[math.ceil(0.975 * draws) - 1],
    }


def effects(deltas):
    vals = list(deltas.values())
    return {
        "n": len(vals),
        "mean": average(vals),
        "median": median(vals) if vals else None,
        "wins": sum(d > TIE for d in vals),
        "ties": sum(abs(d) <= TIE for d in vals),
        "losses": sum(d < -TIE for d in vals),
        "regressions": [k for k, d in deltas.items() if d < -TIE],
        "deltas": deltas,
        "interval": bootstrap(vals),
    }


def paired(keys, control, candidate):
    """One list per generation repeat, matched on repeat. Judge replays stay in their row."""
    if not keys or len(set(keys)) != len(keys) or not control or len(control) != len(candidate):
        raise ValueError("provide a predeclared unique set and matched non-empty repeats")
    repeat_rows = []
    for left, right in zip(control, candidate, strict=True):
        repeat_rows.append(({r["task_id"]: r for r in left}, {r["task_id"]: r for r in right}))
        if len(repeat_rows[-1][0]) != len(left) or len(repeat_rows[-1][1]) != len(right):
            raise ValueError("duplicate task in repeat")
    full, observed = {}, {}
    missing = Counter()
    metrics = defaultdict(list)
    lost = []
    for key in keys:
        pairs = [(left.get(key), right.get(key)) for left, right in repeat_rows]
        a = [score(control_row) for control_row, _ in pairs]
        b = [score(r) for _, r in pairs]
        missing["control"] += a.count(None)
        missing["candidate"] += b.count(None)
        full[key] = fmean((y or 0) - (x or 0) for x, y in zip(a, b, strict=True))
        matched = [y - x for x, y in zip(a, b, strict=True) if x is not None and y is not None]
        if matched:
            observed[key] = fmean(matched)
        if any(
            a_row and a_row.get("usable_output") and not (b_row and b_row.get("usable_output"))
            for a_row, b_row in pairs
        ):
            lost.append(key)
        for metric in METRICS:
            changes = []
            for left, right in pairs:
                x, y = value(left, metric), value(right, metric)
                if x is not None and y is not None:
                    changes.append(y - x)
            if changes:
                metrics[metric].append(fmean(changes))
    return {
        "population": len(keys),
        "repeats": len(control),
        "tolerance": TIE,
        "interpretation": "exploratory" if len(keys) < 10 else "paired by task",
        "difference": "candidate minus control",
        "inclusive": effects(full),
        "both_measured": effects(observed),
        "missing_measurements": dict(missing),
        "lost_exports": lost,
        "metrics": {m: {"n": len(metrics[m]), "mean_delta": average(metrics[m])} for m in METRICS},
    }


def frontier(points):
    """Require comparable accounting and population. Never turn an unpriced point into zero."""
    valid = []
    keys = set()
    for item in points:
        if item["id"] in keys:
            raise ValueError("duplicate point ID")
        keys.add(item["id"])
        if item["cost"] is None or item["score"] is None:
            continue
        if not math.isfinite(item["cost"]) or item["cost"] < 0 or not 0 <= item["score"] <= 1:
            raise ValueError("invalid point")
        if not item.get("basis") or not item.get("population"):
            raise ValueError("comparison needs a common basis")
        valid.append(item)
    result = []
    for p in valid:
        dominators = [
            q["id"]
            for q in valid
            if q["basis"] == p["basis"]
            and q["population"] == p["population"]
            and q["cost"] <= p["cost"]
            and q["score"] >= p["score"]
            and (q["cost"] < p["cost"] or q["score"] > p["score"])
        ]
        result.append({**p, "dominated_by": dominators})
    return result


def plan_time(remaining, slots, *, durations=(), setup_min=0, daily_tasks=None):
    """A conservative sparse-sample estimate using the slowest observed end-to-end time."""
    if remaining < 0 or slots < 0 or setup_min < 0 or (daily_tasks is not None and daily_tasks <= 0):
        raise ValueError("invalid capacity")
    if not slots or not durations:
        return None
    if any(t <= 0 or not math.isfinite(t) for t in durations):
        raise ValueError("invalid duration")
    buffered = math.ceil(remaining / slots) * max(durations) * 1.25
    quota = 1440 * remaining / daily_tasks if daily_tasks else 0
    return {
        "minutes": max(buffered, quota) + setup_min,
        "slot_minutes": buffered,
        "quota_minutes": quota,
        "max_observed_min": max(durations),
    }
