"""Independent reads use only the primary bytes and a locator, never the draft."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import re
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import PurePosixPath
from time import perf_counter
from typing import Any

from ..evidence import (
    Graph,
    Quantity,
    Source,
    decimal_view,
    describe,
    exact_convert,
    exact_unit,
    number,
    stable,
)
from ..jsondata import decode
from . import Check, State, compare
from .mixed_units import combine
from .sheet_view import ConcealedSheet, SheetVisibility, StoredNumber, TablePosition

ACTIVE = {"approved", "governing", "issued for construction", "current", "final", "ifc"}
STALE = {"superseded", "obsolete", "withdrawn", "void", "cancelled", "replaced"}
INTERMEDIATE = {"superseded", "replaced"}
DRAFT = {"draft", "preliminary", "unapproved", "for review"}
MAX_BYTES = 10_000_000
MAX_CELLS = 100_000


class NoMatch(ValueError):
    """The table does not contain this entity. Distinct from corrupt or conflicting data."""


@dataclass(frozen=True)
class Computed:
    """Parallel readings of a saved formula or precision-sensitive output cell."""

    exact: Fraction
    binary: Fraction
    display: Fraction | None
    address: str

    @classmethod
    def literal(cls, cell: StoredNumber, sheet: str):
        from openpyxl.utils.cell import get_column_letter

        row, col = cell.position
        name = f"{sheet}!" if sheet else ""
        return cls(
            Fraction(cell.exact), Fraction(cell.rounded), None, f"{name}{get_column_letter(col)}{row}"
        )


@dataclass(frozen=True)
class Reading:
    source: Source
    value: Decimal | Fraction
    unit: str
    field: str
    entity: tuple[tuple[str, str], ...]
    computed: Computed | None = None
    count_from_label: bool = False
    components: str = ""
    notices: tuple[Source, ...] = ()

    def record(self, graph: Graph) -> None:
        """Preserve adverse evidence without giving it a numerical value."""
        graph.put(self.source)
        for notice in self.notices:
            graph.put(notice)
            a, b = sorted((self.source.id, notice.id))
            graph.link(a, "conflicts-with", b)


def evidence_ids(readings: list[Reading]) -> tuple[str, ...]:
    return tuple(sorted({s.id for r in readings for s in (r.source, *r.notices)}))


@dataclass(frozen=True)
class Decision:
    state: State
    value: Decimal | None
    proven: tuple[str, ...]
    reason: str
    independent_count: int
    exact: Fraction | None = None


def guard_zip(raw: bytes) -> None:
    if len(raw) > MAX_BYTES:
        raise ValueError("document exceeds read budget")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        files = z.infolist()
        if len(files) > 4096 or sum(f.file_size for f in files) > 32_000_000:
            raise ValueError("excessive archive expansion")
        if any(
            f.flag_bits & 1 or ".." in PurePosixPath(f.filename).parts or f.filename.startswith("/")
            for f in files
        ):
            raise ValueError("unsafe archive member")
        if len({f.filename for f in files}) != len(files):
            raise ValueError("duplicate archive member")


class Formula(str):
    """Only cells with a real worksheet formula element receive this type."""

    __slots__ = ("position",)

    position: tuple[int, int]


@contextmanager
def workbook(raw: bytes, *, data_only: bool = False):
    """Keep a single, read-only view while resolving internal sheet references."""
    import openpyxl

    guard_zip(raw)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=data_only, read_only=True, keep_links=False)
    try:
        yield wb
    finally:
        wb.close()


def spreadsheet(raw: bytes, name: str = "", *, first: bool = True) -> tuple[str, list[list]]:
    """Read formulas, never trust the cache. Bound sparse sheet expansion."""
    with workbook(raw) as wb:
        if not name and not first:
            raise ValueError("specify a sheet")
        ws = wb[name] if name else wb.worksheets[0]
        if ws.sheet_state != "visible":
            raise ValueError("hidden worksheets need explicit review")
        return ws.title, sheet_rows(ws)


def measurement_sheet(raw: bytes, name: str, *, inspect_concealed=False):
    """Bind values and dimension metadata to the same package and relationship."""
    with workbook(raw) as wb:
        return measurement_rows(raw, wb, name, inspect_concealed=inspect_concealed)


def measurement_rows(raw, wb, name, *, inspect_concealed=False):
    ws = wb[name]
    if ws.sheet_state != "visible":
        raise ConcealedSheet("hidden worksheets need explicit review")
    rows = sheet_rows(ws)
    try:
        visibility = SheetVisibility.read(
            raw,
            ws._worksheet_path,
            worksheets=(s.title for s in wb.worksheets),
            measurement_rows=rows,
            reconcile=True,
        )
    except ConcealedSheet:
        if not inspect_concealed:
            raise
        # Permit inspecting raw rows while explicitly withholding approval.
        visibility = None
    return rows, visibility


def sheet_rows(ws) -> list[list]:
    """Use the same physical cell limits for named and discovered tables."""
    if (ws.max_row or 1) * (ws.max_column or 1) > MAX_CELLS:
        raise ValueError("sheet exceeds inspection limit")
    # Do not let stale advertised dimensions hide extra rows or columns.
    ws.reset_dimensions()
    rows, width = [], 0
    for row in ws.iter_rows(values_only=False):
        width = max(width, len(row), 1)
        if (len(rows) + 1) * width > MAX_CELLS:
            raise ValueError("sheet exceeds inspection limit")
        values = []
        for cell in row:
            value = cell.value
            if cell.data_type == "f":
                if not isinstance(value, str):
                    raise ValueError("unsupported array formula")
                value = Formula(value)
                value.position = (cell.row, cell.column)
            values.append(value)
        rows.append(values)
    # A dimension-only row after the last physical cell is formatting.
    # Keep every interior gap and every row with even one stored blank cell.
    while rows and not rows[-1]:
        rows.pop()
    for row in rows:
        row.extend([None] * (width - len(row)))
    return rows


def rows_from(raw: bytes, path: str, sheet: str = "") -> list[list]:
    ext = PurePosixPath(path).suffix.lower()
    if len(raw) > MAX_BYTES:
        raise ValueError("table exceeds inspection limit")
    if ext == ".xlsx":
        return spreadsheet(raw, sheet)[1]
    if ext not in {".csv", ".tsv"}:
        raise ValueError("unsupported table")
    reader = csv.reader(
        io.StringIO(raw.decode("utf-8-sig"), newline=""),
        delimiter="\t" if ext == ".tsv" else ",",
        strict=True,
    )
    rows, count = [], 0
    for row in reader:
        count += max(len(row), 1)
        if count > MAX_CELLS:
            raise ValueError("table exceeds inspection limit")
        if row:
            rows.append(row)
    return rows


def table_records(rows: list[list]) -> list[dict]:
    if len(rows) < 2:
        raise ValueError("missing table header or data")
    header = [str(x).strip() if x is not None else "" for x in rows[0]]
    if not all(header) or len(set(header)) != len(header):
        raise ValueError("missing or repeated header")
    if any(len(r) != len(header) for r in rows):
        raise ValueError("nonrectangular table")
    return [dict(zip(header, r, strict=True)) for r in rows[1:]]


def pdf_page(raw: bytes, page: int) -> tuple[str, int]:
    from pypdf import PdfReader

    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("empty or oversized document")
    pdf = PdfReader(io.BytesIO(raw))
    if pdf.is_encrypted or not 1 <= page <= len(pdf.pages):
        raise ValueError("page unavailable")
    return pdf.pages[page - 1].extract_text() or "", len(pdf.pages)


def document(raw: bytes, path: str, page: int = 1) -> str:
    ext = PurePosixPath(path).suffix.lower()
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("empty or oversized document")
    if ext in {".txt", ".md", ".log", ".rst", ".tex", ".html", ".py"}:
        text = raw.decode("utf-8-sig")
        if "\0" in text:
            raise ValueError("binary text")
        return text
    if ext == ".docx":
        from docx import Document

        guard_zip(raw)
        d = Document(io.BytesIO(raw))
        return "\n".join(
            [p.text for p in d.paragraphs]
            + ["\t".join(c.text for c in r.cells) for t in d.tables for r in t.rows]
        )
    if ext == ".pdf":
        return pdf_page(raw, page)[0]
    raise ValueError("no text reader for this format")


def _metadata(row: dict, key: str) -> str:
    matches = [str(v).strip() for k, v in row.items() if k.strip().casefold() == key and v is not None]
    if len(matches) > 1:
        raise ValueError("ambiguous metadata")
    return matches[0] if matches else ""


def read_primary(
    raw: bytes, location: dict[str, Any], *, cache: dict | None = None, saved_cell=None
) -> Reading:
    """Read one exact record for a saved claim. Never collapse multiple outputs."""
    found = read_series(raw, location, cache=cache, saved_cell=saved_cell)
    if len(found) != 1:
        raise ValueError("single record required")
    return found[0]


# Match printed subject names, never values, without regard to capitalization
# or the conventional spacing of a compound heading. Revision names are not
# asset IDs. Do not upgrade a bare filename or a measurement into an entity.
SUBJECTS = frozenset(
    {
        "id",
        "tag",
        "asset",
        "member",
        "element",
        "component",
        "asset_id",
        "equipment_id",
        "component_id",
        "element_id",
        "part_id",
        "member_id",
        "item_id",
        "circuit_id",
        "record_id",
        "object_id",
        "entity_id",
        "serial_number",
    }
)


def subject(name: str) -> str:
    key = re.sub(r"[ _-]+", "_", name.strip().casefold())
    return key if key in SUBJECTS else ""


def identifier(value: object) -> str:
    if type(value) not in (str, int):
        raise ValueError("printed ID is missing, fractional or computed")
    literal = str(value).strip()
    if (
        not literal
        or len(literal) > 256
        or literal.startswith("=")
        or any(ord(ch) < 32 for ch in literal)
        or literal.casefold() in {"?", "-", "unknown", "tbd", "n/a", "null", "none", "pending"}
    ):
        raise ValueError("unresolved printed ID")
    return literal


def entity_fields(row: dict, match: dict, field: str) -> tuple[tuple[str, str], ...]:
    """Intersect the selector with printed identity rather than trusting a unique row."""
    selected = {}
    for name, value in match.items():
        key = subject(name) or name.strip().casefold()
        if key in selected:
            raise ValueError("duplicate entity selector")
        selected[key] = str(value).strip()
    known = set()
    for name, value in row.items():
        key = subject(name)
        if not key or name.strip().casefold() == field.strip().casefold():
            continue
        if key in known:
            raise ValueError("duplicate identity heading")
        known.add(key)
        printed = identifier(value)
        if selected.setdefault(key, printed) != printed:
            raise ValueError("printed identity contradicts selector")
    return tuple(sorted(selected.items()))


# A parenthesized unit can itself contain a grouped denominator, e.g.
# "U (kW/(m²·K))". Extract the entire caption before testing its scale.
# Only the measurement name may be folded. The unit grammar is case sensitive.
UNIT_MARK = re.compile(r"\[([^\[\]]+)\]|\((?=[^)])([^()]*(?:\([^()]*\)[^()]*)?)\)")
UNIT_SUFFIX = re.compile(r"(?:" + UNIT_MARK.pattern + r")\Z")


def _captions(text: str, *, primary=False):
    for mark in UNIT_MARK.finditer(text):
        caption = (mark[1] or mark[2]).strip()
        if mark.end() != len(text) and not (primary and mark[1]):
            # Earlier parentheses can be qualifiers such as "(east)".
            # A recognized scale is still evidence and must agree.
            try:
                exact_unit(caption)
            except ValueError:
                continue
        yield mark, caption


def heading_unit(text: str, *, primary=False) -> str | None:
    label = None
    for _, caption in _captions(text.rstrip(), primary=primary):
        if label is not None and exact_unit(label) != exact_unit(caption):
            raise ValueError("field unit labels disagree")
        label = caption
    return label


def metric(name: str) -> str:
    name = name.strip()
    if name.endswith(("]", ")")):
        # Match the measurement even when consecutive printed scales
        # contradict. The reader must adjudicate that row, never skip it.
        start = end = 0
        for mark, _ in _captions(name):
            if name[end : mark.start()].strip():
                start = mark.start()
            end = mark.end()
        if end == len(name):
            name = name[:start].rstrip()
    return name.casefold()


def _measurement(
    digest,
    path,
    row,
    selector,
    method,
    raw_value,
    label,
    field,
    match,
    *,
    count_from_label=False,
    components="",
) -> Reading:
    exact_unit(label)
    status = _metadata(row, "status").casefold()
    revision = _metadata(row, "revision")
    supersedes = _metadata(row, "supersedes")
    frame = _metadata(row, "frame")
    lineage = _metadata(row, "lineage") or digest
    entity = entity_fields(row, match, field)
    if entity and (method == "labelled text" or len(entity) > len(match)):
        selector += " identity " + json.dumps(dict(entity), ensure_ascii=False, sort_keys=True)
    why = "printed issue status" if status else "no explicit precedence"
    source = Source(
        stable("source", path, revision, selector, digest),
        path,
        revision,
        status,
        selector,
        method,
        why,
        lineage,
        supersedes,
        frame,
    )
    # A printed unit can change with the issue. The measured quantity and
    # physical asset cannot. Keep identifiers case-sensitive, including zeros.
    name = field.strip().casefold() if method == "labelled text" else metric(field)
    if not name:
        raise ValueError("missing measurement name")
    if isinstance(raw_value, Computed):
        return Reading(source, raw_value.exact, label, name, entity, raw_value)
    return Reading(
        source,
        number(raw_value),
        label,
        name,
        entity,
        count_from_label=count_from_label,
        components=components,
    )


class RecordIndex:
    """Exact lookups within one immutable, already decoded register.

    A one-off read pays for a scan only. A second distinct query on the
    same columns builds one index of original positions, including repeats.
    Other column sets use the full scan so changing selectors cannot grow
    memory unboundedly or silently select the first of several matches.
    """

    def __init__(self, rows: list, *, layout: TablePosition | None = None):
        self.rows = rows
        self.layout = layout
        self.columns: tuple[str, ...] | None = None
        self.positions: dict[tuple, list[int]] | None = None
        self.last = None

    def select(self, match: dict) -> list[tuple[int, dict]]:
        columns = tuple(sorted(match))
        sought = tuple(str(match[k]).strip() for k in columns)
        if self.last is not None and self.last[:2] == (columns, sought):
            return self.last[2]
        repeated = self.columns == columns
        if self.columns is None and columns:
            self.columns = columns
        if repeated and self.positions is None and len(self.rows) * len(columns) <= MAX_CELLS:
            positions = {}
            for i, row in enumerate(self.rows):
                if isinstance(row, dict) and all(k in row for k in columns):
                    key = tuple(str(row[k]).strip() for k in columns)
                    positions.setdefault(key, []).append(i)
            self.positions = positions
        if repeated and self.positions is not None:
            hits = [(i, self.rows[i]) for i in self.positions.get(sought, ())]
        elif len(columns) == 1:
            column = columns[0]
            hits = [
                (i, row)
                for i, row in enumerate(self.rows)
                if isinstance(row, dict) and column in row and str(row[column]).strip() == sought[0]
            ]
        else:
            hits = [
                (i, row)
                for i, row in enumerate(self.rows)
                if isinstance(row, dict)
                and all(k in row and str(row[k]).strip() == str(v).strip() for k, v in match.items())
            ]
        if len(hits) <= 16:
            self.last = columns, sought, hits
        return hits


@dataclass(frozen=True)
class IssueNotice:
    """Administrative evidence, never a reading or a supersession link."""

    source: Source
    entity: tuple[tuple[str, str], ...]
    field: str

    def contests(self, reading: Reading) -> bool:
        return (
            self.entity == reading.entity
            and self.field == reading.field
            and self.source.revision == reading.source.revision
            and self.source.status != reading.source.status
        )


def issue_notices(index, hits, *, path, digest, selector, method, match, expected):
    """Read only printed, field-specific notices in the matching table rows."""
    for position, row in hits:
        names = [k for k in row if k.strip().casefold() in {"field", "measurement"}]
        if not names or not any(metric(str(row[k])) == expected for k in names):
            continue
        if len(names) != 1:
            raise ValueError("ambiguous issue notice scope")
        name = names[0]
        if index.layout is not None:
            index.layout.check(
                position,
                row,
                lambda k, scope=name: (
                    k in match or subject(k) or k == scope or k.strip().casefold() in TITLE_FIELDS
                ),
            )
        status = _metadata(row, "status").casefold()
        revision = _metadata(row, "revision")
        if not status or status in ACTIVE or not revision:
            continue
        # Computed metadata cannot establish the scope of a release.
        for k, v in row.items():
            if k == name or k.strip().casefold() in {"revision", "status"}:
                identifier(v)
        entity = entity_fields(row, match, name)
        address = (
            f"{selector} record {position + 1} "
            f"{json.dumps(dict(entity), sort_keys=True)} {name}={row[name]} status"
        )
        source = Source(
            stable("source", path, revision, address, digest),
            path,
            revision,
            status,
            address,
            method,
            "issue notice",
            digest,
        )
        yield IssueNotice(source, entity, expected)


class SheetRecords:
    """Values shared by two locator forms. Evidence and formula checks run on every lookup."""

    def __init__(self, rows, visibility):
        self.rows = rows
        self.visibility = visibility
        self.grid = None
        self.header: int | None = None
        self.table: RecordIndex | None = None

    def addresses(self):
        from .cells import AddressedSheet

        if self.grid is None:
            self.grid = AddressedSheet(self.rows, self.visibility)
        return self.grid

    def register(self, offset):
        if self.header == offset and self.table is not None:
            return self.table
        if not 1 <= offset <= len(self.rows):
            raise ValueError("invalid header row")
        columns = tuple(range(1, len(self.rows[offset - 1]) + 1))
        layout = TablePosition(self.visibility, offset, offset + 1, columns)
        records = RecordIndex(table_records(self.rows[offset - 1 :]), layout=layout)
        # Keep one named table. Alternate header positions must not multiply storage.
        if self.table is None:
            self.header, self.table = offset, records
        return records


class WorkbookRecords:
    """One version of one file inside the caller's bounded, task-local read set."""

    def __init__(self):
        self.sheets: dict[str, SheetRecords] = {}
        self.hidden: dict[str, str] = {}
        self.cells = 0
        self.names: tuple[str, ...] = ()

    def sheet(self, raw: bytes, name: str, *, opened=None) -> SheetRecords:
        if name in self.hidden:
            raise ConcealedSheet(self.hidden[name])
        if name in self.sheets:
            return self.sheets[name]
        room = len(self.sheets) + len(self.hidden) < 32
        try:
            rows, visibility = (
                measurement_sheet(raw, name) if opened is None else measurement_rows(raw, opened, name)
            )
        except ConcealedSheet as exc:
            # Only a definitive sheet-wide rule is reusable. A parse error,
            # changed digest or failure of one record must not block other reads.
            if room:
                self.hidden[name] = str(exc)
            raise
        self.names = visibility.worksheets
        parsed = SheetRecords(rows, visibility)
        cells = len(rows) * max(1, len(rows[0]) if rows else 0)
        if room and self.cells + cells <= MAX_CELLS:
            self.sheets[name] = parsed
            self.cells += cells
        return parsed


