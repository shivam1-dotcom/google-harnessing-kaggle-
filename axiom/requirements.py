"""Conservative extraction of explicit destinations and applicable constraints."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .allocations import share_role
from .evidence import Requirement, stable, unit
from .reductions import bare_output, bare_role, reduction_role
from .scalar_syntax import PATH, UNIT, report_role

ACTION = re.compile(
    r"(?<!\.)\b(save|write|create|deliver|deliverables?|export|submit|produce|return|attach|provide|update|place|put|outputs?|modify|edit|change|replace|overwrite|generate|pack|package|archive|zip|include)\b",
    re.I,
)
APPLICATION = re.compile(
    r"\b(send|post|reply to|schedule a meeting|close (?:the )?(?:case|ticket)|open a work|record in|publish|upload)\b",
    re.I,
)
HARD = re.compile(r"\b(must|shall|required|exactly|no more than|at least|never|do not|only)\b", re.I)
SOFT = re.compile(r"\b(prefer|ideally|if possible|optionally|may)\b", re.I)
FILE = re.compile(
    r"""(?:"([^"\n]+\.[a-zA-Z0-9]{1,8})"|'([^'\n]+\.[a-zA-Z0-9]{1,8})'|"""
    r"\x60([^\x60\n]+\.[a-zA-Z0-9]{1,8})\x60|(?<![\w.])"
    r"(?!(?i:e\.g|i\.e|u\.k|u\.s)\.(?=[\s,;:]))"
    r"((?:/|\.?/)?[\w./+-]+\.[A-Za-z][\w]{0,7}))(?![\w/])"
)
SENTENCE = re.compile(r"(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bU\.S\.)(?<!\bU\.K\.)(?<=[.!?])\s+", re.I)
READ_ONLY = re.compile(
    r"\b(read|given|from|use|using|inputs?|based on|refer to|supplied|provided|sources?|in accordance with)\b",
    re.I,
)
LIST_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
NEGATED = re.compile(r"\b(?:never|do not|don['’]t|must not|shall not|avoid|without)\b", re.I)
EXAMPLE = re.compile(r"\b(?:for example|example|such as|e\.g\.)", re.I)
MEMBER = re.compile(
    r"\b(?:containing|contains|that includes?|including|with (?:the following )?(?:files|members))\b",
    re.I,
)
SEP = re.compile(r"(?:[,;]|\b(?:then|but|instead|separately)\b)", re.I)


# The referenced file supplies the order, even when it appears after an
# output verb. A bare "in order in results.csv" can name a destination.
ORDER_REFERENCE = re.compile(
    r"\b(?:"
    r"(?:in|following|matching|preserving|keeping|using|with)\s+"
    r"(?:the\s+(?:(?:row|record|entry|source|id)\s+)?|(?:row|record|entry|source|id)\s+)"
    r"order\s+(?:of|in|from)"
    r"|(?:in|with|using|following|keeping|preserving)\s+(?:the\s+)?same\s+"
    r"(?:(?:row|record|entry|source|id)\s+)?order\s+as"
    r")\s+(?:the\s+(?:(?:source|input)\s+)?file\s+)?$",
    re.I,
)


# Work on position-preserving path markers, so "preserve the formatting in
# notes.csv" cannot turn into "preserve notes.csv". A list stops at its last
# path, before any new command or acknowledgement.
_KEEP_LEAD = r"(?:^|[;,:]|\b(?:then|and|but|also|must|shall)\b)\s*(?:please\s+)?"
_KEEP_FILES = r"(?P<files>\x00(?:\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+)\x00)*)"
_KEEP_NAMES = r"(?:(?:the|original|existing|current|files?)\s+){0,4}" + _KEEP_FILES
_KEEP_STATE = r"(?:unchanged|untouched|unmodified|intact|as[ -]is)"
_KEEP_END = r"(?=\s*(?:$|[.,;:!?]|\b(?:then|and|but|or|unless|if|when|until|during|except)\b))"
_PRESERVE = re.compile(
    _KEEP_LEAD + r"(?:(?P<keep>leave|keep)|preserve|protect|(?:do not|never|don['’]t)\s+"
    r"(?:write(?:\s+to)?|modify|alter|edit|overwrite|update|change|replace|delete))"
    r"\s+" + _KEEP_NAMES + r"(?(keep)\s+" + _KEEP_STATE + r"|(?:\s+" + _KEEP_STATE + r")?)" + _KEEP_END,
    re.I,
)
_UNTOUCHED = re.compile(
    _KEEP_LEAD
    + _KEEP_NAMES
    + r"\s+(?:must|shall)\s+(?:(?:remain|be left)\s+"
    + _KEEP_STATE
    + r"|not\s+be\s+(?:modified|altered|edited|overwritten|updated|changed|replaced|deleted))"
    + _KEEP_END,
    re.I,
)


def preserved_positions(line: str) -> set[int]:
    """Match the literal object of a preservation order, including quoted paths."""
    if not re.search(r"\b(?:leave|keep|preserve|protect|never|not|don['’]t|shall|must)\b", line, re.I):
        return set()
    marked = FILE.sub(lambda m: "\x00" + " " * (len(m[0]) - 1), line.replace("\x00", " "))
    return {
        i
        for rule in (_PRESERVE, _UNTOUCHED)
        for match in rule.finditer(marked)
        for i in range(*match.span("files"))
        if marked[i] == "\x00"
    }


def prohibited(prefix: str) -> bool:
    """Is the immediately following verb in a negative clause?"""
    return bool(NEGATED.search(SEP.split(prefix)[-1]))


# These three words are common nouns in engineering briefs. They are verbs
# only in a directive and the source in "copy F to G" is never a destination.
_DIRECTION = re.compile(r"\b(?:copy|store|record)\b", re.I)
_LEAD = re.compile(
    r"(?:^|[,;:]|\b(?:and|then|also|please|must|shall|should|may|optionally|"
    r"ideally|never|avoid|not|don['’]t|required to|need to))\s*$",
    re.I,
)
_DEST = re.compile(
    r"\b(?:in|into|to|as|at|under)\s+(?:(?:a|the|new|output|text|named|file|called)\s+){0,5}$",
    re.I,
)
_CONDITIONAL = re.compile(r"\b(?:if|unless|when|until|provided that|subject to)\b", re.I)
_PEERS = re.compile(r"\s*(?:,|,?\s*(?:and|or|nor))\s*$", re.I)
_STORE_FILE = re.compile(
    r"(?:(?:then|also)[, ]+)?(?:please +)?(?:you (?:must |shall )?)?"
    r"(?P<ban>(?:do not|don['’]t|never|not) +)?"
    r"store +(?:(?:(?:a|the) +)?(?:new +)?file +)?",
    re.I,
)
_VALUE_CONTENT = re.compile(
    r" +(?:with|containing) +(?:(?:only|just) +)?(?:(?:the|a|an) +)?"
    r"(?:(?:decimal|integer) +)?(?:number|result|value|integer)(?: +only)?"
    r"(?: +without +units?)?"
    r"(?: +to +(?:[0-9]|zero|one|two|three|four|five|six|seven|eight|nine) +decimal +places?)?"
    r"[.!]?",
    re.I,
)


