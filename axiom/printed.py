"""Verify one manual conversion when only the source supplies its original unit."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .converted import Conflict, Converted, converted_offer, observe
from .evidence import exact_unit
from .keyed import KEY, KINDS, LABEL, SEPARATOR, Conversion, Reading, _format, instruction, symbol
from .locations import TERM, Columns, Locations
from .measurement import UNIT, parse
from .requirements import Contracts

CONVERT = re.compile(
    rf"(?:for|find|select|locate|look up) (?:the )?({LABEL})(?: | ?[:=#] ?){KEY}"
    rf"(?:{SEPARATOR}| )convert (?:the |its )?(?:recorded )?({LABEL}) (?:to|into) ({UNIT})"
    rf"{SEPARATOR}(?:write|save|put|store|output) (.+)",
    re.I | re.ASCII,
)
TYPES = {".csv", ".tsv", ".json", ".xlsx", ".txt", ".md"}
LOG_ASSUMPTION = (
    "The single number and unit on the identified log line were interpreted "
    "as the requested measurement. The log has no field headings."
)


@dataclass(frozen=True)
class Printed(Reading):
    target: str
    places: int | None

    def bind(self, c: Contracts, loc: Locations, clean) -> Converted | None:
        """Resolve the selected row before constructing any conversion operation."""
        if clean(loc.packet) != loc.packet:
            return None
        try:
            selector = self.selector
            dimension = exact_unit(self.target)[1]
            assumptions = ()
            if loc.columns:
                _, _, _, declarations = observe(loc.columns, self)
                if any(not re.fullmatch(UNIT, u) for u in declarations):
                    # Empty/missing labels are not a dimensionless measurement.
                    return None
                if len(set(declarations)) != 1:
                    raise Conflict("conflicting source unit declarations")
                original = declarations[0]
            elif loc.instrument:
                log = loc.instrument
                if len(log.rows) > 1:
                    raise Conflict("multiple readings for the requested identifier")
                if loc.count != 1:
                    return None
                ((value, label),) = log.rows
                original = symbol(label)
                if any(exact_unit(symbol(u))[1] != exact_unit(original)[1] for u in log.labels):
                    return None
                # A structural position replaces a header only inside this check.
                # The graph keeps the actual locator, version and interpretation.
                selector = "line identifier"
                grid = Columns((selector, label), ((self.subject, value),))
                loc = replace(loc, columns=grid)
                assumptions = (LOG_ASSUMPTION,)
            else:
                return None
            if exact_unit(original)[1] != dimension:
                raise Conflict("the printed unit has the wrong physical dimension")
            if original == self.target:
                return None
            op = parse(f"convert from {original} to {self.target}", None)
            if not op:
                return None
            request = Conversion(selector, self.subject, self.field, op, self.places)
            return converted_offer(c, loc, request, clean, assumptions=assumptions)
        except Conflict:
            raise
        except (ArithmeticError, KeyError, ValueError, TypeError):
            return None


def requested(c: Contracts, loc: Locations) -> Printed | None:
    if (
        not (loc.columns or loc.instrument)
        or c.apps
        or c.ambiguous
        or c.conditions
        or c.denied
        or c.members
        or c.require_issue
        or c.sources != set(loc.versions)
        or set(c.outputs) != {loc.output}
    ):
        return None
    text = instruction(c, TYPES, allow_on_sheet=True)
    match = CONVERT.fullmatch(text or "")
    if not match:
        return None
    selector, _, key, field, final, layout = match.groups()
    if not TERM.fullmatch(f"{selector} {key}"):
        return None
    try:
        target = symbol(final)
        if exact_unit(KINDS[field.casefold()])[1] != exact_unit(target)[1]:
            return None
        # Move only the exact negative unit suffix, never drop trailing conditions.
        after = re.fullmatch(r"(.+) (to|in|into) @ (without units?)", layout, re.I)
        if after:
            layout = f"{after[1]} {after[3]} {after[2]} @"
        return Printed(selector, key, field, target, _format(layout, target))
    except (ArithmeticError, KeyError, ValueError):
        return None
