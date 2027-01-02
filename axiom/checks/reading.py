"""Task-local primary evidence reads. No worker estimates or arithmetic conclusions enter here."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from time import perf_counter

import taskbridge

from ..control import Action, Budget, Exhausted, Scheduler
from ..io import MAX_PROJECT, TaskIO
from ..requirements import FILE, source_opening
from .pdf_registers import printed_peer
from .registers import TABLES, discover, labelled_peer
from .sources import (
    ACTIVE,
    DRAFT,
    INTERMEDIATE,
    STALE,
    IssueNotice,
    NoMatch,
    pdf_series,
    read_series,
    resolve,
    subject,
)

TEXT = frozenset({".txt", ".md", ".docx", ".pdf"})
_PAGE_SCOPE = re.compile(
    r"\b(?:(?:only|except|exclude|ignore|skip|avoid|do not|never|without|must not|don't|"
    r"limited to|restricted to)\b[^.!?\n]{0,110}\bpages?|"
    r"pages?\b[^.!?\n]{0,110}\b(?:restricted|unopened|forbidden|off limits|excluded|"
    r"only|permission|must not be (?:read|opened|used)))\b",
    re.I,
)
_SHEET_ACCESS = re.compile(
    r"\b(?:(?:only|except|exclude|ignore|skip|avoid|do not|never|without|must not|don't)\b"
    r"[^.!?\n]{0,100}\b(?:worksheets?|sheets?|tabs?)|"
    r"(?:worksheets?|sheets?|tabs?)\b[^.!?\n]{0,100}\b(?:restricted|unopened|forbidden|"
    r"off limits|excluded|only|permission|must not be (?:read|opened|used)))\b",
    re.I,
)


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
    required_paths: frozenset[str] = frozenset()
    page_fields: dict[tuple[str, int], list[str]] = field(default_factory=dict)
    touched: set[str] = field(default_factory=set)
    pdf_issues: dict[tuple, list | None] = field(default_factory=dict)
    planned_fields: list[str] = field(default_factory=list)
    form_versions: dict[str, str] = field(default_factory=dict)

    def pdf_cache(self, *, register=False):
        # PendingFiles and FinalReads are views of the same task. Their
        # reads, version tracking and individual verdicts remain independent.
        owner = getattr(self.io, "actual", self.io)
        evidence = getattr(owner, "pdf_evidence", None)
        local = self.pdf_issues if register else self.parsed
        return local if evidence is None else evidence.view(local)

    def plan_pages(self, locations):
        """Share PDF decoding only for locators already declared in this audit."""
        for loc in locations:
            name, page, field_name = loc.get("path"), loc.get("page", 1), loc.get("field", "value")
            if isinstance(field_name, str) and 0 < len(field_name.strip()) <= 256:
                key = field_name.strip().casefold()
                if key not in self.planned_fields and len(self.planned_fields) < 100:
                    self.planned_fields.append(key)
            if (
                not isinstance(name, str)
                or not name.lower().endswith(".pdf")
                or type(page) is not int
                or not 1 <= page <= 10000
                or not isinstance(field_name, str)
                or not 0 < len(field_name) <= 256
            ):
                continue
            try:
                path = primary_path(self.io, name, self.output)
            except ValueError:
                # The normal read path still reports missing or disallowed inputs.
                continue
            names = self.page_fields.setdefault((path, page), [])
            if field_name not in names:
                names.append(field_name)

    async def _peers(self, paths, locator, selected, *, optional: bool, cited):
        """Scan one complete group. Partial evidence cannot establish precedence."""
        found = []
        incomplete = False
        for path in paths:
            if optional and self.budget and self.budget.left <= self.budget.reserve:
                return [], True
            try:
                path = primary_path(self.io, path, self.output)
                only = self._worksheet_access(path)
                ext = PurePosixPath(path).suffix.lower()
                if ext == ".pdf" and _PAGE_SCOPE.search(
                    FILE.sub(" document ", self.io.contracts.instruction)
                ):
                    raise ValueError("resolve page scope before whole-document review")
                raw = await self.block(path)
                if ext == ".pdf":
                    seconds = 12
                    if self.budget:
                        reserve = self.budget.reserve if optional else 0.5
                        seconds = self.budget.left - reserve
                    options = await printed_peer(
                        raw,
                        path,
                        selected,
                        cache=self.pdf_cache(register=True),
                        seconds=seconds,
                        also=self.planned_fields,
                    )
                elif ext in TEXT:
                    options = await asyncio.to_thread(
                        labelled_peer, raw, path, selected, cache=self.parsed
                    )
                else:
                    options = await asyncio.to_thread(
                        discover,
                        raw,
                        path,
                        locator,
                        cache=self.parsed,
                        cited=cited.get(path),
                        only=only,
                        form_version=self.form_versions.get(path),
                    )
            except (taskbridge.Cancelled, Exhausted):
                raise
            except NoMatch:
                continue
            except Exception:
                # A duplicate, parse failure or truncated read is not proof
                # that no competing revision exists in that file.
                incomplete = True
                continue
            # Keep adverse records through collection. A later file can
            # identify the same revision as governing.
            found.extend(options)
            if len(found) > 64:
                return [], True
        return found, incomplete

    async def block(self, path):
        # A cached read still contributes evidence, even when the file was
        # consulted only to exclude a competing issue.
        self.touched.add(path)
        if path in self.failed:
            raise ValueError("unreadable or oversized evidence")
        if self.budget and self.budget.left < min(1.0, self.budget.seconds * 0.1):
            raise Exhausted("primary check incomplete")
        if path not in self.blocks:
            try:
                raw = await self.io.read(path)
            except (taskbridge.TaskError, ValueError, OSError):
                # Keep a consistent read set for this audit. A separate
                # recheck starts from an empty cache and may retry.
                self.failed.add(path)
                raise
            if sum(map(len, self.blocks.values())) + len(raw) > MAX_PROJECT:
                self.failed.add(path)
                raise ValueError("source budget")
            self.blocks[path] = raw
        return self.blocks[path]

    async def read(self, loc):
        path = primary_path(self.io, loc["path"], self.output)
        allowed = self._worksheet_access(path)
        if allowed and allowed != loc.get("sheet"):
            raise ValueError("the requested worksheet does not match this location")
        raw = await self.block(path)
        if PurePosixPath(path).suffix.lower() == ".pdf":
            return await pdf_series(
                raw,
                {**loc, "path": path},
                cache=self.pdf_cache(),
                seconds=self.budget.left if self.budget else 12,
                also=self.page_fields.get((path, loc.get("page", 1)), ()),
            )
        return await asyncio.to_thread(read_series, raw, {**loc, "path": path}, cache=self.parsed)

    def _worksheet_access(self, path):
        if not path.lower().endswith(".xlsx"):
            return ""
        c = self.io.contracts
        opening = source_opening(c.instruction, c.workdir)
        if opening and opening.path == path and opening.sheet:
            return opening.sheet
        if _SHEET_ACCESS.search(c.instruction):
            raise ValueError("resolve worksheet access before comparing its records")
        return ""

    async def gather(self, locators: list[dict], outputs: tuple[str, ...]):
        explicit = []
        incomplete = False
        for loc in locators:
            try:
                group = await self.read(loc)
            except (taskbridge.Cancelled, Exhausted):
                raise
            except Exception:
                incomplete = True
                continue
            explicit.extend((loc, reading) for reading in group)
            if len(explicit) > 64:
                return [], True
        readings = [r for _, r in explicit]
        if incomplete or not explicit:
            return readings, incomplete
        # An omitted successor must be printed on an explicitly named input,
        # with the same record selector and a link to an already known revision.
        anchor = next(
            (
                (loc, r)
                for loc, r in sorted(explicit, key=lambda pair: pair[1].source.id)
                if (loc.get("match") and PurePosixPath(r.source.path).suffix.lower() in TABLES)
                or any(subject(k) for k, _ in r.entity)
            ),
            None,
        )
        if anchor is None:
            return readings, False
        locator, selected = anchor
        identified = any(subject(k) for k, _ in selected.entity)
        if selected.source.method == "labelled text" or locator.get("cell"):
            locator = {"match": dict(selected.entity), "field": selected.field}
        elif not locator.get("match"):
            # A single table row can print an identity even without a selector.
            # Use it to find competing issues, never to choose a different row.
            locator = {**locator, "match": dict(selected.entity)}
        formats = TABLES | TEXT if identified else TABLES
        known = {r.source.path for r in readings}
        # An addressed row may have a competing record in another worksheet,
        # a sibling JSON register or the rest of an indexed JSON array.
        cited: dict[str, set[str | tuple[str, ...]]] = {}
        for loc, reading in explicit:
            src = reading.source
            if src.method == "json" and reading.entity:
                route = tuple(map(str, loc.get("json_path", ())))
                cited.setdefault(src.path, set()).add(route)
            elif (
                loc.get("sheet")
                and src.path.lower().endswith(".xlsx")
                and any(subject(k) for k, _ in reading.entity)
                and (src.revision or src.status or src.supersedes)
                and not self._worksheet_access(src.path)
            ):
                cited.setdefault(src.path, set()).add(loc["sheet"])
        candidates = sorted(
            path
            for path in ((self.io.contracts.sources | self.required_paths) - known) | cited.keys()
            if PurePosixPath(path).suffix.lower() in formats
            and path != self.output
            and path not in self.io.contracts.outputs
            and path not in self.io.written
        )
        if not candidates:
            return readings, False
        # The indivisible decision is whether this *measurement* has any
        # competing issue in the named files. Budget the whole search, not
        # the first few names. Already committed reads never use a slot for
        # discretionary discovery, even when the other input comes later.
        stale = all(r.source.status in STALE for r in readings)
        required, optional = [], []
        for path in candidates:
            if stale or path in self.blocks or path in self.required_paths:
                required.append(path)
            else:
                optional.append(path)
        extra = []
        for paths, mandatory in ((required, True), (optional, False)):
            if not paths:
                continue
            seconds = self.budget.left - self.budget.reserve if self.budget else 60
            remaining = self.budget.token_cap - self.budget.spent if self.budget else 1
            estimate = sum(
                0.02 if path in self.blocks else 1.25 if path.lower().endswith(".pdf") else 0.15
                for path in paths
            )
            check = Action(
                f"{selected.source.id}/{len(paths)}",
                "revision-required" if mandatory else "revision-links",
                outputs,
                Action.risk(stale, False, 0.9, 0.5),
                1 if outputs else 0.5,
                estimate,
                mandatory=mandatory,
            )
            if (not mandatory and estimate > seconds) or not self.schedule.choose(
                [check], seconds, remaining
            ):
                return readings, True
            start = perf_counter()
            try:
                options, partial = await self._peers(
                    paths, locator, selected, optional=not mandatory, cited=cited
                )
            finally:
                self.schedule.observe(check, perf_counter() - start)
            incomplete |= partial
            extra.extend(options)
            if len(extra) + len(readings) > 64:
                return readings, True
        # Reach a fixed point before choosing. A later file may link via a
        # second intermediate revision found after it in the sort order.
        notices = [r for r in extra if isinstance(r, IssueNotice)]
        extra = [r for r in extra if not isinstance(r, IssueNotice)]
        inactive = [r for r in extra if r.source.status in STALE | DRAFT]
        issued = {r.source.revision for r in readings if r.source.revision}
        while extra:
            found = [
                r
                for r in extra
                if r.source.supersedes in issued
                and r.source.revision
                and r.source.status in ACTIVE | INTERMEDIATE
            ]
            if not found:
                break
            readings.extend(found)
            issued.update(r.source.revision for r in found)
            extra = [r for r in extra if r not in found]
        # A disconnected record cannot replace a stale issue. It can still
        # contradict a live issue for the exact same entity. Let resolution
        # compare units, frames, revision metadata and values in that case.
        extra = [r for r in extra if r.source.status not in STALE | DRAFT]
        if any(r.source.status not in STALE | DRAFT for r in readings):
            readings.extend(extra)
        elif extra:
            incomplete = True

        # A matching withdrawal can disprove authority, even when its
        # magnitude agrees exactly. Include it only after the complete
        # chain is known, including any superseded intermediates. Neither
        # drafts nor withdrawals may supply a link or a replacement value.
        issues = {r.source.revision: r.source for r in readings if r.source.revision}
        known_ids = {r.source.id for r in readings}
        for row in inactive:
            other = issues.get(row.source.revision)
            if (
                other is not None
                and row.source.id not in known_ids
                and row.source.disputes_issue(other)
            ):
                readings.append(row)
                known_ids.add(row.source.id)
        # Check explicit and discovered issues after resolving the entire
        # chain. Notices must never participate in the search for a successor.
        if notices:
            for i, row in enumerate(readings):
                conflicts = tuple(n.source for n in notices if n.contests(row))
                if conflicts:
                    readings[i] = replace(row, notices=conflicts)
        if len(readings) > len(explicit) and any(
            not loc.get("match") and r.source.method != "labelled text" for loc, r in explicit
        ):
            # A competing issue can invalidate an exact cell or unfiltered
            # record. Require an explicit reference to its replacement.
            proof = resolve(readings, selected.unit).proven
            if proof and set(proof).isdisjoint(r.source.id for _, r in explicit):
                incomplete = True
        return readings, incomplete
