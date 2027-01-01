"""Check an explicitly requested one-line numeric file, independently of its value.

No destination or permission is added. This is the same presentation check
whether the worker types a line, uses linked outputs or submits a revision.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from ..evidence import exact_unit
from ..quantity_language import clauses, output
from ..reductions import bare_output, destination_line, spelled_unit
from ..requirements import destination
from ..scalar_syntax import LITERAL, PATH, UNIT
from . import State, result

# The task can use a descriptive label even when it does not state an
# equation. A direction in which the file is a source is never enough.
_LINE = re.compile(
    rf"(?:please )?(?:write|save|record|store|put|report) [A-Za-z0-9_, -]{{1,240}}? "
    rf"(?:in (?P<unit>{UNIT}(?: [A-Za-z-]+)?) )?(?:to|in|into) (?P<path>{PATH}) "
    r"as (?:a |the )?(?P<kind>bare number|number only|number and unit|number with its unit)"
    r"(?: (?:with|(?:rounded )?to) (?:exactly )?"
    r"(?P<places>[0-9]|zero|one|two|three|four|five|six|seven|eight|nine) decimal places?)?",
    re.ASCII | re.I,
)
_DIGITS = "zero one two three four five six seven eight nine".split()
_UNCERTAIN = re.compile(
    r"\b(?:if|unless|when|until|except|either|otherwise|instead|optional\w*|example|"
    r"e\.g(?=\.)|template|may|might|hold|approval|preserve|append|alternativ\w*|"
    r"(?:each|every) (?:result|value|number)|per line|lines|list|array|"
    r"(?:separate|different|multiple|two|three|several) (?:columns?|rows?|entries|numbers?)|"
    r"(?:line|result|value|number|entry) (?:per|for (?:each|every))|"
    r"(?:result|value|number|entry) (?:on|to|in) (?:its own|each|every) (?:line|row|column)|"
    r"locale|comma|thousands|scientific|engineering notation|significant|fractions?|"
    r"no space|without (?:a )?space|no separator|tab[- ]separated|tabs?|no newline|"
    r"leading (?:plus|zeros?)|decimal separator|attached unit|unit first|prefix|suffix)\b",
    re.I,
)
_NUMERIC = re.compile(rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_FIXED = re.compile(rb"[+-]?(?:([0-9]+)|[0-9]*\.([0-9]+))")


@dataclass(frozen=True)
class NumericLine:
    path: str
    symbol: str
    places: int | None

    @classmethod
    def from_task(cls, c):
        if (
            len(c.outputs) != 1
            or c.no_file_writes
            or c.require_issue
            or c.held_outputs
            or c.members
            or c.conditions
            or c.apps
            or c.scoped
            or len(c.instruction) > 4000
            or _UNCERTAIN.search(c.instruction)
        ):
            return None
        (path,) = c.outputs
        if (
            c.outputs[path].strength != "hard"
            or path in c.sources
            or path in c.denied
            or PurePosixPath(path).suffix.lower() not in {".md", ".txt"}
        ):
            return None
        task = " ".join(c.instruction.split()).removesuffix(".")
        # The question before a complete imperative can end with '?'.
        # A question about a possible output does not itself set a format.
        parts = clauses(re.split(r"[?!]\s+", task)[-1])
        if not parts:
            return None
        text = output(parts[-1]) or parts[-1]
        if re.search(
            r"\b(?:each|every|per|values|results|numbers|entries|columns?|rows?|both)\b", text, re.I
        ):
            return None
        spec = destination_line(text)
        if spec and spec["label"].lower() in LITERAL:
            if spec["style"]:
                return None
            name, unit, kind, places = spec["file"], spec["unit"], spec["label"], spec["places"]
        elif short := bare_output(text):
            name, unit, kind, places = short["path"], short["unit"], "bare number", short["places"]
        elif m := _LINE.fullmatch(text):
            name, unit, kind, places = m["path"], m["unit"], m["kind"], m["places"]
        else:
            return None
        try:
            if destination(name, c.workdir) != path or c.permit(path) != path:
                return None
            symbol = ""
            if "unit" in kind.lower():
                # A long unit name can leave the precise printed spelling
                # unresolved. Require an explicit, recognized symbol.
                symbol = unit
                if not symbol or spelled_unit(symbol):
                    return None
                exact_unit(symbol)
        except ValueError:
            return None
        if places:
            places = int(places) if places.isdigit() else _DIGITS.index(places.lower())
        return cls(path, symbol, places)

    @property
    def instruction(self):
        digits = "" if self.places is None else f", exactly {self.places} decimal places"
        unit = f", one space then {self.symbol}" if self.symbol else ", no unit"
        return f"Write one numeric line{digits}{unit}. Omit labels, formulas and commentary."

    def matches(self, raw: bytes | None):
        if not raw:
            return False
        body = raw.removesuffix(b"\r\n") if raw.endswith(b"\r\n") else raw.removesuffix(b"\n")
        if self.symbol:
            suffix = b" " + self.symbol.encode("utf8")
            if not body.endswith(suffix):
                return False
            body = body[: -len(suffix)]
        if self.places is None:
            return bool(_NUMERIC.fullmatch(body))
        match = _FIXED.fullmatch(body)
        return bool(match and len(match[2] or b"") == self.places)

    def check(self, raw):
        ok = self.matches(raw)
        return result(
            "numeric_line/" + self.path,
            State.PASS if ok else State.FAIL,
            "one matching line" if ok else "missing or incompatible line",
            self.instruction,
            outputs=(self.path,),
            reason="Format only. Check the value separately." if ok else self.instruction,
        )

    def require(self, proposed):
        if self.path in proposed and not self.matches(proposed[self.path]):
            raise ValueError(self.instruction)