# A resource use is a quantity in "write ... use in <unit> to <file>".
# Keep the ordinary input interpretation of the verb everywhere else.
_RESOURCE_USE = re.compile(
    r"(?:please )?(?P<ban>(?:never|do not|don['’]t|(?:you )?(?:must|shall) not) )?"
    r"(?:save|write) (?:the )?(?P<subject>(?:[A-Za-z][A-Za-z0-9-]{0,35} ){1,5})use "
    rf"(?:in (?P<unit>{UNIT}) )?to (?P<file>{PATH})"
    r"(?P<format> as a (?:bare number|number only|number (?:and unit|with its unit))"
    r"(?: (?:rounded )?to [0-9] decimal places?)?)?[.!]?",
    re.I,
)
_RESOURCE_CONNECTOR = re.compile(
    r"\b(?:and|or|then|next|also|please|to|for|with|than|by|but|of|in|on|at|as|"
    r"after|before|not|skip|omit|instead|only|can|must|shall|should|the)\b",
    re.I,
)


def resource_role(line: str, name: str) -> str:
    if len(line) > 700 or "use" not in line.lower():
        return ""
    m = _RESOURCE_USE.fullmatch(" ".join(line.split()))
    if not m or m["file"] != name:
        return ""
    phrase = m["subject"]
    if any(
        rule.search(phrase)
        for rule in (_RESOURCE_CONNECTOR, READ_ONLY, ACTION, _CONDITIONAL, NEGATED, SOFT, EXAMPLE)
    ):
        return ""
    if m["ban"]:
        return "deny"
    if not m["format"] or not m["unit"]:
        return ""
    try:
        unit(m["unit"])
    except ValueError:
        return ""
    return "target"


def destination_prohibited(prefix: str, line: str) -> bool:
    """Only an exact formatting directive can scope 'without' to a unit."""
    if not prohibited(prefix):
        return False
    if len(line) > 900 or not bare_output(" ".join(line.split()).removesuffix(".")):
        return True
    return prohibited(
        re.sub(r"\bas a number without (?:a )?units? (?:in|into|to)\s*$", "", prefix, flags=re.I)
    )


def scalar_destination(before: str, after: str) -> str:
    """Recognize a complete storage instruction, never a noun or a partial clause.

    Other file names remain marked, so removing them cannot create a match.
    """
    lead = _STORE_FILE.fullmatch(before)
    if not lead:
        return ""
    if lead["ban"]:
        return "deny"
    return "target" if _VALUE_CONTENT.fullmatch(after) else ""


def directive(prefix: str):
    # Keep clause matching local even when a source description is long.
    latest = None
    for m in _DIRECTION.finditer(prefix):
        before = prefix[max(0, m.start() - 96) : m.start()]
        if _LEAD.search(before) or re.search(r"\x00\s*to\s*$", before, re.I):
            latest = m
    return latest


def directed_role(prefix: str, suffix: str, *, gated: bool) -> str:
    """File tokens are replaced by NUL here. Keep a preceding input distinct."""
    if (
        not prohibited(prefix)
        and re.search(
            r"\b(?:the|an?) (?:archive|output|package|zip) (?:record|store|copy) (?:in|at|from)\s*$",
            prefix,
            re.I,
        )
        and re.match(r"\s+(?:is|was|refers?|contains?|has)\b", suffix, re.I)
    ):
        return "source"
    action = directive(prefix)
    if not action:
        return ""
    body = prefix[action.end() :]
    if ACTION.search(body) or EXAMPLE.search(prefix):
        return ""
    name = action[0].lower()
    before = prefix[: action.start()]
    negative = prohibited(before)
    parts = body.split("\x00")
    while len(parts) > 1 and _PEERS.fullmatch(parts[-1]):
        parts.pop()
    clause = parts[-1]
    if name == "copy" and (
        re.fullmatch(r"\s*(?:the )?(?:(?:source |input )?file |contents? of )?\s*", clause, re.I)
        or re.search(r"\b(?:of|from)\s+(?:the )?(?:file )?$", clause, re.I)
    ):
        return "source"
    if len(parts) > 1 and not _DEST.fullmatch(clause.lstrip()):
        # A subsequent clause about a second object is not another copy target.
        return ""
    if not _DEST.search(clause):
        return ""
    if re.search(r"\b(?:is|are|was|were|appears?|lies|located|stored|exists?)\b", clause, re.I):
        return ""
    if negative:
        return "deny"
    if re.match(r"\s+(?:is|was|were|are|has|have|contains?|refers?|means?|denotes?)\b", suffix, re.I):
        return "source"
    if (_CONDITIONAL.search(prefix) or _CONDITIONAL.search(suffix)) and not gated:
        return "unresolved"
    # A bare "record in" can direct an application action. Do not
    # reinterpret it as a file request when no object was supplied.
    if len(parts) == 1 and re.fullmatch(r"\s*(?:in|into|to|as|at|under)\s*", body, re.I):
        return ""
    return "target"


def heading_role(words: str) -> str:
    action = ACTION.search(words)
    if action is None and re.search(r"\bfiles?\s*:\s*$", words, re.I):
        action = directive(words)
    if action:
        if prohibited(words[: action.start()]):
            return "deny"
        if SOFT.search(words) or re.search(r"\boptional\b", words, re.I):
            return "optional"
        return "write"
    return "read" if READ_ONLY.search(words) else ""


DENY = re.compile(
    r"(?:^|/)(?:\.git|\.ssh|\.env(?:\..*)?|proc|sys|dev|etc|root|verifier|grader|evaluator|\.aws|\.config|logs)(?:/|$)",
    re.I,
)


def destination(path: str, workdir: str = "/app") -> str:
    if (
        not isinstance(path, str)
        or not path.strip()
        or len(path.encode()) > 1024
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
        or "\\" in path
        or ".." in path.split("/")
        or "://" in path
        or path.startswith("//")
    ):
        raise ValueError("unsafe path")
    normalized = posixpath.normpath(posixpath.join(workdir, path))
    if DENY.search(normalized) or normalized in ("/", workdir, "/tmp"):
        raise ValueError("protected path")
    return normalized


def physical_scope(instruction, paths, workdir="/app"):
    """Keep a recognized path from supplying or negating a physical premise.

    The original task still governs authorization, locations and file type.
    Replace the entire matching token with a separator so adjacent words
    cannot combine to form a new premise.
    """
    known = set(paths)

    def filed(match):
        try:
            path = destination(next(p for p in match.groups() if p), workdir)
        except ValueError:
            return match[0]
        return "[file]" if path in known else match[0]

    return FILE.sub(filed, instruction)


