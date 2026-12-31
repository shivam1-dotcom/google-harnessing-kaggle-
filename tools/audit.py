"""Read-only checks against the pinned PLE kit and the committed Git tree."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import unicodedata
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

import yaml

from . import dataset

ROOT = Path(__file__).resolve().parents[1]
KIT_SHA = "40357c967e22240509792623c54ffd4a61e044d3"
DEFAULT_KIT = ROOT.parent / "ple"
MIB = 1 << 20
REQUIRED = {
    "LICENSE",
    "NOTICE",
    "README.md",
    "requirements.txt",
    "submission.yaml",
    "serve.py",
    "harness.py",
    "taskbridge.py",
    "axiom/evidence.py",
    "axiom/control.py",
    "axiom/repair.py",
    "axiom/checks/sources.py",
    "axiom/requirements.py",
    "axiom/apps.py",
    "axiom/io.py",
    "axiom/project.py",
    "axiom/model.py",
}
PUBLIC_KEY_PATTERN = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\b(?:hf_|ghp_|github_pat_|sk-[A-Za-z]+-)[a-zA-Z0-9_-]{25,}\b"
    rb"|(?i:\b(?:[A-Z_]*API_KEY|HF_TOKEN|ACCESS_TOKEN|PASSWORD)\s*[:=]\s*['\"]?[A-Za-z0-9_+/-]{24,})"
)
BAD_PATH = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|[^/]+\.env|[^/]+\.(?:key|pem|gguf|log|pyc|safetensors)"
    r"|\.venv|work|private|tasks|traces|runs|__pycache__|\.gitmodules)(?:/|$)"
)


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.PIPE, timeout=90)


def head(root: Path) -> str:
    sha = git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("expected full Git commit SHA")
    return sha


def is_clean(root: Path) -> bool:
    return not git(root, "status", "--porcelain", "--untracked-files=all").strip()


def load_kit(path: Path):
    path = path.resolve(strict=True)
    if head(path) != KIT_SHA or not is_clean(path):
        raise ValueError("use a clean separate checkout of google-research/ple at " + KIT_SHA)
    sys.path.insert(0, str(path))
    try:
        from kit import artifacts, spec
    finally:
        sys.path.pop(0)
    if any(Path(mod.__file__).resolve().parent != path / "kit" for mod in (artifacts, spec)):
        raise ValueError("unexpected kit import path")
    return artifacts, spec


def roster(kit: Path):
    load_kit(kit)
    tasks = yaml.safe_load((kit / "eval/dev_set.yaml").read_bytes())["tasks"]
    result = {row["id"]: row for row in tasks}
    if len(result) != len(tasks) or len(tasks) != 29:
        raise ValueError("unexpected public development roster")
    return result


def private_path(directory: Path, repo: Path = ROOT) -> Path:
    path = directory.resolve()
    if path.is_relative_to(repo.resolve()):
        raise ValueError("keep all private reports and records outside the entry")
    return path


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous duplicate metadata field")
    return fields


def validate_config(kit: Path, entry: Path = ROOT):
    _, spec = load_kit(kit)
    config = entry / "submission.yaml"
    if config.stat().st_size > 16 * 1024:
        raise ValueError("YAML exceeds 16 KiB")
    value = spec.load(entry)
    if any(not isinstance(v, str) for v in value.env.values()):
        raise ValueError("environment values must be strings")
    return value


def inspect_entries(entries, read, limit=95 * MIB):
    errors = []
    by_case = {}
    total = 0
    names = {entry.path for entry in entries}
    for path in sorted(REQUIRED - names):
        errors.append("missing " + path)
    for ent in entries:
        key = unicodedata.normalize("NFC", ent.path).casefold()
        if key in by_case:
            errors.append("path collision " + ent.path)
        by_case[key] = ent.path
        if ent.mode not in {"100644", "100755"}:
            errors.append("link, submodule or invalid mode " + ent.path)
            continue
        if ent.size is None or ent.size > limit:
            errors.append("file size " + ent.path)
            continue
        total += ent.size
        artifact = ent.path.startswith("artifacts/")
        if not artifact and BAD_PATH.search(ent.path):
            errors.append("private path " + ent.path)
        data = read(ent.path)
        if data is None or len(data) != ent.size:
            errors.append("missing blob " + ent.path)
            continue
        if data.startswith(b"version https://git-lfs.github.com/spec/"):
            errors.append("LFS pointer " + ent.path)
        if PUBLIC_KEY_PATTERN.search(data):
            errors.append("possible secret in " + ent.path)
        if not artifact and ent.mode != "100644":
            errors.append("review unexpected executable " + ent.path)
        if not artifact and PurePosixPath(ent.path).suffix in {".py", ".yaml", ".sh", ".md", ".txt"}:
            if b"\r" in data:
                errors.append("expected LF " + ent.path)
            if ent.path in REQUIRED and not data.strip():
                errors.append("empty " + ent.path)
    return errors, total


@contextmanager
def batch_reader(entry, blobs):
    """Read objects one at a time without starting one Windows process per file."""
    with subprocess.Popen(
        ["git", "-C", str(entry), "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:

        def read(path):
            obj = blobs.get(path)
            if obj is None:
                return None
            proc.stdin.write(obj.encode("ascii") + b"\n")
            proc.stdin.flush()
            parts = proc.stdout.readline().split()
            if len(parts) != 3 or parts[:2] != [obj.encode(), b"blob"]:
                raise ValueError("Git object read error")
            size = int(parts[-1])
            data = proc.stdout.read(size)
            if len(data) != size or proc.stdout.read(1) != b"\n":
                raise ValueError("short Git object")
            return data

        try:
            yield read
        finally:
            proc.stdin.close()
            proc.stdout.close()
            if proc.wait(timeout=10):
                raise ValueError("Git object reader failed")


def committed(kit: Path, entry: Path = ROOT):
    from .provenance import snapshot, verified_exports

    art, spec = load_kit(kit)
    revision = head(entry)
    entries = art.from_ls_tree(git(entry, "ls-tree", "-rlz", revision))
    blobs = {e.path: e.sha for e in entries if e.is_file}

    def read(path):
        if path not in blobs:
            return None
        return git(entry, "cat-file", "blob", blobs[path])

    with batch_reader(entry, blobs) as reader:
        problems, total = inspect_entries(entries, reader, min(art.MAX_FILE_BYTES, 95 * MIB))
    if not is_clean(entry):
        problems.append("dirty checkout, evidence below covers HEAD only")
    config = read("submission.yaml") or b""
    if len(config) > 16384:
        problems.append("YAML exceeds 16 KiB")
    sub = spec.parse(config.decode("utf-8"))
    if sub.name != "axiomforge-x" or sub.model.provider != "google-cloud":
        problems.append("final entry name or sponsored configuration missing")
    settings = yaml.safe_load(config)
    if "model_base_url" in settings or "AXIOM_BIND_LOCAL" in sub.env:
        problems.append("development-only setting")
    if "/opt/harness" not in sub.install or "{src}/serve.py" not in sub.serve:
        problems.append("review installation and entry paths")
    gitdir = Path(git(entry, "rev-parse", "--absolute-git-dir").decode().strip())
    storage = sum(p.stat().st_size for p in gitdir.rglob("*") if p.is_file() and not p.is_symlink())
    if total + storage > 1024 * MIB:
        problems.append("repository plus Git history exceeds 1 GiB")
    dev = art.load_dev_set(art.DEV_SET_FILE)
    dev_digest = art.dev_set_digest(art.DEV_SET_FILE)
    harness_tree = art.harness_tree(entries)
    rv = art.review(
        entries,
        dev,
        read=read,
        dev_digest=dev_digest,
        harness_digest=harness_tree,
        whole_tree=True,
        harness_entries=entries,
    )
    blockers = list(rv.problems)
    if not rv.usable:
        blockers.append("no usable official task export")
    if rv.usable and (
        rv.provenance.get("manifest") != "ok"
        or rv.provenance.get("edited")
        or rv.provenance.get("dev_set") != "same"
    ):
        blockers.append("unverified or modified export")
    exports = {}
    if rv.accepted and rv.usable and not blockers:
        try:
            manifest = json.loads(
                read("artifacts/manifest.json") or b"{}", object_pairs_hook=unique_fields
            )
            exports = verified_exports(art, rv, manifest, dev_digest)
            if set(exports) != set(rv.usable):
                blockers.append("committed payload differs from the original export")
        except ValueError:
            blockers.append("invalid or inconsistent export manifest")
    return {
        "scope": "source and committed artifacts only, separate live stages required",
        "sha": revision,
        "kit_sha": KIT_SHA,
        "tree": harness_tree,
        "dev_digest": dev_digest,
        "config_sha256": digest(config),
        **snapshot(art, entries, config),
        "model": sub.model.api,
        "tracked_bytes": total,
        "git_bytes": storage,
        "files": len(entries),
        "source_problems": problems,
        "config": "passed kit.spec.parse on Git blob",
        "kit_counts": rv.counts(),
        "warnings": rv.warnings,
        "artifact_problems": blockers,
        "provenance": rv.provenance,
    }, exports


def origin_errors(exports: dict, records: list[dict]):
    """Every accepted output must match an explicit generating trial and vice versa."""
    expected = {}
    errors = []
    for row in records:
        if row.get("kind") != "official" or not row.get("usable_output"):
            continue
        key = row["task_id"]
        if key in expected:
            errors.append("multiple selected origins for " + key)
        expected[key] = row
    try:
        if len({dataset.recorded(row) for row in expected.values()}) > 1:
            errors.append("selected exports mix dataset revisions")
    except ValueError:
        errors.append("verify dataset identity against original results")
    if set(exports) != set(expected):
        errors.append("unmatched or missing tasks compared with selected run origins")
    for name in sorted(exports.keys() & expected.keys()):
        prev = expected[name]["artifact_provenance"]
        current = exports[name]
        if not prev or any(
            current.get(k) != prev.get(k) or not current.get(k)
            for k in ("run", "trial", "tree", "dev_set")
        ):
            errors.append("stale export provenance " + name)
        if prev and current.get("payload_sha256") != prev.get("payload_sha256"):
            errors.append("export content differs from the verified run " + name)
        if current.get("reward") != expected[name]["normalized_score"]:
            errors.append("score and export disagree " + name)
    return errors


def doctor(kit: Path, entry: Path = ROOT, live=True):
    statuses = []

    def check(ok, label, action="", required=True):
        statuses.append(
            {
                "status": "PASS" if ok else "BLOCKED" if required else "UNRUN",
                "check": label,
                "next": "" if ok else action,
            }
        )

    check(sys.version_info[:2] == (3, 12), "Python 3.12", "use the locked Python 3.12 environment")
    for cmd in ("git", "uv"):
        check(bool(shutil.which(cmd)), cmd, "install " + cmd + " on PATH")
    missing = []
    for line in (entry / "requirements-dev.txt").read_text().splitlines():
        if not line or line.startswith((" ", "#")):
            continue
        requirement, _, marker = line.partition(" ; ")
        if "sys_platform == 'emscripten'" in marker or (
            "sys_platform == 'win32'" in marker and sys.platform != "win32"
        ):
            continue
        name, version = requirement.split("==", 1)
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed = ""
        if version != installed:
            missing.append(name)
    check(
        not missing, "development dependencies", "sync requirements-dev.txt for " + ", ".join(missing)
    )
    try:
        sub = validate_config(kit, entry)
        check(True, "pinned kit.spec.load " + sub.model.api)
        check(len(roster(kit)) == 29, "public dev roster")
    except (ImportError, OSError, ValueError, subprocess.SubprocessError):
        check(False, "kit and configuration", "provide --kit with clean pinned upstream " + KIT_SHA)
    check(
        platform.system() == "Linux",
        "Linux for official stages",
        "use Linux with working local Docker",
        live,
    )
    check(
        bool(shutil.which("docker")) and not os.getenv("DOCKER_HOST"),
        "local Docker CLI",
        "install Docker on the runner host and clear remote DOCKER_HOST",
        live,
    )
    check(
        bool(shutil.which("harbor")),
        "Harbor CLI present",
        "uv tool install harbor==0.20.0 --with websockets on Linux",
        live,
    )
    for key in ("HF_TOKEN", "MODEL_API_KEY"):
        check(
            bool(os.getenv(key)),
            key + " in environment",
            "use private --env-file on an approved host",
            live,
        )
    return {
        "system": platform.system(),
        "python": platform.python_version(),
        "logical_cpus": os.cpu_count(),
        "free_gib": round(shutil.disk_usage(entry).free / 2**30, 1),
        "scope": "prerequisites only, no endpoint, token validity or Docker allocation tested",
        "checks": statuses,
    }
