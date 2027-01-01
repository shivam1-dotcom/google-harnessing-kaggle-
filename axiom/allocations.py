"""Parse an explicit equal distribution, preserving stock and consumption roles."""

import re

from .checks.allocation import Allocation, quantity_kind
from .checks.recorded_share import RecordedShare
from .quantity_language import output
from .reductions import destination_line
from .scalar_syntax import _NEGATION, _RESERVED, NAME

_FLAGS = re.ASCII | re.I
_NON_FIELDS = _RESERVED | set(
    "each rest remaining remainder total share some their all no only per".split()
)
_COUNTS = {
    x: i for i, x in enumerate("two three four five six seven eight nine ten eleven twelve".split(), 2)
}
_COUNT = r"(?:[2-9]|[1-9][0-9]{1,3}|" + "|".join(_COUNTS) + ")"
_SINGULARS = (
    "bin|group|load|lot|pack|part|piece|plot|portion|reel|section|segment|share|shift|slot|"
    "tank|tray|unit|vessel|zone"
)
_DISTRIBUTE = re.compile(
    r"(?:split|share|divide|distribute|allocate) (?:the )?"
    rf"(?P<pool>(?:remaining )?{NAME}) "
    rf"(?:(?:evenly|equally) (?P<link>into|between|among|across) (?:the )?(?P<count>{_COUNT})"
    rf"|into (?P<size>{_COUNT}) equal) (?P<recipient>{_SINGULARS})s",
    _FLAGS,
)
_CONSUME = re.compile(
    rf"(?:a single|one) (?:operation|cut|pass|step|cycle|kerf) "
    rf"(?:uses|consumes|removes) (?:the )?(?:stated )?({NAME})",
    _FLAGS,
)
_DEDUCT = re.compile(rf"(?:remove|subtract|deduct) (.+) from ({NAME})", _FLAGS)
_ADJUST = re.compile(r"(add|remove|deduct|subtract) (.+)", _FLAGS)
_SUM = re.compile(r"(start with|combine) (.+)", _FLAGS)


def series(text):
    pieces = re.split(r", and | and |, ", text, flags=_FLAGS)
    if len(pieces) == 2 and "," in text:
        return ()
    if len(pieces) > 1 and not re.fullmatch(rf"{NAME}(?:, {NAME}){{0,6}},? and {NAME}", text, _FLAGS):
        return ()
    return tuple(pieces) if all(re.fullmatch(NAME, x, re.ASCII) for x in pieces) else ()


def entries(steps, pool):
    if not steps:
        return (pool,), ()
    if len(steps) == 1:
        if m := _DEDUCT.fullmatch(steps[0]):
            losses = series(m[1])
            if losses and (pool.lower() == "remainder" or pool == "remaining " + m[2]):
                return (m[2],), losses
            return None
        if m := _CONSUME.fullmatch(steps[0]):
            if pool.startswith("remaining "):
                return (pool.removeprefix("remaining "),), (m[1],)
            return None
    initial = _SUM.fullmatch(steps[0])
    if not initial or not (provided := series(initial[2])):
        return None
    if (initial[1].lower() == "combine") != (len(provided) > 1):
        return None
    used = ()
    for step in steps[1:]:
        if not (m := _ADJUST.fullmatch(step)) or not (items := series(m[2])):
            return None
        if m[1].lower() == "add":
            if used:
                return None
            provided += items
        else:
            used += items
    if pool.lower() == ("remainder" if used else "total"):
        return provided, used
    return None


def distribution(parts):
    if not 3 <= len(parts) <= 7:
        return None
    action = _DISTRIBUTE.fullmatch(parts[-2])
    if not action:
        return None
    number = (action["count"] or action["size"]).lower()
    n = int(number) if number.isdigit() else _COUNTS[number]
    if (action["link"] or "").lower() == "between" and n != 2:
        return None
    pool = re.sub(r"^remaining ", "remaining ", action["pool"], flags=_FLAGS)
    roles = entries(parts[1:-2], pool)
    if not roles:
        return None
    incoming, outgoing = roles
    names = incoming + outgoing
    lowered = {x.lower() for x in names}
    if (
        not 1 <= len(names) <= 8
        or len(lowered) != len(names)
        or lowered & _NON_FIELDS
        or any(not re.fullmatch(NAME, x, re.ASCII) for x in names)
    ):
        return None
    noun = action["recipient"].lower()
    result = re.fullmatch(
        rf"(write|save|store) (?:one {noun}(?: ([a-z]+))?"
        rf"|the ([a-z]+) (?:per {noun}|(?:in|of) each {noun})) (in .{{1,240}})",
        parts[-1],
        _FLAGS,
    )
    if not result:
        return None
    line = f"{result[1]} the result {result[4]}"
    out = destination_line(line)
    if not out or not out["unit"] or not out["style"]:
        return None
    measure = quantity_kind(out["unit"])
    label = (result[2] or result[3] or "").lower()
    if not measure or (label and label != measure):
        return None
    return Allocation(incoming, outgoing, n, measure), line