def technical_token(m: re.Match) -> bool:
    """Separate unquoted unit notation and tagged assets from requested paths."""
    value = m[4]
    if not value or len(value) > 80 or "/" in value:
        return False
    before = m.string[max(0, m.start() - 180) : m.start()]
    if re.search(
        r"\b(?:for|of|at|with|on|by|from|matching)\s+(?:the\s+)?(?:item\s+)?"
        r"(?:tag|asset|id|identifier|member|circuit|serial number)\s*[:=#]?\s*$",
        before,
        re.I,
    ):
        return bool(
            FILE.search(before)
            and re.fullmatch(r"[A-Z][\w-]*\d[\w-]*\.[A-Z][A-Za-z0-9]{0,5}", value)
            and not re.search(
                r"\.(?:XLSX?|DOCX?|PPTX?|CSV|TSV|PDF|PNG|JPE?G|TXT|IFC|DWG|DXF|JSON|ZIP)$", value, re.I
            )
        )
    if not re.fullmatch(r"[A-Za-z]{1,8}\.[A-Za-z]{1,8}", value):
        return False
    if not (
        re.search(r"(?:\[|\bunits?(?:\s+of)?\s+|\d\s+)$", before, re.I)
        or re.search(r"\bin\s+(?:[A-Za-z]+\.[A-Za-z]+\s*(?:,\s*|and\s+))*$", before, re.I)
        and FILE.search(before)
    ):
        return False
    try:
        unit(value.replace(".", "*"))
        return True
    except ValueError:
        return False


def extract_paths(line: str) -> list[tuple[int, str]]:
    return [
        (m.start(), next(x for x in m.groups() if x is not None))
        for m in FILE.finditer(line)
        if not technical_token(m)
    ]


_OPEN_SOURCE = re.compile(
    r"^\s*(?:please[ \t]+)?(?:read|use|open|consult|examine|inspect|refer[ \t]+to)[ \t]+", re.I
)
_AFTER_SOURCE = re.compile(
    r"(?:[ \t]+(?:on[ \t]+)?(?:sheet|worksheet|tab)[ \t]+(?:named[ \t]+)?"
    r"""(?P<sheet>[\w-]{1,31}|(?P<quote>["'\x60])[\w -]{1,31}(?P=quote)))?"""
    r"[ \t]*(?:\.(?=\s|$)|\r?\n|$)",
    re.I,
)
# Bind a contrary *next sentence* to its unambiguous antecedent. A ban on
# changing or publishing a file does not preclude inspecting the input.
_CLOSED_SOURCE = re.compile(
    r"\s*(?:(?:access|reading|inspection)(?: to (?:this|the) (?:file|register))? is "
    r"(?:forbidden|prohibited|denied|not permitted)|"
    r"(?:permission|authorization|authorisation|clearance) is required to "
    r"(?:read|open|access|inspect|use) (?:this file|this register|it)|"
    r"(?:do not|must not|never|don['’]t) (?:read|open|access|inspect|use|consult|examine) "
    r"(?:this file|this register|it)|leave (?:this file|this register|it) unopened)"
    r"[ \t]*(?:[.!](?=\s|$)|\r?\n|$)",
    re.I,
)

_ISSUE = r"(?:the )?(?:governing|controlling|applicable|authoritative) (?:revision|issue)"
# Match complete prohibitions only. "Do not edit the supplied files", "no
# other files" and conditional release rules are all narrower instructions.
_FILE_ACTION = r"(?:create|produce|generate|write|save|export|deliver|publish)"
_FILE_CHANGE = rf"(?:{_FILE_ACTION}|edit|overwrite|modify|change|update|replace)"
_FILE_SCOPE = r"(?:output )?files?"
_EVERY_FILE = r"(?:all files|every file)"
_UNCHANGED = r"(?:unchanged|untouched|unmodified)"
_NO_MUTATIONS = (
    rf"(?:keep|leave) {_EVERY_FILE} {_UNCHANGED}|"
    rf"{_EVERY_FILE} (?:must|shall) remain {_UNCHANGED}|"
    r"no file writes(?: (?:are )?(?:allowed|permitted))?|"
    r"(?:(?:all )?file writes (?:are )?|file creation (?:is )?)"
    r"(?:forbidden|prohibited|not (?:allowed|permitted))"
)
_FILE_STOP = re.compile(
    rf"(?:please )?(?:"
    rf"{_NO_MUTATIONS}|"
    rf"(?:(?:you |the agent )?(?:do not|never|don['’]t|must not|shall not|may not) )"
    rf"(?:(?:edit|overwrite|modify|change|update|replace)(?:,| and| or|, and|, or) ){{0,5}}"
    rf"{_FILE_ACTION}(?:(?:,| and| or|, and|, or) {_FILE_CHANGE}){{0,5}} "
    rf"(?:(?:any|a|new|any new) )?{_FILE_SCOPE}|"
    rf"{_FILE_ACTION} no {_FILE_SCOPE}|"
    rf"no {_FILE_SCOPE} (?:may|shall|must|can|are to) be "
    rf"(?:created|produced|generated|written|saved|exported|delivered|published)"
    rf")[.!]?",
    re.I,
)
_QUOTED = re.compile(r'["“]([^"“”\n]{1,240})["”]')


def _mask_example(match):
    """A quoted prohibition cannot govern an instruction outside the quote."""
    if _FILE_STOP.fullmatch(" ".join(match[1].split())):
        return " " * len(match[0])
    return match[0]


_NO_FILES = (
    r"(?:(?:do not|never|don['’]t|must not) (?:write|produce|create|save|publish|generate) "
    r"(?:(?:any|a|the) )?|(?:write|produce|create|save|publish|generate) no )"
    r"(?:output files?|outputs?|files?)"
)
_ISSUE_GATE = re.compile(
    rf"(?:(?:if|when) {_ISSUE} (?:is (?:unresolved|ambiguous|unclear|uncertain|unknown|"
    rf"unverified|not (?:established|verified|clear))|cannot be (?:verified|established|determined|identified))"
    rf",? (?:then )?{_NO_FILES}|{_NO_FILES} (?:unless|until) {_ISSUE} is "
    r"(?:confirmed|established|resolved|verified|known))"
    r"(?: and (?:explain why|report (?:the )?(?:conflict|discrepancy|reason)))?[.!]?",
    re.I,
)


@dataclass(frozen=True)
class Opening:
    path: str
    sheet: str
    sheet_span: tuple[int, int]
    withheld: bool


def source_opening(text: str, workdir: str) -> Opening | None:
    """A complete read instruction for one file, before any other directions."""
    lead = _OPEN_SOURCE.match(text)
    if not lead:
        return None
    token = FILE.match(text, lead.end())
    if not token or technical_token(token):
        return None
    tail = _AFTER_SOURCE.match(text, token.end())
    if not tail:
        return None
    try:
        path = destination(next(x for x in token.groups() if x), workdir)
    except ValueError:
        return None
    sheet = tail["sheet"] or ""
    if tail["quote"]:
        sheet = sheet[1:-1]
        if not sheet.strip():
            return None
    return Opening(path, sheet, tail.span("sheet"), bool(_CLOSED_SOURCE.match(text, tail.end())))


