"""Offline-first entry point for operators. All data and diagnostics stay outside the entry."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from . import audit, pilot, provenance, records, report

WORK = audit.ROOT.parent / "work"


def arguments():
    top = argparse.ArgumentParser(description=__doc__)
    cmds = top.add_subparsers(dest="command", required=True)
    for name, description in [
        ("doctor", "Check prerequisites without contacting any service"),
        ("contract", "Exercise the configured deployment through a scripted local transport"),
        ("test", "Run all offline unit, fault and integration tests"),
        ("synthetic", "Run the real entry point with a local scripted model and evaluator"),
        ("experiment", "Register and run matched synthetic trials"),
        ("transfer", "Test fixed versus selective repair on four artificial engineering families"),
        ("demo", "Save the synthetic before and after files with their evidence trace"),
        ("stress", "Compare deterministic schedulers at matched read budgets"),
        ("pilot", "Show official launch blockers or run explicitly with a gated local worker"),
        ("ingest", "Import a real generation trial into the private ledger"),
        ("compare", "Compare two predeclared sets of recorded generation trials"),
        ("report", "Regenerate aggregate development coverage, summary and table"),
        ("figures", "Draw the gallery from official aggregates or show missing coverage"),
        ("release-check", "Audit committed blobs, provenance and recorded kit stages"),
    ]:
        p = cmds.add_parser(name, help=description)
        if name in {
            "doctor",
            "contract",
            "pilot",
            "ingest",
            "report",
            "compare",
            "release-check",
            "figures",
        }:
            p.add_argument("--kit", type=Path, default=audit.DEFAULT_KIT)
        if name in {"ingest", "compare", "report", "release-check", "figures"}:
            p.add_argument("--ledger", type=Path, default=WORK / "experiments.jsonl")
        if name == "doctor":
            p.add_argument("--offline", action="store_true")
        if name in {"test", "synthetic"}:
            p.add_argument("--junit", type=Path)
        if name in {
            "experiment",
            "stress",
            "pilot",
            "report",
            "compare",
            "demo",
            "transfer",
            "figures",
        }:
            p.add_argument(
                "--output",
                type=Path,
                required=name in {"experiment", "stress", "demo", "transfer", "figures"},
                default=WORK / "report" if name == "report" else None,
            )
        if name == "experiment":
            p.add_argument("--arms", nargs="+", choices=list("BCDE"), default=list("BCDE"))
        if name == "transfer":
            p.add_argument("--seed", type=int, default=610003)
        if name == "pilot":
            p.add_argument("--entry", type=Path, default=audit.ROOT)
            p.add_argument("--split", type=Path, default=WORK / "pilots.json")
            p.add_argument("--selection", choices=["first", "pilot", "frozen"], default="first")
            p.add_argument(
                "--expect-dataset-revision",
                help="Check the full dataset commit in results.json. The kit still selects the revision.",
            )
            p.add_argument("--url")
            p.add_argument("--env-file", type=Path)
            p.add_argument("--arm", choices=["A", "A-custom", *list("BCDE")])
            p.add_argument("--repeat", type=int, default=1)
            p.add_argument("--check-first", action="store_true")
            p.add_argument("--freeze-confirmed", action="store_true")
            p.add_argument("--no-export", action="store_true")
            p.add_argument("--run-local", action="store_true")
        if name == "ingest":
            p.add_argument("run", type=Path)
            p.add_argument("--design", type=Path)
        if name == "compare":
            p.add_argument("--control", nargs="+", required=True)
            p.add_argument("--candidate", nargs="+", required=True)
            p.add_argument("--population", type=Path, help="JSON list of predeclared public task IDs")
        if name == "release-check":
            p.add_argument("--source-only", action="store_true")
            p.add_argument("--check", type=Path, help="private kit check.json")
        if name in {"report", "release-check", "figures"}:
            p.add_argument("--runs", nargs="+", default=[])
    return top.parse_args()


def print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def execute(args):
    cmd = args.command
    if cmd == "demo":
        from .demo import generate

        print_json(asyncio.run(generate(args.output)))
        return 0
    if cmd == "transfer":
        from .transfer import run

        return asyncio.run(run(args.seed, args.output))
    if cmd == "contract":
        from .contract import check

        print_json(asyncio.run(check(args.kit)))
        return 0
    if cmd == "doctor":
        data = audit.doctor(args.kit, live=not args.offline)
        print_json(data)
        return 2 if any(c["status"] == "BLOCKED" for c in data["checks"]) else 0
    if cmd in {"test", "synthetic"}:
        program = [sys.executable, "-m", "pytest", "-q", "--tb=short"]
        if cmd == "synthetic":
            program += ["tests/test_wire.py", "tests/test_slice.py", "tests/test_mutations.py"]
        if args.junit:
            program += ["--junitxml", str(audit.private_path(args.junit))]
        return subprocess.run(program, cwd=audit.ROOT, check=False).returncode
    if cmd == "experiment":
        from .experiment import measure, register

        dest = audit.private_path(args.output)
        design = register(dest, args.arms)
        asyncio.run(measure(dest, design))
        return 0
    if cmd == "stress":
        from .stress import stress

        stress(args.output)
        return 0
    if cmd == "pilot":
        code, report_data = pilot.launch(args)
        print_json(report_data)
        return code
    if cmd == "ingest":
        design = args.design or args.run.with_name(args.run.name + ".design.json")
        items = records.official_records(args.kit, args.run, records.read_json(design))
        records.append(args.ledger, items)
        print_json(
            {"imported": len(items), "verified_run_exports": sum(r["usable_output"] for r in items)}
        )
        return 0
    rows = [] if cmd == "release-check" and args.source_only else records.ledger_rows(args.ledger)
    if cmd == "compare":
        keys = records.read_json(args.population) if args.population else None
        diff = report.contrast(audit.roster(args.kit), rows, args.control, args.candidate, keys)
        if args.output:
            with audit.private_path(args.output).open("x", encoding="utf8") as f:
                json.dump(diff, f, allow_nan=False, indent=2)
        else:
            print_json(diff)
        return 0
    if cmd in {"report", "figures"}:
        data = report.aggregates(audit.roster(args.kit), rows, args.runs)
        if cmd == "figures":
            from .figures import gallery

            print_json(gallery(args.output, data))
            return 0
        report.write(args.output, data)
        print(report.table(data))
        return 0
    if cmd == "release-check":
        info, exports = audit.committed(args.kit)
        blocking = list(info["source_problems"])
        if not args.source_only:
            blocking += info["artifact_problems"]
            origins = [r for r in rows if r["run_id"] in args.runs]
            if not args.check:
                blocking.append("no recorded Linux kit check with model, smoke, MCP and cancel")
            else:
                check = records.read_json(args.check)
                info["stages"] = pilot.stage_audit(check)
                if not info["stages"]["complete"]:
                    blocking.append("one or more kit stages incomplete")
                proof = args.check.with_name("verification.json")
                if not proof.is_file():
                    blocking.append("missing verification.json from the checked development checkout")
                else:
                    blocking.extend(
                        provenance.release_errors(
                            check,
                            records.read_json(proof),
                            info,
                            origins,
                            audit.digest(args.check.read_bytes()),
                        )
                    )
            if not origins or set(args.runs) != {r["run_id"] for r in origins}:
                blocking.append("identify actual generating runs and verify the configuration delta")
            blocking += audit.origin_errors(exports, origins)
        print_json(
            {
                **info,
                "requested": "source" if args.source_only else "release review",
                "blocking": blocking,
                "passed_requested_checks": not blocking,
            }
        )
        return 2 if blocking else 0
    raise ValueError("unknown command")


def main():
    args = arguments()
    try:
        return execute(args)
    except (OSError, ValueError, TypeError, ImportError, KeyError, subprocess.SubprocessError) as exc:
        # Never forward raw process stderr, provider responses, environment files or trial logs.
        if isinstance(exc, FileNotFoundError):
            message = "required file or program is missing, check input paths and doctor"
        elif type(exc) is ValueError:
            message = str(exc)[:240]
        else:
            message = type(exc).__name__ + " while checking prerequisites or input schema"
        print("BLOCKED · " + message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
