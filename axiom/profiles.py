"""Bind an explicit process, independent variable, endpoint readings and requested quantity."""

import re
from fractions import Fraction

from .checks.profile import RULES, TIME_RATES, UNIFORM, Profile
from .reductions import destination_line
from .scalar_syntax import _RESERVED, NAME

_FLAGS = re.I | re.ASCII
_RATES = "|".join(map(re.escape, TIME_RATES))
_FIELDS = "|".join(map(re.escape, UNIFORM))
_LOADING = re.compile(
    rf"(?:the )?(?P<role>{_RATES}) (?P<verb>changes|varies|increases|decreases|rises|falls) "
    rf"linearly from (?P<a>{NAME}) to (?P<b>{NAME}) (?:over|during) (?P<span>{NAME})",
    _FLAGS,
)
_SINGLE = (
    re.compile(
        rf"(?:the )?(?P<role>{_RATES}) (?P<a>{NAME}) is constant (?:over|for|during) (?P<span>{NAME})",
        _FLAGS,
    ),
    re.compile(
        rf"use (?P<a>{NAME}) as (?:the|a) constant (?P<role>{_RATES}) (?:over|for|during) (?P<span>{NAME})",
        _FLAGS,
    ),
    re.compile(
        rf"use (?P<a>{NAME}) as (?:the|a) uniform (?P<role>{_FIELDS}) over (?P<span>{NAME})", _FLAGS
    ),
)
_EFFICIENCY = re.compile(
    rf"(?:use (?P<field>{NAME}) as (?:the|a) constant efficiency|"
    r"apply (?:a|the) constant efficiency of (?P<percent>(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,6})?)(?: percent|%))",
    _FLAGS,
)
_BLOCKED = _RESERVED | set(
    "the an no unknown possible assumed per is each for set constant during over".split()
)


def profile(parts):
    if len(parts) not in (3, 4):
        return None
    if m := _LOADING.fullmatch(parts[1]):
        roles = {"end": m["b"], "trend": m["verb"].lower()}
    else:
        roles = {}
        for rule in _SINGLE:
            if m := rule.fullmatch(parts[1]):
                break
        else:
            return None
    role = m["role"].lower()
    if len(parts) == 4:
        e = _EFFICIENCY.fullmatch(parts[2])
        if not e or role != "input power":
            return None
        if e["percent"] and not 0 < Fraction(e["percent"]) <= 100:
            return None
        roles.update(percent=e["percent"] or "", efficiency=e["field"] or "")
    elif role == "input power":
        return None
    relation = Profile(role, m["a"], m["span"], **roles)
    names = {n.casefold() for n in relation.names}
    if len(names) != len(relation.names) or names & _BLOCKED:
        return None
    quantity = re.escape(RULES[role].label)
    dest = re.fullmatch(rf"(write|save|store) (?:the )?{quantity} (in .{{1,240}})", parts[-1], _FLAGS)
    if not dest:
        return None
    line = f"{dest[1]} the result {dest[2]}"
    out = destination_line(line)
    if not out or not out["unit"] or not out["style"] or not relation.accepts(out["unit"]):
        return None
    return relation, line
