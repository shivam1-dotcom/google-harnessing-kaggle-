"""Independent preconditions for a literal output from one explicit register.

A positive read permission and a fully consumed instruction are required.
No proposal, approval, or write is generated here.
"""

from __future__ import annotations

import asyncio
import csv
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from time import perf_counter

import taskbridge

from .checks import State, compare, result
from .checks.sheet_view import SheetVisibility
from .checks.sources import MAX_BYTES, rows_from, sheet_rows, workbook
from .evidence import Deliverable, Graph, Source, stable
from .fields import TOKEN
from .forms import extension, positive_inputs
from .io import sha
from .locations import INSPECT, json_table
from .requirements import FILE, Contracts, destination

TABLES = {".csv", ".tsv", ".json", ".xlsx"}
READ = re.compile(
    r"""(?:please )?(?:read|inspect|consult|examine|use|refer to) <source>"""
    r"""(?: (?:on |in )?(?:work)?sheet (?:"([^"]{1,31})"|'([^']{1,31})'|([\w -]{1,31})))?[.!] """,
    re.I,
)
LABEL = r"(?P<field>[\w][\w-]{0,47}(?: [\w-]{1,32}){0,3}?)"
KEY = (
    r"""(?P<id>ID|identifier|tag|asset|member|component|circuit|serial number)"""
    r"""\s*(?:[:=#]\s*| )(?P<key>[\w](?:[\w./-]{0,62}[\w])?)"""
)
DELIVER = r"(?:write|save|copy|put|store)"
LOOKUP = re.compile(
    rf"(?:find|locate|identify|look up) (?:the )?{LABEL}(?: (?:field|column))? for {KEY}[.!] "
    rf"{DELIVER} (?:(?:only|just) )?(?:the )?(?:unique )?value (?:to|in|into) <target> ",
    re.I,
)
DIRECT = re.compile(
    rf"for {KEY},? {DELIVER} (?:only|just) (?:the )?{LABEL}(?: (?:field|column))? "
    rf"(?:to|in|into) <target> ",
    re.I,
)
ABSENT = r"leave (?:the )?(?:output|file|output file) absent"
SKIP = rf"(?:{ABSENT}|do not create (?:the )?(?:output|file|output file))"
EXACT = re.compile(
    rf"only (?:on |(?:if|when) (?:there is )?)an? exact (?:(?P<label>[\w-]{{1,32}}) )?match"
    rf"(?: exists)?[.!] (?:{ABSENT} if there is no match|otherwise,? {SKIP}|"
    rf"if no match is found,? {SKIP})[.!]?",
    re.I,
)
AGREE = re.compile(
    rf"only (?:if|when) (?:the |all )?(?:matching )?(?:records|values) agree[.!] "
    rf"(?:{ABSENT} if the (?:values|records) disagree|otherwise,? {SKIP}|"
    rf"if they disagree,? {SKIP})[.!]?",
    re.I,
)
ID_ALIASES = {"id", "identifier"}


def _label(name):
    return " ".join(name.casefold().split())


def _aliases(name):
    return ID_ALIASES if name in ID_ALIASES else {name}


def _cell(v):
    # Preserve a literal token, including leading zeros and case. Numeric
    # spreadsheet cells can have display formats which change those tokens.
    if type(v) is not str or not TOKEN.fullmatch(v):
        raise ValueError("require an unambiguous literal cell")
    return v


