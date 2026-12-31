"""Identify the official Hub source independently of its planned revision."""

from __future__ import annotations

import re

REPO = "google/physical-engineerings-last-exam"


def revision(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{40}", value) or value == "0" * 40:
        raise ValueError("need the full observed dataset commit")
    return value


def observed(result: dict, design: dict) -> str:
    """A local path or an intended revision cannot establish the actual input."""
    if "tasks_dir" in result:
        raise ValueError("local task paths require separate verification before a Hub comparison")
    if result.get("tasks_repo") != REPO or design.get("dataset_repo", REPO) != REPO:
        raise ValueError("unexpected dataset repository")
    actual = revision(result.get("tasks_revision"))
    expected = design.get("dataset_revision")
    if expected is not None and actual != revision(expected):
        raise ValueError("dataset changed since design, retain the run separately")
    return actual


def recorded(row: dict) -> str:
    if row.get("dataset_repo") != REPO:
        raise ValueError("missing or unexpected dataset source, check the original run")
    return revision(row.get("dataset_revision"))


def check_runs(rows: list[dict]) -> None:
    """Different runs can coexist in a ledger. Each run has a single commit."""
    seen = {}
    for row in rows:
        actual = recorded(row)
        if seen.setdefault(row["run_id"], actual) != actual:
            raise ValueError("mixed dataset revisions within run")
