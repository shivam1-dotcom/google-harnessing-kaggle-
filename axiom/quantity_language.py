"""Normalize complete instructions while keeping file authority external.

Every path, field, unit and numeric literal must survive with its original
spelling. Unknown words stay in the instruction for manual interpretation.
"""

import re

from .scalar_syntax import PATH, UNIT

_FLAGS = re.ASCII | re.I
_INPUT = rf"(?P<sources>{PATH}(?:(?:, | and |, and ){PATH}){{0,3}})"
SOURCE = re.compile(rf"(?:please )?(?:read|use) {_INPUT}", _FLAGS)
_START = rf"(?:please )?(?:using|from|based on|using the values in) {_INPUT}, "
_MERGED = (
    re.compile(_START + r"(?P<task>.+)", _FLAGS),
    re.compile(rf"(?:please )?read {_INPUT}(?: and |, then )(?P<task>.+)", _FLAGS),
    re.compile(rf"(?:please )?use {_INPUT} to (?P<task>.+)", _FLAGS),
)

# Only an explicit leading list grants input authority. The contract layer
# checks it on the original text, prior to any reformulation for arithmetic.
LEADING = re.compile(r"^\s*" + _START, _FLAGS)
_ACTION = r"write|save|store|record|put"
_SEPARATOR = re.compile(rf"(?: and | and then |, then )(?=(?:{_ACTION}) )", _FLAGS)
_OUTPUT = re.compile(
    rf"(?P<verb>{_ACTION}) (?P<label>[A-Za-z0-9_, -]{{1,240}}?) "
    rf"(?:in (?P<unit>{UNIT}(?: [A-Za-z-]+)?) (?:to|in|into) (?P<file>{PATH})"
    rf"|(?:to|in|into) (?P<path>{PATH}) in (?P<post>{UNIT}(?: [A-Za-z-]+)?))"
    r"(?P<format> (?:as |with |rounded |to ).{1,115})?",
    _FLAGS,
)
_FORMAT = re.compile(
    r"(?:the file must contain|the file should contain|include|use|write) "
    r"(?P<what>only (?:the |a )?number(?: and (?:its |the )?unit)?|"
    r"(?:the |a )?(?:bare number|number only|number and unit|number with its unit))"
    r"(?P<digits> (?:rounded )?to .+)?",
    _FLAGS,
)
_SPACED = re.compile(
    rf"(?:as |use |write |include )?(?:a |the )?number(?:,? followed by |, )"
    rf"(?:one|a single|a) space,? (?:(?:and|then) )?(?P<symbol>{UNIT})"
    r"(?P<places> (?:rounded )?to .+)?",
    _FLAGS,
)
_BARE = re.compile(
    r"(?:as |use |write |include )?(?:a |the )?number (?:without (?:a |the )?units?|only|with no units?)"
    r"(?P<places> (?:rounded )?to .+)?",
    _FLAGS,
)
_DIGITS = "zero one two three four five six seven eight nine".split()
_DIGIT = r"(?P<digits>[0-9]|" + "|".join(_DIGITS) + ")"
_PRECISION = re.compile(
    rf"(?P<lead>as .{{1,60}}? (?:rounded )?to|(?:with|use)) (?:exactly )?{_DIGIT} "
    r"(?:decimal places?|digits? after the decimal point)(?P<suffix> and (?:no units?|the unit))?",
    _FLAGS,
)


def precision(text):
    if not (match := _PRECISION.fullmatch(text)):
        return text
    lead, word, suffix = match["lead"], match["digits"].lower(), match["suffix"]
    if lead.lower() in {"with", "use"}:
        if not suffix:
            return text
        base = "as a number only" if "no " in suffix.lower() else "as a number and unit"
        lead = base + " rounded to"
    elif suffix:
        return text
    n = int(word) if word.isdigit() else _DIGITS.index(word)
    return f"{lead} {n} decimal places"


def output(line, following=None):
    match = _OUTPUT.fullmatch(line)
    if not match:
        return None
    label = match["label"]
    if label.lower() == "the answer":
        label = "the result"
    unit = match["unit"] or match["post"]
    file = match["file"] or match["path"]
    fmt = (match["format"] or "").strip()
    if following:
        if fmt:
            return None
        if _SPACED.fullmatch(following) or _BARE.fullmatch(following):
            fmt = following
        elif m := _FORMAT.fullmatch(following):
            fmt = "as a number and unit" if "unit" in m["what"].lower() else "as a number only"
            fmt += m["digits"] or ""
        elif following.lower().startswith("use ") and _PRECISION.fullmatch(following):
            fmt = following
        else:
            return None
    if m := _SPACED.fullmatch(fmt):
        # Units are case-sensitive. Preserve a contradiction, including
        # a spelled-out unit with an unstated symbol, for manual review.
        if m["symbol"] != unit:
            return None
        fmt = "as a number and unit" + (m["places"] or "")
    elif m := _BARE.fullmatch(fmt):
        fmt = "as a number only" + (m["places"] or "")
    if fmt:
        fmt = " " + precision(fmt)
    return f"Write {label} in {unit} to {file}{fmt}"


def clauses(text):
    parts = re.split(r"(?:\.\s+|;\s*)", text)
    # A final 'and' can join a list of paths or introduce a calculation.
    # Give an intact source declaration priority over splitting a command.
    if not SOURCE.fullmatch(parts[0]):
        for pattern in _MERGED:
            if match := pattern.fullmatch(parts[0]):
                parts[:1] = ["Read " + match["sources"], match["task"]]
                break
    if len(parts) < 2 or len(parts) > 8 or not all(parts):
        return parts
    for pos in [-1, -2]:
        segments = _SEPARATOR.split(parts[pos])
        if len(segments) == 2 and pos + len(parts) > 0:
            parts[pos + len(parts) : pos + len(parts) + 1] = segments
            break
    if len(parts) > 2 and (last := output(parts[-2], parts[-1])):
        parts[-2:] = [last]
    elif last := output(parts[-1]):
        parts[-1] = last
    return parts