def records_to_readings(
    records: list | RecordIndex,
    *,
    path: str,
    digest: str,
    field: str,
    match: dict,
    selector: str,
    method: str,
    unit_field: str | None,
    saved_cell=None,
) -> list[Reading]:
    """Apply identical row, metadata, history and unit checks to every source."""
    protected = {
        field.strip().casefold(),
        (unit_field or "unit").strip().casefold(),
        "value",
        "unit",
        "status",
        "revision",
        "supersedes",
        "frame",
        "lineage",
    }
    if (
        not isinstance(match, dict)
        or any(
            not isinstance(k, str)
            or not k.strip()
            or k.strip().casefold() in protected
            or not isinstance(v, (str, int, float))
            or isinstance(v, bool)
            or not str(v).strip()
            for k, v in match.items()
        )
        or len({k.strip().casefold() for k in match}) != len(match)
    ):
        raise ValueError("selector must identify the entity independently")
    index = records if isinstance(records, RecordIndex) else RecordIndex(records)
    hits = index.select(match)
    if not hits:
        raise NoMatch("missing primary record")
    if len(hits) > 1:
        # Repeated matches are valid only as a bounded, identified issue
        # history. Duplicate rows for one issue are never de-duplicated.
        if not match or len(hits) > 16:
            raise ValueError("ambiguous or excessive primary records")
        revisions = [_metadata(item, "revision") for _, item in hits]
        if not all(revisions) or len(set(revisions)) != len(hits):
            raise ValueError("repeated record without distinct revision IDs")
        if any(not _metadata(item, "status") for _, item in hits):
            raise ValueError("revision status missing")
    material_labels = TITLE_FIELDS | {"unit", (unit_field or "unit").strip().casefold()}
    series = []
    for position, row in hits:
        if index.layout is not None:
            index.layout.check(
                position,
                row,
                lambda name: (
                    name in match
                    or name == field
                    or subject(name)
                    or name.strip().casefold() in material_labels
                ),
            )
        raw_value = row[field]
        if isinstance(raw_value, StoredNumber):
            # Without a downstream predicate, neither interpretation alone
            # can authorize a calculated replacement or an exact citation.
            if saved_cell is None:
                raise ValueError("source precision changes under workbook rounding")
            raw_value = saved_cell(raw_value)
        elif isinstance(raw_value, Formula):
            if saved_cell is None:
                raise ValueError("a calculated value is not an independent primary reading")
            raw_value = saved_cell(raw_value)
        # A caller-selected alternate unit column cannot hide a conflicting
        # declaration. The normal Unit header is case-insensitive. Captions
        # may stand alone only if no additional label was requested.
        label = _metadata(row, "unit")
        if unit_field is not None:
            declared = _metadata(row, unit_field.strip().casefold())
            if not declared:
                raise ValueError("missing requested unit field")
            if label and exact_unit(label) != exact_unit(declared):
                raise ValueError("unit columns disagree")
            label = declared
        # A second, contradictory label is a data conflict even for two
        # units with the same dimensions. Never silently pick one scale.
        caption = heading_unit(field, primary=True)
        if caption is not None:
            if label and exact_unit(label) != exact_unit(caption):
                raise ValueError("field and row unit labels disagree")
            label = label or caption
        if not label:
            raise ValueError("unit missing")
        address = selector + f" record {position + 1} {json.dumps(match, sort_keys=True)} {field}"
        series.append(_measurement(digest, path, row, address, method, raw_value, label, field, match))
    return series