_POST_PREFIX = re.compile(
    r"\b(?:a|the|each|this|that|every|one|either|another)"
    r"(?:\s+(?:steel|timber|wooden|wood|concrete|vertical|corner|end|intermediate|"
    r"support|fence|gate|railing|guard|sign|square|circular|round|hollow|central)){0,3}\s+$",
    re.I,
)
_POST_ROLE = re.compile(
    r"(?:['’]s)?\s+(?:height|length|diameter|width|thickness|spacing|section|cross[ -]section|"
    r"base|top|elevation|embedment|deflection|capacity|reaction|load|axis|centreline|centerline|"
    r"stands|starts|ends|carries|supports|extends|projects|rests|rises|terminates|"
    r"(?:is|was)\s+(?:vertical|plumb|fixed|supported|anchored|embedded|mounted))\b",
    re.I,
)


def application_request(words: str, match: re.Match) -> bool:
    """Recognize the action at this position, preserving any later verbs."""
    before = words[: match.start()]
    if prohibited(before) or SOFT.search(before):
        return False
    verb = match[0].casefold()
    if verb == "record in":
        return bool(_LEAD.search(before))
    if verb == "post" and _POST_PREFIX.search(before) and _POST_ROLE.match(words, match.end()):
        # Require a determiner as well as engineering context. An imperative
        # like "Post height to the ticket" must still receive app review.
        return False
    return True


_APPLICATION_NAME = r"(?:the )?(?:[\w-]+ ){0,3}(?:app|application)"
_APP_POSITION = rf"(?:in|using|via|through|on) {_APPLICATION_NAME}"
_RECORD_ACTION = re.compile(
    rf"^(?:(?:you )?(?:must|shall) |please )?(?P<app>{_APP_POSITION},? )?(?:please )?"
    r"(?:change|edit|update|set|revise|modify) (?P<object>.+)",
    re.I,
)
_RECORD_WORDS = frozenset(
    "a an the in at from on for of to by with as and or using id number no keeping format type "
    "structure layout schema template style field fields history example data list table column".split()
)
_RECORD_ID = re.compile(r"\brecord (?:id |number |no )?([\w-]{1,80})(?=$|[ ,.!])", re.I)


def application_edit(words: str) -> bool:
    """Recognize an explicit requested edit for review, never to authorize a tool."""
    if len(words) > 2048 or "?" in words:
        return False
    line = " ".join(words.split())
    if any(pattern.search(line) for pattern in (NEGATED, SOFT, EXAMPLE, _CONDITIONAL)):
        return False
    verb = _RECORD_ACTION.match(line)
    if not verb:
        return False
    target = verb["object"]
    record = _RECORD_ID.search(target)
    if not record or record.start() > 220:
        return False
    if record[1] != "A" and record[1].casefold() in _RECORD_WORDS:
        return False
    before = target[: record.start()].strip()
    after = target[record.end() :].strip()
    return bool(
        verb["app"]
        or re.fullmatch(_APPLICATION_NAME, before, re.I)
        or re.match(rf"{_APP_POSITION}(?:[,.!]|$| (?:using|with|to|based on) )", after, re.I)
    )


def example_only(prefix: str) -> bool:
    start = max((m.end() for m in EXAMPLE.finditer(prefix)), default=0)
    if not start:
        return False
    # A fresh directive after a contrast or semicolon ends the example.
    end = re.search(r"(?:;|\bbut\b|\binstead\b|\bseparately\b)", prefix[start:], re.I)
    return not end or not ACTION.search(prefix[start + end.end() :])


# A directory is a qualifier for named files, never a new writable subtree.
# A bare word after "in" or "to" is usually prose. Require a slash, a
# directory noun, or both. Avoid treating a supplied filename as a folder.
_DIRECTORY = re.compile(
    r"\b(?:in|into|under|inside|within|to|beneath|from)\s+(?:the\s+)?"
    r"(?:(?P<kind>folder|directory)\s+)?"
    r"""(?P<path>"[^"\n]+"|'[^'\n]+'|\x60[^\x60\n]+\x60|(?:\.?/)?[\w+-]+(?:/[\w+-]+)*/?)"""
    r"(?:\s+(?P<end>directory|folder))?(?=\s*(?:[,:]|[.!?]?$))",
    re.I,
)


# Only complete output headings give a quoted name this meaning. In prose,
# the same phrase might describe a column, content or a measurement unit.
_SECTION = re.compile(
    r"\s*(?:#{1,6}\s+)?(?:(?:required|final|optional)\s+)?"
    r"(?:outputs?|deliverables?|results?)(?:\s+files?)?\s+"
    r"(?P<place>in|under|inside|within|beneath|into)\s+"
    r"(?P<article>the\s+)?(?P<noun>(?:folder|directory)\s+)?"
    r"""(?P<label>['"\x60].*):""",
    re.I,
)
_LITERAL_LOCATION = re.compile(
    r"""(?P<quote>['"\x60])(?P<value>.*)(?P=quote)(?P<suffix>\s+(?:directory|folder))?""",
    re.I,
)
_FORMAT = re.compile(
    r"(?:csv|tsv|html|json|xlsx?|docx?|pdf|markdown|text|plain text|xml|yaml|png|jpg|jpeg|ifc|dxf)"
    r"(?:\s+format)?",
    re.I,
)


def _section_location(m: re.Match, workdir: str) -> str | None:
    """Return an exact directory, an empty nonlocation, or None for a held list."""
    label = _LITERAL_LOCATION.fullmatch(m["label"].rstrip())
    if not label:
        return None
    name = label["value"]
    if not name or len(name) > 1024 or name.strip() != name or label["quote"] in name:
        return None
    # Preserve existing single-unit, file and format instructions. Slash paths
    # and an explicit location noun retain their original literal meaning.
    if (
        m["place"].casefold() == "in"
        and not (m["article"] or m["noun"] or label["suffix"])
        and "/" not in name
    ):
        if _FORMAT.fullmatch(name) or FILE.fullmatch(m["label"].rstrip()):
            return ""
        try:
            unit(name)
        except ValueError:
            pass
        else:
            return ""
    if name in {".", "./", workdir, workdir + "/"}:
        return workdir
    if not re.fullmatch(r"(?:\.?/)?[\w+ -]+(?:/[\w+ -]+)*/?", name):
        return None
    try:
        root = destination(name, workdir)
    except ValueError:
        return None
    return root if root.startswith(workdir.rstrip("/") + "/") else None


