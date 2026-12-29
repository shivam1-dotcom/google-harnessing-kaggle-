"""Explicit literal register projections with source and destination witnesses."""

from __future__ import annotations

import asyncio
import csv
import io
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from time import perf_counter

import taskbridge

from .checks import Check, State, compare, result
from .checks.files import select_rows
from .checks.sources import ACTIVE, MAX_BYTES
from .evidence import Deliverable, Graph, Source, stable
from .io import sha
from .requirements import Contracts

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


def focus(c: Contracts) -> bool:
    if (
        len(c.sources) != 1
        or len(c.outputs) != 1
        or c.apps
        or c.members
        or c.ambiguous
        or c.denied
        or len(c.instruction) > 1800
        or not SUBSET.search(c.instruction)
    ):
        return False
    source = next(iter(c.sources))
    path, request = next(iter(c.outputs.items()))
    return (
        source != path
        and request.strength == "hard"
        and PurePosixPath(source).suffix.lower() in REGISTER
        and PurePosixPath(path).suffix.lower() in REPORTS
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
        conditions = list(HOLD.finditer(c.instruction))
        queries = list(ID_LIST.finditer(c.instruction))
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
        if (
            not columns
            or selection["id_field"] not in columns
            or TRANSFORM.search(c.instruction)
            or not SUBSET.search(c.instruction)
        ):
            raise ValueError("literal copy needs all headings including the ID and no transformations")
        if selection["missing"] or selection["repeated"]:
            raise ValueError("missing or repeated IDs prevent an exact projection")
        if (
            len(columns) > 120
            or len(c.instruction) > 32000
            or any(
                not re.search(r"(?<![\w-])" + re.escape(x) + r"(?![\w-])", c.instruction)
                for x in [*ids, *columns]
            )
        ):
            raise ValueError("spell requested IDs and columns exactly as in the task")
        check_list(c.instruction, "IDs", ids)
        check_list(c.instruction, "columns", columns)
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

    def record(self, raw):
        if self.verify(raw).state != State.PASS:
            raise ValueError("invalid projection readback")
        self.graph.put(replace(self.graph.nodes[self.node], version=sha(raw), read_back="PASS"))

    def current(self, observed: str | None) -> Check:
        ok = observed == self.version
        if not ok:
            for dep in self.graph.nodes[self.node].dependencies:
                self.graph.invalidate(dep)
        else:
            self.graph.confirm(self.node)
        return result(
            "projection/source/" + self.path,
            State.PASS if ok else (State.FAIL if observed else State.UNKNOWN),
            observed or "unavailable",
            self.version,
            outputs=(self.path,),
            evidence=self.graph.nodes[self.node].dependencies,
            reason="Check the original register again if the version has changed.",
        )