TITLE_FIELDS = frozenset({"status", "revision", "supersedes", "frame", "lineage"})
PRINTED_VALUE = re.compile(
    r"([+\-−]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+\-]?[0-9]+)?)\s+(\S.{0,95})"
)


_COUNT_LABEL = re.compile(r"(?:[a-z][a-z0-9]*(?:[ _-][a-z0-9]+)*[ _-])?count", re.ASCII)
_COUNT_LITERAL = re.compile(r"(?:0|[1-9][0-9]{0,35})", re.ASCII)
_QUALIFIED = frozenset(
    "per for each of over by to at vs from times plus minus divided after before "
    "rate ratio factor normalized average mean percent percentage fraction unit "
    "index code id missing unknown not no without count".split()
)


def integer_count(name: str, raw: str) -> bool:
    if not _COUNT_LABEL.fullmatch(name) or not _COUNT_LITERAL.fullmatch(raw):
        return False
    return _QUALIFIED.isdisjoint(re.split(r"[ _-]", name)[:-1])


def labelled(text: str, field: str) -> tuple[int, str, str, dict[str, str]]:
    """General document evidence still requires a printed unit."""
    return _labelled(text, field, allow_count=False)[:4]


def _labelled(
    text: str, field: str, *, allow_count: bool
) -> tuple[int, str, str, dict[str, str], bool]:
    """Read one unambiguous field and its title block using the same line boundaries."""
    if not isinstance(field, str) or not field.strip() or len(field) > 256:
        raise ValueError("expected printed field name")
    wanted = field.strip().casefold()
    block: dict[str, str] = {}
    found = None
    for i, line in enumerate(text.splitlines(), 1):
        parts = re.split(r"[:=]", line, maxsplit=1)
        if len(parts) != 2:
            continue
        name, raw = parts[0].strip().casefold(), parts[1].strip()
        key = subject(name)
        if key and name != wanted:
            if key in block:
                raise ValueError("ambiguous document identity")
            block[key] = identifier(raw)
        if name in TITLE_FIELDS:
            if name == "status" and not raw:
                raise ValueError("missing issue status")
            if block.setdefault(name, raw) != raw:
                raise ValueError("conflicting title block")
        if name != wanted:
            continue
        # Count the label before parsing the number. An entry with missing
        # units or an unresolved annotation is evidence, not a blank line.
        if found is not None:
            raise ValueError("expected one labelled measurement")
        hit = PRINTED_VALUE.fullmatch(raw)
        if not hit and allow_count and integer_count(name, raw):
            # The printed label establishes an integer count. Do not infer
            # a scale for unitless lengths, percentages or opaque identifiers.
            found = (i, raw, "1", True)
            continue
        if not hit:
            raise ValueError("incomplete labelled measurement")
        found = (i, hit[1].replace("−", "-"), hit[2], False)
    if found is None:
        raise ValueError("expected one labelled measurement")
    i, value, unit, inferred = found
    return i, value, unit, block, inferred


