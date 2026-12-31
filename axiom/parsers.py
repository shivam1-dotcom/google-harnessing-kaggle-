"""Run native document parsers out of process with a deadline and a clean environment."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
import tempfile
from collections import OrderedDict
from pathlib import Path
from time import perf_counter

from .checks import Check, State, result

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """import sys
sys.path.insert(0,sys.argv[1])
from axiom.parsers import child
child()
"""


def child():
    """Only fixed operations. No user-supplied Python or dynamic imports."""
    if os.name == "posix":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (1800 * 2**20, 1800 * 2**20))
        resource.setrlimit(resource.RLIMIT_CPU, (25, 27))
    request = json.loads(sys.stdin.buffer.readline(32768))
    raw = sys.stdin.buffer.read(10_000_001)
    if len(raw) > 10_000_000:
        raise ValueError("outside parser budget")
    if request["name"] == "crop":
        from .document import page_crop

        image = page_crop(raw, **request["options"])
        reply = {"png": base64.b64encode(image).decode()}
    elif request["name"] == "visible":
        from .checks.visible import inspect_page

        reply = inspect_page(raw, **request["options"])
    elif request["name"] == "pdf_issues":
        from .checks.pdf_registers import inspect_issues

        reply = inspect_issues(raw, **request["options"])
    elif request["name"] == "printed_phrases":
        from .checks.visible import inspect_phrases

        reply = inspect_phrases(raw, **request["options"])
    elif request["name"] == "printed_rows":
        from .checks.visible import inspect_rows

        reply = inspect_rows(raw, **request["options"])
    elif request["name"] == "report":
        from .checks.report import inspect
        from .paper import draw

        try:
            sheet = request["options"]["sheet"]
            document = draw(sheet)
            reply = {
                "file": base64.b64encode(document).decode(),
                "inspection": inspect(document, sheet),
                "reviewed_sha256": hashlib.sha256(document).hexdigest(),
            }
        except ValueError as exc:
            reply = {"reason": str(exc)[:160]}
    elif request["name"] == "envelopes":
        from .envelope_writer import build

        reply = build(request["path"], **request["options"])
    elif request["name"] == "cad":
        from .checks.geometry import model_report

        data, checks = model_report(request["path"], raw, **request["options"])
        reply = {"report": data, "checks": [c.public() for c in checks]}
    else:
        raise ValueError("unknown parser")
    sys.stdout.buffer.write(json.dumps(reply, allow_nan=False).encode() + b"\n")


async def isolated(name: str, path: str, raw: bytes, options: dict, seconds: float = 30) -> dict:
    if len(raw) > 10_000_000:
        raise ValueError("file exceeds parser budget")
    header = json.dumps({"name": name, "options": options, "path": path}).encode()
    if len(header) > 30000:
        raise ValueError("unbounded request")
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "TMPDIR",
            "PATH",
            "LANG",
            "LC_ALL",
        }
    }
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    # Libraries may call Path.home() even to read an in-memory file. The
    # isolated worker need not have a profile. Do not read or leave behind
    # any task- or user-specific native parser configuration.
    with tempfile.TemporaryDirectory(prefix="axiom-parser-") as scratch:
        env.update(
            HOME=scratch,
            USERPROFILE=scratch,
            XDG_CACHE_HOME=scratch,
            XDG_CONFIG_HOME=scratch,
            TMPDIR=scratch,
            TEMP=scratch,
            TMP=scratch,
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            "-c",
            PROGRAM,
            str(ROOT),
            cwd=str(ROOT),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(seconds):
                data, _ = await proc.communicate(header + b"\n" + raw)
            if proc.returncode or len(data) > 20_000_000:
                raise ValueError("parser failed or hit limit")
            return json.loads(data)
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()


def _cad_result(value: dict) -> tuple[dict, list[Check]]:
    for c in value["checks"]:
        c["state"] = State(c["state"])
        c["outputs"] = tuple(c["outputs"])
        c["evidence"] = tuple(c["evidence"])
    return value["report"], [Check(**c) for c in value["checks"]]


async def cad(path: str, raw: bytes, **options) -> tuple[dict, list[Check]]:
    try:
        return _cad_result(await isolated("cad", path, raw, options))
    except (ValueError, OSError, TimeoutError, KeyError, TypeError):
        return {}, [
            result(
                "cad/" + path,
                State.UNKNOWN,
                "native parser unavailable or incomplete",
                "parseable geometry",
                outputs=(path,),
            )
        ]


class CadReviews:
    """Task-local native evidence. Call only after reading the actual file or pending bytes."""

    max_entries = 12
    max_bytes = 1_000_000

    def __init__(self, parse=cad):
        self.parse = parse
        self.entries: OrderedDict[bytes, bytes] = OrderedDict()
        self.used = 0
        self.reused = 0

    async def inspect(self, path: str, raw: bytes, **options) -> tuple[dict, list[Check]]:
        start = perf_counter()
        try:
            # Preserve JSON types and request order, even within a list of pairs.
            params = json.dumps([path, options], allow_nan=False).encode()
        except (TypeError, ValueError, RecursionError):
            return await self.parse(path, raw, **options)
        if len(params) > 30_000 or not raw or len(raw) > 10_000_000:
            return await self.parse(path, raw, **options)
        key = hashlib.sha256(raw).digest() + params
        if key in self.entries:
            self.entries.move_to_end(key)
            found = json.loads(self.entries[key])
            for check in found["checks"]:
                check["elapsed_s"] = perf_counter() - start
            self.reused += 1
            return _cad_result(found)

        report, checks = await self.parse(path, raw, **options)
        if (
            report
            and checks
            and all(c.state is State.PASS and c.outputs == (path,) for c in checks)
            and key not in self.entries
        ):
            # An immutable snapshot isolates callers and bounds both keys and reports.
            value = json.dumps(
                {"report": report, "checks": [c.public() for c in checks]}, allow_nan=False
            ).encode()
            size = len(key) + len(value)
            if size <= self.max_bytes:
                while len(self.entries) >= self.max_entries or self.used + size > self.max_bytes:
                    old_key, old = self.entries.popitem(last=False)
                    self.used -= len(old_key) + len(old)
                self.entries[key] = value
                self.used += size
        return report, checks
