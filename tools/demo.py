"""Persist an inspectable, purely synthetic before/after example outside the harness."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path, PurePosixPath

from tests.fixtures import beam
from tests.memory import project

from .audit import digest, private_path
from .experiment import actual


async def generate(dest: Path):
    dest = private_path(dest)
    if dest.exists():
        raise ValueError("select a new directory for synthetic output")
    files, instruction, plan = beam()
    p, store = project(files, instruction, "E")
    p.plan(**plan)
    await p.first_save()
    first = dict(p.saved)
    await p.audit()
    after = dict(p.saved)
    if not (
        actual(first, 6, 8)
        and actual(after, 6.5, 8)
        and p.repairs == 1
        and first["/app/unrelated.txt"] == after["/app/unrelated.txt"]
        and all(store.files[k] == v for k, v in files.items())
    ):
        raise ValueError("synthetic controls failed")
    dest.mkdir(parents=True, exist_ok=False)
    hashes = {}
    for directory, contents in [("inputs", files), ("before", first), ("after", after)]:
        (dest / directory).mkdir()
        saved = {}
        for path, raw in sorted(contents.items()):
            local = dest / directory / PurePosixPath(path).name
            local.write_bytes(raw)
            saved[path] = local.read_bytes()
            hashes[local.relative_to(dest).as_posix()] = digest(saved[path])
        if saved != contents:
            raise ValueError("failed local read-back")
    report = {
        "scope": "Illustrative synthetic exercise only. No model, professional review, PLE task or grade.",
        "instruction": instruction,
        "policy": "E",
        "summary": p.report(),
        "initial": [c.public() for c in p.initial],
        "after": [c.public() for c in p.checks],
        "graph": p.graph.trace(),
        "records": {k: asdict(v) for k, v in p.graph.nodes.items()},
        "scheduler": p.schedule.log,
        "first_protected_s": p.budget.first_valid,
        "transaction_states": [entry["status"] for entry in p.tx.journal],
        "sha256": hashes,
    }
    (dest / "trace.json").write_text(
        json.dumps(report, indent=2, default=str, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (dest / "README.md").write_text(
        """# Illustrative example only

A uniformly loaded simply supported beam is used to exercise the software. This is synthetic input. No real project, competition run, rating, professional approval or model inference is involved.

Open the workbooks and memos in before and after. The first schedule, calculation and memo agree on 6 m, a 48 kN load and two 24 kN reactions. They balance. The issue marked approved in inputs/a.csv explicitly supersedes the row in inputs/z.csv. Its 6500 mm converts to 6.5 m. At 8 kN/m, that means a 52 kN load and two 26 kN reactions. Both equilibrium checks remain satisfied. The independent revision read makes the difference.

The trace includes source locators, quantities, derivations, both rounds of checks, scheduling decisions, transaction outcomes and fingerprints. The unrelated area note remains identical. Never use these files as competition exports.
""",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "scope": report["scope"],
        "corrected": p.changed,
        "unrelated_unchanged": True,
        "reopened": len(hashes),
        "trace": "trace.json",
    }