def directory_clause(line: str, workdir: str) -> tuple[str, str | None]:
    """Mask one folder. Never drop an unresolved section onto the task root."""
    if line.endswith(":") and (header := _SECTION.fullmatch(line)):
        location = _section_location(header, workdir)
        if location != "":
            start = header.start("place")
            return line[:start] + " " * (len(line) - 1 - start) + ":", location
    choices = []
    for m in _DIRECTORY.finditer(line):
        path = m["path"].strip("\"'\x60")
        # A case-sensitive compound engineering unit can itself look like
        # a relative folder. Treat only bare "in <unit>" as a scale. A
        # directory noun, quote, "the", dot or slash prefix, trailing slash
        # or another location word preserves an explicit path.
        preposition, phrase = m[0].split(maxsplit=1)
        if preposition.casefold() == "in" and phrase == path and "/" in path:
            try:
                unit(path)
            except ValueError:
                pass
            else:
                continue
        if not (m["kind"] or m["end"] or "/" in path):
            continue
        if not re.fullmatch(r"(?:\.?/)?[\w+ -]+(?:/[\w+ -]+)*/?", path):
            continue
        choices.append((m, path))
    if len(choices) != 1:
        return line, ""
    m, path = choices[0]
    tail = line[m.end() :].strip()
    if tail not in ("", ":", ".", "!") and (m.start() or not tail.startswith(",")):
        return line, ""
    # "the task folder" names the session root, even inside a scoped list.
    # Preserve literal directories in "folder task", "'task' folder", and
    # slash-qualified references. Keep the same scope and negative checks.
    if m["end"] and not m["kind"] and m["path"].casefold() in {"task", "current", "working"}:
        root = workdir
    else:
        try:
            root = destination(path, workdir)
        except ValueError:
            return line, ""
        if not root.startswith(workdir.rstrip("/") + "/"):
            return line, ""
    masked = line[: m.start()] + " " * len(m[0]) + line[m.end() :]
    prose = FILE.sub(" ", masked)
    if (
        EXAMPLE.search(prose)
        or _CONDITIONAL.search(prose)
        or (ACTION.search(prose) and READ_ONLY.search(prose))
    ):
        return line, ""
    return masked, root


# Bind a prohibition to a *named object*. A negation somewhere else in the
# sentence, notably a no-edit clause, is not a reason to discard a primary.
_ACCESS = (
    r"(?:read(?:ing)?|open(?:ing)?|access(?:ing)?|inspect(?:ing)?|consult(?:ing)?|"
    r"refer(?:ring)?\s+to|us(?:e|ing)|load(?:ing)?|examin(?:e|ing)|retriev(?:e|ing)|touch(?:ing)?)"
)
_OP = rf"(?:{_ACCESS}|modify|overwrite|edit|change|delete|copy)"
_THEN = r"(?:\s*,\s*(?:(?:and|or|nor)\s+)?|\s+(?:and|or|nor)\s+)"
_NEGATIVE = rf"(?:{NEGATED.pattern}|\bmay not\b|\bforbidden to\b)"
_BAN = re.compile(
    _NEGATIVE
    + r"(?:\s*,\s*(?:under (?:any|no) circumstances|even for reference|for any reason)\s*,)?"
    + r"\s+(?:ever\s+)?"
    + rf"(?:(?:{_OP}){_THEN}){{0,3}}{_ACCESS}(?:{_THEN}{_OP}){{0,3}}\b"
    + r"(?:(?:\s+(?:any|the|these|following|original|supplied|provided|named|source|input|"
    r"files?|documents?|data|contents?|measurements?|values?|readings?|figures?|records?|"
    r"from|in|of|either))\b){0,8}\s*(?::\s*)?$",
    re.I,
)
_PASSIVE_BAN = re.compile(
    r"\s+(?:(?:must|shall|may|should)\s+not|must\s+never)\s+be\s+"
    r"(?:read|opened|accessed|inspected|consulted|used|loaded|examined|touched)\b",
    re.I,
)
_CONTINUATION = re.compile(r"\s*(?:,|(?:,\s*)?(?:and|or|nor)|&)\s*(?:(?:the|file)\s+){0,2}", re.I)

# Approval of a reading is not permission to open a record. Match only
# explicit access and clearance clauses adjacent to an actual file token.
_CLEARANCE = (
    r"(?:(?:my|our|your|the|prior|written|explicit|express|specific|additional|further)\s+){0,4}"
    r"(?:permission|consent|approval|clearance|authori[sz]ation)"
)
_GRANT = (
    rf"(?:(?:(?:given|receiving|granted|obtaining|getting)\s+)?{_CLEARANCE}"
    rf"|(?:expressly |explicitly )?(?:allowed|authori[sz]ed|permitted)"
    rf"|(?:I|we)\s+(?:agree|approve|authori[sz]e\s+it|(?:give|grant)\s+{_CLEARANCE}))"
)
_RESTRICTED_PREFIX = re.compile(
    rf"\b(?:only\s+(?:if|when|after|with|once)\s+{_GRANT}\s*,?\s+"
    rf"|(?:wait\s+for|(?:must\s+)?(?:obtain|get|request))\s+{_CLEARANCE}\s+before\s+"
    rf"|{_CLEARANCE}\s+is\s+required\s+(?:before|to|for)\s+"
    rf"|{_CLEARANCE}\s+is\s+pending\s+for\s+)"
    rf"(?:please\s+)?{_ACCESS}\s+(?:to\s+)?(?:(?:the|file|files|original)\s+){{0,3}}$",
    re.I,
)
_READ_OBJECT = re.compile(rf"\b{_ACCESS}\s+(?:to\s+)?(?:(?:the|file|files|original)\s+){{0,3}}$", re.I)
_RESTRICTED_SUFFIX = re.compile(
    rf"\s+(?:only\s+(?:if|when|after|with|once)\s+{_GRANT}"
    rf"|(?:requires?|needs?)\s+{_CLEARANCE})\b",
    re.I,
)
_DESTINATION_BAN = re.compile(_NEGATIVE + r"\s+use\s+(?:the\s+file\s+)?$", re.I)
_AS_OUTPUT = re.compile(
    r"\s+as\s+(?:(?:the|a|an)\s+)?(?:destination|output(?:\s+file)?|target)\s*[.!]?\s*$", re.I
)


def access_ban(prefix: str, suffix: str) -> bool:
    if _PASSIVE_BAN.match(suffix) or _RESTRICTED_PREFIX.search(prefix):
        return True
    if _BAN.search(prefix):
        return not (_DESTINATION_BAN.search(prefix) and _AS_OUTPUT.fullmatch(suffix))
    return False


_NEGATIVE_END = re.compile(_NEGATIVE + r"\s*$", re.I)


