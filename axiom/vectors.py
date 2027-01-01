"""Bind explicit Cartesian points or perpendicular vector components."""

import re

from .checks.vector import Vector, axis_order
from .reductions import destination_line
from .scalar_syntax import _RESERVED, NAME

_FLAGS = re.ASCII | re.IGNORECASE
_POINT = rf"\({NAME},\s*{NAME}(?:,\s*{NAME})?\)"
_VERB = r"(?:compute|calculate|determine|find) (?:the )?"
_SEPARATION = re.compile(
    _VERB + rf"(?P<kind>(?:straight-line |euclidean |cartesian )?(?:distance|separation)) "
    rf"(?P<link>from|between) (?:the )?(?:cartesian )?(?:points? )?(?P<start>{_POINT}) "
    rf"(?P<join>and|to) (?:point )?(?P<end>{_POINT})",
    _FLAGS,
)
_COMPONENTS = re.compile(
    _VERB + rf"(?P<kind>(?:(?:resultant |vector )?magnitude|resultant(?: magnitude)?)) "
    rf"(?:of|from) (?:the )?(?:mutually )?(?:orthogonal|perpendicular|cartesian) "
    rf"(?:(?P<measure>force|displacement|velocity|acceleration) )?components "
    rf"(?P<items>{_POINT}|{NAME}(?:, {NAME},?)? and {NAME})",
    _FLAGS,
)
_EXCLUDE = _RESERVED | {"origin", "unknown", "each", "all", "given", "sqrt", "assumed"}


def axes(text):
    if text.startswith("("):
        return tuple(re.split(r",\s*", text[1:-1]))
    return tuple(re.split(r", and | and |, ", text, flags=_FLAGS))


def vector(parts):
    if len(parts) != 3:
        return None
    if match := _SEPARATION.fullmatch(parts[1]):
        if (match["link"].lower(), match["join"].lower()) not in {("from", "to"), ("between", "and")}:
            return None
        first, second = axes(match["start"]), axes(match["end"])
        if len(first) != len(second):
            return None
        rule = Vector(first, second, "displacement")
    elif match := _COMPONENTS.fullmatch(parts[1]):
        rule = Vector(axes(match["items"]), (), (match["measure"] or "").lower())
    else:
        return None
    names = {key.casefold() for key in rule.names}
    if len(names) != len(rule.names) or not rule.aligned():
        return None
    for coordinates in (rule.first, rule.second):
        reserved = {k.casefold() for k in coordinates} & _EXCLUDE
        # A coordinate such as By is meaningful alongside Bx or Bz. It
        # remains a preposition in ordinary wording and unlabelled lists.
        if reserved and (reserved != {"by"} or not axis_order(coordinates)):
            return None
    # Generic scalar directives must satisfy the ordinary destination
    # checks. Also allow the original geometric noun to be repeated.
    line = parts[2]
    label = re.escape(match["kind"])
    if named := re.fullmatch(
        rf"(write|save|store) (?:the )?(?:{label}|{rule.kind}) (in .{{1,240}})", line, _FLAGS
    ):
        line = f"{named[1]} the result {named[2]}"
    if not destination_line(line):
        return None
    return rule, line
