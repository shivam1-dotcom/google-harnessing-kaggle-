"""Read views and staged outputs for worker-authored files, including binary formats."""

from __future__ import annotations

import asyncio
import copy
from pathlib import PurePosixPath

import taskbridge

from .archive import names_unique, pack
from .io import MAX_PROJECT, TaskIO, batches, sha
from .repair import Regression


class PendingFiles:
    """A read-only view for replaying obligations against bytes before promotion."""

    def __init__(self, actual: TaskIO, proposed: dict[str, bytes]):
        self.actual = actual
        self.contracts = copy.deepcopy(actual.contracts)
        self.scratch = actual.scratch
        self.proposed = proposed
        self.parsed: dict = {}
        self.versions: dict[str, str] = {}
        self.written = {**actual.written, **{p: sha(blob) for p, blob in proposed.items()}}

    def path(self, path):
        return self.actual.path(path)

    async def read(self, path, *, missing=False):
        path = self.path(path)
        if path in self.proposed:
            return self.proposed[path]
        raw = await self.actual.read(path, missing=missing)
        if raw is not None:
            # Even a register with no match can change the governing issue.
            # Protect every actual read, without retaining another byte cache.
            version = sha(raw)
            if self.versions.setdefault(path, version) != version:
                raise Regression("input changed between retained checks")
        return raw


class FinalReads:
    """One final review, with a bounded byte cache and a fresh closing read.

    A source omitted by the model can still be a competing issue. Keep the
    set of paths consulted by each check, including unsuccessful matches.
    """

    def __init__(self, actual: TaskIO):
        self.actual = actual
        self.path = actual.path
        self.contracts = actual.contracts
        self.written = actual.written
        self.scratch = actual.scratch
        self.parsed: dict = {}
        self.blocks: dict[str, bytes] = {}
        self.used = 0
        self.versions: dict[str, str | None] = {}
        self.changed: set[str] = set()
        self.touched: set[str] = set()

    def remember(self, path: str, raw: bytes | None) -> None:
        version = sha(raw)
        if self.versions.setdefault(path, version) != version:
            self.changed.add(path)
        if raw is not None and path not in self.blocks and self.used + len(raw) <= MAX_PROJECT:
            self.blocks[path] = raw
            self.used += len(raw)

    async def read(self, path: str, *, missing=False):
        path = self.path(path)
        self.touched.add(path)
        if path in self.blocks:
            return self.blocks[path]
        raw = await self.actual.read(path, missing=missing)
        self.remember(path, raw)
        return raw

    async def finish(self) -> dict[str, str | None]:
        self.blocks.clear()
        self.parsed.clear()
        self.used = 0

        async def confirm(path):
            try:
                return sha(await self.actual.read(path, missing=True))
            except (taskbridge.TaskError, ValueError, OSError):
                return None

        current = await batches(sorted(self.versions), confirm)
        self.changed.update(
            p for p, version in current.items() if version is None or version != self.versions[p]
        )
        return current


async def collect(io: TaskIO, files: dict[str, str], archive: str = "") -> dict[str, bytes]:
    """Take an explicit map from output names to generated, per-session scratch files."""
    if not isinstance(files, dict) or not 1 <= len(files) <= 32:
        raise ValueError("map one to 32 destinations to scratch files")
    if archive:
        if PurePosixPath(archive).suffix.lower() != ".zip":
            raise ValueError("use a ZIP destination for an archive")
        names_unique(files)
    selected = {}
    total = 0
    for name, source in files.items():
        src = io.path(source)
        if not src.startswith(io.scratch + "/") or src in io.contracts.sources:
            raise ValueError("only task-local generated scratch files can be promoted")
        dest = name if archive else io.contracts.permit(name)
        if dest in selected or dest.startswith(io.scratch + "/"):
            raise ValueError("duplicate destination or scratch is not a final output")
        data = await io.read(src)
        total += len(data)
        if total > MAX_PROJECT or not data:
            raise ValueError("empty or excessive generated data")
        selected[dest] = data
    if archive:
        return {io.contracts.permit(archive): await asyncio.to_thread(pack, selected)}
    return selected
