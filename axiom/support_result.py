"""One requested vertical reaction with an explicit load and a stated origin.

Restrict the short decision to a complete primary text record. The linked
planner handles supersession and multiple outputs. A second reading of the
three printed quantities must agree with that planner's source resolver.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .checks.arithmetic import literal
from .checks.point_load import bind_point, role_of, stated
from .evidence import exact_convert, exact_unit
from .forms import extension, positive_inputs
from .quantity_language import LEADING, SOURCE, clauses
from .reductions import destination_line, expand, requested_unit
from .requirements import destination
from .scalar_syntax import LITERAL, UNIT

_BEAM = r"(?:a |the )?simply[- ]supported (?:horizontal )?beam"
_LOAD = r"(?:a single|single|one|only one) (?:vertical )?downward (?:point|concentrated) (?:load|force)"
_PREMISES = re.compile(
    rf"(?:(?:for |consider |assume )?{_BEAM} "
    rf"(?:with|carrying|carries|supports|has|subject to|is subject to) {_LOAD}|"
    rf"(?:apply |use ){_LOAD} (?:to|on) {_BEAM})"
    r"(?:[,.] | and )(?:ignore|neglect|exclude|disregard) (?:the )?(?:beam(?:'s)? |self[- ]?)weight",
    re.I | re.ASCII,
)
_QUESTION = re.compile(
    r"(?:find|determine|calculate|compute|give|what is) (?:the )?"
    r"(?:(?:upward reaction|magnitude of (?:the )?(?:upward )?reaction) (?:on|at) "
    r"(?:the )?(?P<location>left|right) support|"
    r"(?:upward |magnitude of (?:the )?)(?P<side>left|right) (?:support )?reaction)\??",
    re.I | re.ASCII,
)
_RECORD = re.compile(
    r"(?P<label>[A-Za-z][A-Za-z_ -]{0,39}?)\s*[:=]\s*"
    r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[Ee][+-]?[0-9]{1,2})?)"
    rf"\s+(?P<unit>{UNIT})",
    re.ASCII,
)


@dataclass(frozen=True)
class Reading:
    label: str
    amount: Fraction
    unit: str

    def as_unit(self, target):
        return exact_convert(self.amount, self.unit, target)


@dataclass(frozen=True)
class SupportResult:
    side: str
    origin: str
    source: str
    length: Reading
    load: Reading
    offset: Reading

    @property
    def distance(self):
        return f"offset_from_{self.origin}"

    @property
    def kind(self):
        return self.side + "_reaction"

    @property
    def formula(self):
        d = self.distance
        arm = f"(span-{d})" if self.side == self.origin else d
        return f"point_load*{arm}/span"

    def basis(self):
        return (
            f"Upward {self.side} support reaction. Balance the downward point load and "
            f"its moment on a simple span. Distance measured from the {self.origin} support. "
            "Beam weight excluded by the instruction."
        )

    def measurements(self):
        return {"span": self.length, "point_load": self.load, self.distance: self.offset}

    def same(self, observed, reading):
        return (
            observed["field"] == reading.label.casefold()
            and not observed["match"]
            and not observed["issues"]
            and observed["files"] == [self.source]
            and observed["unit"] == reading.unit
            and literal(observed["value"]) == reading.amount
        )

    def resolve(self, instruction, catalog, readings, unit):
        if len(catalog) != 3 or catalog.keys() != readings.keys():
            raise ValueError("expected a single, complete beam record")
        aliases = {}
        for name, reading in self.measurements().items():
            (key,) = (k for k, v in catalog.items() if self.same(v, reading))
            if readings[key]["sources"] != [dict(path=self.source, field=reading.label)]:
                raise ValueError("ambiguous source for a beam quantity")
            aliases[name] = key
        (check,) = bind_point(instruction, readings, aliases, {"result": (self.kind, unit)})
        if check.origin != self.origin or check.component != self.side:
            raise ValueError("conflicting support labels")
        return aliases, (check,)

    def confirms(self, fields, unit, answer):
        original = self.measurements()
        if (
            fields.keys() != original.keys()
            or self.side not in {"left", "right"}
            or self.origin not in {"left", "right"}
        ):
            return False
        for name, reading in original.items():
            if not self.same(fields[name], reading):
                return False
        if (role_of(self.length.label), role_of(self.load.label), role_of(self.offset.label)) != (
            "span",
            "load",
            self.origin,
        ):
            return False
        length = self.length.as_unit("m")
        force = self.load.as_unit("N")
        distance = self.offset.as_unit("m")
        if not (length > 0 and force > 0 and 0 <= distance <= length):
            return False
        reaction = exact_convert(answer, unit, "N")
        # Check signed moments about the left support, including the case
        # where the requested left reaction drops out of that balance.
        x = distance if self.origin == "left" else length - distance
        right = reaction if self.side == "right" else force - reaction
        return 0 <= reaction <= force and right * length == force * x


@dataclass(frozen=True)
class SupportBrief:
    side: str
    source: str
    output: str
    unit: str
    show_unit: bool
    places: int | None

    @classmethod
    def match(cls, c):
        if (
            len(c.outputs) != 1
            or len(c.sources) != 1
            or c.no_file_writes
            or c.require_issue
            or c.excluded
            or c.held_outputs
            or len(c.instruction) > 900
            or not stated(c.instruction)
        ):
            return None
        if not (
            positive_inputs(c) or (LEADING.match(c.instruction) and positive_inputs(c, direct=LEADING))
        ):
            return None
        text = " ".join(c.instruction.split()).removesuffix(".")
        # A question can terminate the reaction request. A second question
        # or a new condition must still be interpreted by the full worker.
        text = re.sub(r"\? (?=(?:write|save|store|record|put) )", ". ", text, flags=re.I)
        parts = expand(clauses(text))
        if not 4 <= len(parts) <= 5 or not (first := SOURCE.fullmatch(parts[0])):
            return None
        if not _PREMISES.fullmatch(". ".join(parts[1:-2])) or not (
            question := _QUESTION.fullmatch(parts[-2])
        ):
            return None
        source = destination(first["sources"], c.workdir)
        if {source} != c.sources or extension(source) not in {".txt", ".md"}:
            return None
        if not (out := destination_line(parts[-1])) or not (unit := requested_unit(None, out)):
            return None
        label, style = out["label"].lower(), out["style"]
        if (
            label not in LITERAL | {"the result", "the value"}
            or (label in LITERAL) == bool(style)
            or exact_unit(unit)[2] != "N"
        ):
            return None
        path = c.permit(out["file"])
        if (
            path not in c.outputs
            or c.outputs[path].strength != "hard"
            or extension(path) not in {".txt", ".md"}
        ):
            return None
        return cls(
            (question["location"] or question["side"]).lower(),
            source,
            path,
            unit,
            "unit" in (style or label).lower(),
            int(out["places"]) if out["places"] else None,
        )

    def bind(self, raw):
        if len(raw) > 2048:
            raise ValueError("review the complete beam source")
        fields = {}
        for text in raw.decode("utf-8-sig").splitlines():
            if not text.strip():
                continue
            if (
                not (m := _RECORD.fullmatch(text.strip()))
                or not (key := role_of(m["label"]))
                or key in fields
            ):
                raise ValueError("conflicting or incomplete beam record")
            fields[key] = Reading(m["label"], literal(m["number"]), m["unit"])
        if len(fields) != 3 or not {"span", "load"} <= fields.keys():
            raise ValueError("missing span, force or offset")
        (origin,) = fields.keys() - {"span", "load"}
        return SupportResult(
            self.side, origin, self.source, fields["span"], fields["load"], fields[origin]
        )
