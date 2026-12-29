"""Run native document parsers out of process with a deadline and a clean environment."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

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


async def cad(path: str, raw: bytes, **options) -> tuple[dict, list[Check]]:
    try:
        value = await isolated("cad", path, raw, options)
        for c in value["checks"]:
            c["state"] = State(c["state"])
            c["outputs"] = tuple(c["outputs"])
            c["evidence"] = tuple(c["evidence"])
        return value["report"], [Check(**c) for c in value["checks"]]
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