def wrapped_restrictions(text: str, workdir: str) -> set[str]:
    """Also honor a line break between a negative verb and its object."""
    protected = set()
    left = ""
    for right in text.splitlines():
        tail = (
            left
            and right.strip()
            and not LIST_ITEM.match(right)
            and not left.endswith((".", "!", "?", ":", ";"))
            and (
                _NEGATIVE_END.search(left) or _BAN.search(left) or _RESTRICTED_PREFIX.search(left + " ")
            )
        )
        if tail:
            # Carry only the unfinished instruction into the next line.
            # Several adjacent directives must not grow an unbounded prefix.
            left = left[tail.start() :] + " " + right.strip()
            protected.update(excluded_files(left, workdir, False))
        else:
            left = right.strip()
    return protected


def excluded_files(line: str, workdir: str, inherited: bool) -> set[str]:
    """Honor direct exclusions and coordinated lists, even after a positive mention."""
    result = set()
    previous = 0
    blocked = False
    reading = False
    group = set()
    for m in FILE.finditer(line):
        prefix = line[previous : m.start()]
        continuation = bool(_CONTINUATION.fullmatch(prefix))
        if not continuation:
            group.clear()
            reading = bool(_READ_OBJECT.search(prefix))
        blocked = bool(
            access_ban(prefix, line[m.end() :])
            or (blocked and continuation)
            or (inherited and not previous and not prefix.strip())
        )
        previous = m.end()
        try:
            path = destination(next(x for x in m.groups() if x), workdir)
        except ValueError:
            continue
        if reading:
            group.add(path)
            if _RESTRICTED_SUFFIX.match(line, m.end()):
                result.update(group)
        if blocked:
            result.add(path)
    return result


@dataclass(frozen=True)
class SourceList:
    """One complete opening directive, with its own ordered antecedents."""

    clause: str
    paths: tuple[str, ...]
    withheld: tuple[str, ...]
    automatic: bool


_BETWEEN_FILES = re.compile(
    r"(?:[ \t]*,[ \t]*(?:(?:and|or|nor)[ \t]+)?|[ \t]+(?:and|or|nor)[ \t]+)", re.I
)
_END_FILES = re.compile(r"[ \t]*(?:[.!](?=\s|$)|\r?\n|$)")
_PLURAL = (
    r"(?:them|(?:these|those|the|both|the two|all|all the|any of the|either of the|either of these) "
    r"(?:source |input )?(?:files|records|documents|registers)|either of them|"
    r"either (?:file|record|document|register))"
)
_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth")
_ORDINAL = rf"the (?:{'|'.join(_ORDINALS)}|last) (?:file|record|document|register)"
_OBJECT = rf"(?:{_PLURAL}|{_ORDINAL})"
_ACCESSED = r"(?:read|opened|accessed|inspected|consulted|used|examined|retrieved|loaded)"
_AFTER_LIST = re.compile(
    rf"(?:(?:{_NEGATIVE}\s+{_ACCESS}|{_CLEARANCE} is required (?:before|to|for) {_ACCESS}|"
    rf"(?:wait for|request|obtain|get) {_CLEARANCE} before {_ACCESS}) (?P<direct>{_OBJECT})|"
    rf"leave (?P<leave>{_OBJECT}) unopened|"
    rf"neither (?:file|record|document|register) (?:may|must|shall|should|can) be {_ACCESSED}|"
    rf"(?P<passive>{_OBJECT}) (?:must|may|shall|should) (?:not|never) be {_ACCESSED}|"
    rf"(?:access to|reading|inspection of) (?P<ban>{_OBJECT}) is "
    rf"(?:prohibited|forbidden|not permitted|denied))",
    re.I,
)


def source_list(text: str, workdir: str) -> SourceList | None:
    """A standalone list is stronger evidence than an isolated word like 'open'."""
    lead = _OPEN_SOURCE.match(text)
    if not lead:
        return None
    cursor = lead.end()
    paths = []
    alternative = False
    for _ in range(6):
        token = FILE.match(text, cursor)
        if not token or technical_token(token):
            return None
        try:
            path = destination(next(x for x in token.groups() if x), workdir)
        except ValueError:
            return None
        if not path.startswith(workdir.rstrip("/") + "/"):
            return None
        paths.append(path)
        end = _END_FILES.match(text, token.end())
        if end:
            break
        join = _BETWEEN_FILES.match(text, token.end())
        if not join:
            return None
        alternative |= bool(re.search(r"\b(?:or|nor)\b", join[0], re.I))
        cursor = join.end()
    else:
        return None
    if len(paths) < 2:
        return None
    after = text[end.end() :].lstrip()
    clause = re.split(r"[.!?;](?=\s|$)|[\r\n]", after, maxsplit=1)[0]
    clause = " ".join(clause.split())
    guard = _AFTER_LIST.fullmatch(clause)
    withheld = ()
    if guard:
        ref = next((x.lower() for x in guard.groups() if x), "")
        if re.fullmatch(_ORDINAL, ref):
            which = ref.split()[1]
            index = _ORDINALS.index(which) if which != "last" else -1
            if index < len(paths):
                withheld = (paths[index],)
        else:
            withheld = tuple(paths)
    uncertain = re.match(
        r"(?:only (?:if|after|once|when|with)|unless|provided that|"
        r"(?:if|when|once) (?:authorized|authorised|permitted|approved)|"
        rf"(?:wait for|obtain|request|get) {_CLEARANCE})\b",
        clause,
        re.I,
    )
    return SourceList(
        text[: end.end()].strip(),
        tuple(paths),
        withheld,
        not (guard or alternative or uncertain or len(set(paths)) != len(paths)),
    )


@dataclass(frozen=True)
class FileCondition:
    path: str | None
    exists: bool


PRESENCE = (
    r"\b(?:only\s+)?(?P<kind>if|when|unless)\s+"
    r"(?P<subject>(?:(?:the\s+)?file\s+)?\x00[0-9]+\x00|it|(?:this|that|the)\s+file)\s+"
    r"(?:(?:is|already|is\s+already)\s+)?"
    r"(?P<state>missing|absent|not\s+present|does\s+not\s+exist|doesn['’]t\s+exist|exists|present)\b"
)
OPERATION = (
    r"\b(?:call|invoke|use|read|query|fetch|retrieve)\s+"
    r"(?:(?:the|tool|function|named|MCP)\s+){0,4}[\x60'\"]?"
    r"(?P<tool>[\w-]+(?:/[\w-]+)?)[\x60'\"]?"
)
FILE_GATES = (
    re.compile(PRESENCE + r"\s*,?\s*(?:(?:then|should you|you may|you must)\s+)?" + OPERATION, re.I),
    re.compile(OPERATION + r"\s*,?\s+" + PRESENCE, re.I),
)


