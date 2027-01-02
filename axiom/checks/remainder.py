"""Check a single deduction by adding the proposed remainder back to it.

A full instruction must identify the balance. Neither the proposed formula
nor compatible dimensions establish which reading is the starting amount.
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


def amount(quantity, unit):
    return exact_convert(quantity.magnitude, quantity.unit, unit)


@dataclass(frozen=True)
class Reconciliation(PhysicalRelation):
    def original(self, facts):
        whole, removed = (facts[key] for _, key in self.factors)
        if whole.frame != removed.frame:
            raise ValueError("different or incomplete reference frames")
        return amount(whole, self.unit), amount(removed, self.unit)

    def domain_error(self, facts):
        whole, removed = self.original(facts)
        if not 0 <= removed <= whole:
            return "The deduction must lie between zero and the starting amount."
        return ""

    def expected(self, facts):
        whole, removed = self.original(facts)
        return whole - removed

    def assess(self, facts):
        whole, removed = self.original(facts)
        observed = amount(facts[self.target], self.unit)
        return observed + removed == whole, observed, whole - removed, "0"

    def candidate(self):
        whole, removed = (key for _, key in self.factors)
        return f"{whole} - {removed}"

    def variations(self, facts):
        # At zero, proportional changes cannot distinguish an omitted term.
        # Stay in the physical domain even for empty and fully spent stock.
        whole, removed = self.original(facts)
        delta = (whole or Fraction(1)) / 97
        for reason, larger, smaller in (
            ("an increase in the starting amount", whole + delta, removed),
            ("the same addition to both readings", whole + delta, removed + delta),
            ("an independent change in the deduction", whole + 2 * delta, removed + delta / 3),
        ):
            alternative = dict(facts)
            for (_, key), value in zip(self.factors, (larger, smaller), strict=True):
                q = facts[key]
                alternative[key] = q.with_exact(exact_convert(value, self.unit, q.unit))
            yield reason, alternative


@dataclass(frozen=True)
class Remainder:
    kind: str
    canonical: str
    whole: tuple[str, ...]
    deduction: tuple[str, ...]
    formula = "whole - deduction"

    def basis(self):
        return "Add the deduction back to the result to recover the starting amount in common units."

    def accepts(self, label):
        return exact_unit(label)[2] == self.canonical

    def role(self, field):
        label = normal(field)
        if label in self.whole:
            return "whole"
        if label in self.deduction:
            return "deduction"
        return None

    def inputs(self, catalog, aliases):
        definitions = {key: (self.canonical,) for key in ("whole", "deduction")}
        roles = printed_roles(catalog, aliases, 2, self.role, definitions)
        if not roles:
            return None
        # Without an explicit object link across documents, do not combine
        # a container in one file with an unrelated one in another.
        paths = [
            {item.get("path") for item in catalog[key].get("sources", ())} for _, key in roles.values()
        ]
        if not paths[0] or paths[0] != paths[1] or None in paths[0]:
            return None
        return roles

    def law(self, target, roles):
        return Reconciliation(
            target,
            f"recover the starting amount by adding the deduction to the {self.kind.replace('_', ' ')}",
            tuple(roles[k] for k in ("whole", "deduction")),
            self.canonical,
        )

    def resolve(self, catalog, readings):
        roles = self.inputs(readings, {k: k for k in readings})
        if not roles or set(catalog) != set(readings):
            raise ValueError("use exactly one starting amount and one deduction")
        aliases = {}
        for role, (_, key) in roles.items():
            entry = readings[key]
            (location,) = entry["sources"]
            if set(location) != {"field", "path"} or entry["frame"] or catalog[key]["match"]:
                raise ValueError("use one explicit reading per role")
            catalog[key]["label"] = location["field"]
            aliases[role] = key
        return aliases, (self.law("result", {role: (role, key) for role, key in aliases.items()}),)

    def confirms(self, fields, unit, answer):
        if fields.keys() != {"whole", "deduction"} or not self.accepts(unit):
            return False
        values = {}
        for key, item in fields.items():
            if (
                item.get("match")
                or item["label"].casefold() != item["field"]
                or self.role(item["label"]) != key
            ):
                return False
            values[key] = exact_convert(item["value"], item["unit"], self.canonical)
        result = exact_convert(answer, unit, self.canonical)
        return (
            result >= 0 and values["deduction"] >= 0 and result + values["deduction"] == values["whole"]
        )


_UNITS = {"mass": "kg", "volume": "m3", "length": "m", "energy": "J", "charge": "A*s"}
_STOCK = re.compile(
    r"remaining (?P<kind>mass|volume|length|energy|charge) "
    r"(?:as (?:the )?initial (?P=kind) (?:minus|less) (?:the )?withdrawn (?P=kind)"
    r"|by subtracting (?:the )?withdrawn (?P=kind) from (?:the )?initial (?P=kind))"
)


def operation(text):
    line = re.sub(r"^(?:calculate|compute|determine|find) (?:the )?", "", text.casefold())
    if line == text.casefold():
        return None
    if re.fullmatch(
        r"net mass (?:from (?:the )?gross (?:mass and (?:the )?tare mass|and tare masses)"
        r"|as (?:the )?gross mass minus (?:the )?tare mass)",
        line,
    ):
        return Remainder("net_mass", "kg", ("gross", "gross_mass"), ("tare", "tare_mass"))
    if re.fullmatch(
        r"mass of the contents from (?:the )?(?:full|filled) and empty masses of the same (?:container|vessel|bin)",
        line,
    ):
        return Remainder(
            "net_mass", "kg", ("full", "filled", "full_mass", "filled_mass"), ("empty", "empty_mass")
        )
    if match := _STOCK.fullmatch(line):
        kind = match["kind"]
        return Remainder(
            "remaining_" + kind, _UNITS[kind], ("initial_" + kind,), ("withdrawn_" + kind,)
        )
    return None


def remainder(parts):
    if len(parts) != 3 or not SOURCE.fullmatch(parts[0]):
        return None
    if not (method := operation(parts[1])):
        return None
    title = method.kind.replace("_", " ")
    line = re.sub(
        rf"^((?:save|write|store|report) )(?:the )?{title}(?= in )",
        lambda m: m[1] + "the result",
        parts[2],
        flags=re.I | re.ASCII,
    )
    if not (out := destination_line(line)) or not out["unit"]:
        return None
    label = out["label"].casefold()
    if (label not in LITERAL and label not in {"the result", "the value", method.kind}) or bool(
        out["style"]
    ) == (label in LITERAL):
        return None
    try:
        if not method.accepts(out["unit"]):
            return None
    except ValueError:
        return None
    return method, line


def bind_remainder(contracts, readings, catalog, aliases, columns):
    instruction = contracts.instruction
    if len(instruction) > 1400 or len(aliases) != 2 or not columns:
        return ()
    parts = clauses(" ".join(instruction.split()).removesuffix("."))
    if not (claim := remainder(parts)):
        return ()
    if len(contracts.sources) != 1 or any(
        {ref["path"] for ref in readings[key]} != contracts.sources for key in aliases.values()
    ):
        return ()
    method, _ = claim
    targets = [
        key
        for key, (name, label) in columns.items()
        if (len(columns) == 1 or normal(name) in {method.kind, "result"}) and method.accepts(label)
    ]
    if len(targets) != 1 or not (roles := method.inputs(catalog, aliases)):
        return ()
    return (method.law(targets[0], roles),)