def _records(source, raw, sheet, *, quantitative=False):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("missing or oversized input")
    if sheet:
        with workbook(raw) as wb:
            if wb.sheetnames.count(sheet) != 1 or wb[sheet].sheet_state != "visible":
                raise ValueError("expected a named visible worksheet")
            ws = wb[sheet]
            rows = sheet_rows(ws)
            if rows:
                SheetVisibility.read(
                    raw, ws._worksheet_path, measurement_rows=rows if quantitative else None
                ).require(range(1, len(rows) + 1), range(1, len(rows[0]) + 1))
    elif extension(source) == ".json":
        rows, header = json_table(raw, parse_float=Decimal) if quantitative else json_table(raw)
        if header:
            rows = [header, *rows]
    else:
        try:
            rows = rows_from(raw, source)
        except csv.Error as exc:
            raise ValueError("malformed delimited register") from exc
    if len(rows) < 2 or not rows[0] or any(len(r) != len(rows[0]) for r in rows):
        raise ValueError("require a complete register")
    if not all(type(h) is str for h in rows[0]):
        raise ValueError("require literal headings")
    labels = [_label(h) for h in rows[0]]
    if not all(labels) or len(set(labels)) != len(labels):
        raise ValueError("ambiguous headings")
    # SI prefixes are case sensitive. Preserve their spelling for quantitative review.
    return (rows[0] if quantitative else labels), rows[1:]


@dataclass(frozen=True)
class Finding:
    version: str
    value: bytes | None
    reason: str
    count: int

    def accepts(self, raw):
        if self.value is None:
            return raw is None
        return raw is not None and raw in (self.value, self.value + b"\n", self.value + b"\r\n")


