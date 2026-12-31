"""Explicit local-only launcher. The default command checks prerequisites without starting services."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import dataset
from .audit import (
    KIT_SHA,
    ROOT,
    digest,
    git,
    head,
    is_clean,
    load_kit,
    private_path,
    roster,
    validate_config,
)
from .provenance import receipt, snapshot
from .records import read_json

MUST_PASS = ("submission.yaml", "files", "build", "model", "listen", "smoke", "mcp", "cancel")


def stage_audit(check):
    stages = check["stages"]
    missing = [
        name
        for name in MUST_PASS
        if not any(s["name"] == name and s["status"] == "pass" for s in stages)
    ]
    issues = [s["name"] for s in stages if s["status"] not in {"pass", "warn"}]
    if check.get("unready", "") not in {"", "artifacts", "own-model"}:
        issues.append("repository not ready")
    if "cancel" not in check.get("requested", []):
        issues.append("cancellation not requested")
    return {
        "complete": not (missing or issues or check["untested"]),
        "missing": missing,
        "failed_or_skipped": issues,
        "warnings": [s["name"] for s in stages if s["status"] == "warn"],
        "untested": check["untested"],
        "kit_ready": check["ready"],
        "kit_reason": check.get("unready", ""),
    }


def local_address(address):
    url = urlsplit(address)
    if (
        url.scheme not in {"http", "https"}
        or url.hostname not in {"localhost", "127.0.0.1"}
        or not url.port
        or url.username is not None
        or url.password is not None
        or url.path.rstrip("/") != "/v1"
        or url.query
        or url.fragment
    ):
        raise ValueError("launcher supports an authenticated local gate at localhost:port/v1 only")
    return address


def private_settings(path, entry):
    private_path(path, entry)
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode) or path.stat().st_mode & 0o077:
        raise ValueError("use a private regular 0600 env file outside the entry")
    keys = set()
    for line in path.read_text(encoding="utf8").splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        name, equal, val = line.partition("=")
        if (
            name not in {"HF_TOKEN", "MODEL_API_KEY"}
            or name in keys
            or not equal
            or not val.strip()
            or "$" in val
            or any(c.isspace() for c in val)
        ):
            raise ValueError(
                "use just HF_TOKEN and MODEL_API_KEY as simple lines in the launcher env file"
            )
        keys.add(name)
    if keys != {"HF_TOKEN", "MODEL_API_KEY"}:
        raise ValueError("missing dataset or self-hosted model setting")


def prepared(kit: Path, entry: Path, split: Path, selection: str):
    public = roster(kit)
    plan = read_json(split)
    pilot = plan["pilot"]
    held = plan["holdout"]
    if not pilot or len(set(pilot + held)) != len(pilot + held) or set(pilot + held) - set(public):
        raise ValueError("invalid predeclared split")
    if plan["max_spend_inr"] != 0 or plan["trials"] != 1:
        raise ValueError("use one trial slot with no additional spending")
    sub = validate_config(kit, entry)
    if selection == "pilot":
        tasks = pilot
    elif selection == "first":
        tasks = pilot[:1]
    elif selection == "frozen":
        tasks = list(public)
    else:
        raise ValueError("invalid run selection")
    blockers = []
    if platform.system() != "Linux":
        blockers.append("Linux and local Docker required")
    if os.environ.get("DOCKER_HOST"):
        blockers.append("remote Docker is unsupported")
    for name in ["uv", "harbor", "docker"]:
        if not shutil.which(name):
            blockers.append("missing " + name)
    if sub.model.provider != "openai-compatible":
        blockers.append("use a separate reviewed self-hosted development checkout")
    if not is_clean(entry):
        blockers.append("commit and review development changes before running")
    return sub, plan, tasks, blockers


def launch(args):
    expected = args.expect_dataset_revision
    if expected is not None:
        dataset.revision(expected)
    kit, entry = args.kit.resolve(), args.entry.resolve()
    sub, plan, tasks, blockers = prepared(kit, entry, args.split, args.selection)
    if not args.run_local:
        blockers.append("planning only, --run-local is reserved for a confirmed no-cost setup")
    if not args.env_file or not args.url or not args.output or not args.arm:
        blockers.append("need --env-file, --url, --output and --arm")
    if blockers:
        return 2, {"scope": "no launch", "selected": len(tasks), "blocked": blockers}
    address = local_address(args.url)
    private_settings(args.env_file, entry)
    envfile = args.env_file.resolve()
    out = private_path(private_path(args.output, entry), ROOT)
    if out.exists() or not re.fullmatch("[a-zA-Z0-9_-]{1,90}", out.name):
        raise ValueError("use a fresh private run directory outside the submission")
    if args.arm in {"B", "C", "D", "E"}:
        if args.arm != sub.env.get("AXIOM_POLICY", "E"):
            raise ValueError("requested arm differs from YAML")
        token_cap = int(sub.env.get("AXIOM_TOKEN_CAP", "2000000"))
        time_cap = int(sub.env.get("AXIOM_TIME_CAP", "21600"))
        if token_cap > plan["token_cap"] or time_cap > plan["time_cap_s"]:
            raise ValueError("use a development checkout with the declared caps")
    else:
        token_cap, time_cap = None, None
    if args.no_export and args.selection in {"first", "frozen"}:
        raise ValueError("keep the first and frozen exports")
    if args.selection == "frozen" and not args.freeze_confirmed:
        raise ValueError("reserve transfer tasks until the reviewed revision is frozen")
    if args.repeat < 1:
        raise ValueError("invalid repeat")
    art, _ = load_kit(kit)
    entries = art.from_ls_tree(git(entry, "ls-tree", "-rlz", "HEAD"))
    tree = art.harness_tree(entries)
    config = (entry / "submission.yaml").read_bytes()
    design = {
        "kind": "generation",
        "utc_started": datetime.now(UTC).isoformat(),
        "run_id": out.name,
        "kit_sha": KIT_SHA,
        "harness_sha": head(entry),
        "tree": tree,
        "entry_name": sub.name,
        "config_digest": digest(config),
        **snapshot(art, entries, config),
        "arm": args.arm,
        "tasks": tasks,
        "worker_model": sub.model.api,
        "judge_model": sub.model.name,
        "dataset_repo": dataset.REPO,
        "dataset_revision": expected,
        "time_cap_s": time_cap,
        "token_cap": token_cap,
        "effort_requested": sub.env.get("REASONING_EFFORT"),
        "concurrency": 1,
        "repeat": args.repeat,
        "max_spend_inr": 0,
        "attempts": plan["attempts"],
        "no_export": args.no_export,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    design_file = out.with_name(out.name + ".design.json")
    with design_file.open("x", encoding="utf8") as dest:
        json.dump(design, dest, indent=2)
    # No accidental fallback to cloud judge, proxy settings or hosted endpoints.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("JUDGE_", "MODEL_", "OPENAI_", "ANTHROPIC_", "GOOGLE_", "GEMINI_", "HF_", "UV_ENV_FILE")
        )
    }
    base = ["uv", "run", "python"]
    connection = ["--env-file", str(envfile), "--model-base-url", address]
    if args.check_first:
        check_dir = out.with_name(out.name + ".check")
        if check_dir.exists():
            raise ValueError("choose a new check directory")
        cmd = [
            *base,
            "-m",
            "kit",
            "check",
            str(entry),
            "--work",
            str(check_dir),
            "--cancel-test",
            "--rebuild",
            *connection,
        ]
        result = subprocess.run(cmd, cwd=kit, env=env, check=False)
        if result.returncode:
            return result.returncode, {"blocked": "kit check failed, inspect its local report"}
        observed = read_json(check_dir / "check.json")
        if observed.get("submission") != sub.name:
            raise ValueError("different submission in kit check report")
        stages = stage_audit(observed)
        if not stages["complete"]:
            return 2, stages
    if head(entry) != design["harness_sha"] or not is_clean(entry):
        raise ValueError("checkout changed during preflight")
    if args.check_first:
        receipt(check_dir / "check.json", design)
    cmd = [
        *base,
        "eval/run.py",
        str(entry),
        *connection,
        "--trials",
        "1",
        "--attempts",
        str(plan["attempts"]),
        "--tasks",
        ",".join(tasks),
        "--out",
        str(out),
    ]
    if args.no_export:
        cmd.append("--no-export")
    result = subprocess.run(cmd, cwd=kit, env=env, check=False)
    outcome = {
        "evaluator_exit": result.returncode,
        "review_results_and_export_before_import": True,
    }
    if result.returncode == 0:
        outcome["dataset_revision"] = dataset.observed(read_json(out / "results.json"), design)
        outcome["dataset_repo"] = dataset.REPO
    return result.returncode, outcome
