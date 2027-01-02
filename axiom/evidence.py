"""Typed task graph and a small, dimension-checked expression evaluator.

A graph belongs to exactly one task. Source file ordering and timestamps have no
authority. Only dependency edges participate in invalidation.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field, replace
from decimal import Context, Decimal, Inexact, InvalidOperation
from fractions import Fraction
from math import isqrt
from typing import Literal

Kind = Literal["observed", "inferred", "assumption", "unknown"]
Relation = Literal[
    "derived-from",
    "supersedes",
    "satisfies",
    "conflicts-with",
    "written-to",
    "references",
    "checked-by",
]
DEPENDENCY = {"derived-from", "written-to"}


def stable(kind: str, *parts: object) -> str:
    body = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return kind + "-" + hashlib.sha256(body.encode()).hexdigest()[:20]


@dataclass(frozen=True)
class Source:
    id: str
    path: str
    revision: str
    status: str
    locator: str
    method: str
    authority: str
    lineage: str
    supersedes: str = ""
    frame: str = ""

    def disputes_issue(self, other: Source) -> bool:
        """Compare publication metadata within a single measurement history."""
        return (
            bool(self.revision)
            and self.revision == other.revision
            and (self.status, self.supersedes) != (other.status, other.supersedes)
        )


@dataclass(frozen=True)
class Requirement:
    id: str
    output: str
    destination: str
    strength: Literal["hard", "soft", "unknown"]
    applicable: bool | None
    predicate: str
    evidence: tuple[str, ...] = ()
    status: str = "UNKNOWN"


@dataclass(frozen=True)
class Quantity:
    id: str
    value: Decimal | None
    unit: str
    canonical_unit: str
    uncertainty: Decimal | None = None
    frame: str = ""
    lineage: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()
    kind: Kind = "unknown"
    revisions: tuple[str, ...] = ()
    # Only non-representable results need a separate magnitude. The public
    # decimal is a display value and must never silently become a new input.
    exact: Fraction | None = None

    def __post_init__(self) -> None:
        if self.exact is not None and (
            not isinstance(self.exact, Fraction)
            or self.value != number(decimal_view(bounded_ratio(self.exact)))
        ):
            raise ValueError("inconsistent exact quantity")

    @property
    def magnitude(self) -> Fraction:
        return self.exact if self.exact is not None else Fraction(number(self.value))

    def with_exact(self, amount: Fraction) -> Quantity:
        value = number(decimal_view(bounded_ratio(amount)))
        return replace(self, value=value, exact=amount if amount != value else None)

    def in_units(self, label: str) -> Decimal:
        return decimal_view(exact_convert(self.magnitude, self.unit, label))


@dataclass(frozen=True)
class Calculation:
    id: str
    expression: str
    inputs: tuple[str, ...]
    precision: int
    assumptions: tuple[str, ...]
    outputs: tuple[str, ...]
    checks: tuple[str, ...] = ()
    # Only a terminal display can approximate a non-rational root. All
    # arithmetic feeding another calculation remains an exact ratio.
    root_places: int | None = None


@dataclass(frozen=True)
class Deliverable:
    id: str
    path: str
    format: str
    components: tuple[str, ...]
    dependencies: tuple[str, ...]
    version: str = ""
    read_back: str = "UNKNOWN"


@dataclass(frozen=True)
class Finding:
    id: str
    requirement: str
    severity: str
    observed: str
    expected: str
    evidence: tuple[str, ...]
    fix: str
    confidence: float
    blocked: str = ""
    state: str = "open"


Record = Source | Quantity | Calculation | Deliverable | Requirement | Finding


@dataclass
class Graph:
    nodes: dict[str, Record] = field(default_factory=dict)
    links: set[tuple[str, Relation, str]] = field(default_factory=set)
    downstream: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    upstream: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    stale: set[str] = field(default_factory=set)
    checked: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    # Current file observations are reversible. Never erase the separate
    # invalidations caused by an actual change of inputs or calculations.
    unconfirmed: set[str] = field(default_factory=set)

    def pending(self) -> list[str]:
        return sorted(self.stale | self.unconfirmed)

    def put(self, node: Record) -> str:
        old = self.nodes.get(node.id)
        if old is not None and old != node:
            if type(old) is not type(node):
                raise ValueError("node type changed")
            # Annotating an unchanged reading does not change any numeric dependency.
            if not (
                isinstance(node, Quantity)
                and isinstance(old, Quantity)
                and (node.value, node.exact, node.unit, node.frame, node.uncertainty)
                == (old.value, old.exact, old.unit, old.frame, old.uncertainty)
            ):
                self.invalidate(node.id)
        self.nodes[node.id] = node
        return node.id

    def link(self, subject: str, relation: Relation, obj: str) -> None:
        if subject not in self.nodes or obj not in self.nodes:
            raise ValueError("unknown graph endpoint")
        if relation in DEPENDENCY:
            parent, child = (obj, subject) if relation == "derived-from" else (subject, obj)
            if child == parent or parent in self.descendants(child):
                raise ValueError("circular derivation")
            self.downstream[parent].add(child)
            self.upstream[child].add(parent)
        elif relation == "checked-by":
            # A test of a result cannot supply that result's numerical value.
            if not isinstance(self.nodes[subject], Quantity) or not isinstance(
                self.nodes[obj], Calculation
            ):
                raise ValueError("invalid verification endpoints")
            self.checked[obj].add(subject)
        elif relation not in {"references", "satisfies", "conflicts-with", "supersedes"}:
            raise ValueError("unsupported relation")
        self.links.add((subject, relation, obj))

    def descendants(self, node: str) -> set[str]:
        if node not in self.nodes:
            raise KeyError(node)
        todo = deque([node])
        seen = set()
        while todo:
            for child in self.downstream.get(todo.popleft(), ()):
                if child not in seen:
                    seen.add(child)
                    todo.append(child)
        return seen

    def invalidate(self, node: str) -> set[str]:
        changed = self.descendants(node)
        self.stale.update(changed)
        return changed

    def confirm(self, node: str) -> None:
        if node not in self.nodes or self.upstream.get(node, set()) & self.stale:
            raise ValueError("stale or missing dependency")
        self.stale.discard(node)

    def outputs(self, node: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                self.nodes[k].path
                for k in self.descendants(node)
                if isinstance(self.nodes[k], Deliverable)
            )
        )

    def direct_outputs(self, changed: set[str]) -> set[str]:
        """Files consuming changed quantities directly, after exact recomputation."""
        return {
            node.path
            for key in changed
            for child in self.downstream.get(key, ())
            if isinstance(node := self.nodes[child], Deliverable)
        }

    def blocked_corrections(self, candidates: set[str], unresolved: set[str]) -> set[str]:
        """Hold joint calculations and checks until their operands can change together.

        A held correction can itself be needed by a second calculation. Propagate
        through pending changes, never through a confirmed common input or just
        because two independent results appear in the same file.
        """
        if not candidates or not unresolved:
            return set()
        by_step = defaultdict(set)
        for key in candidates:
            for step in self.descendants(key):
                if isinstance(self.nodes[step], Calculation):
                    by_step[step].add(key)
        held = unresolved.copy()
        pending = list(held)
        while pending:
            for step in self.descendants(pending.pop()):
                for key in by_step.pop(step, ()):
                    if key not in held:
                        held.add(key)
                        pending.append(key)
        return held & candidates

    def review_outputs(self, node: str) -> tuple[str, ...]:
        """Find deliveries that need rechecking, independently of rerendering."""
        if not self.checked:
            return self.outputs(node)
        children = self.descendants(node)
        paths = {self.nodes[k].path for k in children if isinstance(self.nodes[k], Deliverable)}
        for proof in self.checked.keys() & children:
            for result in self.checked[proof]:
                paths.update(self.outputs(result))
        return tuple(sorted(paths))

    def trace(self) -> dict:
        """Private diagnostics. Never send task data to logging."""
        return {
            "nodes": {k: type(v).__name__ for k, v in sorted(self.nodes.items())},
            "edges": sorted(self.links),
            "stale": self.pending(),
        }

    def compact(self) -> dict:
        keep = {}
        for key, node in sorted(self.nodes.items()):
            match node:
                case Source():
                    status = "unconfirmed" if key in self.unconfirmed else node.status
                    keep[key] = [node.path, node.locator, node.revision, status, node.frame]
                case Quantity():
                    keep[key] = [
                        str(node.exact if node.exact is not None else node.value),
                        node.unit,
                        "unknown" if key in self.unconfirmed else node.kind,
                        node.frame,
                        node.alternatives,
                        node.lineage,
                    ]
                case Calculation():
                    keep[key] = [node.expression, node.inputs, node.assumptions, node.checks]
                    if node.root_places is not None:
                        keep[key].append(node.root_places)
                case Requirement():
                    status = "UNKNOWN" if key in self.unconfirmed else node.status
                    keep[key] = [node.destination, node.predicate, status]
                case Deliverable():
                    status = "UNKNOWN" if key in self.unconfirmed else node.read_back
                    keep[key] = [node.path, node.version, status]
                case Finding() if node.state != "closed":
                    keep[key] = [node.requirement, node.observed, node.expected, node.blocked]
        return {"facts": keep, "stale": self.pending()}


# Canonical base dimensions length, mass, time, electric current, temperature.
Dimension = tuple[int, int, int, int, int]
ZERO: Dimension = (0, 0, 0, 0, 0)
UNITS: dict[str, tuple[Decimal, Dimension, str]] = {}


def _units(dim: Dimension, canonical: str, factors: dict[str, str]) -> None:
    for label, factor in factors.items():
        UNITS[label] = Decimal(factor), dim, canonical


_units(ZERO, "1", {"1": "1", "": "1", "%": ".01"})
_units(
    (1, 0, 0, 0, 0),
    "m",
    {"m": "1", "mm": ".001", "cm": ".01", "km": "1000", "ft": "0.3048", "in": "0.0254"},
)
_units((2, 0, 0, 0, 0), "m2", {"m2": "1", "mm2": "1e-6", "ft2": ".09290304", "ha": "10000"})
_units((3, 0, 0, 0, 0), "m3", {"m3": "1", "L": ".001", "mL": "1e-6"})
_units((4, 0, 0, 0, 0), "m4", {"m4": "1"})
_units((0, 1, 0, 0, 0), "kg", {"kg": "1", "g": ".001", "t": "1000"})
_units((0, 0, 1, 0, 0), "s", {"s": "1", "min": "60", "h": "3600"})
_units((0, 0, -1, 0, 0), "Hz", {"Hz": "1", "kHz": "1000"})
_units((0, 0, 0, 1, 0), "A", {"A": "1", "mA": ".001", "kA": "1000"})
# Retain the existing ambiguity guard for bare C on project documents.
_units((0, 0, 1, 1, 0), "A*s", {"A*s": "1", "Ah": "3600", "mAh": "3.6", "kAh": "3.6e6"})
_units((0, 0, 0, 0, 1), "K", {"K": "1", "delta_C": "1"})
_units(
    (1, 1, -2, 0, 0),
    "N",
    {"N": "1", "kN": "1000", "MN": "1e6", "lbf": "4.4482216152605", "kip": "4448.2216152605"},
)
_units((0, 1, -2, 0, 0), "N/m", {"N/m": "1", "kN/m": "1000", "N/mm": "1000"})

# Compute the two nonterminating catalogue entries without changing the
# importing task's precision flags or depending on its rounding context.
_RATIOS = {
    "psi": Fraction(UNITS["lbf"][0]) / Fraction(UNITS["in"][0]) ** 2,
    "m3/h": Fraction(1, 3600),
}


def _catalogue(label: str) -> str:
    r = _RATIOS[label]
    return str(Context(prec=28).divide(Decimal(r.numerator), Decimal(r.denominator)))


_units(
    (-1, 1, -2, 0, 0),
    "Pa",
    {
        "Pa": "1",
        "kPa": "1e3",
        "MPa": "1e6",
        "GPa": "1e9",
        "N/m2": "1",
        "kN/m2": "1000",
        "N/mm2": "1e6",
        "psi": _catalogue("psi"),
    },
)
_units(
    (2, 1, -2, 0, 0),
    "J",
    {"J": "1", "kJ": "1000", "Wh": "3600", "kWh": "3.6e6", "MWh": "3.6e9", "N*m": "1", "kN*m": "1e3"},
)
_units((2, 1, -3, 0, 0), "W", {"mW": ".001", "W": "1", "kW": "1000", "MW": "1e6"})
_units((2, 1, -3, -1, 0), "V", {"V": "1", "mV": ".001", "kV": "1000"})
# Keep the prefix literal. In particular, mΩ and MΩ differ by nine orders
# of magnitude. The same spelling rules apply to measurements per length.
_units(
    (2, 1, -3, -2, 0),
    "ohm",
    {
        label: factor
        for factor, labels in (
            ("1e-6", "µΩ μΩ µohm μohm microohm microohms"),
            ("1e-3", "mΩ mohm mohms milliohm milliohms"),
            ("1", "Ω ohm ohms"),
            ("1e3", "kΩ kohm kohms kilohm kilohms kiloohm kiloohms"),
            ("1e6", "MΩ Mohm Mohms megohm megohms megaohm megaohms"),
            ("1e9", "GΩ Gohm Gohms gigaohm gigaohms"),
        )
        for label in labels.split()
    },
)
_units(
    (1, 1, -3, -2, 0),
    "ohm/m",
    {"ohm/m": "1", "Ω/m": "1", "ohm/km": ".001", "Ω/km": ".001", "mΩ/m": ".001"},
)
_units((1, 0, -1, 0, 0), "m/s", {"m/s": "1", "mm/s": ".001"})
_units((3, 0, -1, 0, 0), "m3/s", {"m3/s": "1", "L/s": ".001", "m3/h": _catalogue("m3/h")})
_units((0, 1, -1, 0, 0), "kg/s", {"kg/s": "1", "g/s": ".001"})
_units((-1, 1, 0, 0, 0), "kg/m", {"kg/m": "1"})
_units((-3, 1, 0, 0, 0), "kg/m3", {"kg/m3": "1"})
_units((2, 0, -2, 0, -1), "J/kg/K", {"J/kg/K": "1", "kJ/kg/K": "1000"})
_units((1, 0, -2, 0, 0), "m/s2", {"m/s2": "1"})
_units((-2, 1, 0, 0, 0), "kg/m2", {"kg/m2": "1"})
_units((-2, 1, -2, 0, 0), "N/m3", {"N/m3": "1"})
_units((-2, 0, 0, 1, 0), "A/m2", {"A/m2": "1"})
_units((0, 1, -3, 0, 0), "W/m2", {"W/m2": "1"})
_units((1, 1, -3, 0, -1), "W/(m*K)", {"W/(m*K)": "1"})
_units((0, 1, -3, 0, -1), "W/(m2*K)", {"W/(m2*K)": "1"})
# Register a representative of each additional dimension. All other spellings
# and their scale factors come from the same bounded compound-unit grammar.
_units((1, 1, -1, 0, 0), "N*s", {"N*s": "1"})
_units((2, 1, 0, 0, 0), "kg*m2", {"kg*m2": "1"})
_units((3, 1, -2, 0, 0), "N*m2", {"N*m2": "1"})
_units((0, -1, 2, 0, 0), "m/N", {"m/N": "1"})
_units((2, 0, -1, 0, 0), "m2/s", {"m2/s": "1"})
_units((-1, 1, -1, 0, 0), "Pa*s", {"Pa*s": "1"})
_units((2, 1, -2, 0, -1), "J/K", {"J/K": "1"})
_units((2, 1, -3, 0, -1), "W/K", {"W/K": "1"})
_units((-2, -1, 3, 0, 1), "K/W", {"K/W": "1"})
CANONICAL = {dim: canonical for _, dim, canonical in UNITS.values()}


def _exact_scale(key: str) -> Fraction:
    # The decimal catalogue necessarily approximates repeating quotients.
    return _RATIOS[key] if key in _RATIOS else Fraction(UNITS[key][0])


def _compound(key: str) -> tuple[Fraction, Dimension, str]:
    """Explicit products, powers and one ratio of known dimensional units.

    A grouped denominator removes ambiguity in labels such as W/(m*K).
    The result must have a recognized physical dimension. No case-folding,
    unnamed conversion factors, implicit multiplication or affine scales.
    """
    numerator, slash, denominator = key.partition("/")
    if slash:
        if denominator.startswith("(") and denominator.endswith(")"):
            denominator = denominator[1:-1]
        elif "*" in denominator:
            raise ValueError("group a product in the denominator")
        if not denominator or "/" in denominator:
            raise ValueError("invalid unit ratio")
    scale = Fraction(1)
    dimension = list(ZERO)
    groups = [(numerator, 1)]
    if slash:
        groups.append((denominator, -1))
    for group, sign in groups:
        factors = group.split("*")
        if len(factors) > 4:
            raise ValueError("excessive unit factors")
        for term in factors:
            power = 1
            if term not in UNITS:
                raised = re.fullmatch(r"(m|cm|mm|km|ft|in|s|min|h)([234])", term)
                if not raised:
                    raise ValueError(f"unsupported unit {term!r}")
                term, power = raised[1], int(raised[2])
            exponents = UNITS[term][1]
            if exponents == ZERO and not (sign == 1 and numerator == "1" and slash):
                raise ValueError("unexpected dimensionless factor")
            scale *= _exact_scale(term) ** (power * sign)
            for i, exponent in enumerate(exponents):
                dimension[i] += sign * power * exponent
    dim = tuple(dimension)
    if dim not in CANONICAL:
        raise ValueError("unregistered compound dimension")
    return scale, dim, CANONICAL[dim]


def _unit_key(label: str) -> str:
    if not isinstance(label, str) or len(label) > 96:
        raise ValueError("invalid unit label")
    key = (
        label.strip()
        .replace("²", "2")
        .replace("³", "3")
        .replace("⁴", "4")
        .replace("·", "*")
        .replace("^2", "2")
        .replace("^3", "3")
        .replace("^4", "4")
    )
    return re.sub(r"[ \t]*([*/])[ \t]*", r"\1", key)


def unit(label: str) -> tuple[Decimal, Dimension, str]:
    key = _unit_key(label)
    if key in UNITS:
        return UNITS[key]
    scale, dim, canonical = _compound(key)
    return decimal_view(scale), dim, canonical


def exact_unit(label: str) -> tuple[Fraction, Dimension, str]:
    """Use the same dimensional grammar without first rounding a ratio."""
    key = _unit_key(label)
    if key in UNITS:
        return _exact_scale(key), UNITS[key][1], UNITS[key][2]
    return _compound(key)


def number(value: object, *, min_exponent: int = -90) -> Decimal:
    try:
        literal = str(value).strip().replace("−", "-")
        if "_" in literal:
            raise ValueError("ambiguous number")
        d = Decimal(literal)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("invalid number") from exc
    if not d.is_finite() or not min_exponent <= d.adjusted() <= 90 or len(d.as_tuple().digits) > 100:
        raise ValueError("non-finite or extreme number")
    return d


def within(observed: Decimal | Fraction, expected: Decimal | Fraction, tolerance: Decimal) -> bool:
    """Compare residuals without rounding an endpoint back onto the boundary."""
    return abs(Fraction(observed) - Fraction(expected)) <= tolerance


def exact_convert(value: object, original: str, target: str) -> Fraction:
    """Compare primary readings before any decimal rendering or tolerance."""
    scale, dim, _ = exact_unit(original)
    other, wanted, _ = exact_unit(target)
    if dim != wanted:
        raise ValueError("incompatible dimensions")
    amount = bounded_ratio(value) if isinstance(value, Fraction) else Fraction(number(value))
    return amount * scale / other


def decimal_view(value: Fraction) -> Decimal:
    """Retain terminating readings up to the input precision.

    Preserve the ordinary 28-digit display for recurring quotients. Neither
    evidence resolution nor a zero-tolerance check relies on that display.
    """
    n, d = Decimal(value.numerator), Decimal(value.denominator)
    ctx = Context(prec=100)
    v = ctx.divide(n, d)
    return Context(prec=28).divide(n, d) if ctx.flags[Inexact] else v


def describe(value: Fraction) -> Decimal | Fraction:
    """Never display two unequal claims as if they were identical."""
    v = decimal_view(value)
    return v if v == value else value


def convert(value: object, original: str, target: str) -> Decimal:
    return decimal_view(exact_convert(value, original, target))


def expression(text: str) -> tuple[ast.AST, tuple[str, ...]]:
    if not isinstance(text, str) or len(text) > 512:
        raise ValueError("expression size")
    try:
        node = ast.parse(text, mode="eval").body
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("invalid expression") from exc
    nodes = list(ast.walk(node))
    if len(nodes) > 100:
        raise ValueError("expression complexity")
    allowed = (
        ast.Name,
        ast.Load,
        ast.Constant,
        ast.BinOp,
        ast.UnaryOp,
        ast.Mult,
        ast.Div,
        ast.Add,
        ast.Sub,
        ast.USub,
        ast.UAdd,
        ast.Pow,
        ast.Call,
    )
    if any(not isinstance(n, allowed) for n in nodes):
        raise ValueError("use arithmetic only")
    # sqrt is a unary arithmetic primitive. Never resolve a callable, even
    # when a field happens to be named sqrt. Require its literal spelling.
    functions = set()
    for term in nodes:
        if not isinstance(term, ast.Call):
            continue
        if (
            not isinstance(term.func, ast.Name)
            or term.func.id != "sqrt"
            or len(term.args) != 1
            or term.keywords
            or "," in text
            or not re.match(r"sqrt[ \t]*\(", ast.get_source_segment(text, term) or "")
        ):
            raise ValueError("use arithmetic only")
        functions.add(term.func)
    inputs = {n.id for n in nodes if isinstance(n, ast.Name) and n not in functions}
    if functions and "sqrt" in inputs:
        raise ValueError("ambiguous square root operand")
    return node, tuple(sorted(inputs))


def same_expression(left: str, right: str) -> bool:
    """Ignore spacing and grouping, but never merge distinct decimal literals."""

    def normalized(text):
        node = expression(text)[0]
        for term in ast.walk(node):
            if isinstance(term, ast.Constant) and type(term.value) in (int, float):
                raw = ast.get_source_segment(text, term) if type(term.value) is float else term.value
                term.value = str(Fraction(number(raw)))
        return ast.dump(node)

    return normalized(left) == normalized(right)


def bounded_ratio(v: Fraction, *, partial_sum=False) -> Fraction:
    # Enforce the original magnitude range. In addition, nested powers of
    # values close to 1 must not create arbitrarily large integers.
    n, d = abs(v.numerator), v.denominator
    if n.bit_length() > 4096 or d.bit_length() > 4096:
        raise ValueError("excessive arithmetic precision")
    if not partial_sum and n and (n * 10**90 < d or n >= 10**91 * d):
        raise ValueError("non-finite or extreme number")
    return v


def evaluate_exact(text: str, facts: dict[str, Quantity], target: str) -> Fraction:
    """Dimension-checked arithmetic. Retain the residual until the final test."""
    return evaluate_result(text, facts, target)


def evaluate_result(
    text: str, facts: dict[str, Quantity], target: str, *, root_places: int | None = None
) -> Fraction:
    """Return an exact quantity or the explicitly requested final root digits."""
    tree, names = expression(text)
    if any(k not in facts or facts[k].value is None for k in names):
        raise ValueError("unknown operand")
    if len({facts[k].frame for k in names if facts[k].frame}) > 1:
        raise ValueError("different coordinate frames")

    def visit(n: ast.AST) -> tuple[Fraction, Dimension]:
        match n:
            case ast.Name(id=k):
                q = facts[k]
                scale, dim, _ = exact_unit(q.unit)
                return q.magnitude * scale, dim
            case ast.Constant(value=v) if type(v) in (int, float):
                # Python converts floating literals to binary before building
                # the AST. Read the authored decimal spelling for arithmetic.
                literal = ast.get_source_segment(text, n) if isinstance(v, float) else v
                return Fraction(number(literal)), ZERO
            case ast.UnaryOp(operand=a, op=op):
                x, dx = visit(a)
                return (-x if isinstance(op, ast.USub) else x), dx
            case ast.Call(func=ast.Name(id="sqrt"), args=[arg]):
                x, dx = visit(arg)
                if x < 0 or any(power % 2 for power in dx):
                    raise ValueError("square root needs a nonnegative value and even unit powers")
                n, d = isqrt(x.numerator), isqrt(x.denominator)
                if n * n != x.numerator or d * d != x.denominator:
                    raise ValueError("square root is not an exact ratio")
                return bounded_ratio(Fraction(n, d)), tuple(power // 2 for power in dx)
            case ast.BinOp(left=a, right=b, op=op):
                x, dx = visit(a)
                y, dy = visit(b)
                if isinstance(op, (ast.Add, ast.Sub)):
                    if dx != dy:
                        raise ValueError("addition needs matching dimensions")
                    return bounded_ratio(x + y if isinstance(op, ast.Add) else x - y), dx
                if isinstance(op, ast.Pow):
                    if dy != ZERO or y != int(y) or abs(y) > 4 or (not x and y <= 0):
                        raise ValueError("invalid power")
                    return bounded_ratio(x ** int(y)), tuple(t * int(y) for t in dx)
                div = isinstance(op, ast.Div)
                if div and not y:
                    raise ValueError("zero denominator")
                return bounded_ratio(x / y if div else x * y), tuple(
                    t - u if div else t + u for t, u in zip(dx, dy, strict=True)
                )
            case _:
                raise ValueError("unsupported term")

    scale, wanted, _ = exact_unit(target)
    if root_places is not None:
        if not isinstance(tree, ast.Call) or type(root_places) is not int or not 0 <= root_places <= 9:
            raise ValueError("round only a final square root to a specified precision")
        # Scale the original square into the requested display unit first.
        # The midpoint test stays exact even just above or below a tie.
        square, dim = visit(tree.args[0])
        if square < 0 or dim != tuple(d * 2 for d in wanted):
            raise ValueError("invalid square for the requested unit")
        ticks = 10**root_places
        scaled = square * (ticks / scale) ** 2
        n, d = scaled.numerator, scaled.denominator
        lower = isqrt(n // d)
        delta = 4 * n - d * (2 * lower + 1) ** 2
        if delta > 0 or (delta == 0 and lower % 2):
            lower += 1
        return bounded_ratio(Fraction(lower, ticks))
    result, dim = visit(tree)
    if dim != wanted:
        raise ValueError("result dimensions do not match requested unit")
    return bounded_ratio(result / scale)


def evaluate(text: str, facts: dict[str, Quantity], target: str) -> Decimal:
    return number(decimal_view(evaluate_exact(text, facts, target)))


def key_name(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", name):
        raise ValueError("invalid fact ID")
    return name
