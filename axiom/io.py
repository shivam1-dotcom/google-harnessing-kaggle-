"""Bounded, task-only I/O. No access to host file APIs for task paths."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import shlex
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import taskbridge

from .pdf_evidence import PDFEvidence
from .requirements import Contracts, destination

MAX_READ = 10_000_000
MAX_PROJECT = 32_000_000
PROTECTED = re.compile(
    r"(?i)(?:\b(?:HF_TOKEN|MODEL_API_KEY|JUDGE_API_KEY|MODEL_PROXY_KEY|OPENAI_API_KEY|"
    r"ANTHROPIC_API_KEY|GEMINI_API_KEY|AWS_SECRET_ACCESS_KEY|printenv|os\.environ|"
    r"getenv|curl|wget|ssh|scp|netcat|ncat|nslookup|socket|requests|urllib|httpx|"
    r"pip3?|sudo|dockerd?|eval_script|grader|verifier|evaluator)\b|"
    r"/(?:proc|sys|dev/tcp|run/secrets|etc/shadow|root|logs)(?:/|\b)|"
    r"https?://|(?:^|[;&|]\s*)env(?:\s|$)|\.\./|\.ssh\b|\.env\b)"
)


def safe_command(command: str) -> str:
    if not isinstance(command, str) or len(command.encode()) > 256_000 or not command.strip():
        raise ValueError("command must be nonempty and bounded")
    if PROTECTED.search(command) or "\x00" in command:
        raise ValueError("command outside task policy")
    return command


def sha(raw: bytes | None) -> str | None:
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


async def batches[T](paths: Iterable[str], action: Callable[[str], Awaitable[T]]) -> dict[str, T]:
    """Run independent file operations four at a time. Join every task before returning."""
    names = tuple(paths)
    if len(names) != len(set(names)):
        raise ValueError("duplicate path in batch")
    results = {}
    for i in range(0, len(names), 4):
        window = names[i : i + 4]
        tasks = [asyncio.create_task(action(path)) for path in window]
        try:
            values = await asyncio.gather(*tasks)
        except BaseException:
            for job in tasks:
                job.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        results.update(zip(window, values, strict=True))
    return results


def checks_exec(reply: dict) -> str:
    if reply.get("timed_out"):
        raise TimeoutError("task command timed out")
    if not reply.get("ok", True) or reply.get("exit_code") != 0:
        raise taskbridge.TaskError("command failed, exit=" + str(reply.get("exit_code")))
    if reply.get("truncated") or not isinstance(reply.get("output"), str):
        raise taskbridge.TaskError("truncated or missing command output")
    return reply["output"]


class TaskIO:
    def __init__(self, session: taskbridge.Session, contracts: Contracts):
        self.session = session
        self.contracts = contracts
        self.scratch = "/tmp/axiom-" + secrets.token_hex(12)
        self.written: dict[str, str] = {}
        self.pdf_evidence = PDFEvidence()
        self.truncations = 0
        self.timeouts = 0

    def path(self, path: str) -> str:
        normalized = destination(path, self.contracts.workdir)
        if normalized in self.contracts.excluded:
            raise ValueError("task excludes this file")
        if not (
            normalized.startswith(self.contracts.workdir.rstrip("/") + "/")
            or normalized.startswith(self.scratch + "/")
            or normalized in self.contracts.outputs
            or normalized in self.contracts.sources
            or normalized in self.contracts.ambiguous
        ):
            raise ValueError("outside the project")
        return normalized

    async def read(self, path: str, *, missing: bool = False) -> bytes | None:
        path = self.path(path)
        reply = await self.session.read_result(path)
        if not reply.get("ok"):
            if missing and re.search(
                r"\b(no such file or directory|file not found|enoent)\b",
                str(reply.get("error", "")),
                re.I,
            ):
                return None
            raise taskbridge.TaskError("unreadable file")
        if reply.get("truncated"):
            self.truncations += 1
            raise taskbridge.TaskError("partial file, use a task-side query")
        try:
            raw = base64.b64decode(reply["content_b64"], validate=True)
        except (ValueError, KeyError, TypeError) as exc:
            raise taskbridge.TaskError("invalid file data") from exc
        if len(raw) > MAX_READ or len(raw) != reply.get("size"):
            raise taskbridge.TaskError("incorrect or excessive file size")
        return raw

    async def read_set(self, paths: Iterable[str], *, missing: bool = False) -> dict[str, bytes | None]:
        used = 0

        async def capture(path: str):
            nonlocal used
            value = await self.read(path, missing=missing)
            used += len(value or b"")
            if used > MAX_PROJECT:
                raise ValueError("read set exceeds project budget")
            return value

        return await batches(paths, capture)

    async def stage(self, path: str, raw: bytes) -> bytes:
        if self.path(path) != path or not path.startswith(self.scratch + "/") or len(raw) > MAX_READ:
            raise ValueError("invalid staging request")
        self.contracts.permit(path, scratch=self.scratch)
        if await self.session.write_file(path, raw) != len(raw):
            raise taskbridge.TaskError("short write")
        saved = await self.read(path)
        if saved != raw:
            raise taskbridge.TaskError("staging read-back differs")
        return saved

    @property
    def requires_file_tools(self):
        # A command's text alone cannot establish which files it will change.
        # Prohibitions apply to the task, even after a change of tool menu.
        c = self.contracts
        return bool(c.excluded or c.denied or c.no_file_writes or c.require_issue)

    async def command(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
        if self.contracts.require_issue:
            raise ValueError("use file readers and linked_outputs to verify the governing revision")
        if self.requires_file_tools:
            raise ValueError("use file tools to respect the task's file restrictions")
        reply = await self.session.exec(safe_command(command), timeout_sec)
        if reply.get("timed_out"):
            self.timeouts += 1
        if reply.get("truncated"):
            self.truncations += 1
        return {key: reply.get(key) for key in ("exit_code", "timed_out", "truncated", "output")}

    async def inventory(self) -> dict:
        # No file contents. Hidden or oversized trees are not fully traversed.
        script = """import os,json,importlib.util,sys