def _locator(location: dict, ext: str) -> None:
    """An unsupported qualifier is an unresolved constraint, never an ignorable hint."""
    allowed = {"path", "field", "match"}
    if ext in {".csv", ".tsv", ".xlsx"}:
        allowed.update({"unit_field", "header_row"})
        if ext == ".xlsx":
            allowed.add("sheet")
            if not location.get("sheet"):
                raise ValueError("sheet name required")
            if {"cell", "unit_cell"} & location.keys():
                allowed = {"path", "field", "sheet", "cell", "unit_cell"}
                if not {"cell", "unit_cell"} <= location.keys():
                    raise ValueError("select a cell and its unit cell together")
                for name in ("cell", "unit_cell"):
                    address = location[name]
                    if not isinstance(address, str) or not re.fullmatch(
                        r"[a-zA-Z]{1,3}[1-9][0-9]{0,6}", address
                    ):
                        raise ValueError("expected one A1 reference")
                if location["cell"].upper() == location["unit_cell"].upper():
                    raise ValueError("measurement needs a separate unit cell")
    elif ext == ".json":
        allowed.update({"unit_field", "json_path"})
    elif ext == ".pdf":
        allowed.add("page")
    if location.keys() - allowed:
        raise ValueError("location terms do not apply to the selected format or mode")
    for name in {"page", "header_row"} & location.keys():
        if type(location[name]) is not int or location[name] < 1:
            raise ValueError("expected a positive integer location")
    for name in {"sheet", "field", "unit_field"} & location.keys():
        if not isinstance(location[name], str) or not location[name].strip():
            raise ValueError("expected a nonempty printed name")


