"""Check the stated rate against the amount delivered over one full interval.

The instruction supplies the physical assumption. Neither units alone nor the
worker's proposed variable names can establish a constant operating history.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from ..evidence import exact_convert, exact_unit
from ..quantity_language import SOURCE, clauses
from ..reductions import destination_line
from ..scalar_syntax import LITERAL
from .ramps import normal
from .relations import PhysicalRelation
from .roles import printed_roles


@dataclass(frozen=True)
class Process:
    kind: str
    amount: str
    rate: str
    printed: str


PROCESSES = (
    Process("volume", "m3", "m3/s", r"flow|flow_rate|volume_flow|volumetric_flow(?:_rate)?"),
    Process("mass", "kg", "kg/s", r"mass_flow(?:_rate)?"),
    Process("energy", "J", "W", r"power|electrical_power"),
    Process("distance", "m", "m/s", r"speed|travel_speed"),
    Process("charge", "A*s", "A", r"current|dc_current"),
)
_TIME = r"elapsed|elapsed_time|duration|time_interval|interval|operating_time|run_time"
_SPAN = r"(?:throughout|over|for|during) the (?:(?:entire|whole|full|recorded|given|specified) )?(?:interval|duration|run|time interval)"
_DECLARATION = re.compile(
    r"(?:(?:the )?(?P<rate>[a-z ]{1,32}?) (?:is|was|remains|remained|stays|stayed|was held|is held) constant"
    r"|(?:assume|use|at|with) (?:a )?constant (?P<fixed>[a-z ]{1,32}?)) " + _SPAN,
    re.I | re.ASCII,
)
_OPERATION = re.compile(
    r"(?:calculate|compute|determine|find) (?:the )?(?:total )?([a-z]+)", re.I | re.ASCII
)


def stated(parts):
    if len(parts) not in (3, 4) or not SOURCE.fullmatch(parts[0]):
        return None
    body = parts[1:-1]
    if len(body) == 1 and ", " in body[0]:
        body = body[0].split(", ")
    if not (1 <= len(body) <= 2 and (claim := _DECLARATION.fullmatch(body[0]))):
        return None
    name = normal(claim["rate"] or claim["fixed"])
    process = next((p for p in PROCESSES if re.fullmatch(p.printed, name)), None)
    if not process:
        return None
    if len(body) == 2:
        requested = _OPERATION.fullmatch(body[1])
        if not requested or requested[1].casefold() != process.kind:
            return None
    return process, len(body) == 2


def interval(parts):
    """Bind the single-file instruction before opening a measurement."""
    parsed = stated(parts)
    if not parsed:
        return None
    process, named = parsed
    line, count = re.subn(
        rf"^((?:write|save|report|store) )(?:the )?(?:total )?{process.kind}(?= in )",
        lambda m: m[1] + process.kind,
        parts[-1],
        flags=re.ASCII | re.I,
    )
    if not (named or count) or not (out := destination_line(line)):
        return None
    label = out["label"].casefold()
    plain = label in LITERAL
    if label not in {process.kind, "the result", "the value"} and not plain:
        return None
    if not out["unit"] or plain == bool(out["style"]):
        return None
    try:
        if exact_unit(out["unit"])[2] != process.amount:
            return None
    except ValueError:
        return None
    return Interval(process), line


def amount(q, unit):
    return exact_convert(q.magnitude, q.unit, unit)


@dataclass(frozen=True)
class RateBalance(PhysicalRelation):
    rate_unit: str = ""

    def original(self, facts):
        rate, duration = (facts[key] for _, key in self.factors)
        if rate.frame and duration.frame and rate.frame != duration.frame:
            raise ValueError("different reference frames")
        return amount(rate, self.rate_unit), amount(duration, "s")

    def domain_error(self, facts):
        rate, seconds = self.original(facts)
        if seconds <= 0 or rate < 0:
            return "A positive elapsed time and nonnegative rate are required for this magnitude."
        return ""

    def expected(self, facts):
        rate, seconds = self.original(facts)
        return rate * seconds

    def assess(self, facts):
        # Recover the average rate from the requested total. Compare exact
        # ratios before any field, report or display rounding.
        rate, seconds = self.original(facts)
        observed = amount(facts[self.target], self.unit)
        return observed / seconds == rate, observed, self.expected(facts), "0"

    def candidate(self):
        return " * ".join(key for _, key in self.factors)

    def variations(self, facts):
        yield from super().variations(facts)
        # Multiplicative perturbations cannot expose a constant zero.
        (_, rate), (_, duration) = self.factors
        if facts[rate].magnitude == 0:
            for multiplier in (Fraction(1), Fraction(5, 4)):
                changed = dict(facts)
                changed[rate] = facts[rate].with_exact(Fraction(1))
                changed[duration] = facts[duration].with_exact(facts[duration].magnitude * multiplier)
                yield "a nonzero rate for a previously idle interval", changed


def inputs(process, catalog, aliases):
    definitions = {"rate": (process.rate, process.printed), "duration": ("s", _TIME)}

    def role(field):
        return next(
            (k for k, (_, pat) in definitions.items() if re.fullmatch(pat, normal(field))), None
        )

    return printed_roles(catalog, aliases, 2, role, definitions, compound=True)


def balance(process, target, roles):
    return RateBalance(
        target,
        f"recover the recorded rate from {process.kind} and elapsed time",
        (roles["rate"], roles["duration"]),
        process.amount,
        # Constancy is stated in the brief. No new assumption needs to be
        # appended to a numeric-only deliverable.
        rate_unit=process.rate,
    )


def bind_interval(instruction, catalog, aliases, columns):
    if len(instruction) > 1400 or len(aliases) != 2 or not columns:
        return ()
    parts = clauses(" ".join(instruction.split()).removesuffix("."))
    claim = interval(parts)
    if not claim:
        return ()
    process = claim[0].process
    targets = [
        key
        for key, (name, label) in columns.items()
        if (len(columns) == 1 or normal(name) in {process.kind, "total_" + process.kind, "result"})
        and exact_unit(label)[2] == process.amount
    ]
    if len(targets) != 1 or not (roles := inputs(process, catalog, aliases)):
        return ()
    return (balance(process, targets[0], roles),)


@dataclass(frozen=True)
class Interval:
    process: Process

    @property
    def kind(self):
        return self.process.kind

    @property
    def formula(self):
        return "rate * duration"

    def basis(self):
        return "The rate is constant over the whole interval. Check total divided by elapsed time against the printed rate."

    def accepts(self, unit):
        return exact_unit(unit)[2] == self.process.amount

    def resolve(self, catalog, readings):
        roles = inputs(self.process, readings, {k: k for k in readings})
        if not roles or set(catalog) != set(readings):
            raise ValueError("use the two printed measurements for this interval")
        aliases = {}
        for role, (_, key) in roles.items():
            row = readings[key]
            (source,) = row["sources"]
            if source.keys() != {"path", "field"} or catalog[key]["match"] or row["frame"]:
                raise ValueError("use one explicit field for each interval role")
            catalog[key]["label"] = source["field"]
            aliases[role] = key
        return aliases, (balance(self.process, "result", {k: (k, v) for k, v in aliases.items()}),)

    def confirms(self, fields, unit, answer):
        if fields.keys() != {"rate", "duration"} or not self.accepts(unit):
            return False
        if any(
            item.get("match") or item["label"].casefold() != item["field"] for item in fields.values()
        ):
            return False
        if not re.fullmatch(self.process.printed, normal(fields["rate"]["label"])) or not re.fullmatch(
            _TIME, normal(fields["duration"]["label"])
        ):
            return False

        def measured(role, target):
            item = fields[role]
            return exact_convert(item["value"], item["unit"], target)

        duration = measured("duration", "s")
        rate = measured("rate", self.process.rate)
        total = exact_convert(answer, unit, self.process.amount)
        return duration > 0 and rate >= 0 and total / duration == rate
