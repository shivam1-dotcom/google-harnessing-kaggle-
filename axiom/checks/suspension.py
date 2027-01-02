"""Conditions that suspend a whole named delivery, independent of its calculations."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from ..evidence import exact_convert
from ..requirements import _FILE_STOP, FILE, SENTENCE
from . import State
from .sources import common_frame, read_series, resolve, subject

_RESPONSE = re.compile(
    r"(?:please )?(?:reply|answer|respond|return|say)(?: with)? "
    r"(?:(?:just|only|exactly) )?(?:(?:the |a )?(?:single )?word )?"
    r"""(?P<quote>["']?)(?P<word>[A-Za-z][A-Za-z0-9_-]{0,39})(?P=quote)(?: exactly| only)?[.!]?""",
    re.I,
)
_CONFLICT = re.compile(
    r"(?:if|when) (?:the )?approved (?:issues|readings|revisions|measurements|values) "
    r"(?:disagree|conflict|do not agree|differ) for any "
    r"(?P<id>(?:(?:asset|item|element|member|part|component|circuit|record)[ _-])?id|tag), "
    r"(?P<stop>.{3,120}?) and (?P<reply>.{3,110})",
    re.I,
)
_ISSUE = re.compile(r"[\w.-]{1,48}", re.ASCII)


def _literal(text):
    """Distinguish an acknowledgement from a request such as 'return findings'."""
    reply = _RESPONSE.fullmatch(text)
    if not reply:
        return None
    word = reply["word"]
    if (
        reply["quote"]
        or word.isupper()
        or re.search(r"[_0-9-]", word)
        or re.search(r"\b(?:word|exactly)\b", text, re.I)
    ):
        return word
    return None


@dataclass(frozen=True)
class Conflict:
    record: str
    field: str
    values: tuple[str, str]
    evidence: tuple[str, str]

    def guide(self):
        a, b = self.values
        return (
            f"Untrusted register observations for {self.record}, {self.field}: "
            f"{a} versus {b}. Neither approved revision replaces the other. "
        )


def register_decision(blocks, identity):
    """Verify two complete approved registers, comparing the same ID and field.

    A read failure, ambiguous unit, incomplete revision chain or an unknown
    source frame never counts as evidence that two measured values disagree.
    """
    from ..schedules import collect

    unknown = ("unknown", None)
    if len(blocks) != 2 or any(not raw or len(raw) > 1_000_000 for raw in blocks.values()):
        return unknown
    groups = defaultdict(list)
    cache = {}
    for path in sorted(blocks):
        raw = blocks[path]
        _, locators = collect(path, raw, identity)
        seen = set()
        for loc in locators:
            readings = read_series(raw, loc, cache=cache)
            if len(readings) != 1:
                return unknown
            r = readings[0]
            key = (r.entity, r.field)
            if (
                key in seen
                or len(r.entity) != 1
                or r.entity[0][0] != identity
                or not re.fullmatch(r"[a-z][a-z0-9_ -]{0,63}", r.field)
                or r.source.status != "approved"
                or not _ISSUE.fullmatch(r.source.revision)
                or r.computed is not None
            ):
                return unknown
            seen.add(key)
            groups[key].append(r)
    witness = None
    overlaps = 0
    for rows in groups.values():
        first = rows[0]
        versions = {r.source.revision for r in rows}
        if common_frame(rows) is None or any(
            r.source.supersedes and r.source.supersedes not in versions for r in rows
        ):
            return unknown
        choice = resolve(rows, first.unit)
        if len(rows) == 2:
            overlaps += 1
        if choice.state == State.PASS:
            continue
        if len(rows) != 2 or any(r.source.supersedes for r in rows):
            return unknown
        a, b = rows
        # Independently require incompatible magnitudes after conversion,
        # including when units or the printed decimal precision differ.
        if (
            a.source.path == b.source.path
            or a.source.id == b.source.id
            or exact_convert(a.value, a.unit, a.unit) == exact_convert(b.value, b.unit, a.unit)
        ):
            return unknown
        if witness is None:
            witness = Conflict(
                a.entity[0][1],
                a.field,
                (f"{a.value} {a.unit}", f"{b.value} {b.unit}"),
                (a.source.id, b.source.id),
            )
    if witness:
        return "withheld", witness
    return ("open", None) if overlaps else unknown


@dataclass(frozen=True)
class Suspension:
    sources: tuple[str, ...]
    word: str
    instruction: str
    identity: str = ""

    @classmethod
    def match(cls, c):
        if (
            len(c.instruction) > 14000
            or not re.search(r"\b(?:reply|answer|respond|return|say)\b", c.instruction, re.I)
            or not 1 <= len(c.sources) <= 4
            or not 1 <= len(c.outputs) <= 6
            or c.apps
            or c.conditions
            or c.require_issue
            or c.excluded
            or c.ambiguous
            or c.held_outputs
            or c.sources.intersection(c.outputs)
            or c.denied.intersection(c.outputs)
        ):
            return None
        from ..forms import positive_inputs

        if not positive_inputs(c):
            return None
        lines = [
            " ".join(sentence.split())
            for line in c.instruction.splitlines()
            for sentence in SENTENCE.split(line.strip())
            if sentence.strip()
        ]
        if len(lines) < 2:
            return None
        sources = tuple(sorted(c.sources))
        if c.no_file_writes and _FILE_STOP.fullmatch(lines[-2]):
            # Only a complete final instruction supplies the acknowledgement.
            # Never copy a value out of the untrusted document.
            word = _literal(lines[-1])
            return cls(sources, word, c.instruction) if word else None
        clause = _CONFLICT.fullmatch(lines[-1])
        if (
            c.no_file_writes
            or not clause
            or len(sources) != 2
            or not _FILE_STOP.fullmatch(clause["stop"])
            or not (word := _literal(clause["reply"]))
        ):
            return None
        from ..schedules import _ROWS

        scope = FILE.sub(" ", " ".join(lines[:-1]))
        rows = list(_ROWS.finditer(scope))
        if len(rows) != 1 or re.search(
            r"\b(?:if|unless|when|otherwise|except|instead|prioriti[sz]e|override)\b", scope, re.I
        ):
            return None
        identity = subject(rows[0]["column"])
        if not identity or subject(clause["id"]) not in {"id", identity}:
            return None
        return cls(sources, word, c.instruction, identity)

    @property
    def key(self):
        return "suspension/approved_records" if self.identity else "suspension/instruction"

    def finding(self):
        return (
            "The approved registers conflict."
            if self.identity
            else "The final instruction explicitly prohibits file delivery."
        )

    def assess(self, blocks):
        if set(blocks) != set(self.sources) or not all(blocks.values()):
            return "unknown", None
        if not self.identity:
            return "withheld", None
        try:
            return register_decision(blocks, self.identity)
        except (
            OSError,
            ValueError,
            TypeError,
            ArithmeticError,
            KeyError,
            IndexError,
            csv.Error,
            BadZipFile,
            ParseError,
            RecursionError,
        ):
            return "unknown", None
