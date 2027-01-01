"""Bind one complete, identified rate table to a stated time model.

The compact reviewer works only with a single, rectangular delimited file.
It requires an explicit interpolation or duration rule. Every row supplies
both a timestamp or duration and a rate. Nothing is sorted or filled in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .checks.allocation import quantity_kind
from .checks.arithmetic import evaluate_terms, literal
from .checks.interval import PROCESSES, Process
from .checks.ramps import normal
from .checks.rate_table import RateIntegral, integrated
from .checks.sources import DRAFT, STALE
from .evidence import exact_convert, exact_unit
from .forms import extension, positive_inputs
from .quantity_language import SOURCE, clauses
from .reductions import destination_line
from .requirements import destination
from .scalar_syntax import UNIT
from .symbols import bind

_FLAGS = re.ASCII | re.I
_MODEL = re.compile(
    r"(?:the )?(?P<rate>[a-z -]{1,33}?) "
    r"(?:(?:is|was|remains|remained) constant (?:in|during|over|throughout|for) (?:each|every) interval"
    r"|(?P<linear>(?:changes|varies|changed|varied) linearly between (?:successive |consecutive |adjacent )?(?:samples|readings)))",
    _FLAGS,
)
_HEADER = re.compile(rf"([A-Za-z][A-Za-z _-]{{0,35}}?) *(?:\[({UNIT})\]|\(({UNIT})\))")
_VALUE = re.compile(r"[+-]?(?:[0-9]{1,18}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})")
_ROW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,23}")
_DURATIONS = {"duration", "interval_duration", "elapsed_duration"}
_SAMPLES = {"time", "sample_time", "elapsed_time", "timestamp"}
_QUALIFIERS = (
    DRAFT
    | STALE
    | {
        "total",
        "subtotal",
        "sum",
        "hold",
        "skip",
        "invalid",
        "excluded",
        "mean",
        "average",
        "cancelled",
        "pending",
        "ignore",
        "if",
        "unless",
        "except",
        "only",
        "when",
        "conditional",
        "not",
        "omit",
        "exclude",
        "optional",
        "skipped",
        "omitted",
        "inactive",
        "cancel",
        "suspended",
        "estimate",
        "unverified",
        "review",
        "rejected",
        "provisional",
        "unused",
        "deleted",
        "disabled",
        "canceled",
    }
)


@dataclass(frozen=True)
class HistoryBrief:
    source: str
    output: str
    process: Process
    linear: bool
    unit: str
    show_unit: bool
    places: int | None
    count: int | None

    @classmethod
    def match(cls, c):
        if (
            len(c.outputs) != 1
            or len(c.sources) != 1
            or c.no_file_writes
            or c.excluded
            or c.held_outputs
            or c.require_issue
            or c.scoped
            or len(c.instruction) > 900
            or not positive_inputs(c, extensions={".csv", ".tsv"})
        ):
            return None
        parts = clauses(" ".join(c.instruction.split()).removesuffix("."))
        if len(parts) not in (3, 4):
            return None
        start = SOURCE.fullmatch(parts[0])
        law = _MODEL.fullmatch(parts[1])
        if not start or not law:
            return None
        source = destination(start["sources"], c.workdir)
        if c.sources != {source}:
            return None
        process = next((p for p in PROCESSES if re.fullmatch(p.printed, normal(law["rate"]))), None)
        if not process:
            return None
        linear = bool(law["linear"])
        count = None
        if len(parts) == 4:
            plural = "samples" if linear else "intervals"
            n = re.fullmatch(
                rf"(?:use|include) all (?:([1-9][0-9]?) )?(?:rows|{plural})", parts[2], _FLAGS
            )
            if n is None:
                return None
            count = int(n[1]) if n[1] else None
        line, matched = re.subn(
            rf"^((?:write|save|report|store) )(?:the )?total {process.kind}(?= in )",
            lambda m: m[1] + process.kind,
            parts[-1],
            flags=_FLAGS,
        )
        if not matched or not (out := destination_line(line)) or not out["style"] or not out["unit"]:
            return None
        unit = out["unit"]
        output = c.permit(out["file"])
        if (
            output not in c.outputs
            or c.outputs[output].strength != "hard"
            or extension(output) not in {".txt", ".md"}
            or quantity_kind(unit) != quantity_kind(process.amount)
            or exact_unit(unit)[2] != process.amount
        ):
            return None
        places = int(out["places"]) if out["places"] else None
        return cls(source, output, process, linear, unit, "unit" in out["style"].lower(), places, count)

    def bind(self, raw):
        """Read literal rows before a separate pass through the source resolver."""
        text = raw.decode("utf-8-sig")
        if len(raw) > 16000 or '"' in text or re.search(r"[^\S \t\n\r]|[\x00-\x08\x0e-\x1f\x7f]", text):
            raise ValueError("use a plain unquoted measurement table")
        sep = "\t" if extension(self.source) == ".tsv" else ","
        records = [line.split(sep) for line in text.splitlines()]
        if (
            not 3 <= len(records) <= 9
            or any(len(row) != 3 for row in records)
            or (self.count is not None and self.count != len(records) - 1)
        ):
            raise ValueError("expected the complete set of interval records")
        header, *rows = records
        identity = "sample" if self.linear else "interval"
        (i,) = [
            n for n, key in enumerate(header) if key.casefold() in {"id", identity, identity + "_id"}
        ]
        columns = {}
        for j, label in enumerate(header):
            if j == i:
                continue
            if not (m := _HEADER.fullmatch(label)):
                raise ValueError("missing unit or ambiguous heading")
            field = normal(m[1])
            unit = m[2] or m[3]
            if field in (_SAMPLES if self.linear else _DURATIONS):
                role = "time"
                if quantity_kind(unit) != "time":
                    raise ValueError("missing time scale")
            elif re.fullmatch(self.process.printed, field):
                role = "rate"
                if exact_unit(unit)[2] != self.process.rate:
                    raise ValueError("wrong rate units")
            else:
                raise ValueError("unclear physical quantity or time base")
            columns[role] = Column(j, label, m[1].casefold(), unit)
        if columns.keys() != {"time", "rate"}:
            raise ValueError("each row needs both time and rate")
        time, rate = columns["time"], columns["rate"]
        seen = set()
        data = []
        for row in rows:
            key = row[i]
            if (
                not _ROW_ID.fullmatch(key)
                or key.casefold() in seen
                or _QUALIFIERS.intersection(re.findall("[a-z]+", key.casefold()))
            ):
                raise ValueError("missing, duplicate or qualified record identifier")
            seen.add(key.casefold())
            data.append(Reading(key, time.read(row), rate.read(row)))
        result = History(self, header[i], time, rate, tuple(data))
        # Reject invalid durations and nonmonotone samples in their supplied order.
        result.expected()
        return result


@dataclass(frozen=True)
class Column:
    index: int
    heading: str
    name: str
    unit: str

    def read(self, row):
        value = row[self.index].strip()
        if not _VALUE.fullmatch(value):
            raise ValueError("provide a complete numeric series")
        return Fraction(value)


@dataclass(frozen=True)
class Reading:
    key: str
    time: Fraction
    rate: Fraction


@dataclass(frozen=True)
class History:
    brief: HistoryBrief
    identity: str
    time: Column
    rate: Column
    rows: tuple[Reading, ...]

    @property
    def kind(self):
        return self.brief.process.kind

    @property
    def formula(self):
        if self.brief.linear:
            # Assign half the span on each side to the intervening sample.
            # Endpoints have just one neighbour. The independent check uses
            # complete segments instead of these sample weights.
            n = len(self.rows)
            terms = [f"r{i} * (t{min(i + 1, n)} - t{max(1, i - 1)})" for i in range(1, n + 1)]
            return "(" + " + ".join(terms) + ") / 2"
        return " + ".join(f"t{i} * r{i}" for i in range(1, len(self.rows) + 1))

    def basis(self):
        rule = (
            "Linearly interpolate between adjacent sample times in file order"
            if self.brief.linear
            else "Apply each recorded rate over its full duration"
        )
        return f"{rule}. Use all {len(self.rows)} rows. t denotes {self.time.heading} and r denotes {self.rate.heading}."

    def expected(self):
        p = self.brief.process
        times = [exact_convert(row.time, self.time.unit, "s") for row in self.rows]
        rates = [exact_convert(row.rate, self.rate.unit, p.rate) for row in self.rows]
        return integrated(times, rates, self.brief.linear)

    def records(self):
        for i, row in enumerate(self.rows, 1):
            yield f"t{i}", row.key, self.time, row.time
            yield f"r{i}", row.key, self.rate, row.rate

    def locator(self, key, column):
        return {"path": self.brief.source, "field": column.heading, "match": {self.identity: key}}

    def matched(self, item, key, column, amount):
        return (
            item["field"] == column.name
            and item["match"] == {self.identity.casefold(): key}
            and item["unit"] == column.unit
            and literal(item["value"]) == amount
            and item["files"] == [self.brief.source]
            and not item["issues"]
        )

    def resolve(self, catalog, readings):
        if len(catalog) != 2 * len(self.rows) or catalog.keys() != readings.keys():
            raise ValueError("unaccounted measurements")
        aliases = {}
        for name, key, column, amount in self.records():
            (label,) = [k for k, item in catalog.items() if self.matched(item, key, column, amount)]
            entry = readings[label]
            if (
                entry["frame"]
                or entry["sources"] != [self.locator(key, column)]
                or entry["unit"] != column.unit
                or literal(entry["value"]) != amount
            ):
                raise ValueError("independent row readers disagree")
            aliases[name] = label
        if set(aliases.values()) != readings.keys():
            raise ValueError("unmatched or reused rows")
        law = RateIntegral(
            "result",
            "integrate the entire stated rate history",
            tuple(aliases.items()),
            self.brief.process.amount,
            rate_unit=self.brief.process.rate,
            linear=self.brief.linear,
        )
        return aliases, (law,)

    def check_bindings(self, project, fields):
        if (
            len(project.readings) != len(fields)
            or len(fields) != 2 * len(self.rows)
            or len(project.relations) != 1
            or not isinstance(project.relations[0], RateIntegral)
        ):
            return False
        bindings = []
        for name, key, col, amount in self.records():
            loc = self.locator(key, col)
            (label,) = [k for k, locs in project.readings.items() if locs == [loc]]
            bindings.append((name, label))
            fact = project.facts[label]
            if (
                fact.unit != col.unit
                or fact.magnitude != amount
                or not self.matched(fields[name], key, col, amount)
            ):
                return False
        relation = project.relations[0]
        return (
            relation.factors == tuple(bindings)
            and relation.target == "result"
            and project.calcs["result"]["expression"] == bind(self.formula, dict(bindings))
            and project.calcs["result"]["unit"] == self.brief.unit
            and project.specs.keys() == {self.brief.output}
            and relation.linear == self.brief.linear
            and relation.rate_unit == self.brief.process.rate
            and relation.unit == self.brief.process.amount
        )

    def recalculate(self, fields, unit):
        values = {name: (literal(item["value"]), item["unit"]) for name, item in fields.items()}
        return evaluate_terms(self.formula, values, unit, limit=128)

    def confirms(self, fields, unit, answer):
        p = self.brief.process
        return (
            unit == self.brief.unit
            and len(fields) == 2 * len(self.rows)
            and all(
                self.matched(fields[name], key, col, amount)
                for name, key, col, amount in self.records()
            )
            and exact_convert(answer, unit, p.amount) == self.expected()
        )
