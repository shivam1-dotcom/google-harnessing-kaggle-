"""Offer source locations for an explicit entity. The worker interprets the evidence."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, replace

import taskbridge

from .checks import State, result
from .checks.sources import MAX_CELLS, Formula, document, rows_from, sheet_rows, workbook
from .evidence import Graph, Source, stable
from .forms import EXTENSIONS, extension, positive_inputs
from .io import sha
from .jsondata import InexactNumber, decode, wire_float
from .measurement import NUMBER, UNIT
from .requirements import Contracts, destination, extract_paths

FORMATS = EXTENSIONS | {".json", ".docx", ".pdf", ".xlsx"}
INSPECT = re.compile(r"^\s*(?:please\s+)?(?:read|inspect|consult|examine|use|refer to)\b", re.I)
TERM = re.compile(
    r"""\b(?:ID|identifier|tag|asset|member|component|circuit|serial number)\b"""
    r"""\s*(?:[:=#]\s*)?['"]?(?=[\w./-]{0,63}\d)([\w][\w./-]{0,62}[\w])['"]?(?=[,.:;!?)\s]|$)""",
    re.I,
)
PAGE = re.compile(r"\bpage\s+([1-9]\d{0,4})(?=\s*(?:[.,;]|$))", re.I)
SHEET = re.compile(
    r"""\b(?:work)?sheet\s+(?:"([^"\n]{1,31})"|'([^'\n]{1,31})'|([\w -]{1,31}))(?=\s*(?:[.,;]|$))""",
    re.I,
)
RISK = re.compile(
    r"\b(?:if|unless|before|after|until|except|exclude|excluded|ignore|skip|instead|restricted|"
    r"confidential|forbidden|permission|first obtain|password|do not touch|must not touch|leave unopened)\b",
    re.I,
)


def lookup_scope(c: Contracts) -> Contracts:
    # Permission to look up a literal does not select a governing document
    # for calculations. Keep this interpretation local to a plain lookup.
    if c.ambiguous:
        return replace(c, sources=c.sources | c.ambiguous, ambiguous=set())
    return c


def request(c: Contracts, *, subject: str | None = None):
    c = lookup_scope(c)
    if (
        len(c.outputs) != 1
        or len(c.sources) > 3
        or not positive_inputs(c, extensions=FORMATS, direct=INSPECT)
        or RISK.search(c.instruction)
    ):
        return None
    path, req = next(iter(c.outputs.items()))
    if req.strength != "hard" or extension(path) not in {".txt", ".md"}:
        return None
    keys = (
        {subject}
        if subject
        else {s for s in TERM.findall(c.instruction) if any(ch.isdigit() for ch in s)}
    )
    if len(keys) != 1:
        return None
    names = dict.fromkeys(destination(s, c.workdir) for _, s in extract_paths(c.instruction))
    inputs = {p: {} for p in names if p in c.sources}
    for suffix, pattern, label in [(".xlsx", SHEET, "sheet"), (".pdf", PAGE, "page")]:
        targets = [p for p in inputs if extension(p) == suffix]
        if targets:
            choices = list(pattern.finditer(c.instruction))
            if len(targets) != 1 or len(choices) != 1:
                return None
            value = next(v for v in choices[0].groups() if v)
            inputs[targets[0]][label] = int(value) if label == "page" else value
    return path, keys.pop(), inputs


@dataclass(frozen=True)
class NumericToken:
    text: str


def _record_number(token):
    try:
        return wire_float(token)
    except InexactNumber:
        return NumericToken(token)


def json_table(raw, *, parse_float=_record_number):
    data = decode(raw.decode("utf-8-sig"), parse_float=parse_float)
    if not isinstance(data, list) or not data:
        raise ValueError("require flat array")
    header = None
    if all(isinstance(x, dict) and x.keys() == data[0].keys() for x in data):
        names = list(data[0])
        header = names
        data = [[x[k] for k in names] for x in data]
    if (
        not all(isinstance(x, list) for x in data)
        or sum(map(len, data)) > MAX_CELLS
        or any(isinstance(v, (dict, list)) for x in data for v in x)
    ):
        raise ValueError("require a flat table")
    return data, header


def _locate(raw: bytes, path: str, key: str, options: dict):
    """Return bounded, complete hits in source order. No authority inference."""
    if not raw or len(raw) > 2_000_000:
        raise ValueError("document needs manual inspection")
    ext = extension(path)
    table = ext in {".csv", ".tsv", ".xlsx", ".json"}
    header = None
    if ext == ".xlsx":
        with workbook(raw) as book:
            ws = book[options["sheet"]]
            if ws.sheet_state != "visible":
                raise ValueError("sheet visibility")
            rows = sheet_rows(ws)
            sheet_path = ws._worksheet_path
    elif ext == ".json":
        rows, header = json_table(raw)
    elif table:
        rows = rows_from(raw, path)
    else:
        rows = document(raw, path, **options).splitlines()
    token = re.compile(r"(?<![\w./-])" + re.escape(key) + r"(?![\w/-]|\.\w)")
    hits = []
    for index, row in enumerate(rows, 1):
        match = any(str(v).strip() == key for v in row if v is not None) if table else token.search(row)
        if not match:
            continue
        if table and any(isinstance(v, Formula) for v in row):
            raise ValueError("formula needs independent evaluation")
        hits.append([index, row])
        if len(hits) > 16:
            raise ValueError("too many matches for the brief")
    if not hits:
        raise ValueError("no complete record")
    if ext == ".xlsx":
        from .checks.sheet_view import SheetVisibility

        SheetVisibility.read(raw, sheet_path).require(
            {1, *(i for i, _ in hits)}, range(1, len(rows[0]) + 1)
        )
    elif ext == ".docx":
        from .checks.word import check_register

        check_register(raw, rows)
    data = dict(path=path, **options, location="table row" if table else "text line", hits=hits)
    if header:
        data["fields"] = header
    elif hits[0][0] != 1 and len(str(rows[0])) <= 300:
        if table and any(isinstance(v, Formula) for v in rows[0]):
            raise ValueError("calculated header")
        data["first"] = rows[0]
    if ext in {".csv", ".tsv"}:
        data["location"] = "non-empty record"
    if ext == ".json":
        data["location"] = "array member"

        # Flat source tables cannot themselves contain JSON objects in cells.
        # Tag long numbers in the display only. The typed source stays intact.
        def shown(row):
            return [{"json_number": v.text} if isinstance(v, NumericToken) else v for v in row]

        data["hits"] = [[i, shown(row)] for i, row in hits]
        if "first" in data:
            data["first"] = shown(data["first"])
    if ext == ".pdf":
        data["scope"] = "embedded page text only"
    if ext == ".docx":
        data["scope"] = "paragraphs followed by table rows, no drawings"
    return data, rows


def locate(raw: bytes, path: str, key: str, options: dict) -> dict:
    return _locate(raw, path, key, options)[0]


@dataclass(frozen=True)
class Columns:
    headings: tuple[str, ...]
    matches: tuple[tuple, ...]

    @classmethod
    def inspect(cls, view, rows):
        """Check the table layout before discarding nonmatching records."""
        header = view.get("fields", view.get("first"))
        if not header:
            return None
        pipes = isinstance(header, str) and header.strip().startswith("|")

        def cells(row, *, title=False):
            if not isinstance(row, str):
                return tuple(row)
            if pipes:
                if not row.strip().endswith("|") or not row.strip().startswith("|"):
                    return ()
                return tuple(v.strip() for v in row.strip()[1:-1].split("|"))
            if title:
                # "Length (mm)" occupies one field in a whitespace table.
                row = re.sub(r"(?<=\w)[ \t]+(?=\([\w./²³-]{1,16}\))", "", row)
            return tuple(row.split())

        labels = cells(header, title=True)
        if not 2 <= len(labels) <= 48 or not all(
            isinstance(x, str) and x and x == x.strip() and len(x) <= 96 for x in labels
        ):
            return None
        bases = {x.partition("(")[0].strip().casefold() for x in labels}
        if "" in bases or len(bases) != len(labels):
            return None
        positions = {i for i, _ in view["hits"]}
        selected = []
        start = 1 if "fields" in view else 2
        for i, row in enumerate(rows, 1):
            if i < start:
                continue
            values = cells(row)
            if len(values) != len(labels) or values == labels:
                return None
            if i in positions:
                selected.append(values)
        if not selected or len(selected) != len(positions):
            return None
        return cls(labels, tuple(selected))


@dataclass(frozen=True)
class LabelledLine:
    """One literal observation in a homogeneous text log, without a header."""

    selector: str
    identifier: str
    field: str
    value: str

    @classmethod
    def inspect(cls, lines, key):
        from .fields import TOKEN

        if not 1 <= len(lines) <= 4096:
            return None
        # Permit an explicit record type or a bare ID. Refuse mixed fields,
        # surrounding prose, control characters and repeated observations.
        seen = set()
        signature = None
        chosen = None
        for line in lines:
            if len(line) > 512 or not line.replace("\t", " ").isprintable():
                return None
            items = line.split()
            selector = ""
            if len(items) == 4:
                selector = items.pop(0).casefold()
                if selector not in {
                    "id",
                    "identifier",
                    "asset",
                    "member",
                    "component",
                    "circuit",
                    "tag",
                }:
                    return None
            if len(items) != 3:
                return None
            ident, field, value = items
            if (
                not re.fullmatch(r"(?=[\w./-]*\d)[\w][\w./-]{0,62}[\w]", ident)
                or not re.fullmatch(r"[^\W\d_][\w-]{0,62}", field)
                or not TOKEN.fullmatch(value)
                or value == ident
                or ident in seen
                or field.casefold() in {"id", "identifier", selector}
            ):
                return None
            current = (selector, field.casefold())
            if signature is not None and current != signature:
                return None
            signature = current
            seen.add(ident)
            if ident == key:
                chosen = cls(selector, ident, field, value)
        return chosen


@dataclass(frozen=True)
class Instrument:
    """Shape of a complete three-token log. Never synthesize printed headings."""

    rows: tuple[tuple[str, str], ...]
    labels: frozenset[str]

    @classmethod
    def inspect(cls, lines, key):
        if not 1 <= len(lines) <= 4096:
            return None
        grammar = re.compile(rf"([A-Za-z0-9][A-Za-z0-9_-]{{0,62}})[ \t]+({NUMBER})[ \t]+({UNIT})")
        selected, labels = [], set()
        for index, line in enumerate(lines):
            value = line.strip(" \t")
            if index == 0 and value.casefold() in {"test results", "readings", "measurements"}:
                continue
            match = grammar.fullmatch(value)
            if not match:
                return None
            identifier, number, unit = match.groups()
            labels.add(unit)
            if identifier == key:
                selected.append((number, unit))
        return cls(tuple(selected), frozenset(labels)) if selected else None


@dataclass(frozen=True)
class Locations:
    output: str
    versions: dict[str, str]
    graph: Graph
    packet: str
    count: int
    columns: Columns | None = None
    registers: tuple[tuple[str, Columns | LabelledLine], ...] = ()
    instrument: Instrument | None = None

    def current(self, path, actual):
        expected = self.versions[path]
        state = State.UNKNOWN if actual is None else State.PASS if actual == expected else State.FAIL
        return result(
            "literal_source/" + path,
            state,
            actual or "unavailable",
            expected,
            outputs=(self.output,),
            evidence=tuple(
                k for k, n in self.graph.nodes.items() if isinstance(n, Source) and n.path == path
            ),
            reason="source version only" if state == State.PASS else "recheck the original evidence",
        )


def build(c, query, files):
    path, key, inputs = query
    graph = Graph()
    requirement = graph.put(c.outputs[path])
    versions = {}
    packet = []
    count = 0
    columns = None
    registers = []
    instrument = None
    for name, opts in inputs.items():
        view, rows = _locate(files[name], name, key, opts)
        if len(inputs) == 1:
            columns = Columns.inspect(view, rows)
            if (
                not columns
                and extension(name) in {".txt", ".md"}
                and re.search(r"\bconvert\b", c.instruction, re.I)
            ):
                instrument = Instrument.inspect(rows, key)
        elif c.opening_list and extension(name) in {".txt", ".md", ".csv", ".tsv", ".json"}:
            # Reuse the complete table already read, including the header and
            # rejected rows. Keep only validated headings and exact matches.
            entry = LabelledLine.inspect(rows, key) if extension(name) in {".txt", ".md"} else None
            grid = entry or Columns.inspect(view, rows)
            if grid:
                registers.append((name, grid))
        versions[name] = sha(files[name])
        for index, _ in view["hits"]:
            locator = " ".join(f"{k} {v}" for k, v in opts.items())
            locator = f"{locator} {view['location']} {index}".strip()
            node = Source(
                stable("match", name, versions[name], locator),
                name,
                "",
                "unassessed",
                locator,
                "literal lookup",
                "no precedence assigned",
                versions[name],
            )
            graph.link(requirement, "references", graph.put(node))
            count += 1
        packet.append(view)
    text = json.dumps(
        dict(subject=key, sources=packet),
        ensure_ascii=False,
        default=str,
        allow_nan=False,
        separators=(",", ":"),
    )
    if len(text.encode()) > 5400:
        raise ValueError("lookup requires detailed review")
    return Locations(path, versions, graph, text, count, columns, tuple(registers), instrument)


async def prepare_locations(io, budget, *, subject: str | None = None):
    available = budget.left - budget.reserve
    if available < 5 or io.written:
        return None
    try:
        query = request(io.contracts, subject=subject)
        if query is None:
            return None
        async with asyncio.timeout(min(4, available * 0.15)):
            files = await io.read_set(list(query[2]))
            reading = await asyncio.to_thread(build, io.contracts, query, files)
            if reading.columns is not None:
                for name, opts in query[2].items():
                    if extension(name) == ".pdf":
                        from .parsers import isolated

                        proof = await isolated(
                            "printed_rows", name, files[name], dict(**opts, subject=query[1])
                        )
                        if proof.get("visible") is not True or proof.get("count") != reading.count:
                            return None
            io.contracts.sources.update(reading.versions)
            io.contracts.ambiguous.difference_update(reading.versions)
            return reading
    except (taskbridge.Cancelled, asyncio.CancelledError):
        raise
    except Exception:
        # This is an optional fast path. A malformed document, timeout or
        # unavailable parser leaves the original worker and tools in place.
        return None