def json_document(raw: bytes, *, cache=None, digest=""):
    """Share bounded decoded data across locators, never a resolved decision."""
    if cache is None:
        return decode(raw, parse_float=Decimal)
    key = ("json-document", digest or hashlib.sha256(raw).hexdigest())
    if key in cache:
        return cache[key]
    value = decode(raw, parse_float=Decimal)
    # Every object or array contributes its first slot, each comma one
    # more. Punctuation inside strings only overestimates the space needed.
    if len(cache) < 8 and sum(raw.count(c) for c in (b"{", b"[", b",")) <= MAX_CELLS:
        cache[key] = value
    return value


def _component(value, key):
    # The tool schema uses strings. A decimal string indexes an array only
    # while traversing an actual array. Object keys, including "01", are exact.
    if isinstance(value, list):
        if isinstance(key, str) and re.fullmatch(r"0|[1-9][0-9]{0,8}", key):
            key = int(key)
        if type(key) is not int or not 0 <= key < len(value):
            raise ValueError("invalid JSON array index")
    elif not isinstance(value, dict) or not isinstance(key, str) or key not in value:
        raise ValueError("missing JSON object key")
    return value[key]


def _match_document(row, match):
    if not isinstance(match, dict) or any(
        not isinstance(k, str) or not subject(k) or row.get(subject(k)) != identifier(v)
        for k, v in match.items()
    ):
        raise ValueError("expected an exact printed ID for this document")