@dataclass(frozen=True)
class RecordRule:
    instruction: str
    source: str
    path: str
    sheet: str
    column: str
    key: str
    field: str
    consensus: bool

    @staticmethod
    def register_request(c: Contracts, extensions):
        if len(c.sources) != 1 or c.excluded or c.denied or len(c.instruction) > 2048:
            return None
        text = c.instruction.strip()
        refs = list(FILE.finditer(text))
        if len(refs) != 2:
            return None
        first, second = refs
        try:
            source, path = (destination(next(x for x in m.groups() if x), c.workdir) for m in refs)
        except ValueError:
            return None
        if (
            {source} != c.sources
            or extension(path) != ".txt"
            or path == source
            or c.require_issue
            or not (
                (set(c.outputs) == {path} and c.outputs[path].strength == "hard" and not c.ambiguous)
                or (not c.outputs and c.ambiguous == {path})
            )
        ):
            return None
        # "Copy ... only if" is ambiguous to the generic direction parser.
        # Resolve only the destination after consuming the entire condition.
        if not positive_inputs(replace(c, ambiguous=set()), extensions=extensions, direct=INSPECT):
            return None
        body = (
            text[: first.start()]
            + "<source>"
            + text[first.end() : second.start()]
            + "<target>"
            + text[second.end() :]
        )
        opening = READ.match(body)
        if not opening:
            return None
        sheet = next((s for s in opening.groups() if s), "")
        if bool(sheet) != (extension(source) == ".xlsx") or sheet != sheet.strip():
            return None
        return source, path, sheet, body[opening.end() :]

    @classmethod
    def attach(cls, c: Contracts):
        parsed = cls.register_request(c, TABLES)
        if not parsed:
            return None
        source, path, sheet, body = parsed
        request = LOOKUP.match(body) or DIRECT.match(body)
        if not request:
            return None
        key = request["key"]
        column = _label(request["id"])
        field = _label(request["field"])
        exact = EXACT.fullmatch(body, request.end())
        agree = AGREE.fullmatch(body, request.end())
        if (
            not (agree or exact)
            or field in _aliases(column)
            or (exact and exact["label"] and _label(exact["label"]) not in _aliases(column))
            or not any(ch.isdigit() for ch in key)
            or re.search(
                r"\b(?:first|last|latest|current|valid|average|if|optional|minimum|maximum|rounded|converted|total|not|except|without|all|newest)\b",
                field,
            )
        ):
            return None
        if path in c.ambiguous:
            c.ambiguous.remove(path)
            c.declare(path, "literal field subject to the stated register condition")
        return cls(c.instruction, source, path, sheet, column, key, field, bool(agree))

    def trace(self, request, finding, raw):
        """Pin the full register, since another matching row can reverse the decision."""
        version = finding.version
        graph = Graph()
        source = graph.put(
            Source(
                stable("register", self.source, self.sheet, version, self.column, self.key),
                self.source,
                "",
                "",
                f"{self.sheet} all exact {self.column} matches for {self.key}".strip(),
                "literal field with agreement" if self.consensus else "literal field",
                "explicitly named register",
                version,
            )
        )
        node = graph.put(
            Deliverable(
                stable("file", self.path), self.path, ".txt", (self.field,), (source,), sha(raw), "PASS"
            )
        )
        graph.link(source, "written-to", node)
        graph.link(node, "satisfies", graph.put(request))
        return graph

    def inspect(self, raw: bytes) -> Finding:
        labels, rows = _records(self.source, raw, self.sheet)
        matches = [j for j, h in enumerate(labels) if h in _aliases(self.column)]
        if len(matches) != 1 or self.field not in labels:
            raise ValueError("missing or ambiguous identifier or result column")
        k = matches[0]
        v = labels.index(self.field)
        hits = []
        for row in rows:
            if _cell(row[k]) != self.key:
                continue
            value = row[v]
            if type(value) is int and extension(self.source) == ".json":
                value = str(value)
            if (
                type(value) is not str
                or len(value) > 200
                or not re.fullmatch(r"[\w][\w./:+%°()-]{0,127}(?: [\w./:+%°()-]+)*", value)
            ):
                raise ValueError("expected one plain literal without calculation")
            hits.append(value)
        version = sha(raw)
        if not hits:
            if self.consensus:
                raise ValueError("no records to compare for agreement")
            return Finding(
                version, None, "No exact identifier match. The output must remain absent.", 0
            )
        if len(set(hits)) != 1:
            if not self.consensus:
                raise ValueError("the exact identifier has conflicting values")
            return Finding(
                version, None, "The matching values disagree. The output must remain absent.", len(hits)
            )
        return Finding(version, hits[0].encode(), "", len(hits))

    async def read(self, io, instruction, pinned):
        c = io.contracts
        if (
            instruction != self.instruction
            or c.instruction != self.instruction
            or self.path not in c.outputs
            or c.sources != {self.source}
            or c.denied
            or c.excluded
            or c.ambiguous
            or c.conditions
            or c.apps
        ):
            raise ValueError("the register request or access conditions changed")
        raw = await io.read(self.source)
        if pinned is not None and sha(raw) != pinned:
            raise ValueError("the source changed after delivery")
        try:
            return await asyncio.to_thread(self.inspect, raw)
        except Exception as exc:
            # A malformed archive, unsupported display or incomplete record is
            # inconclusive. It must never become an empty list of matches.
            raise ValueError("cannot confirm the exact register and literal cells") from exc

    async def require(self, io, instruction, pinned, raw):
        f = await self.read(io, instruction, pinned)
        if f.value is None:
            raise ValueError(f.reason)
        if not f.accepts(raw):
            raise ValueError(
                f.reason
                or "Use only the literal field for the exact identifier. Check all matching records."
            )
        return f

    async def review(self, io, instruction, pinned, raw):
        start = perf_counter()
        key = "register-condition/" + self.path
        meta = dict(start=start, outputs=(self.path,), evidence=(self.source,))
        try:
            found = await self.read(io, instruction, pinned)
        except (OSError, ValueError, taskbridge.TaskError):
            return result(
                key,
                State.UNKNOWN,
                "unconfirmed",
                "complete current source",
                **meta,
                reason="Unable to confirm the register condition and current delivery.",
            ), False
        digest = io.written.get(self.path)
        hold = found.value is None
        if hold:
            valid = raw is None and digest is None and pinned is None
        else:
            valid = found.accepts(raw) and digest == sha(raw) and found.version == pinned
        observed = dict(version=found.version, matches=found.count, present=raw is not None)
        expected = "file absent" if hold else "verified literal delivery"
        return compare(
            key,
            valid,
            observed,
            expected,
            **meta,
            reason=found.reason or "Check the current literal against the exact identifier.",
        ), hold and valid
