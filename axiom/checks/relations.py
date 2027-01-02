"""Physical identities independent of the proposed arithmetic expression.

Compare in canonical units, then perturb single and joint observations in memory.
This distinguishes repeated use of a coincident dimension from a legitimate
dependency. The tests are necessary conditions under explicit assumptions,
not proofs of the full method.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from math import prod
from time import perf_counter
from typing import ClassVar

from ..evidence import Quantity, number, unit
from ..evidence import evaluate_exact as evaluate
from . import Check, State, compare, result
from .statics import reduce_loads


@dataclass(frozen=True)
class PhysicalRelation(ABC):
    method_hint: ClassVar[bool] = True

    target: str
    caption: str
    factors: tuple[tuple[str, str], ...]
    unit: str
    assumption: str = ""
    # Additional calculated quantities compared with this result. They
    # participate in verification without becoming arithmetic inputs.
    related: tuple[str, ...] = field(default=(), kw_only=True)
    limitation: ClassVar[str] = ""

    @property
    def targets(self):
        return (self.target, *self.related)

    @property
    def key(self):
        return "physical/" + self.target

    @property
    def reason(self):
        return (
            f"physical relation for {self.target}, {self.caption}. Required factors: "
            + " and ".join(role for role, _ in self.factors)
        )

    @abstractmethod
    def expected(self, facts: dict[str, Quantity]) -> Decimal | Fraction:
        """Compute a separate expectation in the displayed check unit."""

    def domain_error(self, facts: dict[str, Quantity]) -> str:
        """Return an independently established violation of the required input domain."""
        return ""

    def candidate(self) -> str | None:
        """An optional symbolic alternative. It cannot approve or save a proposal."""
        return None

    def observe(self, facts):
        q = facts[self.target]
        return q.in_units(self.unit)

    def assess(self, facts):
        observed, expected = self.observe(facts), self.expected(facts)
        tolerance = abs(expected) * Decimal("1e-12")
        return abs(observed - expected) <= tolerance, observed, expected, str(tolerance)

    def challenges(self):
        """Axial probes do not expose a missing mixed term in a product."""
        for role, key in self.factors:
            yield f"an independent change in {role}", ((key, Decimal("1.013")),)
        if len(self.factors) >= 2:
            # Distinct, bounded directions preserve sign, frame and dimension.
            # Neither test changes a primary observation or an output file.
            for alternating in (True, False):
                yield (
                    "a joint change in governing factors",
                    tuple(
                        (
                            key,
                            Decimal(1)
                            + Decimal((-1) ** i * (11 + 2 * i) if alternating else -(17 + 3 * i))
                            / 1000,
                        )
                        for i, (_, key) in enumerate(self.factors)
                    ),
                )

    def variations(self, facts):
        """Challenge the method on copies, keeping shared graph quantities intact."""
        for description, changes in self.challenges():
            variant = dict(facts)
            for key, factor in changes:
                q = variant[key]
                variant[key] = q.with_exact(q.magnitude * Fraction(factor))
            yield description, variant

    def inspect(
        self, facts: dict[str, Quantity], calculations: dict, outputs: tuple[str, ...], *, probe=False
    ) -> Check:
        start = perf_counter()
        primary = tuple(k for _, k in self.factors)
        meta = dict(
            start=start,
            unit=self.unit,
            evidence=primary + self.related,
            outputs=outputs,
            reason=self.reason,
        )
        try:
            if any(k not in calculations for k in self.targets) or any(
                k in calculations for k in primary
            ):
                return result(self.key, State.UNKNOWN, "unbound relation", self.caption, **meta)
            if problem := self.domain_error(facts):
                return result(
                    self.key,
                    State.FAIL,
                    problem,
                    "admissible physical inputs",
                    **{**meta, "reason": problem},
                )
            first = self.assess(facts)
            comparisons = [(*first, "")]
            if probe:
                # Calculations have already been topologically ordered. Recompute
                # the entire relevant program, including any paired result.
                for description, variant in self.variations(facts):
                    pending = set(self.targets)
                    for target, spec in calculations.items():
                        value = evaluate(spec["expression"], variant, spec["unit"])
                        variant[target] = variant[target].with_exact(value)
                        pending.discard(target)
                        if not pending:
                            break
                    comparisons.append((*self.assess(variant), description))
            for good, seen, expected, tolerance, challenge in comparisons:
                if not good:
                    if challenge:
                        meta["reason"] += ". Fails " + challenge
                    return compare(self.key, False, seen, expected, tolerance=tolerance, **meta)
            good, seen, expected, tolerance = first
            return compare(self.key, good, seen, expected, tolerance=tolerance, **meta)
        except (KeyError, ValueError, ArithmeticError, TypeError):
            return result(self.key, State.UNKNOWN, "unsupported relation", self.caption, **meta)


@dataclass(frozen=True)
class Product(PhysicalRelation):
    def domain_error(self, facts):
        for role, key in self.factors:
            if facts[key].magnitude <= 0:
                return (
                    f"The {role} dimension must be positive for the {self.caption}. "
                    "Review the primary measurement and sign convention."
                )
        return ""

    def expected(self, facts):
        return prod(facts[key].in_units("m") for _, key in self.factors)


@dataclass(frozen=True)
class BeamResult(PhysicalRelation):
    component: str = "total"

    def candidate(self):
        # Uniform-load magnitudes only. The verifier instead integrates the
        # load distribution and balances moments about the actual supports.
        span, intensity = (key for _, key in self.factors)
        if self.component not in {"total", "left", "right"}:
            return None
        return f"{intensity}*{span}" + ("" if self.component == "total" else "/2")

    def expected(self, facts):
        x, w = (facts[key] for _, key in self.factors)
        span = x.in_units("m")
        intensity = w.in_units("N/m")
        if span <= 0 or intensity <= 0:
            raise ValueError("positive span and loading required")
        zero = Decimal(0)
        actions = reduce_loads(
            a=zero, b=span, start=zero, end=span, line_from=-intensity, line_to=-intensity
        )
        left, right = actions.reactions()
        return {"total": -actions.force, "left": left, "right": right}[self.component]


SIMPLE = re.compile(r"\bsimply[- ]supported\b", re.I)
LINE = re.compile(r"\b(?:uniform(?:ly distributed)?\s+(?:line\s+)?load|UDL)\b", re.I)
ENTIRE = re.compile(
    r"\b(?:over|across|along|throughout|covering|on)\s+(?:(?:its|the)\s+)?"
    r"(?:entire|full|whole)\s+(?:span|length|beam)\b|\bfull[- ]span\s+(?:uniform|UDL)\b",
    re.I,
)
COMPLEX = re.compile(
    r"\b(?:point|moment|overhang\w*|offset\w*|self[- ]?weight|additional|incline\w*|slope\w*|"
    r"oblique|horizontal|axial|fixed|twist\w*|cantilever\w*|intermediate|continuous|couple|"
    r"partial\w*|segments?|zones?|portions?|"
    r"starts?(?!\s+(?:(?:each|every|the)\s+)?(?:note|row|record|paragraph|report|section|table)\s+with\b)|"
    r"ends? at|between|quarter|central|middle|third|half|"
    r"first (?!read|verify|write|open)|last|line load (?:only|restricted)|restricted|west edge|east edge|"
    r"imposed displacement|separate spans|multi[- ]?span|not loaded|from x|second (?:uniform|load)|"
    r"concentrated|triangular|trapezoid\w*|vary\w*|vari\w*|non[- ]?uniform|patch|"
    r"negative|signed|factor\w*|combine\w*|ignore|except|unless|instead|"
    r"not (?:a |an )?(?:uniform|simply|over|on|fully)|moving|dynam\w*|loaded length|"
    r"(?:do not|never|don['’]t|without|no|avoid|cannot)\s+(?:make\s+)?(?:any\s+)?assum\w*)\b"
    r"|\d\s*(?:k?N|m|mm|ft|%)\b|\b(?:from|at)\s+\d",
    re.I,
)
ASSUMPTION = "The uniform line load acts over the full span between supports."


def simple_supports(instruction, layout, catalog, aliases) -> tuple[BeamResult, ...]:
    """A compact schedule is appropriate only under established static assumptions."""
    if (
        not layout.record
        or len(aliases) != 2
        or "assume_full_span" in layout.columns
        or not SIMPLE.search(instruction)
        or not LINE.search(instruction)
        or COMPLEX.search(
            re.sub(r"\bno additional (?:text|lines?|comments?|words?)\b", "", instruction, flags=re.I)
        )
        or not re.search(r"\b(?:positive|magnitudes?)\b", instruction, re.I)
        or not re.search(r"\b(?:reaction\w*|resultant)\b", instruction, re.I)
    ):
        return ()
    by_unit = {catalog[k]["unit"]: (name, k) for name, k in aliases.items()}
    if set(by_unit) != {"m", "N/m"} or any(number(catalog[k]["value"]) <= 0 for k in aliases.values()):
        return ()
    span, load = by_unit["m"], by_unit["N/m"]
    if span[0] not in {
        "span",
        "length",
        "clear_span",
        "span_length",
        "beam_length",
        "l",
        "input_span",
        "input_length",
    }:
        return ()
    if load[0] not in {
        "line_load",
        "load",
        "distributed_load",
        "uniform_load",
        "w",
        "intensity",
        "udl",
        "load_intensity",
        "input_load",
        "force_per_length",
    }:
        return ()
    if "span" not in span[0] and not re.search(r"\b(?:span|spans|length)\b", instruction, re.I):
        return ()
    assumption = "" if ENTIRE.search(instruction) else ASSUMPTION
    checks = []
    for key, (name, label) in layout.columns.items():
        if unit(label)[2] != "N":
            continue
        title = re.sub(r"[_-]+", " ", name.casefold())
        if title in {
            "left",
            "right",
            "left reaction",
            "right reaction",
            "left support reaction",
            "right support reaction",
        }:
            component = title.split()[0]
            caption = "use moments about the opposite support with the resultant at midspan"
        elif title in {
            "total",
            "total force",
            "total load",
            "resultant",
            "resultant force",
            "total downward force",
        } or (title == "force" and re.search(r"\btotal\b", instruction, re.I)):
            component = "total"
            caption = "integrate the uniform line load along the span"
        else:
            return ()
        checks.append(BeamResult(key, caption, (span, load), "N", assumption, component))
    return tuple(checks)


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
    + r"|signed|coordinates?|datum|elevations?|differences?|vectors?|displacements?|orientations?"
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


_MEASUREMENT_LABELS = frozenset(
    {"dimension", "field", "name", "axis", "parameter", "attribute", "measure", "property"}
)
_DIMENSIONS = frozenset({"length", "width", "thickness", "height", "depth"})


_SOLID = re.compile(
    r"\brectangular\s+(?:(?:foundation|concrete|base|solid)\s+)?(?:pad|plate|slab|block)\b", re.I
)
_REQUEST = re.compile(
    r"\s+(?:has|with|of|is\s+of)\s+(?:a\s+)?(?:uniform|constant)\s+(?:height|thickness|depth)"
    r"\s*[,.;]\s*(?:please\s+)?(?:calculate|find|report|compute|determine|give)\s+"
    r"(?:(?:its|the)\s+)?(?:plan|footprint)\s+area(?:\s+and\s+(?:its\s+)?(?:gross\s+)?volume)?"
    r"(?=\s*[.,;\n]|\s*$)",
    re.I,
)
_IRREGULAR = re.compile(
    r"\b(?:rounded|radiused|chamfer\w*|fillet\w*|notch\w*|bevel\w*|rebate\w*|curved|another|adjacent|"
    r"hollow|overlap\w*|cut[- ]?out\w*|drill\w*|perforat\w*|step(?:ped|s)?|segmented)\b",
    re.I,
)
_OTHER_SOLID = re.compile(
    r"\b(?:not|beside|near|different|borders?|adjoining|both(?!\s+(?:tables|files|outputs|sheets)\b)|every\s+(?:pad|slab|block|plate)|"
    r"(?:pads|slabs|blocks|plates)|\w+[- ]shaped|multip\w*|subtract\w*|deduct\w*)\b",
    re.I,
)
_RECORD_LAYOUT = re.compile(
    r"\b(?:(?:start|begin)\s+each\s+record\s+with|(?:one|a\s+single)\s+(?:data\s+)?row\s+for\s+each)"
    r"\s+(?:(?:asset|item|element|member|part|component|circuit|record)[ _-]id|id|tag)\b",
    re.I,
)


def _plan(instruction):
    if _IRREGULAR.search(instruction):
        return False
    if PLAN.search(instruction):
        return True
    # A request that names a solid instead of an explicit footprint must
    # link the plan area to that same solid and its uniform section.
    matches = list(_SOLID.finditer(instruction))
    return bool(
        len(matches) == 1
        and _REQUEST.match(instruction, matches[0].end())
        and not _OTHER_SOLID.search(instruction)
    )


def _footprint(instruction, columns, aliases) -> tuple[Product, ...]:
    if not _plan(instruction) or QUALIFIED.search(NONE.sub("", instruction)):
        return ()
    roles = set(aliases)
    if not ({"length", "width"} <= roles <= _DIMENSIONS) or len(roles) > 3:
        return ()
    axes = [("length", aliases["length"]), ("width", aliases["width"])]
    height = roles - {"length", "width"}
    checks = []
    for key, (title, label) in columns.items():
        name = title.casefold().replace("_", " ").strip()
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


def _printed_roles(locator):
    labels = [locator.get("field", "")]
    labels.extend(
        value
        for name, value in locator.get("match", {}).items()
        if name.strip().casefold() in _MEASUREMENT_LABELS
    )
    return {str(v).strip().casefold() for v in labels} & _DIMENSIONS


def rectangle(instruction, layout, catalog, aliases) -> tuple[Product, ...]:
    """Offer the shortcut only for positive, labelled magnitudes."""
    if not layout.record:
        return ()
    for role, key in aliases.items():
        item = catalog[key]
        if item["unit"] != "m" or number(item["value"]) <= 0 or _printed_roles(item) != {role}:
            return ()
    # A record marker describes the file layout. Keep other instances of
    # "each" in scope since they may ask for several bodies per record.
    return _footprint(_RECORD_LAYOUT.sub("record", instruction), layout.columns, aliases)


def linked_rectangle(instruction, catalog, columns) -> tuple[Product, ...]:
    """Recover one object's independent geometry from explicit primary selectors.

    Neither variable names nor their current signs define roles. A nonpositive
    dimension must not turn off a check that would run on a valid magnitude.
    """
    from .sources import identifier, subject

    if not _plan(instruction):
        return ()
    aliases = {}
    entity = None
    for key, item in catalog.items():
        if unit(item["unit"])[2] != "m":
            continue
        roles = set()
        for locator in item["sources"]:
            match = locator.get("match")
            if not isinstance(match, dict) or not all(isinstance(k, str) for k in match):
                return ()
            found = _printed_roles(locator)
            if len(found) != 1:
                return ()
            roles.update(found)
            markers = [(subject(k), v) for k, v in match.items() if subject(k)]
            if len(markers) != 1:
                return ()
            field, value = markers[0]
            try:
                code = identifier(value)
            except ValueError:
                return ()
            if entity is None:
                if not re.search(r"(?<![\w.-])" + re.escape(code) + r"(?![\w-])", instruction):
                    return ()
                entity = field, code
            elif entity != (field, code):
                return ()
        if len(roles) != 1:
            return ()
        role = roles.pop()
        if role in aliases:
            return ()
        aliases[role] = key
    return _footprint(instruction, columns, aliases)