async def pdf_series(raw: bytes, location: dict, *, cache=None, seconds=12, also=()) -> list[Reading]:
    """Use independent text and display evidence without supplying a proposed result."""
    from .visible import corroborate

    path = location.get("path")
    if not isinstance(path, str) or PurePosixPath(path).suffix.lower() != ".pdf":
        raise ValueError("PDF path required")
    _locator(location, ".pdf")
    page = location.get("page", 1)
    field = location.get("field", "value")
    match = location.get("match", {})
    i, value, label, row, bounds = await corroborate(raw, path, page, field, cache, seconds, also)
    _match_document(row, match)
    position = f"page {page} line {i} {field} visible PDF bounds {bounds}"
    return [
        _measurement(
            hashlib.sha256(raw).hexdigest(),
            path,
            row,
            position,
            "labelled text",
            value,
            label,
            field,
            match,
        )
    ]


def read_series(
    raw: bytes, location: dict[str, Any], *, cache: dict | None = None, saved_cell=None
) -> list[Reading]:
    """The caller supplies select-by-ID/path fields. Reject assertions about authority."""
    if not isinstance(location, dict) or not isinstance(location.get("path"), str):
        raise ValueError("invalid locator, do not supply conclusions")
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("missing or oversized evidence")
    path = location["path"]
    ext = PurePosixPath(path).suffix.lower()
    if ext == ".pdf":
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(pdf_series(raw, location, cache=cache))
        raise ValueError("use the asynchronous PDF reader inside an event loop")
    _locator(location, ext)
    field = location.get("field", "value")
    match = location.get("match", {})
    selector, method = "", ""
    if ext in {".csv", ".tsv", ".xlsx", ".json"}:
        digest = hashlib.sha256(raw).hexdigest()
        sheet = location.get("sheet", "")
        if ext == ".json":
            keys = location.get("json_path", [])
            if not isinstance(keys, list) or any(type(k) not in (str, int) for k in keys):
                raise ValueError("invalid JSON path")
            selector, method = str(keys), "json"
            cache_key = ("array", path, digest, tuple(keys))
            records = cache.get(cache_key) if cache is not None else None
            if records is None:
                value = json_document(raw, cache=cache, digest=digest)
                for key in keys:
                    value = _component(value, key)
                values = value if isinstance(value, list) else [value]
                records = RecordIndex(values)
                if (
                    cache is not None
                    and len(cache) < 8
                    and len(values) <= MAX_CELLS
                    and sum(len(r) if isinstance(r, dict) else 1 for r in values) <= MAX_CELLS
                ):
                    cache[cache_key] = records
        elif ext == ".xlsx":
            cache_key = ("workbook", path, digest)
            book = cache.get(cache_key) if cache is not None else None
            if book is None:
                book = WorkbookRecords()
                if cache is not None and len(cache) < 8:
                    cache[cache_key] = book
            view = book.sheet(raw, sheet)
            if "cell" in location:
                return view.addresses().locate(location, path, digest, saved_cell=saved_cell)
            records = view.register(location.get("header_row", 1))
            selector, method = sheet, "worksheet"
        else:
            selector = sheet
            offset = location.get("header_row", 1)
            cache_key = ("table", path, digest, sheet, offset)
            records = cache.get(cache_key) if cache is not None else None
            if records is None:
                rows = rows_from(raw, path, sheet)
                if not 1 <= offset <= len(rows):
                    raise ValueError("invalid header row")
                records = RecordIndex(table_records(rows[offset - 1 :]))
                if cache is not None and len(cache) < 8:
                    cache[cache_key] = records
            method = "delimited"
        return records_to_readings(
            records,
            path=path,
            digest=digest,
            field=field,
            match=match,
            selector=selector,
            method=method,
            unit_field=location.get("unit_field"),
            saved_cell=saved_cell,
        )
    else:
        page = location.get("page", 1)
        if ext == ".docx":
            from .word import evidence_lines

            lines = evidence_lines(raw, cache)
            text = "\n".join(line for _, line in lines)
        else:
            text = document(raw, path, page)
        i, raw_value, label, row, count = _labelled(text, field, allow_count=ext in {".txt", ".md"})
        _match_document(row, match)
        position = lines[i - 1][0] if ext == ".docx" else f"page {page} line {i}"
        selector, method = f"{position} {field}", "labelled text"
        components = ""
        if count:
            selector += " [integer count from label]"
        elif ext in {".txt", ".md"} and (parts := combine(raw_value, label)):
            raw_value, label, components = parts
            selector += " [mixed measurement]"
    return [
        _measurement(
            hashlib.sha256(raw).hexdigest(),
            path,
            row,
            selector,
            method,
            raw_value,
            label,
            field,
            match,
            count_from_label=count,
            components=components,
        )
    ]


