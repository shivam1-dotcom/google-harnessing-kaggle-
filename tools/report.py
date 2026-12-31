"""Publication-safe aggregates. No raw task IDs, traces, secrets or simulated results."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from statistics import fmean

from . import dataset
from .analysis import bootstrap, frontier, index, paired, score, summarize, value
from .audit import digest, private_path

MATCH_FIELDS = ("kit_sha", "dataset_repo", "dataset_revision", "judge_model", "concurrency")
SINGLE_FIELDS = (
    *MATCH_FIELDS,
    "arm",
    "worker_model",
    "token_cap",
    "time_cap_s",
    "effort_requested",
    "config_digest",
    "harness_sha",
    "repeat",
)


def groups(rows):
    result = defaultdict(list)
    for row in rows:
        if row["kind"] != "official":
            raise ValueError("report only accepts official generation records")
        dataset.recorded(row)
        result[row["run_id"]].append(row)
    for name, run in result.items():
        if not re.fullmatch("[a-zA-Z0-9_-]{1,90}", name):
            raise ValueError("unsafe record label")
        if len({tuple(r[k] for k in SINGLE_FIELDS) for r in run}) != 1:
            raise ValueError("mixed configuration within run")
    return result


def contrast(population, rows, left, right, keys=None):
    sets = groups(rows)
    if set(left) & set(right) or len(set(left + right)) != len(left + right):
        raise ValueError("select independent runs")
    if not (left and right) or set(left + right) - sets.keys():
        raise ValueError("select recorded control and candidate repeats")
    pair_groups = []
    for names in [left, right]:
        runs = sorted([sets[name] for name in names], key=lambda run: run[0]["repeat"])
        if len({r[0]["repeat"] for r in runs}) != len(names):
            raise ValueError("duplicate repeat")
        if len({tuple(r[0][k] for k in SINGLE_FIELDS if k != "repeat") for r in runs}) != 1:
            raise ValueError("configuration changed between repeats")
        pair_groups.append(runs)
    a, b = pair_groups
    if [r[0]["repeat"] for r in a] != [r[0]["repeat"] for r in b]:
        raise ValueError("independent repeats must be matched")
    one, two = a[0][0], b[0][0]
    if any(one[k] != two[k] for k in MATCH_FIELDS):
        raise ValueError("kit, dataset, judge and concurrency must match")
    if keys is None:
        keys = sorted(index(a[0], population))
        if any(set(index(r, population)) != set(keys) for r in [*a, *b]):
            raise ValueError("provide an explicit predeclared task set for mismatched coverage")
    if set(keys) - set(population):
        raise ValueError("comparison contains unknown tasks")
    result = paired(keys, a, b)
    result["dataset_repo"] = one["dataset_repo"]
    result["dataset_revision"] = one["dataset_revision"]
    result["differences"] = [k for k in SINGLE_FIELDS if one[k] != two[k]]
    result["population_hash"] = digest(json.dumps(sorted(keys)).encode())
    return result


def points(population, runs, metric):
    """Plot only complete matched populations. Exclude unknown usage or currencies."""
    items = []
    for label, run in runs.items():
        ids = sorted(index(run, population))
        if any(score(r) is None or value(r, metric) is None for r in run):
            continue
        if metric in {"tokens", "estimated_worker_usd"} and any(
            r.get("missing_usage_bound") for r in run
        ):
            continue
        sample = run[0]
        scores = [score(r) for r in run]
        basis = [
            metric,
            sample["judge_model"],
            sample["dataset_revision"],
            sample["kit_sha"],
            sample["concurrency"],
        ]
        if metric == "estimated_worker_usd":
            if len({r["cost_basis"] for r in run}) != 1:
                continue
            basis.append(sample["cost_basis"])
        stamp = digest(json.dumps(ids).encode())[:16]
        point = {
            "id": label,
            "basis": basis,
            "population": stamp,
            "n": len(ids),
            "arm": sample["arm"],
            "model": sample["worker_model"],
            "judge": sample["judge_model"],
            "cost": fmean(value(r, metric) for r in run),
            "score": fmean(scores),
            "interval": bootstrap(scores),
            "time_cap_s": sample["time_cap_s"],
            "token_cap": sample["token_cap"],
        }
        items.append(point)
    return frontier(items)


def display(v):
    if v is None:
        return "—"
    return f"{v:.5g}" if isinstance(v, float) else str(v).replace("|", "/").replace("\n", " ")


def aggregates(population, rows, chosen):
    all_runs = groups(rows)
    if set(chosen) - set(all_runs):
        raise ValueError("requested run unavailable")
    if all_runs and not chosen:
        raise ValueError("select one or more official runs for this report")
    selected = {label: all_runs[label] for label in chosen}
    report = {
        "source": "official evaluator records only",
        "roster": len(population),
        "runs": {},
        "points": {},
        "control_comparisons": [],
    }
    if not selected:
        report["empty"] = summarize(population, [])
    for name, run in selected.items():
        report["runs"][name] = {
            **{k: run[0][k] for k in SINGLE_FIELDS},
            **summarize(population, run),
            "cost_basis": sorted({r["cost_basis"] for r in run}),
        }
    for metric in ("estimated_worker_usd", "tokens", "requests"):
        report["points"][metric] = points(population, selected, metric)
    for name in list(selected)[1:]:
        try:
            pair = contrast(population, rows, [chosen[0]], [name])
        except ValueError:
            continue
        for view in ("inclusive", "both_measured"):
            pair[view].pop("deltas")
            pair[view]["regressions"] = len(pair[view]["regressions"])
        pair["lost_exports"] = len(pair["lost_exports"])
        report["control_comparisons"].append({"left": chosen[0], "right": name, **pair})
    return report


def table(data):
    lines = [
        "# Development coverage",
        "",
        "Only imported generation trials appear here. A dash means unknown.",
        "",
        "| Run | Arm | Worker | Judge | Attempted | Measured | Usable | Zero-filled mean | Measured mean | Mean worker USD | Mean judge USD | Mean calls | Mean tokens | Mean agent s |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, r in (data["runs"] or {"No run": data.get("empty")}).items():
        stats = r["metrics"]
        row = [
            name,
            r.get("arm"),
            r.get("worker_model"),
            r.get("judge_model"),
            *[f"{r[k]}/{r['total']}" for k in ("attempted", "measured", "usable_exports")],
            r["zero_filled_mean"],
            r["measured_only_mean"],
        ]
        row += [
            stats[k]["mean"] if stats[k]["known"] == r["attempted"] else None
            for k in ("estimated_worker_usd", "judge_usd", "requests", "tokens", "wall_s")
        ]
        lines.append("| " + " | ".join(map(display, row)) + " |")
    lines += [
        "",
        "Missing tasks contribute zero to the whole-set mean when a run exists. No-run means are unavailable.",
        "Costs are estimates for observed worker usage where priced. Judge cost is separate. Agent time excludes image setup and judging.",
    ]
    if not data["runs"]:
        lines += [
            "",
            "No official attempt was recorded. Score, compute, efficiency, cross-model and paired effects remain unmeasured.",
        ]
    for name, run in data["runs"].items():
        lines += [
            "",
            f"## {name}",
            "",
            f"Dataset `{run['dataset_repo']}` at `{run['dataset_revision']}`",
            "",
            f"{run['unmeasured_attempts']} attempted without a measurement, {run['unattempted']} unattempted.",
            "Primary outcomes by count",
            "",
            *[f"- {k} · {v}" for k, v in run["primary_failure"].items() if v],
            "",
            "Worker cost basis · " + ", ".join(run["cost_basis"]),
        ]
        stats = run["metrics"]
        lines += [
            "",
            f"Measured zeros {run['zero_scores']} · Full credit {run['full_credit']} · Partial credit {run['partial_credit']}",
            f"Attempted without usable export {run['attempted'] - run['usable_exports']}. An export gap alone cannot diagnose its cause.",
            f"Median time to first verified file {display(stats['first_valid_s']['median'])} s across {stats['first_valid_s']['known']} observations.",
            "",
            "| Observed event | Affected tasks | Known | Fraction of known |",
            "|---|---:|---:|---:|",
        ]
        for key in (
            "check_failures",
            "unknown_checks",
            "repair_count",
            "rollback_count",
            "truncations",
            "timeouts",
        ):
            s = stats[key]
            lines.append(
                f"| {key.replace('_', ' ')} | {display(s['affected_attempts'])} | {s['known']} | {display(s['rate_observed'])} |"
            )
    for comparison in data["control_comparisons"]:
        lines += ["", f"## {comparison['right']} minus {comparison['left']}", ""]
        for k in ("inclusive", "both_measured"):
            p = comparison[k]
            interval = p["interval"]
            ci = (
                f"95% paired bootstrap [{display(interval['low'])}, {display(interval['high'])}]."
                if interval
                else "Exploratory, fewer than ten matched tasks."
            )
            lines.append(
                f"- {k.replace('_', ' ')} · n = {p['n']}, mean {display(p['mean'])}, median {display(p['median'])}, W/T/L {p['wins']}/{p['ties']}/{p['losses']}. {ci}"
            )
        lines += [
            "",
            f"Lost exports {comparison['lost_exports']}. Configuration differences include {', '.join(comparison['differences']) or 'none'}.",
            "",
            "| Paired quantity | Known pairs | Mean change |",
            "|---|---:|---:|",
        ]
        for key in (
            "estimated_worker_usd",
            "judge_usd",
            "tokens",
            "requests",
            "wall_s",
            "first_valid_s",
            "tool_calls",
            "rollback_count",
        ):
            metric = comparison["metrics"][key]
            lines.append(
                f"| {key.replace('_', ' ')} | {metric['n']} | {display(metric['mean_delta'])} |"
            )
    return "\n".join(lines) + "\n"


def write(directory: Path, data):
    directory = private_path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in (
        ("summary.json", json.dumps(data, indent=2, allow_nan=False) + "\n"),
        ("comparison.md", table(data)),
    ):
        path = private_path(directory / name)
        path.write_text(text, encoding="utf8", newline="\n")
