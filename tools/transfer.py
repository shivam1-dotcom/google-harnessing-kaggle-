"""Synthetic design-transfer study. No dataset or model. No official metrics."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import statistics
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from tests.memory import project

from .audit import ROOT as repo
from .audit import head, is_clean, private_path

FAMILIES = {
    "structural": (
        "pressure",
        "kPa",
        "Pa",
        [("area", "m2", 3)],
        "force",
        "kN",
        "pressure*area",
        lambda x: 3 * x,
    ),
    "civil": (
        "depth",
        "m",
        "mm",
        [("length", "m", 11), ("width", "m", 7)],
        "volume",
        "m3",
        "length*depth*width",
        lambda x: 77 * x,
    ),
    "electrical": (
        "amps",
        "A",
        "mA",
        [("resistance", "ohm", 2)],
        "drop",
        "V",
        "amps*resistance",
        lambda x: 2 * x,
    ),
    "mechanical": (
        "flow",
        "kg/s",
        "g/s",
        [("cp", "kJ/kg/K", 4), ("delta", "K", 8)],
        "heat",
        "kW",
        "flow*cp*delta",
        lambda x: 32 * x,
    ),
}
SCENARIOS = ["stale", "clean", "ambiguous", "omitted", "mapped", "duplicate", "irrelevant"]


def cases(seed):
    rng = random.Random(seed)
    rows = []
    for family, (name, unit, scaled, other, out, out_unit, expression, oracle) in FAMILIES.items():
        for scenario in SCENARIOS:
            for draw in range(2):
                old = rng.randint(1, 25)
                new = old + rng.randint(1, 6)
                key = "sect" + str(rng.randint(1, 5000))
                prior = "issue" + str(rng.randrange(100, 200)) + ".csv"
                current = "issue" + str(rng.randrange(300, 400)) + ".csv"
                if draw:
                    prior, current = current, prior
                header = "asset,measure,unit,revision,status,supersedes\n"
                active = scenario == "ambiguous"
                mapped = scenario == "mapped" or (draw and scenario != "clean")
                issued = f"{key},{new * 1000 if mapped else new},{scaled if mapped else unit},Q,approved,{'' if active else 'J'}\n"
                files = {
                    "/app/" + prior: (
                        header + f"{key},{old},{unit},J,{'approved' if active else 'superseded'},\n"
                    ).encode(),
                    "/app/" + current: (
                        header + issued * (2 if scenario == "duplicate" else 1)
                    ).encode(),
                }
                if scenario == "irrelevant":
                    files["/app/zz.csv"] = (header + f"other,890,{unit},X,approved,Q\n").encode()
                initial = new if scenario == "clean" else old
                locs = [dict(path=p, field="measure", match={"asset": key}) for p in [prior, current]]
                if scenario == "omitted":
                    locs = locs[:1]
                rng.shuffle(locs)
                inputs = [dict(key=name, unit=unit, value=initial, sources=locs)]
                for k, u, v in [*other, ("datum", "m", 5)]:
                    files[f"/app/{k}.txt"] = f"status: current\n{k}: {v} {u}\n".encode()
                    inputs.append(
                        dict(key=k, unit=u, value=v, sources=[dict(path=k + ".txt", field=k)])
                    )
                calculations = [
                    dict(key=out, unit=out_unit, expression=expression),
                    dict(key="control", unit="m", expression="datum+datum"),
                ]
                # Additional disconnected branches make recomputation unnecessary.
                outputs = [
                    dict(
                        path="schedule.xlsx",
                        sheet="Schedule",
                        rows=[["Asset", "Result", "Unit"], [key, "{{" + out + "}}", out_unit]],
                    ),
                    dict(
                        path="register.csv",
                        rows=[["Asset", "Result", "Unit"], [key, "{{" + out + "}}", out_unit]],
                    ),
                    dict(path="findings.txt", text=out + ": {{" + out + "}} " + out_unit),
                ]
                for ix in range(1, 4):
                    outputs.append(
                        dict(path=f"note-{ix}.md", text=f"Unrelated {ix} · datum " + "{{control}} m")
                    )
                outputs.append(
                    dict(
                        path="other.xlsx", sheet="Other", rows=[["Datum", "Unit"], ["{{control}}", "m"]]
                    )
                )
                if draw:
                    outputs.reverse()
                names = list(files)
                rng.shuffle(names)
                instruction = (
                    "Read "
                    + ", ".join(names)
                    + ". Use explicit approval and supersession. Save "
                    + ", ".join(x["path"] for x in outputs)
                    + "."
                )
                rows.append(
                    dict(
                        family=family,
                        scenario=scenario,
                        draw=draw,
                        source=key,
                        unit=out_unit,
                        old_value=oracle(initial),
                        expected=oracle(new),
                        output=out,
                        files=files,
                        instruction=instruction,
                        plan=dict(inputs=inputs, calculations=calculations, outputs=outputs),
                    )
                )
    rng.shuffle(rows)
    return rows


def reopen(files, case):
    book = load_workbook(io.BytesIO(files["/app/schedule.xlsx"]), data_only=True, read_only=True)
    try:
        key, num, unit = list(book["Schedule"].values)[1]
        assert key == case["source"] and unit == case["unit"]
        csv_row = list(csv.reader(io.StringIO(files["/app/register.csv"].decode())))[1]
        memo = files["/app/findings.txt"].decode().strip()
        assert csv_row == [key, str(num), unit]
        assert memo == case["output"] + ": " + str(num) + " " + unit
        check = load_workbook(io.BytesIO(files["/app/other.xlsx"]), read_only=True, data_only=True)
        try:
            assert list(check["Other"].values)[1] == (10, "m")
        finally:
            check.close()
        return Decimal(str(num))
    finally:
        book.close()


async def one(case, arm):
    p, mem = project(case["files"], case["instruction"], arm)
    start = time.perf_counter()
    p.plan(**case["plan"])
    await p.first_save()
    initial = reopen(mem.files, case)
    assert initial == case["old_value"]
    protected = {
        k: v
        for k, v in mem.files.items()
        if "/app/note-" in k or k.endswith("other.xlsx") or k in case["files"]
    }
    audit_start = time.perf_counter()
    await p.audit()
    wall = time.perf_counter() - audit_start
    actual = reopen(mem.files, case)
    protected_ok = all(mem.files[k] == v for k, v in protected.items())
    ambiguous = case["scenario"] in {"ambiguous", "duplicate"}
    clean = case["scenario"] == "clean"
    unknown = any(c.state == "UNKNOWN" for c in p.checks)
    resolved = (
        (unknown and actual == initial and p.repairs == 0)
        if ambiguous
        else (actual == case["expected"] and not unknown)
    )
    return dict(
        arm=arm,
        category=case["scenario"],
        family=case["family"],
        draw=case["draw"],
        stale=not ambiguous and not clean,
        clean=clean,
        ambiguous=ambiguous,
        not_changed=initial == actual,
        harm=(clean or ambiguous) and (actual != initial or bool(p.repairs)) or not protected_ok,
        detected=any(c.state == "FAIL" for c in p.initial),
        repaired=bool(p.repairs),
        correct_readback=resolved,
        uncertain=unknown,
        protected=protected_ok,
        audit_ms=wall * 1000,
        session_ms=(time.perf_counter() - start) * 1000,
        regenerated=len(p.regenerated),
        recomputed=len(p.recomputed),
        first_valid_s=p.budget.first_valid,
        requests=len(mem.requests),
    )


def prepare(seed, out):
    if not is_clean(repo):
        raise ValueError("clean revision required")
    out = private_path(out)
    out.mkdir(exist_ok=False, parents=True)
    tests = cases(seed)
    manifest = dict(
        kind="synthetic transfer only",
        utc=datetime.now(UTC).isoformat(),
        source=head(repo),
        arms=["C", "E"],
        seed=seed,
        conditions=SCENARIOS,
        families=list(FAMILIES),
        draws=2,
        case_sha256=hashlib.sha256(
            json.dumps(tests, sort_keys=True, default=bytes.hex).encode()
        ).hexdigest(),
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        config_sha256=hashlib.sha256((repo / "submission.yaml").read_bytes()).hexdigest(),
        order="alternating",
        worker=None,
        judge=None,
        spend=0,
        time_cap_s=60,
        token_cap=200000,
        concurrency=1,
    )
    (out / "design.json").write_text(json.dumps(manifest, indent=2))
    return out, tests


async def run(seed, out):
    out, tests = prepare(seed, out)
    data = []
    with (out / "trials.jsonl").open("x") as f:
        for i, case in enumerate(tests):
            for arm in "CE" if i % 2 == 0 else "EC":
                r = await one(case, arm)
                data.append(r)
                f.write(json.dumps(r) + "\n")
                f.flush()
    summary = {}
    for arm in "CE":
        rows = [r for r in data if r["arm"] == arm]
        summary[arm] = dict(
            n=len(rows),
            total_stale=sum(r["stale"] for r in rows),
            corrected=sum(r["stale"] and r["correct_readback"] and r["repaired"] for r in rows),
            detected=sum(r["stale"] and r["detected"] for r in rows),
            clean=sum(r["clean"] for r in rows),
            clean_alarms=sum(r["clean"] and r["detected"] for r in rows),
            ambiguous=sum(r["ambiguous"] for r in rows),
            abstentions=sum(r["ambiguous"] and r["correct_readback"] for r in rows),
            unresolved_stale=sum(r["stale"] and r["uncertain"] for r in rows),
            harm=sum(r["harm"] for r in rows),
            retained=sum(r["protected"] for r in rows),
            regenerated=sum(r["regenerated"] for r in rows),
            recomputed=sum(r["recomputed"] for r in rows),
            median_audit_ms=statistics.median(r["audit_ms"] for r in rows if r["repaired"]),
            all_reads_writes=sum(r["requests"] for r in rows),
            failures_by_case={
                s: sum(not r["correct_readback"] for r in rows if r["category"] == s) for s in SCENARIOS
            },
        )
    print(json.dumps(summary, indent=2))
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return int(any(r["harm"] or not r["correct_readback"] for r in data))
