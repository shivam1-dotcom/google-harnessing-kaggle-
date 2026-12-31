"""Retain a user-defined binary decision with the exact measured register row.

A named value, two literal labels, comparator and units must all be present.
No engineering limit, interpretation of a safety standard or label is inferred.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from .checks.sources import MAX_BYTES, MAX_CELLS
from .evidence import Calculation, Deliverable, Graph, Quantity, Source, exact_unit, stable
from .field_condition import KEY, LABEL, TABLES, Finding, RecordRule, _cell, _label, _records
from .forms import extension
from .io import sha
from .measurement import NUMBER, UNIT, numeric

SYMBOL = rf"(?:{UNIT}|%|°[CF])"
COMPARISONS = {
    "above": ">",
    "greater than": ">",
    "more than": ">",
    "over": ">",
    "below": "<",
    "less than": "<",
    "under": "<",
    "at least": ">=",
    "greater than or equal to": ">=",
    "at most": "<=",
    "less than or equal to": "<=",
}
RELATIONS = "|".join(sorted(COMPARISONS, key=len, reverse=True))
REQUEST = re.compile(
    rf"for {KEY},? (?:classify|label|categorize|categorise) (?:the )?{LABEL} as "
    rf"(?P<yes>[\w-]{{1,40}}) (?P<relation>{RELATIONS}) (?P<limit>{NUMBER}) ?(?P<unit>{SYMBOL})"
    rf",? and (?P<no>[\w-]{{1,40}}) otherwise[.!] "
    r"(?:write|save|copy|store|put) (?:(?:just|only) )?(?:the |that |this )?"
    r"(?:word|label|classification|result)(?: alone| only)? (?:to|in|into) <target>[.!]?",
    re.I,
)
HEADING = re.compile(rf"(?P<name>[\w-]+(?: [\w-]+){{0,3}})(?:\s*(?:\(({SYMBOL})\)|\[({SYMBOL})\]))?")
READING = re.compile(rf"({NUMBER})(?:[ \t]*({SYMBOL}))?")
QUALIFIED = re.compile(
    r"\b(?:min|max|minimum|maximum|peak|total|mean|average|first|last|latest|valid|rounded|median|adjusted|corrected|approved|estimated|predicted|any|all)\b",
    re.I,
)
# No offset conversion. Equal symbols below support only a direct comparison.
LITERAL = {"C", "°C", "F", "°F", "%"}
IDENTIFIERS = {"id", "identifier"}
LOG_IDENTIFIERS = {"sensor", "device", "channel", "instrument", "meter", "gauge"}


def scales(left, right):
    if left in LITERAL or right in LITERAL:
        if left != right:
            raise ValueError("incompatible or offset units")
        return Fraction(1), Fraction(1), left
    a, dim, name = exact_unit(left)
    b, other, _ = exact_unit(right)
    if dim != other:
        raise ValueError("incompatible quantities")
    return a, b, name


def _log(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("bounded log required")
    lines = raw.decode("utf-8-sig").splitlines()
    if not 2 <= len(lines) <= 4097:
        raise ValueError("unsupported log size")
    heads = lines[0].split()
    size = len(heads)
    if not 2 <= size <= 48 or size * len(lines) > MAX_CELLS:
        raise ValueError("unsupported log columns")
    rows = []
    for line in lines[1:]:
        fields = line.split()
        if len(fields) == size:
            row = fields
        elif len(fields) == 2 * size - 1:
            row = [fields[0], *(fields[i] + " " + fields[i + 1] for i in range(1, len(fields), 2))]
        else:
            raise ValueError("ambiguous record width")
        if not all(READING.fullmatch(cell) for cell in row[1:]):
            raise ValueError("require complete measurement rows")
        rows.append(row)
    return heads, rows


def _reading(value, unit):
    # Preserve authored decimal lexemes. Floats from a spreadsheet parser may
    # already be rounded, and a display format may have changed the scale.
    if type(value) not in (str, int, Decimal):
        raise ValueError("missing or nonliteral result")
    text = str(value)
    if len(text) > 128 or not (match := READING.fullmatch(text.strip())):
        raise ValueError("single measured value required")
    token = match[2] or unit
    if not token or (match[2] and unit and match[2] != unit):
        raise ValueError("a stated unit must match the heading")
    return numeric(match[1]), token


@dataclass(frozen=True)
class Compared(Finding):
    row: int
    reading: Decimal
    unit: str
    canonical: str


@dataclass(frozen=True)
class Threshold(RecordRule):
    operator: str
    limit: Decimal
    unit: str
    yes: str
    no: str

    @classmethod
    def attach(cls, c):
        if c.ambiguous or not re.search(r"\b(?:classify|label|categori[sz]e)\b", c.instruction, re.I):
            return None
        selected = cls.register_request(c, TABLES | {".txt"})
        if not selected:
            return None
        source, path, sheet, body = selected
        m = REQUEST.fullmatch(body)
        if (
            not m
            or m["yes"].casefold() == m["no"].casefold()
            or QUALIFIED.search(m["field"])
            or not any(ch.isdigit() for ch in m["key"])
        ):
            return None
        try:
            limit = numeric(m["limit"])
            scales(m["unit"], m["unit"])
            operator = COMPARISONS[m["relation"].lower()]
        except (ArithmeticError, KeyError, ValueError):
            return None
        return cls(
            c.instruction,
            source,
            path,
            sheet,
            _label(m["id"]),
            m["key"],
            _label(m["field"]),
            False,
            operator,
            limit,
            m["unit"],
            m["yes"],
            m["no"],
        )

    def inspect(self, raw):
        log = extension(self.source) == ".txt"
        headings, rows = _log(raw) if log else _records(self.source, raw, self.sheet, quantitative=True)
        labels = []
        units = []
        for heading in headings:
            parsed = HEADING.fullmatch(heading.strip())
            if not parsed:
                raise ValueError("unclear heading or unit")
            labels.append(_label(parsed["name"]))
            units.append(parsed[2] or parsed[3] or "")
        if len(set(labels)) != len(labels) or self.field not in labels:
            raise ValueError("missing or ambiguous measurement")
        names = IDENTIFIERS if self.column in IDENTIFIERS else {self.column}
        selectors = [i for i, v in enumerate(labels) if v in names]
        # For a plain instrument log only, the leading tag is the one
        # non-measurement column. Never infer such a role in a general table.
        if (
            not selectors
            and log
            and self.column in IDENTIFIERS | {"tag"}
            and labels[0] in LOG_IDENTIFIERS
        ):
            selectors = [0]
        if len(selectors) != 1 or (log and selectors[0] != 0):
            raise ValueError("one identifier column required")
        k, v = selectors[0], labels.index(self.field)
        if k == v or units[k]:
            raise ValueError("invalid identifier field")
        matches = [(i, row[v]) for i, row in enumerate(rows, 2) if _cell(row[k]) == self.key]
        if len(matches) != 1:
            raise ValueError("one exact record required")
        row, value = matches[0]
        actual, unit = _reading(value, units[v])
        left, right, canonical = scales(unit, self.unit)
        # Preserve equality for non-terminating conversions such as km/h to m/s.
        delta = Fraction(actual) * left - Fraction(self.limit) * right
        hit = {">": delta > 0, "<": delta < 0, ">=": delta >= 0, "<=": delta <= 0}[self.operator]
        label = self.yes if hit else self.no
        reason = "Recheck the exact record, measurement units and the stated equality boundary."
        return Compared(sha(raw), label.encode(), reason, 1, row, actual, unit, canonical)

    def trace(self, request, finding, raw):
        g = Graph()
        origin = g.put(
            Source(
                stable("reading", self.source, finding.version, self.sheet, finding.row, self.field),
                self.source,
                "",
                "",
                " ".join(
                    x
                    for x in (self.sheet, f"record {finding.row}", self.column, self.key, self.field)
                    if x
                ),
                "exact register measurement",
                "named source",
                finding.version,
            )
        )
        req = g.put(request)
        measure = g.put(
            Quantity(
                stable("observed", origin),
                finding.reading,
                finding.unit,
                finding.canonical,
                lineage=(origin,),
                kind="observed",
            )
        )
        limit = g.put(
            Quantity(
                stable("stated", req, self.operator, self.limit, self.unit),
                self.limit,
                self.unit,
                finding.canonical,
                lineage=(req,),
                kind="observed",
            )
        )
        decision = stable("rule", measure, self.operator, limit, self.yes, self.no)
        dest = stable("file", self.path)
        g.put(
            Calculation(
                decision,
                f"reading {self.operator} limit",
                (measure, limit),
                0,
                (),
                (dest,),
                ("exact rational comparison",),
            )
        )
        g.put(Deliverable(dest, self.path, ".txt", ("label",), (decision,), sha(raw), "PASS"))
        g.link(measure, "derived-from", origin)
        g.link(limit, "references", req)
        g.link(decision, "derived-from", measure)
        g.link(decision, "derived-from", limit)
        g.link(decision, "written-to", dest)
        g.link(dest, "satisfies", req)
        return g
