"""Physical identities independent of the proposed arithmetic expression.

Compare in canonical units, then perturb one observation at a time in memory.
This distinguishes repeated use of a coincident dimension from a legitimate
dependency. The tests are necessary conditions under explicit assumptions,
not proofs of the full method.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal
from math import prod
from time import perf_counter

from ..evidence import Quantity, convert, evaluate, number, unit
from . import Check, State, compare, result


@dataclass(frozen=True)
class Product:
    target: str
    caption: str
    factors: tuple[tuple[str, str], ...]
    unit: str

    @property
    def key(self):
        return "physical/" + self.target

    @property
    def reason(self):
        return (
            f"physical relation for {self.target}, {self.caption}. Required factors: "
            + " and ".join(role for role, _ in self.factors)
        )

    def expected(self, facts):
        return prod(convert(facts[key].value, facts[key].unit, "m") for _, key in self.factors)

    def observe(self, facts):
        q = facts[self.target]
        return convert(q.value, q.unit, self.unit)

    def inspect(
        self, facts: dict[str, Quantity], calculations: dict, outputs: tuple[str, ...], *, probe=False
    ) -> Check:
        start = perf_counter()
        evidence = tuple(k for _, k in self.factors)
        meta = dict(start=start, unit=self.unit, evidence=evidence, outputs=outputs, reason=self.reason)
        try:
            if self.target not in calculations or any(k in calculations for k in evidence):
                return result(self.key, State.UNKNOWN, "unbound relation", self.caption, **meta)
            first = (self.observe(facts), self.expected(facts))
            comparisons = [first]
            if probe:
                # Calculations have already been topologically ordered. Reuse the
                # submitted program, never its previous intermediate answers.
                for key in evidence:
                    variant = dict(facts)
                    q = variant[key]
                    variant[key] = replace(q, value=number(q.value) * Decimal("1.013"))
                    for target, spec in calculations.items():
                        value = evaluate(spec["expression"], variant, spec["unit"])
                        variant[target] = replace(variant[target], value=value)
                        if target == self.target:
                            break
                    comparisons.append((self.observe(variant), self.expected(variant)))
            for i, (seen, expected) in enumerate(comparisons):
                tolerance = abs(expected) * Decimal("1e-12")
                if abs(seen - expected) > tolerance:
                    if i:
                        meta["reason"] += ". Fails an independent change in " + self.factors[i - 1][0]
                    return compare(self.key, False, seen, expected, tolerance=str(tolerance), **meta)
            return compare(
                self.key, True, *first, tolerance=str(abs(first[1]) * Decimal("1e-12")), **meta
            )
        except (KeyError, ValueError, ArithmeticError, TypeError):
            return result(self.key, State.UNKNOWN, "unsupported relation", self.caption, **meta)


PLAN = re.compile(
    r"\brectangular\s+(?:(?:plan|horizontal)\s+)?footprint\b|\brectangular\s+plan\s+area\b"
    r"|\b(?:footprint|plan)\s+area\s+of\s+(?:(?:a|the)\s+)?rectangular\b",
    re.I,
)
EXCLUSION = r"(?:openings?|holes?|voids?|recess(?:es)?|cutouts?|deductions?|allowances?|overpour|waste|losses?|offsets?)"
NONE = re.compile(
    r"\b(?:without|no)\s+" + EXCLUSION + r"(?:\s*(?:,|and|or|,\s*or|,\s*and)\s*" + EXCLUSION + r")*\b",
    re.I,
)
QUALIFIED = re.compile(
    r"\b(?:"
    + EXCLUSION
    + r"|if|unless|except|ignore|neglect|subtract\w*|less|minus|taper\w*|slop\w*|inclined|"
    r"vari\w+|vary\w*|perimeter|partial\w*|half|twice|adjust\w*|factor\w*|extra\s+material|"
    r"aggregate\w*|combined|sum|multiple|several|two(?!\s+rows\b)|three|four|five|each|per\s+unit|"
    r"surfaces?|sides?|faces?|walls?|roof\w*|paint\w*|cross[- ]?section\w*|"
    r"projected|diagonal|curved|exposed|interior|fraction\w*|double\w*|percentage|scale\s+factor|"
    r"irregular|nonuniform|non-uniform|different\s+(?:depth|height|thickness)\w*|"
    r"not\s+(?:a\s+)?(?:rectangular|uniform)|net\s+of|additional\s+material)\b"
    r"|\b\d+\s+(?:pieces?|units?|blocks?|members?|pads?|objects?)\b|%",
    re.I,
)
UNIFORM = re.compile(
    r"\b(?:constant|uniform)\s+(?:depth|thickness|height|solid)\b"
    r"|\b(?:body|slab|solid|block|pad|depth|thickness|height|prism)\s+is\s+(?:uniform|constant)\b"
    r"|\bright rectangular prism\b",
    re.I,
)


def rectangle(instruction, layout, catalog, aliases) -> tuple[Product, ...]:
    """Only labelled, positive, orthogonal dimensions for one named part."""
    if not layout.record or not PLAN.search(instruction) or QUALIFIED.search(NONE.sub("", instruction)):
        return ()
    roles = set(aliases)
    if (
        not ({"length", "width"} <= roles <= {"length", "width", "thickness", "height", "depth"})
        or len(roles) > 3
    ):
        return ()
    for role, key in aliases.items():
        item = catalog[key]
        if item["unit"] != "m" or number(item["value"]) <= 0:
            return ()
        labels = [
            item["field"],
            *(
                v
                for k, v in item["match"].items()
                if k
                in {
                    "dimension",
                    "field",
                    "name",
                    "axis",
                    "parameter",
                    "attribute",
                    "measure",
                    "property",
                }
            ),
        ]
        if role not in {v.strip().casefold() for v in labels}:
            return ()
    axes = [("length", aliases["length"]), ("width", aliases["width"])]
    height = roles - {"length", "width"}
    checks = []
    for key, (title, label) in layout.columns.items():
        name = title.casefold().strip()
        if name in {"area", "footprint area", "plan area", "footprint"} and unit(label)[2] == "m2":
            checks.append(Product(key, "rectangular plan", tuple(axes), "m2"))
        if (
            height
            and name in {"volume", "gross volume"}
            and unit(label)[2] == "m3"
            and UNIFORM.search(instruction)
        ):
            vertical = next(iter(height))
            checks.append(
                Product(key, "uniform rectangular volume", (*axes, (vertical, aliases[vertical])), "m3")
            )
    return tuple(checks)
