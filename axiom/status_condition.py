"""File permissions conditional on the issue status of one named measurement.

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
from .checks.sources import ACTIVE, DRAFT, STALE
from .forms import extension, index, positive_inputs
from .io import sha
from .repair import Regression
from .requirements import _FILE_STOP, destination
from .scalar_syntax import PATH
from .upstream import tool

_OPEN = re.compile(rf"(?:please )?(?:read|use) ({PATH})", re.I)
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
        action = clause["action"]
        word = _LITERAL.search(action)
        stop = action[: word.start()] if word else action
        status = clause["status"].casefold()
        if status not in BLOCKS or not _FILE_STOP.fullmatch(stop):
            return None
        return cls(source, status, len(parts) == 4, word["word"] if word else "", c.instruction)

    def decide(self, raw):
        if not raw or len(raw) > 16000 or len(raw.splitlines()) > 80:
            return "unknown"
        # Compare a unique literal title with the title actually attached
        # to each measured quantity by the independent primary reader.
        labels = {}
        for line in raw.decode("utf-8-sig").splitlines():
            if not line.strip():
                continue
            pair = re.fullmatch(r"([A-Za-z][A-Za-z0-9_ -]{0,39})\s*[:=]\s*([^:=]+)", line.strip())
            if not pair or (key := pair[1].strip().casefold()) in labels:
                return "unknown"
            labels[key] = pair[2].strip().casefold()
        status = labels.get("status")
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
class StatusCondition:
    rule: Rule
    decision: str
    version: str | None
    prior: dict[str, str | None]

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
        expected = {"issue_status/" + self.rule.source}
        expected.update("status_preserved/" + path for path in self.prior)
        return (
            len(checks) == len(expected)
            and {c.key for c in checks} == expected
            and all(c.state == State.PASS for c in checks)
        )

    def guide(self):
        if self.confirmable:
            return (
                f"The recorded status is {self.rule.status}. This matches the file prohibition. "
                "Call confirm_no_change with empty arguments if you agree. "
                "If uncertain, inspect the source with read_file."
            )
        if self.decision == "withheld":
            return (
                "The source was read. Its status matches the condition prohibiting file writes. "
                "Leave the files untouched. Reply as instructed, respecting the exact format."
            )
        if self.blocked:
            return "The required issue status is uncertain. Preserve files and report the uncertainty."
        return "The source status permits further review. Verify the calculation before saving."

    async def current(self, io):
        try:
            raw = await io.read(self.rule.source, missing=True)
        except (OSError, ValueError, taskbridge.TaskError):
            return False
        return bool(
            self.version
            and self.version == sha(raw)
            and self.rule.instruction == io.contracts.instruction
            and io.contracts.sources == {self.rule.source}
        )

    async def permission(self, io):
        if self.blocked or not await self.current(io):
            raise Regression("the file status or its source version is unresolved")
        return {self.rule.source: self.version}

    async def check(self, io):
        valid = self.decision != "unknown" and await self.current(io)
        if self.blocked:
            valid = valid and not io.written and set(self.prior) == set(io.contracts.outputs)
        return result(
            "issue_status/" + self.rule.source,
            State.PASS if valid else State.UNKNOWN,
            self.decision if valid else "unresolved",
            "verified issue status",
            outputs=tuple(sorted(io.contracts.outputs)),
            evidence=(self.rule.source,),
            reason="The applicable permission depends on an unchanged source with a clear status.",
        )

    def preserved(self, path, raw):
        same = path in self.prior and self.prior[path] == sha(raw)
        return result(
            "status_preserved/" + path,
            State.PASS if same else State.UNKNOWN,
            "unchanged" if same else "missing baseline or changed",
            "unchanged",
            outputs=(path,),
            evidence=(self.rule.source,),
            reason="A withheld delivery must preserve every original file.",
        )


async def inspect_status(io):
    rule = Rule.match(io.contracts)
    if not rule:
        return None
    try:
        raw = await io.read(rule.source)
        decision = await asyncio.to_thread(rule.decide, raw)
        prior = {}
        if decision == "withheld":
            original = await io.read_set(sorted(io.contracts.outputs), missing=True)
            prior = {p: sha(v) for p, v in original.items()}
        return StatusCondition(rule, decision, sha(raw), prior)
    except (OSError, KeyError, ValueError, ArithmeticError, taskbridge.TaskError):
        return StatusCondition(rule, "unknown", None, {})