excluded=set(json.loads(sys.argv[1]))
rows=[]
for root,ds,fs in os.walk('.',followlinks=False):
    ds[:]=sorted(x for x in ds if not x.startswith('.') and x not in ('node_modules','__pycache__'))[:100]
    if root.count('/')>7: ds.clear()
    for f in sorted(fs):
        p=os.path.join(root,f)
        if os.path.abspath(p) in excluded: continue
        if f.startswith('.') or os.path.islink(p): continue
        try: rows.append([p,os.stat(p).st_size])
        except OSError: continue
        if len(rows)>200: break
    if len(rows)>200: break
print(json.dumps(dict(files=rows[:200],limit_reached=len(rows)>200,
 available=[p for p in ['numpy','sympy','openpyxl','docx','pypdf','pymupdf','ifcopenshell','ezdxf','PIL','pytesseract'] if importlib.util.find_spec(p)])))"""
        excluded = json.dumps(sorted(self.contracts.excluded))
        if len(excluded) > 32000:
            raise ValueError("too many inventory exclusions")
        reply = await self.session.exec(
            "python3 -I -c " + shlex.quote(script) + " " + shlex.quote(excluded), 20
        )
        return json.loads(checks_exec(reply))

    async def action(self, payload: dict) -> None:
        """Send an immutable helper plus quoted JSON data. Never interpolate file names."""
        command = (
            "python3 -I -c "
            + shlex.quote(PROMOTE)
            + " "
            + shlex.quote(json.dumps(payload, separators=(",", ":")))
        )
        if len(command.encode()) > 120000:
            raise ValueError("transaction metadata exceeds single command limit")
        out = checks_exec(await self.session.exec(command, 30))
        if out.strip() != "committed":
            raise taskbridge.TaskError("promotion was not acknowledged")


# A single task-local command narrows the cancellation window. Use sibling
# temporary files so cross-filesystem /tmp -> /app moves cannot tear a file.
PROMOTE = r"""import os,sys,json,tempfile,hashlib,pathlib,shutil,signal
P=pathlib.Path
p=json.loads(sys.argv[1])
root=P(p["root"])
def safe(q):
    path=P(q)
    if not path.is_absolute() or path.resolve()!=path or path.is_symlink():
        raise ValueError("non-canonical path")
    return path
def digest(q):
    if not q.exists(): return None
    if not q.is_file() or q.stat().st_size>10000000: raise ValueError("unbounded file")
    return hashlib.sha256(q.read_bytes()).hexdigest()
def copyatomic(src,dst,expected):
    dst.parent.mkdir(parents=True,exist_ok=True)
    if src is None:
        if dst.exists(): dst.unlink()
        return
    fd,t=tempfile.mkstemp(prefix=".axiom-",dir=str(dst.parent))
    try:
        with os.fdopen(fd,"wb") as f,src.open("rb") as fp:
            shutil.copyfileobj(fp,f)
            f.flush()
            os.fsync(f.fileno())
        if digest(P(t))!=expected: raise ValueError("copy checksum")
        os.replace(t,dst)
    finally:
        if os.path.exists(t): os.unlink(t)
def halt(*_): raise InterruptedError()
def check_dependencies():
    if p["restore"]: return
    for path,expected in p.get("dependencies",{}).items():
        if not expected or digest(safe(path))!=expected:
            raise ValueError("changed dependency")
signal.signal(signal.SIGTERM,halt)
safe(root)
check_dependencies()
entries=[]
for item in p["files"]:
    dest=safe(item["path"])
    new=safe(item["new"])
    old=safe(item["old"]) if item["old"] else None
    if new.parent!=root or (old and old.parent!=root): raise ValueError("outside staging")
    current=digest(dest)
    if not p["restore"] and current!=item["before"]: raise ValueError("concurrent change")
    if p["restore"] and current==item["before"]: continue
    if p["restore"] and current!=item["after"] and not p.get("damaged"):
        raise ValueError("unrelated modification")
    if old and not p["restore"] and not old.exists():
        copyatomic(dest,old,item["before"])
    if old and digest(old)!=item["before"]: raise ValueError("backup changed")
    if not p["restore"] and digest(new)!=item["after"]: raise ValueError("staging changed")
    entries.append((dest,new,old,item))
done=[]
try:
    for dest,new,old,item in entries:
        if p["restore"]: copyatomic(old,dest,item["before"])
        else:
            if digest(dest)!=item["before"]: raise ValueError("concurrent change")
            done.append((dest,old,item))
            copyatomic(new,dest,item["after"])
    check_dependencies()
except BaseException:
    for dest,old,item in reversed(done):
        copyatomic(old,dest,item["before"])
    raise
print("committed")
"""