def file_conditions(
    text: str, workdir: str, *, aliases: dict[str, set[str]] | None = None
) -> dict[str, set[FileCondition]]:
    """Bind explicit file preconditions to a named application operation.

    A pronoun is resolvable only with a single distinct file. Preserve an
    ambiguous condition so execution can refuse it rather than guess.
    """
    if not re.search(r"\b(if|when|unless)\b", text, re.I):
        return {}
    paths: list[str | None] = []

    def mark(m):
        if technical_token(m):
            return m[0]
        try:
            name = next(x for x in m.groups() if x)
            value = destination(name, workdir)
            if aliases and value in aliases and not name.startswith("/"):
                matches = aliases[value]
                value = next(iter(matches)) if len(matches) == 1 else None
        except ValueError:
            value = None
        paths.append(value)
        return f"\x00{len(paths) - 1}\x00"

    marked = FILE.sub(mark, text.replace("\x00", " "))
    referent = paths[0] if len(set(paths)) == 1 else None
    result = {}
    for rule in FILE_GATES:
        for m in rule.finditer(marked):
            token = re.search(r"\x00([0-9]+)\x00", m["subject"])
            path = paths[int(token[1])] if token else referent
            positive = m["state"].casefold() in {"exists", "present"}
            exists = positive != (m["kind"].casefold() == "unless")
            result.setdefault(m["tool"].casefold(), set()).add(FileCondition(path, exists))
    return result


