"""Verify an explicitly ordered literal list against several primary records.

Keep the original order decision and each source independently. Nothing in this
module renders or approves a file, resolves authority, or chooses between rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from time import perf_counter

from .checks import State, compare
from .evidence import Deliverable, Graph, Source, stable
from .fields import TOKEN
from .io import sha
from .locations import TERM, Columns, LabelledLine, Locations
from .requirements import FILE, Contracts, destination

_ORDER = re.compile(
    r"(?:in )?(?:the )?(?P<reverse>reverse )?(?:(?:(?:stated|given|specified|listed) )?"
    r"(?:source|input|file|document) order|(?:stated|given|specified|listed) order|"
    r"order (?:given|listed|specified))",
    re.I,
)
_FIELD = re.compile(
    r"[,.; ]*(?:write|save|list|copy|export) (?:just |only )?(?:the )?"
    r"(?P<field>[\w-]+(?: [\w-]+){0,3}) (?:in|to|into|as)",
    re.I,
)
_ABBREVIATIONS = {"dept": "department", "ref": "reference", "qty": "quantity", "rev": "revision"}


def order(tail: str, paths: tuple[str, ...]) -> tuple[str, ...]:
    # A conjunction may join the order and line format. Both must still
    # consume the entire instruction, with no implicit fallback to sorting.
    terms = [
        p.strip().casefold()
        for p in re.split(r"[,.;!]|\s+and\s+(?=one per line\b|in\b)", tail, flags=re.I)
        if p.strip()
    ]
    if len(terms) != 2 or terms.count("one per line") != 1:
        return ()
    terms.remove("one per line")
    if match := _ORDER.fullmatch(terms[0]):
        return paths[::-1] if match["reverse"] else paths
    # Explicit named sequence. Never derive precedence from dates or sorting.
    items = re.split(r" (?:followed by|then) ", terms[0])
    if len(items) != len(paths):
        return ()
    by_name = {PurePosixPath(p).stem.casefold(): p for p in paths}
    if len(by_name) != len(paths):
        return ()
    chosen = []
    for item in items:
        stem = re.sub(r" (?:record|file|entry)$", "", item)
        if stem in {"northern", "southern", "eastern", "western"} and stem not in by_name:
            stem = stem.removesuffix("ern")
        if stem not in by_name:
            return ()
        chosen.append(by_name[stem])
    return tuple(chosen) if set(chosen) == set(paths) else ()


def canonical(heading: str):
    name = heading.casefold()
    return _ABBREVIATIONS.get(name, name)


@dataclass(frozen=True)
class Line:
    source: Source
    grid: Columns | LabelledLine
    selector: str
    subject: str
    field: str

    def matches(self, value):
        if isinstance(self.grid, LabelledLine):
            return (
                self.grid.identifier == self.subject
                and self.grid.field == self.field
                and self.grid.value == value
            )
        (row,) = self.grid.matches
        named = dict(zip(self.grid.headings, row, strict=True))
        return named[self.selector] == self.subject and named[self.field] == value


@dataclass(frozen=True)
class OrderedFields:
    instruction: str
    path: str
    records: tuple[Line, ...]
    graph: Graph
    node: str

    @property
    def versions(self):
        return {r.source.path: r.source.lineage for r in self.records}

    def in_scope(self, c: Contracts):
        return bool(
            self.instruction == c.instruction
            and c.sources == set(self.versions)
            and set(c.outputs) == {self.path}
            and not (c.ambiguous or c.denied or c.excluded or c.conditions or c.apps or c.members)
        )

    def verify(self, raw: bytes | None):
        started = perf_counter()
        ok = False
        if raw and len(raw) <= 4096:
            try:
                lines = raw.decode("utf-8").replace("\r\n", "\n").removesuffix("\n").split("\n")
                ok = len(lines) == len(self.records) and all(
                    r.matches(value) for r, value in zip(self.records, lines, strict=True)
                )
            except (ValueError, KeyError, UnicodeError):
                pass
        return compare(
            "ordered/" + self.path,
            ok,
            "exact ordered fields" if ok else "unmatched lines",
            "one literal value per named source in the requested order",
            start=started,
            outputs=(self.path,),
            evidence=tuple(r.source.id for r in self.records),
            reason="Read the named column on the matching record in each file. Preserve order and repeated values.",
        )

    def saved(self, raw):
        if self.verify(raw).state != State.PASS:
            raise ValueError("ordered field read-back failed")
        self.graph.put(replace(self.graph.nodes[self.node], version=sha(raw), read_back="PASS"))

    def reconcile(self, observations, confirmed):
        stale = [r for r in self.records if observations.get(r.source.path) != r.source.lineage]
        for record in stale:
            self.graph.invalidate(record.source.id)
        if not confirmed or stale:
            self.graph.stale.add(self.node)
        else:
            self.graph.confirm(self.node)


def select(grid, kind, subject, request):
    identities = {"id", "identifier"} if kind in {"id", "identifier"} else {kind}
    name = request.casefold()
    names = {name, re.sub(r" (?:codes?|labels?|entries|values?|numbers?|fields?)$", "", name)}
    alternatives = {canonical(n) for n in names}
    if isinstance(grid, LabelledLine):
        if (
            (grid.selector or "id") not in identities
            or grid.identifier != subject
            or canonical(grid.field) not in alternatives
        ):
            raise ValueError("text record does not identify the requested observation")
        return grid.selector, grid.field
    (selector,) = [s for s in grid.headings if s.casefold() in identities]
    (field,) = [s for s in grid.headings if canonical(s) in alternatives]
    (row,) = grid.matches
    value = row[grid.headings.index(field)]
    if (
        field == selector
        or row[grid.headings.index(selector)] != subject
        or row.count(subject) != 1
        or not isinstance(value, str)
        or not TOKEN.fullmatch(value)
    ):
        raise ValueError("literal field not unambiguous")
    return selector, field


def bind(c: Contracts, loc: Locations, clean) -> OrderedFields | None:
    opening = c.opening_list
    if (
        not opening
        or not opening.automatic
        or len(c.instruction) > 1800
        or len(c.outputs) != 1
        or not 2 <= len(opening.paths) <= 3
        or tuple(loc.versions) != opening.paths
        or len(loc.registers) != len(opening.paths)
        or loc.count != len(opening.paths)
        or not loc.output.lower().endswith(".txt")
        or clean(loc.packet) != loc.packet
    ):
        return None
    try:
        body = " ".join(c.instruction.lstrip().removeprefix(opening.clause).split())
        (out,) = FILE.finditer(body)
        (term,) = TERM.finditer(body[: out.start()])
        if not re.fullmatch(r"(?:for|locate|find|look up) (?:the )?", body[: term.start()], re.I):
            return None
        cmd = _FIELD.fullmatch(body[term.end() : out.start()].rstrip())
        order_paths = order(body[out.end() :], opening.paths)
        dest = destination(next(x for x in out.groups() if x), c.workdir)
        if (
            not cmd
            or not order_paths
            or dest != loc.output
            or c.permit(dest) != dest
            or c.outputs[dest].strength != "hard"
        ):
            return None
        kind = term[0].split()[0].rstrip(":=#").casefold()
        subject = term[1]
        field = cmd["field"]
        table = dict(loc.registers)
        records = []
        for path in order_paths:
            grid = table[path]
            selector, heading = select(grid, kind, subject, field)
            (source,) = [
                s for s in loc.graph.nodes.values() if isinstance(s, Source) and s.path == path
            ]
            if source.lineage != loc.versions[path]:
                return None
            records.append(Line(source, grid, selector, subject, heading))
        refs = tuple(r.source.id for r in records)
        node = stable("ordered", *refs, subject, field, dest)
        binding = OrderedFields(c.instruction, dest, tuple(records), loc.graph, node)
        if not binding.in_scope(c):
            return None
        loc.graph.put(Deliverable(node, dest, ".txt", tuple(r.field for r in records), refs))
        loc.graph.link(node, "satisfies", loc.graph.put(c.outputs[dest]))
        for ref in refs:
            loc.graph.link(ref, "written-to", node)
        return binding
    except (ValueError, KeyError, TypeError, IndexError):
        return None
