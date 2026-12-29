"""Task-local primary evidence reads. No worker estimates or arithmetic conclusions enter here."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from time import perf_counter

import taskbridge

from ..control import Action, Budget, Exhausted, Scheduler
from ..io import MAX_PROJECT, TaskIO
from .sources import ACTIVE, STALE, NoMatch, read_primary


def primary_path(io: TaskIO, path: str, output: str = "") -> str:
    path = io.path(path)
    if (
        path == output
        or path in io.written
        or path in io.contracts.outputs
        or path.startswith(io.scratch + "/")
    ):
        raise ValueError("primary evidence cannot be generated work or scratch")
    return path


@dataclass
class Reader:
    io: TaskIO
    budget: Budget | None = None
    schedule: Scheduler = field(default_factory=lambda: Scheduler(False))
    output: str = ""
    blocks: dict[str, bytes] = field(default_factory=dict)
    failed: set[str] = field(default_factory=set)
    parsed: dict[tuple, list] = field(default_factory=dict)

    async def block(self, path):
        if path in self.failed:
            raise ValueError("unreadable or oversized evidence")
        if self.budget and self.budget.left < min(1.0, self.budget.seconds * 0.1):
            raise Exhausted("primary check incomplete")
        if path not in self.blocks:
            raw = await self.io.read(path)
            if sum(map(len, self.blocks.values())) + len(raw) > MAX_PROJECT:
                self.failed.add(path)
                raise ValueError("source budget")
            self.blocks[path] = raw
        return self.blocks[path]

    async def read(self, loc):
        path = primary_path(self.io, loc["path"], self.output)
        raw = await self.block(path)
        return await asyncio.to_thread(read_primary, raw, {**loc, "path": path}, cache=self.parsed)

    async def gather(self, locators: list[dict], outputs: tuple[str, ...]):
        explicit = []
        incomplete = False
        for loc in locators:
            try:
                reading = await self.read(loc)
            except (taskbridge.Cancelled, Exhausted):
                raise
            except Exception:
                incomplete = True
                continue
            explicit.append((loc, reading))
        readings = [r for _, r in explicit]
        if incomplete or not explicit:
            return readings, incomplete
        # An omitted successor must be printed on an explicitly named input,
        # with the same record selector and a link to an already known revision.
        anchor = next(
            (
                (loc, r)
                for loc, r in sorted(explicit, key=lambda pair: pair[1].source.id)
                if loc.get("match")
                and r.source.revision
                and not loc.get("cell")
                and PurePosixPath(r.source.path).suffix.lower() in {".csv", ".tsv", ".xlsx", ".json"}
            ),
            None,
        )
        if anchor is None:
            return readings, False
        locator, first = anchor
        suffix = PurePosixPath(first.source.path).suffix.lower()
        known = {r.source.path for r in readings}
        candidates = sorted(
            path
            for path in self.io.contracts.sources - known
            if PurePosixPath(path).suffix.lower() == suffix
            and path != self.output
            and path not in self.io.contracts.outputs
            and path not in self.io.written
        )
        if not candidates:
            return readings, False
        if len(candidates) > 8:
            # Do not select an order-dependent subset and declare it authoritative.
            return readings, True
        pending = []
        stale = all(r.source.status in STALE for r in readings)
        for path in candidates:
            pending.append(
                Action(
                    path,
                    "revision-links",
                    outputs,
                    Action.risk(stale, False, 0.9, 0.5),
                    1 if outputs else 0.5,
                    0.15 if path not in self.blocks else 0.02,
                    mandatory=stale or path in self.blocks,
                )
            )
        extra = []
        while pending:
            seconds = self.budget.left - self.budget.reserve if self.budget else 60
            remaining = self.budget.token_cap - self.budget.spent if self.budget else 1
            check = self.schedule.choose(pending, seconds, remaining)
            if check is None:
                return readings, True
            pending.remove(check)
            start = perf_counter()
            try:
                option = await self.read({**locator, "path": check.key})
            except (taskbridge.Cancelled, Exhausted):
                raise
            except NoMatch:
                continue
            except Exception:
                # A duplicate record, parse failure or truncated read cannot
                # be treated as proof that no conflicting successor exists.
                incomplete = True
                continue
            finally:
                self.schedule.observe(check, perf_counter() - start)
            s = option.source
            if s.revision and s.supersedes and s.status in ACTIVE:
                extra.append(option)
        # Reach a fixed point before choosing. A later file may link via a
        # second intermediate revision found after it in the sort order.
        issued = {r.source.revision for r in readings if r.source.revision}
        while extra:
            found = [r for r in extra if r.source.supersedes in issued]
            if not found:
                break
            readings.extend(found)
            issued.update(r.source.revision for r in found)
            extra = [r for r in extra if r not in found]
        return readings, incomplete