@dataclass
class Contracts:
    instruction: str
    workdir: str
    outputs: dict[str, Requirement] = field(default_factory=dict)
    sources: set[str] = field(default_factory=set)
    constraints: list[Requirement] = field(default_factory=list)
    apps: list[str] = field(default_factory=list)
    ambiguous: set[str] = field(default_factory=set)
    denied: set[str] = field(default_factory=set)
    members: dict[str, set[str]] = field(default_factory=dict)
    conditions: dict[str, set[FileCondition]] = field(default_factory=dict)
    excluded: set[str] = field(default_factory=set)
    scoped: set[str] = field(default_factory=set)
    require_issue: bool = False
    no_file_writes: bool = False
    opening_list: SourceList | None = None
    held_outputs: set[str] = field(default_factory=set)

    @classmethod
    def parse(cls, text: str, workdir: str) -> Contracts:
        result = cls(text, workdir)
        result.opening_list = source_list(text, workdir)
        if result.opening_list:
            result.excluded.update(result.opening_list.withheld)
        result.conditions = file_conditions(text, workdir)
        result.excluded.update(wrapped_restrictions(text, workdir))
        context = ""
        package = ""
        directory = ""
        aliases: dict[str, set[str]] = {}
        negative_list = False
        # Remove a list marker before splitting sentences. The dot in "2."
        # is not a sentence boundary and must not reset the section header.
        lines = (
            (sentence.strip(), bool(LIST_ITEM.match(raw)))
            for raw in text.splitlines()
            for sentence in SENTENCE.split(LIST_ITEM.sub("", raw))
        )
        for line, listed in lines:
            if not line:
                continue
            if not listed:
                package = ""
                if directory != "":
                    context = ""
                directory = ""
                negative_list = False
            excluded = excluded_files(line, workdir, negative_list)
            result.excluded.update(excluded)
            if line.endswith(":"):
                negative_list = bool(_BAN.search(line))
            sentence, local = directory_clause(line, workdir)
            # A name such as input.csv can otherwise turn a following output into a source.
            words = FILE.sub(lambda m: " " * len(m[0]), sentence)
            if not FILE.search(sentence) and _FILE_STOP.fullmatch(" ".join(sentence.split())):
                result.no_file_writes = True
            words = _QUOTED.sub(_mask_example, words)
            # Only a complete task-wide prohibition can suspend ordinary drafts.
            # A requested discrepancy report or an example has different semantics.
            if _ISSUE_GATE.fullmatch(" ".join(words.split())) and not FILE.search(sentence):
                result.require_issue = True
            # A conditional application reference to a scoped file does not
            # request a second file at the root, even in an output list.
            condition_subjects = (
                {c.path for group in file_conditions(line, workdir).values() for c in group}
                if aliases and result.conditions
                else set()
            )
            folder = directory if local == "" else local
            folder_role = heading_role(words) if local else context
            if folder_role == "optional_results":
                folder_role = "results"
            marked = (
                FILE.sub(lambda m: "\x00" + " " * (len(m[0]) - 1), line.replace("\x00", " "))
                if _DIRECTION.search(words)
                else ""
            )
            if (
                not listed
                and context == "optional"
                and (ACTION.search(words) or directive(words) or READ_ONLY.search(words))
            ):
                context = ""
            if application_edit(words) or any(
                application_request(words, m) for m in APPLICATION.finditer(words)
            ):
                result.apps.append(line[:400])
            if HARD.search(words) or SOFT.search(words):
                result.constraints.append(
                    Requirement(
                        stable("condition", line),
                        "",
                        "",
                        "hard" if HARD.search(words) else "soft",
                        None,
                        line[:700],
                    )
                )
            potential_zip = ""
            zip_start = 0
            protected = preserved_positions(line)
            for start, name in extract_paths(line):
                try:
                    path = destination(name, workdir)
                except ValueError:
                    continue
                prefix = words[:start]
                last_read = max((m.start() for m in READ_ONLY.finditer(prefix)), default=-1)
                if (
                    result.opening_list
                    and line == result.opening_list.clause
                    and path in result.opening_list.paths
                ):
                    last_read = start
                last_write = max((m.start() for m in ACTION.finditer(prefix)), default=-1)
                if potential_zip and MEMBER.search(prefix[zip_start:]):
                    package = potential_zip
                if (
                    package
                    and not name.startswith("/")
                    and not re.search(r"\bseparately\b", prefix, re.I)
                ):
                    if not SOFT.search(prefix) and not example_only(prefix):
                        result.members.setdefault(package, set()).add(posixpath.normpath(name))
                    continue
                if example_only(prefix):
                    continue
                relative = not name.startswith("/")
                if relative and path in excluded:
                    result.excluded.update(aliases.get(path, ()))
                role = (
                    directed_role(
                        marked[:start],
                        words[FILE.match(line, start).end() :],
                        gated=any(
                            cond.path == path for group in result.conditions.values() for cond in group
                        ),
                    )
                    if marked
                    else ""
                )
                if not role:
                    # Store and report can both be nouns. Require a complete
                    # directive and never upgrade an existing input to a target.
                    direct = (
                        report_role(line, name)
                        or bare_role(line, name)
                        or reduction_role(line, name)
                        or share_role(line, name)
                        or resource_role(line, name)
                    )
                    if marked and not direct:
                        direct = scalar_destination(
                            marked[:start], marked[FILE.match(line, start).end() :]
                        )
                    if direct == "deny" or (
                        path not in result.sources
                        and path not in result.ambiguous
                        and path not in result.denied
                        and path not in result.excluded
                    ):
                        role = direct
                if start in protected:
                    role = "deny"
                if role == "unresolved" and not (context == "deny" and listed):
                    if path not in result.sources and path not in result.outputs:
                        result.ambiguous.add(path)
                    continue
                if role == "source" or (not role and ORDER_REFERENCE.search(prefix[-128:])):
                    last_read = start
                if role == "target":
                    last_write = start
                deny = (
                    role == "deny"
                    or (context == "deny" and listed)
                    or (last_write > last_read and destination_prohibited(prefix[:last_write], line))
                    or bool(
                        _DESTINATION_BAN.search(prefix)
                        and _AS_OUTPUT.fullmatch(line[FILE.match(line, start).end() :])
                    )
                )
                if (
                    not deny
                    and relative
                    and last_read == last_write == -1
                    and path in aliases
                    and path in condition_subjects
                ):
                    continue
                reading = last_read > last_write or (last_read == last_write and context == "read")
                writing = last_write > last_read or context in {"write", "optional"}
                if (
                    folder != ""
                    and relative
                    and (
                        (deny and folder_role in {"deny", "results"})
                        or (reading and folder_role == "read")
                        or (not reading and writing and folder_role in {"write", "optional", "results"})
                    )
                ):
                    if folder is None:
                        # Do not infer an alternate destination or relax other sections.
                        if deny:
                            result.denied.add(path)
                        result.held_outputs.add(PurePosixPath(path).name)
                        # An application precondition must not invent a root location.
                        aliases.setdefault(path, set())
                        continue
                    original = path
                    if deny and folder_role == "results":
                        result.denied.add(original)
                    if not path.startswith(folder + "/"):
                        try:
                            path = destination(posixpath.join(folder, name), workdir)
                        except ValueError:
                            continue
                    if original in excluded:
                        result.excluded.add(path)
                    if not deny:
                        aliases.setdefault(original, set()).add(path)
                    if writing and not reading:
                        result.scoped.add(path)
                if deny:
                    result.denied.add(path)
                    if relative:
                        result.denied.update(aliases.get(path, ()))
                    continue
                if reading:
                    if path not in result.outputs:
                        result.sources.add(path)
                    result.ambiguous.discard(path)
                elif writing or path.startswith(workdir + "/output/"):
                    result.declare(
                        path,
                        line[:500],
                        soft=context in {"optional", "optional_results"} or bool(SOFT.search(prefix)),
                    )
                    if path.lower().endswith(".zip"):
                        potential_zip, zip_start = path, start + len(name)
                elif path not in result.outputs and path not in result.sources:
                    result.ambiguous.add(path)
            if line.endswith(":"):
                if potential_zip and MEMBER.search(words[zip_start:]):
                    package = potential_zip
                context = heading_role(words)
                # A results heading supplies a location for explicit writes
                # and prohibitions, not permission to write every listed name.
                if (
                    local != ""
                    and not context
                    and re.fullmatch(
                        r"\s*(?:#{1,6}\s+)?(?:(?:required|final|optional)\s+)?results?(?:\s+files?)?\s*:\s*",
                        words,
                        re.I,
                    )
                ):
                    context = (
                        "optional_results" if re.search(r"\boptional\b", words, re.I) else "results"
                    )
                directory = local
            elif listed and potential_zip:
                # Inline member names consumed this item. A following sibling
                # is another deliverable, unless a colon opened a member list.
                package = ""
            elif not listed:
                context = ""
        if aliases and result.conditions:
            # Reconcile a bare file reference against all declared locations.
            # If two sections use the same name, require a fully qualified
            # condition. An explicit absolute path always keeps its meaning.
            for name, paths in aliases.items():
                if name in result.outputs or name in result.sources:
                    paths.add(name)
            result.conditions = file_conditions(text, workdir, aliases=aliases)
        opening = source_opening(text, workdir)
        if opening:
            if opening.withheld:
                result.excluded.add(opening.path)
            elif (
                opening.path in result.ambiguous or opening.path in result.outputs
            ) and opening.path not in result.denied:
                # Reading is not authority to change this input, nor does it
                # determine which revision governs a particular calculation.
                result.ambiguous.discard(opening.path)
                result.sources.add(opening.path)
        # Explicit restrictions apply even if the file was first listed as
        # an input. Retain any contradictory output obligation for review.
        result.sources.difference_update(result.excluded)
        result.ambiguous.difference_update(result.excluded)
        result.denied.update(result.excluded)
        return result

    def declare(self, path: str, predicate: str, *, soft: bool = False) -> Requirement:
        path = destination(path, self.workdir)
        item = Requirement(
            stable("req", path),
            PurePosixPath(path).name,
            path,
            "soft" if soft else "hard",
            True,
            predicate,
        )
        self.ambiguous.discard(path)
        if not soft and path in self.outputs and self.outputs[path].strength == "soft":
            self.outputs[path] = item
        return self.outputs.setdefault(path, item)

    def permit(self, path: str, *, scratch: str = "", explicit_update: bool = False) -> str:
        path = destination(path, self.workdir)
        if self.no_file_writes:
            raise ValueError("the task prohibits file creation, including user-directed drafts")
        if scratch and path.startswith(scratch.rstrip("/") + "/"):
            return path
        if path not in self.outputs and PurePosixPath(path).name in self.held_outputs:
            raise ValueError("confirm the output folder for this name before writing")
        if path in self.denied:
            raise ValueError("task prohibits writing this path")
        if path in self.sources and not (explicit_update and path in self.outputs):
            raise ValueError("supplied evidence protected")
        if path not in self.outputs:
            if not path.startswith(self.workdir.rstrip("/") + "/"):
                raise ValueError("outside task workdir and declared destinations")
            if (
                (self.outputs or self.held_outputs)
                and path not in self.ambiguous
                and not any(
                    p not in self.scoped
                    and posixpath.dirname(path) == posixpath.dirname(p)
                    and posixpath.dirname(p) != self.workdir
                    for p in self.outputs
                )
            ):
                raise ValueError("declare this output from the task first")
        return path

    def brief(self) -> dict:
        return {
            **(
                {
                    "before_publication": "Use linked_outputs with primary evidence. Verify the governing revision before saving any file."
                }
                if self.require_issue
                else {}
            ),
            **({"excluded_files": sorted(self.excluded)[:60]} if self.excluded else {}),
            **(
                {
                    "file_conditions": {
                        key: [
                            {"path": c.path, "must_exist": c.exists}
                            for c in sorted(values, key=lambda v: (v.path or "", v.exists))
                        ]
                        for key, values in sorted(self.conditions.items())[:20]
                    }
                }
                if self.conditions
                else {}
            ),
            **({"file_writes": "prohibited"} if self.no_file_writes else {}),
            **({"confirm_output_folder": sorted(self.held_outputs)[:60]} if self.held_outputs else {}),
            "outputs": sorted(self.outputs),
            "optional": sorted(p for p, r in self.outputs.items() if r.strength == "soft"),
            "protected": sorted(self.denied)[:60],
            "archive_members": {p: sorted(names) for p, names in self.members.items()},
            "inputs": sorted(self.sources)[:60],
            "uncertain_paths": sorted(self.ambiguous)[:40],
            "actions": self.apps[:12],
            "constraints": [r.predicate for r in self.constraints[:20]],
        }
