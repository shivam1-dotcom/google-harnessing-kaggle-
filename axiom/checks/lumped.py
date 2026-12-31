"""Read a completely declared group of ideal elements in series or parallel.

The project evaluates a dimensioned expression. A second check reduces the
network two elements at a time and tests the displayed result independently.
This does not establish design adequacy or rate an installed assembly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from fractions import Fraction

from ..evidence import bounded_ratio, exact_convert, exact_unit, number
from ..forms import blocked_input, extension, positive_inputs
from ..requirements import destination
from ..scalar_syntax import NAME, PATH, UNIT

_COUNT = {word: n for n, word in enumerate("zero one two three four five six seven eight".split())}
_MEMBER = re.compile(
    rf"(?:the )?(?P<count>[2-8]|two|three|four|five|six|seven|eight|all) "
    r"(?P<kind>(?:ideal )?resistors|linear springs)"
    rf"(?: (?:in|from) (?P<file>{PATH}))? (?:are|are connected|are arranged) "
    r"in (?P<link>series|parallel)",
    re.I,
)
_READ = re.compile(rf"(?:please )?(?:read|use) (?P<source>{PATH})", re.I)
_OUTPUT = re.compile(
    r"(?:save|write|store) (?:the )?(?:equivalent|combined|total) "
    r"(?P<property>resistance|stiffness|spring constant) "
    rf"in (?P<unit>{UNIT}) (?:to|in) (?P<path>{PATH}) as "
    r"(?P<format>a number only|a bare number|a plain number without units|a number and unit|a number with its unit)"
    r"(?: (?:rounded )?to (?P<places>[0-9]) decimal places?)?",
    re.I,
)
_ELEMENT = re.compile(
    rf"(?P<key>{NAME})\s*[:=]\s*"
    rf"(?P<value>[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?)\s+(?P<unit>{UNIT})"
)
_RESERVED = frozenset(
    "approved draft limit maximum minimum total equivalent status revision alternative spare "
    "min max comment note reference excluded unused combined rated backup tolerance".split()
)


@dataclass(frozen=True)
class Group:
    source: str
    output: str
    count: int | None
    resistance: bool
    series: bool
    unit: str
    places: int | None
    show_unit: bool

    @classmethod
    def match(cls, c):
        """Bind the exact collection, property, topology and output before any read."""
        if (
            len(c.instruction) > 900
            or len(c.sources) != 1
            or len(c.outputs) != 1
            or c.no_file_writes
            or c.excluded
            or c.held_outputs
            or c.require_issue
            or blocked_input(c.instruction)
        ):
            return None
        text = " ".join(c.instruction.split()).removesuffix(".")
        parts = re.split(r"\.\s+|;\s*| and (?=(?:write|save|store) )", text, flags=re.I)
        if len(parts) != 3:
            return None
        left, right, last = parts
        if not _READ.fullmatch(left):
            left, right = right, left
        read, group, dest = _READ.fullmatch(left), _MEMBER.fullmatch(right), _OUTPUT.fullmatch(last)
        if not read or not group or not dest:
            return None
        # The conjunction may join only an unconditional read to the output
        # directive. No other phrase may qualify the input permission.
        if not positive_inputs(replace(c, instruction=left + ".")):
            return None
        source = destination(read["source"], c.workdir)
        output = c.permit(dest["path"])
        if (
            c.sources != {source}
            or extension(source) not in {".md", ".txt"}
            or (group["file"] and destination(group["file"], c.workdir) != source)
            or output not in c.outputs
            or c.outputs[output].strength != "hard"
            or extension(output) not in {".md", ".txt"}
        ):
            return None
        resistors = group["kind"].lower().endswith("resistors")
        if resistors != (dest["property"].lower() == "resistance"):
            return None
        if exact_unit(dest["unit"])[2] != ("ohm" if resistors else "N/m"):
            return None
        n = group["count"].lower()
        size = int(n) if n.isdigit() else _COUNT.get(n)
        return cls(
            source,
            output,
            size,
            resistors,
            group["link"].lower() == "series",
            dest["unit"],
            int(dest["places"]) if dest["places"] else None,
            dest["format"].lower() in {"a number and unit", "a number with its unit"},
        )

    def bind(self, raw: bytes):
        labels, values = [], []
        for line in raw.decode("utf-8-sig").splitlines():
            if not line.strip():
                continue
            part = _ELEMENT.fullmatch(line.strip())
            if not part or _RESERVED.intersection(re.findall("[a-z]+", part["key"].lower())):
                raise ValueError("uncertain element list")
            magnitude = exact_convert(number(part["value"]), part["unit"], self.unit)
            if magnitude <= 0:
                raise ValueError("only positive, finite element values are supported")
            labels.append(part["key"])
            values.append(magnitude)
        if (
            not 2 <= len(labels) <= 8
            or len({n.lower() for n in labels}) != len(labels)
            or (self.count and self.count != len(labels))
        ):
            raise ValueError("ambiguous element count")
        if self.series == self.resistance:
            expression = " + ".join(labels)
        else:
            expression = "1 / (" + " + ".join("1 / " + k for k in labels) + ")"
        return Network(self, expression, tuple(values))


@dataclass(frozen=True)
class Network:
    group: Group
    expression: str
    values: tuple[Fraction, ...]

    def equivalent(self):
        """Iterate pairwise balances in the requested unit, outside the expression evaluator."""
        total = self.values[0]
        for v in self.values[1:]:
            if self.group.resistance:
                # Current adds at parallel branches. Series drops add.
                updated = total + v if self.group.series else total * v / (total + v)
            else:
                # Equal force in series. Parallel springs share displacement.
                updated = total * v / (total + v) if self.group.series else total + v
            total = bounded_ratio(updated)
        return total

    def matches(self, magnitude):
        expected = self.equivalent()
        if self.group.places is not None:
            scale = 10**self.group.places
            expected = Fraction(round(scale * expected), scale)
        return magnitude == expected

    def description(self):
        elements = "ideal resistors" if self.group.resistance else "linear springs"
        return f"{len(self.values)} {elements} in " + ("series" if self.group.series else "parallel")
