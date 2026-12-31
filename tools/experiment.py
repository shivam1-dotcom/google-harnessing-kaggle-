"""Pre-registered simulated loopback trials. Neither grades nor exports PLE tasks."""

import csv
import hashlib
import io
import json
import random
import re
import statistics
from datetime import UTC, datetime
from pathlib import Path

from openpyxl import load_workbook

from tests.fixtures import beam
from tests.simulator import Evaluator, Model, call, server

from .audit import ROOT as repo
from .audit import head, is_clean, private_path


def digest(x):
    return hashlib.sha256(x).hexdigest()


def cases():
    rng = random.Random(20261229)
    for n, category in enumerate(
        ["stale"] * 6
        + ["clean"] * 4
        + ["ambiguous", "missing", "duplicate", "copied", "frame", "draft"]
    ):
        old = rng.randint(5, 17) / 2
        span = old + rng.choice([0.5, 1, 1.5, 2])
        load = rng.randint(2, 16)
        clean = category in {"clean", "copied"}
        files, text, plan = beam(
            old=old,
            span=span,
            load=load,
            clean=clean,
            metric=n % 2 == 0,
            ambiguous=category == "ambiguous",
        )
        locs = plan["inputs"][0]["sources"]
        rng.shuffle(locs)
        if category == "missing":
            del files["/app/a.csv"]
        if category == "duplicate":
            files["/app/a.csv"] += files["/app/a.csv"].splitlines(True)[1]
        if category == "copied":
            files["/app/copy.csv"] = files["/app/a.csv"]
            locs.append({**locs[-1], "path": "copy.csv"})
        if category == "frame":
            plan["inputs"][0]["frame"] = "local"
            for key, frame in [("/app/a.csv", "other"), ("/app/z.csv", "local")]:
                header, data = files[key].decode().strip().splitlines()
                files[key] = (header + ",frame\n" + data + "," + frame + "\n").encode()
        if category == "draft":
            files["/app/a.csv"] = files["/app/a.csv"].replace(b"approved", b"draft")
        files["/app/extra.csv"] = b"name,value,unit\nnoise,999,m\n"
        if n % 2:
            files = dict(reversed(list(files.items())))
        yield dict(
            id=f"sample-{n:02}",
            category=category,
            old=old,
            span=span,
            load=load,
            instruction=text,
            files=files,
            plan=plan,
            clean=clean,
        )


def actual(files, span, load):
    # Independent oracle: direct workbook reader, csv reader, targeted memo regex.
    try:
        total = span * load
        wb = load_workbook(io.BytesIO(files["/app/schedule.xlsx"]), read_only=True, data_only=True)
        try:
            if wb.sheetnames != ["Loads"]:
                return False
            r = list(wb["Loads"].values)
            if r[0] != ("ID", "Span (m)", "Total (kN)", "Left (kN)", "Right (kN)") or r[1] != (
                "S1",
                span,
                total,
                total * 0.5,
                total * 0.5,
            ):
                return False
        finally:
            wb.close()
        schedule = list(csv.reader(io.StringIO(files["/app/calculation.csv"].decode())))
        if schedule[0] != ["span_m", "line_kN_per_m", "total_kN", "left_kN", "right_kN"] or list(
            map(float, schedule[1])
        ) != [span, load, total, total / 2, total / 2]:
            return False
        values = re.findall(r"([\d.]+) (m|kN)\b", files["/app/memo.md"].decode())
        return [(float(v), u) for v, u in values] == [
            (span, "m"),
            (total, "kN"),
            (total / 2, "kN"),
            (total / 2, "kN"),
        ]
    except (KeyError, ValueError, IndexError, OSError):
        return False


def register(out, arms):
    out = private_path(out)
    sha = head(repo)
    if not is_clean(repo):
        raise ValueError("commit the reviewed changes before registering a run")
    if not arms or len(set(arms)) != len(arms) or set(arms) - set("BCDE"):
        raise ValueError("expected unique arm labels B to E")
    case_list = list(cases())
    manifest = dict(
        kind="synthetic only",
        utc=datetime.now(UTC).isoformat(),
        source=sha,
        kit=None,
        config_sha256=digest((repo / "submission.yaml").read_bytes()),
        script_sha256=digest(Path(__file__).read_bytes()),
        arms=arms,
        case_sha256=digest(json.dumps(case_list, sort_keys=True, default=bytes.hex).encode()),
        cases=[(c["id"], c["category"]) for c in case_list],
        worker="scripted HTTP, test-deployment",
        judge=None,
        time_cap_s=60,
        token_cap=200000,
        effort_requested="xhigh",
        repeat=1,
        concurrency=1,
        max_retries=3,
        seed=20261229,
        spend=0,
        outcomes="Oracle agreement, repairs, clean regressions, abstention, unchanged unrelated bytes, regenerated files, latency. Matched initial drafts. Scripted generic review returns no new evidence. No inference or grading.",
    )
    out.mkdir(exist_ok=False, parents=True)
    (out / "design.json").write_text(json.dumps(manifest, indent=2))
    return manifest