_LABEL = r"[A-Za-z][A-Za-z0-9_]{0,30}(?: [A-Za-z][A-Za-z0-9_]{0,30}){0,3}"
_NUMBER = r"(?:the )?(?:recorded|stated|listed|given) number of "
_RESERVE = re.compile(
    rf"(?:the )?(?:(?:stated|listed|recorded) )?(?P<out>{_LABEL}) (?:is|are) "
    rf"(?:reserved|set aside|withheld) (?:within|from|out of) (?:the )?(?P<pool>{_LABEL})",
    _FLAGS,
)
_SUBTRACT = re.compile(
    rf"(?:deduct|subtract|remove|reserve|set aside) (?:the )?(?P<out>{_LABEL}) from (?:the )?(?P<pool>{_LABEL})",
    _FLAGS,
)
_EVEN = re.compile(
    rf"(?:split|share|divide|distribute|allocate) (?:the )?(?P<item>{_LABEL}) "
    rf"(?:(?:equally|evenly) (?:among|across|over|into) {_NUMBER}|into {_NUMBER}equal )(?P<noun>{_SINGULARS})s",
    _FLAGS,
)
_FINAL_EVEN = re.compile(
    rf"(?:split|share|divide|distribute|allocate) (?:the )?(?P<item>{_LABEL}) "
    rf"(?:among|across|over|into) {_NUMBER}(?P<noun>{_SINGULARS})s (?:equally|evenly)",
    _FLAGS,
)
_REST = re.compile(
    rf"(?:all )?(?:the )?(?P<item>remaining {_LABEL}|remainder|balance) "
    rf"(?:goes into|is divided into|is split into|is shared among) {_NUMBER}equal (?P<noun>{_SINGULARS})s",
    _FLAGS,
)
_FORBIDDEN = _RESERVED | set(
    "not never excluding including net remaining balance rest remainder if unless only before "
    "after plus less minus by either each every more per given stated a an the count or and "
    "include optional approximately subject other separate already maximum minimum about "
    "no ignore except rather without unapproved approved draft previous".split()
)


def share_role(line, name):
    """Only an imperative with a typed share and an explicit file grants a target."""
    if len(line) > 900 or "report" not in line.lower():
        return ""
    command, denied = _NEGATION.subn("", " ".join(line.split()).removesuffix("."), count=1)
    match = re.fullmatch(
        rf"report the ([a-z]+) (?:per|of each|in each) (?:{_SINGULARS}) "
        rf"(in [a-z0-9²³*/.-]+(?: [a-z-]+)? to {re.escape(name)} as .{{1,110}})",
        command,
        _FLAGS,
    )
    if not match or not name.lower().endswith((".txt", ".md")):
        return ""
    if denied:
        return "deny"
    spec = destination_line("Report the result " + match[2])
    if (
        not spec
        or not spec["unit"]
        or not spec["style"]
        or spec["file"] != name
        or quantity_kind(spec["unit"]) != match[1].lower()
    ):
        return ""
    return "target"


def recorded(parts):
    """Bind one equal share with a recipient count drawn from primary evidence."""
    if len(parts) not in (3, 4):
        return None
    split = _EVEN.fullmatch(parts[-2]) or _FINAL_EVEN.fullmatch(parts[-2]) or _REST.fullmatch(parts[-2])
    if not split:
        return None
    recipient = split["noun"].lower()
    target = re.fullmatch(
        rf"(write|save|store|record|report) (?:the ([a-z]+) (?:per {recipient}|(?:in|of) each {recipient})|"
        rf"(?:a single|one|each) {recipient}['’]s ([a-z]+)|one {recipient} ([a-z]+)) "
        r"(in .{1,240})",
        parts[-1],
        _FLAGS,
    )
    if not target:
        return None
    name = (target[2] or target[3] or target[4]).lower()
    line = output(f"Write the result {target[5]}")
    out = destination_line(line) if line else None
    if not out or not out["style"] or not out["unit"] or quantity_kind(out["unit"]) != name:
        return None
    item = split["item"].lower()
    kept = ""
    if len(parts) == 4:
        deduction = _SUBTRACT.fullmatch(parts[1]) or _RESERVE.fullmatch(parts[1])
        if not deduction:
            return None
        pool, kept = deduction["pool"], deduction["out"]
        nouns = {"remainder", "balance", "remaining " + name, "remaining " + pool.lower()}
        if name == "area":
            nouns.add("remaining land")
        if item not in nouns:
            return None
    else:
        pool = split["item"]
    for token in (pool, kept):
        words = re.split("[ _]", token.casefold())
        if _FORBIDDEN.intersection(words):
            return None
    return RecordedShare(pool, kept, recipient, name), line