def common_frame(readings: list[Reading], required: str = "") -> str | None:
    """Return an optional printed frame, or None for incompatible evidence.

    A blank label may be legitimate for a scalar. Placeholders such as
    'TBD' cannot identify a common frame, even if repeated on every row.
    """
    labels = {r.source.frame for r in readings}
    if required != "":
        if not labels or not isinstance(required, str):
            return None
        labels.add(required)
    if len(labels) > 1:
        return None
    label = next(iter(labels), "")
    if not label:
        return ""
    try:
        return identifier(label)
    except ValueError:
        return None


def resolve(
    readings: list[Reading], target: str, frame: str = "", *, incomplete: bool = False
) -> Decision:
    rows = sorted(readings, key=lambda r: r.source.id)
    count = len({r.source.lineage for r in rows})

    def unknown(why):
        return Decision(State.UNKNOWN, None, (), why, count)

    if not rows or incomplete:
        return unknown("missing, unreadable or truncated evidence")
    if len({(r.field, r.entity) for r in rows}) > 1:
        return unknown("asset or measurement selector changed across evidence")
    if any(r.notices for r in rows):
        return unknown("conflicting issue notice for the same measurement and revision")
    if common_frame(rows, frame) is None:
        return unknown("source frame not established or conflicting coordinate frames")
    if any(r.source.status and r.source.status not in ACTIVE | STALE | DRAFT for r in rows):
        return unknown("unrecognized issue status")
    revisions = {}
    for r in rows:
        s = r.source
        metadata = (s.status, s.supersedes)
        if s.revision and revisions.setdefault(s.revision, metadata) != metadata:
            return unknown("conflicting metadata for same revision")
    candidates = [r for r in rows if r.source.status not in STALE | DRAFT]
    if any(r.source.revision and r.source.revision == r.source.supersedes for r in rows):
        return unknown("self-supersession")
    by_rev = {
        r.source.revision: r.source.supersedes
        for r in rows
        if r.source.revision and r.source.supersedes
    }
    for start in by_rev:
        seen = set()
        while start in by_rev:
            if start in seen:
                return unknown("circular revision references")
            seen.add(start)
            start = by_rev[start]
    # Traverse only from explicitly live issues. A superseded intermediate
    # can connect the chain. A draft, void or withdrawn issue cannot.
    superseded = set()
    for r in candidates:
        if r.source.status not in ACTIVE:
            continue
        previous = r.source.supersedes
        while previous and previous not in superseded:
            superseded.add(previous)
            if previous not in revisions or revisions[previous][0] not in ACTIVE | INTERMEDIATE:
                break
            previous = by_rev.get(previous)
    current = [r for r in candidates if r.source.revision not in superseded]
    if not current:
        return unknown("no applicable issue")
    if any(r.source.supersedes and not r.source.revision for r in current):
        return unknown("superseding revision not identified")
    if len(current) < len(rows) and not all(r.source.status in ACTIVE for r in current):
        return unknown("no explicit governing issue")
    try:
        # A supersession link may change the scale of a measurement, but
        # cannot establish that a volume is now a flow, for example.
        if superseded:
            dimension = exact_unit(target)[1]
            if any(
                r.source.revision in superseded
                and r.source.status in ACTIVE | INTERMEDIATE
                and exact_unit(r.unit)[1] != dimension
                for r in rows
            ):
                return unknown("measurement dimension changed across issues")
        values = {exact_convert(r.value, r.unit, target) for r in current}
    except ValueError:
        return unknown("incompatible source unit")
    if len(values) != 1:
        return unknown("conflicting applicable readings")
    exact = values.pop()
    return Decision(
        State.PASS,
        decimal_view(exact),
        tuple(r.source.id for r in current),
        "explicit issue precedence" if len(current) != len(rows) else "uncontested primary reading",
        len({r.source.lineage for r in current}),
        exact,
    )


