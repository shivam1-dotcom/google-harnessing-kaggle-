"""Read one uniquely identified value, then reconcile the saved number in source units."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from time import perf_counter

from .checks import Check, State, compare, result
from .checks.sources import ACTIVE
from .evidence import Calculation, Deliverable, Quantity, Source, exact_convert, exact_unit, stable
from .fields import FieldProjection
from .io import sha
from .keyed import KINDS, Conversion, Reading, symbol
from .locations import Locations, NumericToken
from .measurement import NUMBER, UNIT, numeric
from .requirements import Contracts


class Conflict(ValueError):
    """The cited table positively contradicts the single requested reading."""


@dataclass(frozen=True)
class ConversionHold:
    """Keep a reason to withhold distinct from verification of an older file."""

    path: str
    subject: str
    issue: str
    prior: str | None
    observed: bool
    evidence: tuple[str, ...]

    @classmethod
    def record(cls, locations, request, issue, previous, *, observed):
        if not issue and (not observed or previous is None):
            raise ValueError("no conversion conflict established")
        return cls(
            locations.output,
            request.subject,
            issue,
            sha(previous),
            observed,
            tuple(k for k, node in locations.graph.nodes.items() if isinstance(node, Source)),
        )

    @property
    def explanation(self):
        # Only the bounded task identifier and an internal reason are reported.
        # The source may have changed after this initial observation.
        if self.issue:
            return (
                f"Conversion withheld for {self.subject}. The first source review found "
                f"{self.issue}. No new result was verified for {self.path}."
            )
        return (
            f"Conversion withheld. {self.path} already existed at first inspection. "
            "No new result was verified."
        )

    def pending(self):
        return result(
            "conversion/pending/" + self.path,
            State.UNKNOWN,
            "withheld",
            "verified result",
            outputs=(self.path,),
            evidence=self.evidence,
            reason="The conversion remains unresolved.",
        )

    def preservation(self, raw):
        actual = sha(raw)
        return compare(
            "preserved/" + self.path,
            (self.prior == actual) if self.observed else None,
            actual or "absent",
            (self.prior or "absent") if self.observed else "unknown",
            outputs=(self.path,),
            reason="Recheck the destination against its original state.",
        )


def _unique(items):
    (value,) = items
    return value


def observe(grid, request: Reading, *, original: str | None = None):
    """Recover the named source and all its unit declarations, without a proposed number."""
    selector = _unique(h for h in grid.headings if h.casefold() in request.selectors)
    rows = [dict(zip(grid.headings, row, strict=True)) for row in grid.matches]
    keys = [r for r in rows if r[selector] == request.subject]
    if len(keys) > 1:
        raise Conflict("multiple readings for the requested identifier")
    row = _unique(keys)
    if len(rows) != 1 or list(row.values()).count(request.subject) != 1:
        raise ValueError("ambiguous hit")
    fields = {}
    name = re.escape(request.field)
    labels = {"unit", "units", "uom", "unit of measure", request.field.casefold() + " unit"}
    unit_columns = []
    for heading, value in row.items():
        if heading == selector or heading.casefold() in labels:
            continue
        if heading.casefold() in {"status", "issue status", "approval status"}:
            if str(value).strip().casefold() not in ACTIVE:
                raise Conflict("unresolved issue status")
        m = re.fullmatch(
            rf"{name}(?: ?(?:\(({UNIT})\)|\[({UNIT})\])|[ _]({UNIT}))?",
            heading,
            re.I | re.ASCII,
        )
        if m:
            fields[heading] = [x for x in m.groups() if x]
        elif original and request.field.casefold() in KINDS and re.fullmatch(UNIT, heading):
            try:
                if exact_unit(symbol(heading))[1] == exact_unit(original)[1]:
                    unit_columns.append(heading)
            except ValueError:
                continue
    # A unit alone can identify a known quantity only when the matching
    # dimension is unique. Never select between two unlabeled measurements.
    if not fields and len(unit_columns) == 1 and symbol(unit_columns[0]) == original:
        fields[unit_columns[0]] = unit_columns
    field = _unique(fields)
    declarations = fields[field]
    declared = [str(v).strip() for k, v in row.items() if k.casefold() in labels]
    if len(declared) > 1:
        raise ValueError("multiple unit columns")
    declarations.extend(declared)
    observed = row[field]
    cell = observed.text if isinstance(observed, NumericToken) else str(observed)
    match = re.fullmatch(rf"({NUMBER})(?:[ \t]+({UNIT}))?", cell.strip())
    if not match:
        raise ValueError("expected one decimal measurement")
    if match[2]:
        declarations.append(match[2])
    if not declarations:
        raise ValueError("no independent unit declaration")
    return selector, field, numeric(match[1]), tuple(symbol(u) for u in declarations)


def _read(grid, request: Conversion):
    original = request.operation.original
    selector, field, value, declarations = observe(grid, request, original=original)
    if any(u != original for u in declarations):
        raise Conflict("source and requested units disagree")
    return selector, field, value


def _propose(request: Conversion, value: Decimal) -> str:
    op, places = request.operation, request.places
    if places is None:
        return op.propose(value).decode("ascii")
    scaled = exact_convert(value, op.original, op.target) * 10**places
    if not places and scaled.denominator != 1:
        raise ValueError("requested an integer but conversion is fractional")
    if scaled.denominator == 2:
        raise ValueError("a tie requires a rounding convention")
    n = round(scaled)
    whole, part = divmod(abs(n), 10**places)
    return ("-" if n < 0 else "") + str(whole) + (f".{part:0{places}d}" if places else "")


@dataclass(frozen=True)
class Converted(FieldProjection):
    request: Conversion

    def preview(self):
        op = self.request.operation
        return json.dumps(
            dict(
                source=self.source,
                match={self.selector: self.subject},
                column=self.field,
                operation=op.formula(),
                places=self.request.places,
                path=self.path,
                lines=[self.table[0][0]],
            ),
            ensure_ascii=False,
            separators=(",", ":"),
        )

    def verify(self, raw: bytes | None) -> Check:
        return self.replay(None if self.node in self.graph.stale else raw)

    def replay(self, raw: bytes | None) -> Check:
        start = perf_counter()
        request = self.request
        op, places = request.operation, request.places
        observed, expected, tolerance = "unavailable", op.formula(), "exact"
        good = False
        if raw and len(raw) <= 96:
            try:
                selector, field, original = _read(self.grid, request)
                line = raw.decode("ascii").removesuffix("\n")
                if raw.endswith(b"\r\n"):
                    line = line[:-1]
                observed = line
                number = numeric(line)
                if places is None and not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", line):
                    raise ValueError("expected a plain number")
                if places is not None:
                    suffix = rf"\.[0-9]{{{places}}}" if places else ""
                    if not re.fullmatch(r"-?(?:0|[1-9][0-9]*)" + suffix, line):
                        raise ValueError("incorrect decimal layout")
                if number.is_zero() and number.is_signed():
                    raise ValueError("negative zero")
                if (selector, field, request.subject) != (self.selector, self.field, self.subject):
                    raise ValueError("changed source binding")
                expected = f"{original} {op.original} in {op.target}"
                if places:
                    # The renderer works in target units. Independently test
                    # the inverse interval in canonical units, excluding ties.
                    a, dim, canonical = exact_unit(op.original)
                    b, wanted, _ = exact_unit(op.target)
                    residual = abs(Fraction(number) * b - Fraction(original) * a)
                    bound = b / (2 * 10**places)
                    tolerance = f"strictly less than {bound} {canonical}"
                    good = dim == wanted and residual < bound
                else:
                    good = op.valid(original, number)
            except (ArithmeticError, UnicodeError, ValueError, KeyError, TypeError):
                pass
        return compare(
            "field/" + self.path,
            good,
            observed,
            expected,
            start=start,
            unit=op.target,
            tolerance=tolerance,
            outputs=(self.path,),
            evidence=self.graph.nodes[self.node].dependencies,
            reason="Recheck the selected source quantity, inverse conversion and decimal format.",
        )


def converted_offer(
    c: Contracts, loc: Locations, request: Conversion, clean, *, assumptions: tuple[str, ...] = ()
) -> Converted | None:
    if not loc.columns or len(loc.versions) != 1 or clean(loc.packet) != loc.packet:
        return None
    try:
        source = _unique(loc.versions)
        selector, field, value = _read(loc.columns, request)
        op = request.operation
        line = _propose(request, value)
        graph = loc.graph
        ref = _unique(k for k, n in graph.nodes.items() if isinstance(n, Source) and n.path == source)
        reading = stable("reading", ref, selector, request.subject, field)
        calc = stable("conversion", reading, op.formula(), request.places)
        node = stable("converted", calc, loc.output)
        proof = Converted(
            loc.output,
            source,
            loc.versions[source],
            "\n",
            ((line,),),
            graph,
            node,
            loc.columns,
            request.subject,
            selector,
            field,
            request,
        )
        display = proof.preview()
        if len((display + loc.packet).encode()) > 5400 or clean(display) != display:
            return None
        graph.put(
            Quantity(
                reading,
                value,
                op.original,
                exact_unit(op.original)[2],
                lineage=(ref,),
                kind="observed",
            )
        )
        graph.put(
            Calculation(
                calc, op.formula(), (reading,), 120, assumptions, (node,), ("field/" + loc.output,)
            )
        )
        graph.put(Deliverable(node, loc.output, ".txt", (field,), (calc,)))
        graph.link(reading, "derived-from", ref)
        graph.link(calc, "derived-from", reading)
        graph.link(calc, "written-to", node)
        graph.link(node, "satisfies", c.outputs[loc.output].id)
        return proof if proof.verify(proof.render()).state == State.PASS else None
    except Conflict:
        raise
    except (ArithmeticError, ValueError, KeyError, IndexError, TypeError):
        return None
