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

from .inventory import Listing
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
        # Shared by linked projects and individual saves for this task.
        # A first save can fail before the project is registered.
        self.recovery_required: set[str] = set()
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
        return bool(
            c.excluded or c.denied or c.no_file_writes or c.require_issue or self.recovery_required
        )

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

    async def inventory(self, *, folder="", find="", start=1, sha256=None) -> dict:
        request = Listing.prepare(self.contracts, folder=folder, find=find, start=start, sha256=sha256)
        reply = await self.session.exec(request.command(), 20)
        if reply.get("timed_out"):
            self.timeouts += 1
        if reply.get("truncated"):
            self.truncations += 1
        return request.read(checks_exec(reply))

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
def unchanged(q,expected):
    if digest(safe(q))!=expected: raise ValueError("concurrent change")
def identity(path):
    st=safe(path).stat()
    if not st.st_ino: raise ValueError("file identity unavailable")
    return [st.st_dev,st.st_ino,st.st_mtime_ns]
def witness(item,path):
    key=staged(item["new"]+".owner")
    data=[item["path"],item["before"],item["after"],identity(path)]
    return key,json.dumps(data,separators=(",",":")).encode()
def installed(item,dst):
    unchanged(dst,item["after"])
    key,contents=witness(item,dst)
    if digest(key)!=hashlib.sha256(contents).hexdigest():
        raise ValueError("different file at destination")
def copyatomic(src,dst,expected,prior,*,install=None,restore=None):
    if src is None:
        if restore is None: raise ValueError("missing creation record")
        installed(restore,dst)
        dst.unlink()
        return
    dst.parent.mkdir(parents=True,exist_ok=True)
    fd,t=tempfile.mkstemp(prefix=".axiom-",dir=str(dst.parent))
    try:
        with os.fdopen(fd,"wb") as f,safe(src).open("rb") as fp:
            shutil.copyfileobj(fp,f)
            f.flush()
            os.fsync(f.fileno())
        if digest(P(t))!=expected: raise ValueError("copy checksum")
        # This file identity survives loss of the acknowledgement or staged
        # bytes. Write the receipt before publication so a failed exclusive
        # create cannot turn an equal file from another writer into our own.
        if install is not None:
            key,contents=witness(install,P(t))
            with key.open("xb") as receipt:
                receipt.write(contents)
                receipt.flush()
                os.fsync(receipt.fileno())
        if restore is not None:
            installed(restore,dst)
        else:
            unchanged(dst,prior)
        if prior is None:
            # Both paths are siblings. Linking is an atomic create-if-absent
            # operation. Do not fall back to replacement on unsupported mounts.
            os.link(t,dst)
        else:
            os.replace(t,dst)
    finally:
        if os.path.exists(t): os.unlink(t)
def halt(*_): raise InterruptedError()
def check_dependencies():
    for path,expected in p.get("dependencies",{}).items():
        if not expected or digest(safe(path))!=expected:
            raise ValueError("changed dependency")
def staged(q):
    path=safe(q)
    if path.parent!=root: raise ValueError("outside staging")
    return path
def recover(items):
    # Only undo our own bytes. An absent or different file may be an
    # intentional change. Each unaffected sibling can still be restored.
    failed=False
    for item in reversed(items):
        try:
            dest=safe(item["path"])
            if digest(dest)==item["before"]: continue
            old=staged(item["old"]) if item["old"] else None
            if (old is None)!=(item["before"] is None): raise ValueError("missing backup")
            copyatomic(old,dest,item["before"],item["after"],restore=item)
            unchanged(dest,item["before"])
        except (OSError,ValueError,RuntimeError):
            failed=True
    if failed: raise ValueError("incomplete restoration")
signal.signal(signal.SIGTERM,halt)
safe(root)
if p["restore"]:
    recover(p["files"])
else:
    check_dependencies()
    entries=[]
    for item in p["files"]:
        dest=safe(item["path"])
        new=staged(item["new"])
        old=staged(item["old"]) if item["old"] else None
        unchanged(dest,item["before"])
        if (old is None)!=(item["before"] is None): raise ValueError("missing backup")
        if old and not old.exists():
            copyatomic(dest,old,item["before"],None)
        if old and digest(old)!=item["before"]: raise ValueError("backup changed")
        if digest(new)!=item["after"]: raise ValueError("staging changed")
        entries.append((dest,new,item))
    done=[]
    try:
        for dest,new,item in entries:
            unchanged(dest,item["before"])
            done.append(item)
            copyatomic(new,dest,item["after"],item["before"],install=item)
        check_dependencies()
        for dest,_,item in entries:
            installed(item,dest)
    except BaseException:
        recover(done)
        raise
print("committed")
"""