def issue_ids(readings: list[Reading], proof: tuple[str, ...]) -> tuple[str, ...]:
    """A printed citation must represent every governing issue, without introducing markup."""
    selected = {r.source.id: r.source.revision for r in readings if r.source.id in proof}
    if (
        not selected
        or selected.keys() != set(proof)
        or not all(re.fullmatch(r"[\w][\w./ -]{0,63}", rev) for rev in selected.values())
    ):
        return ()
    return tuple(sorted(set(selected.values())))


def verify_source(
    q: Quantity, readings: list[Reading], outputs: tuple[str, ...], *, incomplete: bool = False
) -> tuple[Check, Decision]:
    start = perf_counter()
    choice = resolve(readings, q.unit, q.frame, incomplete=incomplete)
    checked = (
        None
        if choice.exact is None or q.value is None
        else abs(q.magnitude - choice.exact) <= (q.uncertainty or 0)
    )
    if q.revisions and checked is not None:
        issues = issue_ids(readings, choice.proven)
        if not issues or issues != q.revisions:
            return compare(
                "source/" + q.id,
                False if issues else None,
                q.revisions,
                issues,
                start=start,
                evidence=choice.proven,
                outputs=outputs,
                reason="governing revision changed" if issues else "incomplete citation evidence",
            ), choice
    return compare(
        "source/" + q.id,
        checked,
        describe(q.magnitude) if q.value is not None else None,
        describe(choice.exact) if choice.exact is not None else None,
        unit=q.unit,
        start=start,
        tolerance=str(q.uncertainty or 0),
        # An unresolved finding needs locators for review. The decision's
        # proven set stays empty until the authority conflict is resolved.
        evidence=choice.proven or evidence_ids(readings),
        outputs=outputs,
        reason=choice.reason,
    ), choice
