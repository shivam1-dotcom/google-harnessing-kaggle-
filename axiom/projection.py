"""Explicit literal register projections with source and destination witnesses."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from time import perf_counter

import taskbridge

from .checks import Check, State, compare, result
from .checks.files import select_rows
from .checks.sources import ACTIVE, MAX_BYTES
from .evidence import Deliverable, Graph, Source, stable
from .io import TaskIO, sha
from .requirements import FILE, Contracts, destination, source_opening, technical_token

DELIMITERS = {".csv": ",", ".tsv": "\t"}
REGISTER = frozenset({*DELIMITERS, ".xlsx"})
REPORTS = frozenset({*DELIMITERS, ".txt", ".md", ".json"})
SUBSET = re.compile(
    r"\b(?:look\s*up|select|extract|fetch|copy|IDs?|tags?|records?|rows?|retrieve)\b", re.I
)
TRANSFORM = re.compile(
    r"\b(?:conver\w*|round\w*|transfor\w*|normaliz\w*|normalis\w*|rescal\w*|renam\w*|"
    r"calculat\w*|sum(?:mar\w*)?|compute\w*|products?|sort\w*|transpose\w*|replace\s+values?|"
    r"multiply|divide|append\w*|without (?:a |the )?header|no header)\b",
    re.I,
)
NUMBER = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")


def directions(c: Contracts, source: str, target: str) -> str:
    """Names carry no instructions, requested values, or selection criteria."""

    def mask(match: re.Match) -> str:
        if not technical_token(match):
            name = next(group for group in match.groups() if group)
            try:
                path = destination(name, c.workdir)
            except ValueError:
                return match[0]
            if path in (source, target) and PurePosixPath(path).suffix.lower() in REGISTER | REPORTS:
                # A non-word sentinel keeps words apart without forming a new
                # phrase or treating the dot in the extension as a sentence end.
                return "\0"
        return match[0]

    text = c.instruction
    if PurePosixPath(source).suffix.lower() == ".xlsx":
        opened = source_opening(text, c.workdir)
        if opened and opened.path == source and opened.sheet:
            start, end = opened.sheet_span
            text = text[:start] + "\0" + text[end:]
    return FILE.sub(mask, text)


def focus(c: Contracts) -> bool:
    if (
        len(c.sources) != 1
        or len(c.outputs) != 1
        or c.apps
        or c.members
        or c.ambiguous
        or c.denied
        or len(c.instruction) > 1800
    ):
        return False
    source = next(iter(c.sources))
    path, request = next(iter(c.outputs.items()))
    return (
        source != path
        and request.strength == "hard"
        and PurePosixPath(source).suffix.lower() in REGISTER
        and PurePosixPath(path).suffix.lower() in REPORTS
        and SUBSET.search(directions(c, source, path)) is not None
    )


def literal(value):
    if not value.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    trimmed = re.sub(r"^[\ufeff\s]+", "", value)
    return bool(trimmed and (trimmed[0] not in "=+-@＝＋－＠" or NUMBER.fullmatch(trimmed)))


def check_list(text: str, label: str, actual: list[str]) -> None:
    """Retain unambiguous requested lists independently of model-selected rows."""
    for match in re.finditer(
        r"\b" + label + r"(?:[ \t]*[:=][ \t]*|[ \t]+)([^\n.;]{1,2400})(?=[\n.;]|$)", text, re.I
    ):
        sequence = re.split(
            r"\s+in\s+(?:(?:this|that|the|listed|given|exact)\s+)*order\b",
            match[1],
            maxsplit=1,
            flags=re.I,
        )[0].strip()
        items = [v.strip(" \t\"'\x60") for v in sequence.split(",")]
        if not items or not all(re.fullmatch(r"[\w-]{1,200}", v) for v in items):
            continue
        if items != actual:
            raise ValueError("respect all listed " + label + " in the specified order")


GAP = r"(?:missing|absent|not present|not found)"
REPEAT = r"(?:duplicate(?:d)?|repeated|not unique)"
HOLD = re.compile(
    r"\b(?:if|when)\s+(?:(?:any|one|an?)\s+)?(?:(?:requested|listed|required)\s+)?"
    r"(?:ID|identifier|record|key|tag)\s+(?:is\s+)?(?P<fault>" + GAP + "|" + REPEAT + r")"
    r"(?:\s+or\s+(?P<second>" + GAP + "|" + REPEAT + r"))?\s*[,;:]?\s*(?:then\s+)?"
    r"(?:(?:create|write|save|produce|issue)\s+no\s+(?:output|file)|"
    r"(?:do not|never|don't|don't ever|must not)\s+(?:create|write|save|produce|issue)\s+"
    r"(?:(?:the|a|any)\s+)?(?:output|file|report))"
    r"(?:[ \t]+and[ \t]+(?:report|explain|identify|state|name|list|flag|describe|mention)"
    r"\b(?![^.!?\n]{0,140}\b(?:unless|except|instead|otherwise|until|but|if|when)\b)[^.!?\n]{0,140})?"
    r"[ \t]*(?:[.!?\n]|$)",
    re.I,
)
ID_LIST = re.compile(
    r"(?<![\w-])(?P<field>[\w-]{1,80})\s+(?i:IDs)\s*[:=]?\s*"
    r"(?P<values>[\w-]+(?:\s*,\s*[\w-]+){0,79})"
    r"(?:[ \t]+(?i:in (?:this|that|the given|the listed) order))?[ \t]*(?:[.!?\n]|$)"
)


@dataclass(frozen=True)
class Coverage:
    source: str
    path: str
    field: str
    ids: tuple[str, ...]
    gaps: bool
    duplicates: bool

    @classmethod
    def bind(cls, c):
        if not focus(c):
            return None
        origin = next(iter(c.sources))
        text = directions(c, origin, next(iter(c.outputs)))
        conditions = list(HOLD.finditer(text))
        queries = list(ID_LIST.finditer(text))
        if (
            len(conditions) != 1
            or len(queries) != 1
            or PurePosixPath(origin).suffix.lower() not in DELIMITERS
        ):
            return None
        condition = conditions[0]
        field = queries[0]["field"]
        ids = tuple(x.strip() for x in queries[0]["values"].split(","))
        if (
            len(set(ids)) != len(ids)
            or max(map(len, ids)) > 200
            or field.casefold()
            in {
                "the",
                "these",
                "include",
                "requested",
                "following",
                "for",
                "use",
                "listed",
                "select",
                "find",
                "copy",
                "extract",
            }
        ):
            return None
        faults = [condition["fault"], condition["second"] or ""]
        return cls(
            origin,
            next(iter(c.outputs)),
            field,
            ids,
            any(re.fullmatch(GAP, x, re.I) for x in faults),
            any(re.fullmatch(REPEAT, x, re.I) for x in faults),
        )

    async def read(self, io):
        raw = await io.read(self.source)
        selected = await asyncio.to_thread(
            select_rows, raw, self.source, id_field=self.field, ids=list(self.ids), columns=[self.field]
        )
        issues = []
        if self.gaps and selected["missing"]:
            issues.append("missing IDs " + ", ".join(selected["missing"]))
        if self.duplicates and selected["repeated"]:
            issues.append("duplicated IDs " + ", ".join(selected["repeated"]))
        return selected["sha256"], ". ".join(issues)

    async def require(self, io, dependencies):
        observed, reason = await self.read(io)
        if reason:
            raise ValueError("Withhold the output. " + reason)
        if dependencies.setdefault(self.source, observed) != observed:
            raise ValueError("register changed during review")

    async def review(self, io, raw):
        """Return a check and whether this condition explicitly replaces delivery."""
        start = perf_counter()
        meta = dict(start=start, evidence=(self.source,), outputs=(self.path,))
        key = "coverage/" + self.path
        try:
            _, issue = await self.read(io)
        except (ValueError, OSError, taskbridge.TaskError):
            return result(
                key,
                State.UNKNOWN,
                "unavailable",
                "verified ID coverage",
                **meta,
                reason="Unable to check all requested IDs.",
            ), False
        if issue:
            return compare(
                key,
                raw is None,
                "absent" if raw is None else "present",
                "withheld file",
                reason="Withhold the output. " + issue,
                **meta,
            ), True
        return result(key, State.PASS, "no hold", "requested ID checks", **meta), False


@dataclass(frozen=True)
class Projection:
    path: str
    source: str
    version: str
    delimiter: str
    table: tuple[tuple[str, ...], ...]
    graph: Graph
    node: str

    @classmethod
    def bind(cls, c, selection, path, columns, ids):
        origin = selection["path"]
        if PurePosixPath(origin).suffix.lower() == ".xlsx":
            if selection.get("visibility") != "dimensions-checked":
                raise ValueError("literal copy requires a visible worksheet selection")
            opened = source_opening(c.instruction, c.workdir)
            if opened and opened.path == origin and opened.sheet and opened.sheet != selection["sheet"]:
                raise ValueError("use the requested worksheet for the literal copy")
        request = c.outputs.get(path)
        ext = PurePosixPath(path).suffix.lower()
        if (
            not request
            or request.strength != "hard"
            or origin not in c.sources
            or path == origin
            or c.permit(path) != path
            or ext not in DELIMITERS
        ):
            raise ValueError("use a named register and a required new CSV or TSV destination")
        if len(c.instruction) > 32000:
            raise ValueError("spell requested IDs and columns exactly as in the task")
        text = directions(c, origin, path)
        if (
            not columns
            or selection["id_field"] not in columns
            or TRANSFORM.search(text)
            or not SUBSET.search(text)
        ):
            raise ValueError("literal copy needs all headings including the ID and no transformations")
        if selection["missing"] or selection["repeated"]:
            raise ValueError("missing or repeated IDs prevent an exact projection")
        if len(columns) > 120 or any(
            not re.search(r"(?<![\w-])" + re.escape(x) + r"(?![\w-])", text) for x in [*ids, *columns]
        ):
            raise ValueError("spell requested IDs and columns exactly as in the task")
        check_list(text, "IDs", ids)
        check_list(text, "columns", columns)
        headings = selection["headings"]
        if [row[1] for row in selection["rows"]] != ids:
            raise ValueError("incorrect selection order")
        version = selection["sha256"]
        records = [tuple(columns)]
        graph = Graph()
        deps = []
        for row in selection["rows"]:
            data = dict(zip(headings, row[1:], strict=True))
            meta = {k.casefold(): v for k, v in data.items()}
            if "status" in meta and meta["status"].strip().casefold() not in ACTIVE:
                raise ValueError("resolve the applicable revision before exporting")
            values = tuple(data[name] for name in columns)
            records.append(values)
            ref = stable(
                "selection", origin, version, selection["sheet"], selection["header_row"], row[0]
            )
            locator = f"{selection['sheet']} header {selection['header_row']} record {row[0]}"
            deps.append(
                graph.put(
                    Source(
                        ref,
                        origin,
                        meta.get("revision", ""),
                        meta.get("status", ""),
                        locator,
                        "literal table cells",
                        "named register and exact unique ID",
                        meta.get("lineage") or version,
                        meta.get("supersedes", ""),
                        meta.get("frame", ""),
                    )
                )
            )
        if not all(literal(v) for row in records for v in row):
            raise ValueError("blank, control or formula-like fields need explicit review")
        node = graph.put(
            Deliverable(stable("projection", path), path, ext, tuple(columns), tuple(deps))
        )
        graph.link(node, "satisfies", graph.put(request))
        for dep in deps:
            graph.link(dep, "written-to", node)
        return cls(path, origin, version, DELIMITERS[ext], tuple(records), graph, node)

    def render(self):
        buffer = io.StringIO(newline="")
        csv.writer(buffer, delimiter=self.delimiter, lineterminator="\r\n").writerows(self.table)
        return buffer.getvalue().encode()

    def verify(self, raw: bytes | None) -> Check:
        start = perf_counter()
        correct = False
        if raw and len(raw) <= min(MAX_BYTES, 4 * len(self.render()) + 32):
            try:
                parser = csv.reader(
                    io.StringIO(raw.decode("utf-8-sig"), newline=""),
                    delimiter=self.delimiter,
                    strict=True,
                )
                correct = all(
                    tuple(row) == expected for row, expected in zip(parser, self.table, strict=True)
                )
            except (ValueError, csv.Error, UnicodeError):
                pass
        return compare(
            "projection/" + self.path,
            correct,
            "literal rows" if correct else "changed or missing fields",
            "exact headings, fields and order",
            start=start,
            outputs=(self.path,),
            evidence=self.graph.nodes[self.node].dependencies,
            reason="Reconcile selected fields against the original source version.",
        )

    def replay(self, raw: bytes | None) -> Check:
        """Recompute the content check. Only a paired review can confirm freshness."""
        return self.verify(raw)

    def committed(self, version: str | None) -> bool:
        node = self.graph.nodes.get(self.node)
        return bool(
            version
            and isinstance(node, Deliverable)
            and node.path == self.path
            and node.version == version
            and node.read_back == "PASS"
        )

    def record(self, raw):
        if self.verify(raw).state != State.PASS:
            raise ValueError("invalid projection readback")
        self.graph.put(replace(self.graph.nodes[self.node], version=sha(raw), read_back="PASS"))

    def current(self, observed: str | None) -> Check:
        ok = observed == self.version
        node = self.graph.nodes.get(self.node)
        dependencies = node.dependencies if isinstance(node, Deliverable) else ()
        if not ok:
            for dep in dependencies:
                self.graph.invalidate(dep)
        return result(
            "projection/source/" + self.path,
            State.PASS if ok else (State.FAIL if observed else State.UNKNOWN),
            observed or "unavailable",
            self.version,
            outputs=(self.path,),
            evidence=dependencies,
            reason="Check the original register again if the version has changed.",
        )

    def reconcile(
        self, observed_source: str | None, observed_output: str | None, saved: str | None
    ) -> list[Check]:
        """Confirm one pair after all reads finish. A source check alone is insufficient."""
        self.graph.stale.add(self.node)
        source = self.current(observed_source)
        matched = self.committed(saved) and observed_output == saved
        if matched and source.state == State.PASS:
            try:
                self.graph.confirm(self.node)
            except ValueError:
                matched = False
        if matched:
            return [source]
        if self.node in self.graph.nodes:
            self.graph.invalidate(self.node)
        return [
            source,
            result(
                "projection/receipt/" + self.path,
                State.FAIL if observed_output and saved and observed_output != saved else State.UNKNOWN,
                "unchecked or changed",
                "verified bytes from the original publication and current dependencies",
                outputs=(self.path,),
                reason="Recheck the delivery and its source before relying on this file.",
            ),
        ]


FIELDS = re.compile(
    r"\b(?i:columns|fields)(?:[ \t]*[:=][ \t]*|[ \t]+)"
    r"(?P<names>[\w-]+(?:[ \t]*,[ \t]*[\w-]+){1,79})"
    r"(?:[ \t]+(?i:in (?:this|that|the given|the listed) order))?[ \t]*(?:[.!?\n]|$)"
)
KEEP = re.compile(
    r"\b(?:if|when) (?:the )?(?:destination|target|output(?: file)?) (?:already )?exists,? "
    r"(?:do not|never|don't) (?:replace|overwrite|change|modify) (?:it|the (?:file|destination|target))\b",
    re.I,
)
VERBATIM = re.compile(
    r"\b(?:literal (?:text|spelling|values?|strings?|cells?)|verbatim|"
    r"(?:copy|transfer|reproduce) (?:the |all )?(?:printed |selected )?(?:cells?|values?|text) exactly)\b",
    re.I,
)
QUALIFIER = re.compile(
    r"\b(?:if|unless|before|after|until|only when|only if|when|except|without|instead|never|"
    r"do not|don't|cannot|must not|should not|avoid|ignore|skip|omit|excluding|exclude|"
    r"forbidden|unopened|restricted|prohibited|permission|clearance|authori[sz]ation|"
    r"may not|shall not|not permitted|access (?:is )?denied|"
    r"optional\w*|sample|example|reverse\w*|partial\w*|latest|earliest|previous|"
    r"filter\w*|combine\w*|merge\w*|map\w*|translate\w*|group by|deduplicat\w*|"
    r"unique only|derive\w*|change\w*|reformat\w*|trim\w*|anonymi\w*|mask\w*|"
    r"uppercase|lowercase|percent\w*|scale\w*|subtotal\w*|add\w*|remove\w*|"
    r"only(?!\s+(?:the\s+)?(?:columns|fields)\b)|meeting|greater|less than|nonzero|where|matching|threshold\w*|"
    r"first|last|top|bottom|maximum|minimum|highest|lowest|limit|subset|between|"
    r"delimiter|semicolon|preamble|header (?:on )?(?:line|row)|no (?:file|output|copy))\b",
    re.I,
)


@dataclass(frozen=True)
class RegisterRequest:
    """Exact selection from explicit instructions, with no inferred transforms."""

    source: str
    target: str
    field: str
    ids: tuple[str, ...]
    columns: tuple[str, ...]
    sheet: str = ""
    keep: bool = False

    @classmethod
    def bind(cls, c: Contracts):
        if c.conditions or not focus(c):
            return None
        source = next(iter(c.sources))
        dest = next(iter(c.outputs))
        text = directions(c, source, dest)
        if PurePosixPath(dest).suffix.lower() not in DELIMITERS or not VERBATIM.search(text):
            return None
        # Prefetch only a simple affirmative source sentence. Do not collect
        # evidence from a negated example or from a file merely mentioned.
        opened = source_opening(c.instruction, c.workdir)
        if (
            not opened
            or opened.withheld
            or opened.path != source
            or not PurePosixPath(source).is_relative_to(c.workdir)
            or (PurePosixPath(source).suffix.lower() == ".xlsx") != bool(opened.sheet)
        ):
            return None
        ids = list(ID_LIST.finditer(text))
        columns = list(FIELDS.finditer(text))
        if len(ids) != 1 or len(columns) != 1 or len(list(KEEP.finditer(text))) > 1:
            return None
        remaining = KEEP.sub("", text)
        if QUALIFIER.search(remaining) or TRANSFORM.search(text):
            return None
        if not re.search(r"\b(?:copy|extract|look up|select|find|retrieve|transfer)\b", text, re.I):
            return None
        # A second, differently worded list is ambiguous even if it did
        # not fit the grammar of the first one.
        if (
            len(re.findall(r"\bIDs\b", text, re.I)) != 1
            or len(re.findall(r"\b(?:columns|fields)\b", text, re.I)) != 1
        ):
            return None
        keys = tuple(t.strip() for t in ids[0]["values"].split(","))
        fields = tuple(t.strip() for t in columns[0]["names"].split(","))
        if (
            len(set(keys)) != len(keys)
            or len(set(fields)) != len(fields)
            or max(map(len, keys + fields)) > 80
            or ids[0]["field"] not in fields
            or sum(map(len, keys + fields)) > 1200
        ):
            return None
        return cls(source, dest, ids[0]["field"], keys, fields, opened.sheet, bool(KEEP.search(text)))


@dataclass(frozen=True)
class Retained:
    path: str
    version: str

    def verify(self, data: bytes | None) -> Check:
        observed = sha(data)
        return result(
            "preserved/" + self.path,
            State.PASS if observed == self.version else State.FAIL if observed else State.UNKNOWN,
            observed or "unavailable",
            self.version,
            evidence=(self.path,),
            outputs=(self.path,),
            reason="The user requires this existing file to remain unchanged.",
        )


@dataclass(frozen=True)
class SelectionOffer:
    request: RegisterRequest
    proposal: Projection

    @property
    def preview(self):
        # No source cell contents in the controller instructions.
        return dict(
            source=self.request.source,
            sheet=self.request.sheet,
            matching_field=self.request.field,
            requested_ids=self.request.ids,
            columns=self.request.columns,
            destination=self.request.target,
            unique_records=len(self.proposal.table) - 1,
        )

    def display(self, clean) -> str | None:
        """The worker may approve only a complete and unchanged preview."""
        try:
            data = json.dumps({**self.preview, "table": self.proposal.table}, ensure_ascii=False)
            return data if len(data.encode()) <= 5400 and clean(data) == data else None
        except (ValueError, TypeError):
            return None


async def prepare_selection(io: TaskIO, budget) -> SelectionOffer | Retained | None:
    query = RegisterRequest.bind(io.contracts)
    if not query or budget.left - budget.reserve < 5:
        return None
    try:
        async with asyncio.timeout(min(10.0, budget.left - budget.reserve)):
            prior = await io.read(query.target, missing=True)
            if prior is not None:
                return Retained(query.target, sha(prior)) if query.keep else None
            raw = await io.read(query.source)
            rows = await asyncio.to_thread(
                select_rows,
                raw,
                query.source,
                id_field=query.field,
                ids=list(query.ids),
                columns=list(query.columns),
                sheet=query.sheet,
                literal=True,
            )
            proposal = Projection.bind(
                io.contracts, rows, query.target, list(query.columns), list(query.ids)
            )
            return SelectionOffer(query, proposal)
    except (ValueError, KeyError, TypeError, ImportError, OSError, taskbridge.TaskError):
        # Unsupported formats, unavailable or ambiguous rows and malformed
        # requests stay on the ordinary review path. Never infer an approval.
        return None
