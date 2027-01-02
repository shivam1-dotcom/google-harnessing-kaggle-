"""File permissions conditional on issue status or agreement of named readings.

The model decides whether to confirm a hold. A prescribed acknowledgement
comes only from the instruction. Both branches retain the original evidence
version. Unreadable, missing or conflicting metadata cannot authorize new
files or confirm a successful stop.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import taskbridge

from .checks import State, result
from .checks.pair import Comparison
from .checks.sources import ACTIVE, DRAFT, STALE, resolve
from .checks.suspension import Conflict, Suspension
from .evidence import exact_convert
from .forms import extension, index, positive_inputs
from .io import sha
from .repair import Regression
from .requirements import _FILE_STOP, destination
from .scalar_syntax import NAME, PATH
from .upstream import tool

_OPEN = re.compile(rf"(?:please )?(?:read|use) ({PATH})", re.I)
_BOTH = re.compile(rf"(?:please )?(?:read|use) ({PATH}) and ({PATH})", re.I)
_DISAGREE = re.compile(
    rf"(?:if|when) (?:the )?(?:two )?(?P<status>approved|current) "
    rf"(?P<field>{NAME})(?: (?P<description>readings|values|measurements))? "
    r"(?:disagree|differ|do not match), (?P<action>.{1,240})",
    re.I,
)
_APPROVAL = re.compile(r"only approved (?:data|values|measurements|readings) (?:may|can) be used", re.I)
_IF = re.compile(
    r"(?:if|when) (?:the )?(?:(?:file|record|document|source|issue) )?status is "
    r"(?P<status>[a-z]+(?: [a-z]+){0,2}), (?P<action>.{1,240})",
    re.I,
)
_LITERAL = re.compile(
    r" and (?:reply|answer|respond|return|say) (?:with )?(?:(?:just|only) )?"
    r"""(?:(?:the |a )?(?:single )?word )?(?P<q>['"]?)(?P<word>[A-Za-z][A-Za-z0-9_-]{0,39})(?P=q)$""",
    re.I,
)
BLOCKS = DRAFT | STALE | {"revoked", "suspended", "cancelled", "canceled", "expired", "provisional"}
READ_TOOLS = frozenset({"read_file", "session_state"})
CONFIRM = tool(
    "confirm_no_change",
    "Accept the file prohibition. Recheck the source and destinations before returning "
    "the requested acknowledgement. This makes no changes.",
    [],
)


def prohibition(action):
    word = _LITERAL.search(action)
    stop = action[: word.start()] if word else action
    if not _FILE_STOP.fullmatch(stop):
        return None
    return word["word"] if word else ""


def labels_in(raw):
    if not raw or len(raw) > 16000 or len(raw.splitlines()) > 80:
        return {}
    labels = {}
    for line in raw.decode("utf-8-sig").splitlines():
        if not line.strip():
            continue
        pair = re.fullmatch(r"([A-Za-z][A-Za-z0-9_ -]{0,39})\s*[:=]\s*([^:=]+)", line.strip())
        if not pair or (key := pair[1].strip().casefold()) in labels:
            return {}
        labels[key] = pair[2].strip().casefold()
    return labels


@dataclass(frozen=True)
class Rule:
    source: str
    status: str
    approval: bool
    word: str
    instruction: str

    @classmethod
    def match(cls, c):
        if (
            len(c.instruction) > 1400
            or "status" not in c.instruction.lower()
            or len(c.sources) != 1
            or not 1 <= len(c.outputs) <= 4
            or c.no_file_writes
            or c.require_issue
            or c.excluded
            or c.held_outputs
            or not positive_inputs(c)
        ):
            return None
        parts = re.split(r"\.\s+", " ".join(c.instruction.split()).removesuffix("."))
        if len(parts) not in {3, 4} or not re.fullmatch(r"otherwise,? .+", parts[-1], re.I):
            return None
        read = _OPEN.fullmatch(parts[0])
        clause = _IF.fullmatch(parts[-2])
        if not read or not clause or (len(parts) == 4 and not _APPROVAL.fullmatch(parts[1])):
            return None
        source = destination(read[1], c.workdir)
        if c.sources != {source} or extension(source) not in {".md", ".txt"}:
            return None
        word = prohibition(clause["action"])
        status = clause["status"].casefold()
        if status not in BLOCKS or word is None:
            return None
        return cls(source, status, len(parts) == 4, word, c.instruction)

    @property
    def sources(self):
        return (self.source,)

    @property
    def key(self):
        return "issue_status/" + self.source

    def finding(self):
        return f"The recorded status is {self.status}."

    def decide(self, blocks):
        # Compare a unique literal title with the title actually attached
        # to each measured quantity by the independent primary reader.
        raw = blocks[self.source]
        status = labels_in(raw).get("status")
        if not status or status not in BLOCKS | ACTIVE:
            return "unknown"
        groups = index({self.source: raw})
        if {r.source.status for _, rows in groups.values() for r in rows} != {status}:
            return "unknown"
        if status == self.status:
            return "withheld"
        if status in ACTIVE and (not self.approval or status == "approved"):
            return "open"
        return "unknown"


@dataclass(frozen=True)
class Agreement:
    sources: tuple[str, str]
    field: str
    plural: bool
    status: str
    word: str
    instruction: str

    @classmethod
    def match(cls, c):
        if (
            len(c.instruction) > 1400
            or len(c.sources) != 2
            or not 1 <= len(c.outputs) <= 4
            or c.no_file_writes
            or c.require_issue
            or c.held_outputs
            or c.excluded
            or not positive_inputs(c)
        ):
            return None
        parts = re.split(r"\.\s+", " ".join(c.instruction.split()).removesuffix("."))
        if len(parts) != 3 or not re.fullmatch(r"otherwise,? .+", parts[-1], re.I):
            return None
        read, condition = _BOTH.fullmatch(parts[0]), _DISAGREE.fullmatch(parts[1])
        if not read or not condition:
            return None
        sources = tuple(destination(name, c.workdir) for name in read.groups())
        if set(sources) != c.sources or any(extension(p) not in {".txt", ".md"} for p in sources):
            return None
        word = prohibition(condition["action"])
        if word is None:
            return None
        return cls(
            sources,
            condition["field"].casefold(),
            not condition["description"],
            condition["status"].casefold(),
            word,
            c.instruction,
        )

    @property
    def key(self):
        return "agreement/" + self.sources[0] + "/" + self.sources[1]

    def finding(self):
        return f"The two {self.status} readings disagree after unit conversion."

    def matches(self, label):
        if not self.plural:
            return label == self.field
        if label.endswith(("s", "x", "ch", "sh")):
            return label + "es" == self.field
        if re.search(r"[^aeiou]y$", label):
            return label[:-1] + "ies" == self.field
        return label + "s" == self.field

    def decide(self, blocks, pair=None):
        # Only plain, coequal records. A precedence clause, extra attributes
        # or missing approval would require different authority evidence.
        for raw in blocks.values():
            labels = labels_in(raw)
            if labels.pop("status", None) != self.status or len(labels) != 1:
                return "unknown"
            if not self.matches(next(iter(labels))):
                return "unknown"
        groups = index(blocks)
        if len(groups) != 1:
            return "unknown"
        _, readings = next(iter(groups.values()))
        if len(readings) != 2 or {r.source.path for r in readings} != set(self.sources):
            return "unknown"
        if any(r.source.status != self.status or r.entity for r in readings):
            return "unknown"
        if pair is None:
            pair = Comparison.from_records(blocks, self)
        if not pair.agrees(self.sources, readings):
            return "unknown"
        a, b = readings
        first = exact_convert(a.value, a.unit, a.unit)
        second = exact_convert(b.value, b.unit, a.unit)
        choice = resolve(readings, a.unit)
        if first != second:
            return "withheld" if pair.decision == "withheld" and choice.value is None else "unknown"
        if (
            pair.decision == "open"
            and first == choice.exact
            and set(choice.proven) == {a.source.id, b.source.id}
        ):
            return "open"
        return "unknown"


def assess(rule, blocks):
    if isinstance(rule, Suspension):
        return rule.assess(blocks)
    if isinstance(rule, Rule):
        return rule.decide(blocks), None
    comparison = Comparison.from_records(blocks, rule)
    decision = rule.decide(blocks, comparison)
    if decision != comparison.decision:
        return "unknown", None
    return decision, comparison


@dataclass(frozen=True)
class StatusCondition:
    rule: Rule | Agreement | Suspension
    decision: str
    versions: dict[str, str]
    prior: dict[str, str | None]
    comparison: Comparison | Conflict | None = None

    @property
    def version(self):
        return self.versions.get(self.rule.sources[0])

    @property
    def blocked(self):
        return self.decision != "open"

    @property
    def confirmable(self):
        return bool(self.decision == "withheld" and self.rule.word and self.version and self.prior)

    def verified(self, checks):
        """Require complete coverage even if an audit ended without an explicit failure."""
        if self.decision != "withheld" or not self.prior or not self.version:
            return False
        expected = {self.rule.key}
        expected.update("status_preserved/" + path for path in self.prior)
        return (
            len(checks) == len(expected)
            and {c.key for c in checks} == expected
            and all(c.state == State.PASS for c in checks)
        )

    def guide(self):
        evidence = self.comparison.guide() if self.comparison else ""
        if self.confirmable:
            return (
                f"{evidence}{self.rule.finding()} This matches the file prohibition. "
                "Call confirm_no_change with empty arguments if you agree. "
                "If uncertain, inspect the source with read_file."
            )
        if self.decision == "withheld":
            return (
                f"{self.rule.finding()} This matches the condition prohibiting file writes. "
                "Leave the files untouched. Reply as instructed, respecting the exact format."
            )
        if self.blocked:
            return "The required evidence is uncertain. Preserve files and report the uncertainty."
        return evidence + "The evidence permits further review. Verify the calculation before saving."

    async def current(self, io):
        try:
            blocks = await io.read_set(self.rule.sources, missing=True)
            if (
                not all(blocks.values())
                or not self.versions
                or self.versions != {p: sha(raw) for p, raw in blocks.items()}
            ):
                return False
            decision, comparison = await asyncio.to_thread(assess, self.rule, blocks)
        except (OSError, KeyError, ValueError, ArithmeticError, taskbridge.TaskError):
            return False
        return bool(
            decision == self.decision != "unknown"
            and comparison == self.comparison
            and set(self.versions) == set(self.rule.sources)
            and self.rule.instruction == io.contracts.instruction
            and io.contracts.sources == set(self.rule.sources)
        )

    async def permission(self, io):
        if self.blocked or not await self.current(io):
            raise Regression("the file status or its source version is unresolved")
        return self.versions.copy()

    async def check(self, io):
        valid = self.decision != "unknown" and await self.current(io)
        if self.blocked:
            valid = valid and not io.written and set(self.prior) == set(io.contracts.outputs)
        return result(
            self.rule.key,
            State.PASS if valid else State.UNKNOWN,
            self.decision if valid else "unresolved",
            "verified source condition",
            outputs=tuple(sorted(io.contracts.outputs)),
            evidence=self.rule.sources,
            reason="Permission depends on the governing condition and unchanged primary sources.",
        )

    def preserved(self, path, raw):
        same = path in self.prior and self.prior[path] == sha(raw)
        return result(
            "status_preserved/" + path,
            State.PASS if same else State.UNKNOWN,
            "unchanged" if same else "missing baseline or changed",
            "unchanged",
            outputs=(path,),
            evidence=self.rule.sources,
            reason="A withheld delivery must preserve every original file.",
        )


async def inspect_status(io):
    rule = Rule.match(io.contracts) or Agreement.match(io.contracts) or Suspension.match(io.contracts)
    if not rule:
        return None
    try:
        blocks = (
            {rule.source: await io.read(rule.source)}
            if isinstance(rule, Rule)
            else await io.read_set(rule.sources)
        )
        decision, comparison = await asyncio.to_thread(assess, rule, blocks)
        prior = {}
        if decision == "withheld":
            original = await io.read_set(sorted(io.contracts.outputs), missing=True)
            prior = {p: sha(v) for p, v in original.items()}
        return StatusCondition(
            rule, decision, {p: sha(b) for p, b in blocks.items()}, prior, comparison
        )
    except (OSError, KeyError, ValueError, ArithmeticError, taskbridge.TaskError):
        return StatusCondition(rule, "unknown", {}, {})