async def measure(out, design):
    rows = []
    for arm in design["arms"]:
        async with Model([]) as model, server(model, arm) as url:
            for c in cases():
                model.seen.clear()
                model.script = [
                    [call("read_file", {"path": "z.csv"}, "first")],
                    [call("linked_outputs", c["plan"], "compose")],
                    "Draft completed.",
                ]
                if arm == "B" or c["category"] not in ("stale", "clean", "copied"):
                    model.script += ["Review found no additional evidence."]
                ev = Evaluator(c["files"], c["instruction"], model)
                started = datetime.now(UTC).isoformat()
                final = await ev.run(url)
                log = next(
                    (log_entry for log_entry in ev.logs if log_entry.get("event") == "usage_summary"),
                    {},
                )
                scan = next(
                    (log_entry for log_entry in ev.logs if log_entry.get("event") == "source_audit"), {}
                )
                first = {p: b for i, p, b in ev.memory.promoted if i == 1}
                after = ev.memory.files
                first_span = c["span"] if c["clean"] else c["old"]
                unchanged = (
                    all(after.get(k) == v for k, v in c["files"].items())
                    and after.get("/app/unrelated.txt")
                    == first.get("/app/unrelated.txt")
                    == b"Area 10 m2.\n"
                )
                unknown = c["category"] != "stale" and not c["clean"]
                a = actual(after, c["span"], c["load"]) if not unknown else None
                b = actual(first, first_span, c["load"])
                row = dict(
                    kind="synthetic",
                    run=out.name,
                    utc=started,
                    revision=design["source"],
                    arm=arm,
                    case=c["id"],
                    category=c["category"],
                    first_consistent=b,
                    final_oracle=a,
                    preserved=unchanged,
                    clean=c["clean"],
                    new_harm=(c["clean"] and not a) or not unchanged,
                    flagged=bool(scan.get("failed")),
                    unresolved="UNKNOWN" in final,
                    abstained=(not scan.get("repaired") and "UNKNOWN" in final) if unknown else None,
                    corrected_after_readback=(bool(a) and b) if c["category"] == "stale" else None,
                    calls=len(model.seen),
                    controller=log,
                    rerenders=scan.get("regenerated", 0),
                    wall_s=ev.wall,
                    frames=len(ev.frames),
                )
                rows.append(row)
                with (out / "trials.jsonl").open("a", encoding="utf8") as f:
                    f.write(json.dumps(row) + "\n")
    report = {}
    for a in design["arms"]:
        group = [r for r in rows if r["arm"] == a]
        report[a] = {
            "n": len(group),
            "consistent_initial": sum(r["first_consistent"] for r in group),
            "stale": sum(r["category"] == "stale" for r in group),
            "detected_stale": sum(r["flagged"] and r["category"] == "stale" for r in group),
            "corrected_readback": sum(bool(r["corrected_after_readback"]) for r in group),
            "clean": sum(r["clean"] for r in group),
            "clean_alarms": sum(r["clean"] and r["flagged"] for r in group),
            "uncertain": sum(r["abstained"] is not None for r in group),
            "explicit_abstentions": sum(bool(r["abstained"]) for r in group),
            "harmful": sum(r["new_harm"] for r in group),
            "retained": sum(r["preserved"] for r in group),
            "regenerated": sum(r["rerenders"] for r in group),
            "scripted_calls": sum(r["calls"] for r in group),
            "median_s": statistics.median(r["wall_s"] for r in group),
            "median_first_s": statistics.median(
                r["controller"]["first_file_s"]
                for r in group
                if r["controller"].get("first_file_s") is not None
            ),
            "median_frames": statistics.median(r["frames"] for r in group),
        }
    (out / "summary.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    errors = [
        (r["arm"], r["case"], r["category"])
        for r in rows
        if not r["first_consistent"]
        or r["new_harm"]
        or not r["preserved"]
        or (r["clean"] and r["flagged"])
        or (r["arm"] != "B" and (r["corrected_after_readback"] is False or r["abstained"] is False))
    ]
    if errors:
        raise ValueError(f"failed synthetic checks {errors}")
    return report
