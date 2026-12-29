"""Fixed vs adaptive source-check stress with explicit artificial budgets.

Use only saved synthetic facts. No assumption that the stress regimes reflect PLE.
"""

import hashlib
import json
import random
from datetime import UTC, datetime
from pathlib import Path

from axiom.checks import State
from axiom.checks.sources import read_primary, verify_source
from axiom.control import Action, Scheduler
from axiom.evidence import Quantity, number

from .audit import ROOT as repo
from .audit import head, is_clean, private_path


def trial(seed, regime, cap, adaptive):
    rng = random.Random(seed)
    candidates = []
    facts = {}
    for i in range(12):
        k = f"d{i:02}"
        noisy = i < 6
        quality = 0.35 if noisy else 0.99
        risk = Action.risk(noisy, False, quality, 0.7)
        d = i % 3 + 1
        a = Action(k, "reading", tuple(f"report-{n}" for n in range(d)), risk, 0.8, 1)
        candidates.append(a)
        bad = noisy if regime == "aligned" else not noisy if regime == "reversed" else i % 2 == 0
        raw = f"status: approved\nlevel: {10 + i} m\n".encode()
        observed = Quantity(k, number(10 + i - int(bad)), "m", "m")
        facts[k] = (raw, observed, bad)
    rng.shuffle(candidates)
    plan = Scheduler(adaptive, family_cap=12)
    found = 0
    alarms = 0
    for j in range(cap):
        action = plan.choose(candidates, cap - j, 1)
        if not action:
            break
        raw, estimate, bad = facts[action.key]
        reading = read_primary(raw, {"path": action.key + ".txt", "field": "level"})
        check, _ = verify_source(estimate, [reading], action.outputs)
        if check.state == State.FAIL:
            if bad:
                found += 1
            else:
                alarms += 1
        plan.observe(action, 1.0)
        candidates.remove(action)
    return {"found": found, "alarms": alarms, "tested": len(plan.log)}


def stress(out: Path):
    if not is_clean(repo):
        raise ValueError("commit the reviewed changes before registering a run")
    d = private_path(out)
    d.mkdir(exist_ok=False, parents=True)
    design = dict(
        scope="synthetic action count experiment only",
        armed=datetime.now(UTC).isoformat(),
        sha=head(repo),
        script=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        seeds=list(range(112, 152)),
        caps=[3, 6, 12],
        regimes=["aligned", "unrelated", "reversed"],
        budget="equal unit cost per reread. 12 inputs per case, 6 independently detectable off-by-one errors. Confidence signal either correct, unrelated or reversed. Compare both policies on identical shuffles. No network or model.",
    )
    (d / "design.json").write_text(json.dumps(design, indent=2))
    summary = []
    with (d / "trials.jsonl").open("x") as f:
        for regime in design["regimes"]:
            for cap in design["caps"]:
                rows = []
                for seed in design["seeds"]:
                    p = {
                        k: trial(seed, regime, cap, adaptive)
                        for k, adaptive in [("C", False), ("D", True)]
                    }
                    f.write(json.dumps(dict(p, seed=seed, regime=regime, cap=cap)) + "\n")
                    rows.append(p)
                summary.append(
                    dict(
                        regime=regime,
                        cap=cap,
                        total_faults=6 * len(rows),
                        false_alarms=sum(r[a]["alarms"] for r in rows for a in ["C", "D"]),
                        **{a: sum(r[a]["found"] for r in rows) for a in ["C", "D"]},
                    )
                )
    (d / "summary.json").write_text(json.dumps(summary, indent=2))
    print(*summary, sep="\n")
