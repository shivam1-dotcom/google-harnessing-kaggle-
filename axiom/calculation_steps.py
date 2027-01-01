"""Build one project graph for a connected set of stated calculations.

Each named intermediate needs a unit. Only the final display can round.
Leave incomplete systems, implicit methods and unrelated tasks to the
ordinary worker. No file is read here.
"""

from __future__ import annotations

import ast
import keyword
import re
from dataclasses import dataclass

from .evidence import describe, exact_unit, expression
from .scalar_syntax import _RESERVED, NAME, UNIT
from .symbols import bind

_DEFINITION = re.compile(
    rf"(?P<selector>for {NAME} [A-Za-z0-9][A-Za-z0-9_/-]{{0,49}}, )?"
    rf"(?:compute|calculate|evaluate|determine|find|let|set) (?P<symbol>{NAME})"
    rf"(?: \[(?P<header>{UNIT})\])? *= *"
    r"(?P<formula>[A-Za-z0-9_ +*/().-]{1,170}?)"
    rf"(?: in (?P<unit>{UNIT}))?",
    re.ASCII | re.I,
)


@dataclass(frozen=True)
class Step:
    name: str
    formula: str
    inputs: tuple[str, ...]
    unit: str | None


@dataclass(frozen=True)
class CalculationSteps:
    sources: tuple[str, ...]
    steps: tuple[Step, ...]

    @property
    def kind(self):
        return self.steps[-1].name

    @property
    def formula(self):
        return self.steps[-1].formula

    def accepts(self, unit):
        return self.steps[-1].unit in (None, unit)

    def keyed(self):
        for i, step in enumerate(self.steps, 1):
            yield ("result" if step.name == self.kind else f"step{i}"), step

    def plan(self, inputs, unit):
        if inputs.keys() != set(self.sources) or not self.accepts(unit):
            raise ValueError("unresolved calculation inputs or destination unit")
        aliases = dict(inputs)
        calculations = []
        for key, step in self.keyed():
            if (
                key in aliases.values()
                or step.name in aliases
                or not set(step.inputs) <= aliases.keys()
            ):
                raise ValueError("ambiguous or unresolved step")
            calculations.append(
                dict(key=key, unit=step.unit or unit, expression=bind(step.formula, aliases))
            )
            aliases[step.name] = key
        return calculations

    def basis(self, project):
        return [
            {
                "name": step.name,
                "expression": step.formula,
                "exact": str(describe(project.facts[key].magnitude)),
                "unit": project.facts[key].unit,
            }
            for key, step in self.keyed()
        ]


def calculations(parts):
    if not 4 <= len(parts) <= 8:
        return None
    steps = {}
    scope = ""
    for i, line in enumerate(parts[1:-1]):
        m = _DEFINITION.fullmatch(line)
        if not m or (i and m["selector"]) or (m["header"] and m["unit"]):
            return None
        if not i:
            scope = m["selector"] or ""
        symbol = m["symbol"]
        label = m["unit"] or m["header"]
        if not label and i != len(parts) - 3:
            return None
        if label:
            exact_unit(label)
        formula = m["formula"].strip()
        tree, names = expression(formula)
        if (
            not names
            or symbol in steps
            or any(
                isinstance(n, ast.Call)
                or isinstance(n, ast.Constant)
                and type(n.value) not in (int, float)
                for n in ast.walk(tree)
            )
        ):
            return None
        steps[symbol] = Step(symbol, formula, names, label)

    # Every equation must contribute to the single requested result. A
    # disconnected definition may represent another required deliverable.
    terminal = next(reversed(steps))
    needed = {terminal}
    pending = [terminal]
    while pending:
        for word in steps[pending.pop()].inputs:
            if word not in needed:
                needed.add(word)
                if word in steps:
                    pending.append(word)
    if not steps.keys() <= needed:
        return None
    folded = {name.casefold() for name in needed}
    if (
        len(folded) != len(needed)
        or folded & (_RESERVED | {"sqrt"})
        or any(keyword.iskeyword(v) for v in needed)
    ):
        return None
    primary = tuple(sorted(needed - steps.keys()))
    if not 1 <= len(primary) <= 8:
        return None
    available = set(primary)
    ordered = []
    while steps:
        ready = [s for s in steps.values() if set(s.inputs) <= available]
        if not ready:
            return None
        for step in ready:
            steps.pop(step.name)
            ordered.append(step)
            available.add(step.name)
    result = CalculationSteps(primary, tuple(ordered))
    return result, f"{scope}Compute {result.kind} = {result.formula}"
