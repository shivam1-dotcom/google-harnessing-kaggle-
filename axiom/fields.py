"""A narrow, optional single-column projection onto a new text file.

Record location remains separate from deciding what a record means. Filtered
requests, authority decisions, calculations, and uncertain layout need review.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from time import perf_counter

from .checks import Check, compare
from .evidence import Deliverable, Source, stable
from .locations import INSPECT, PAGE, SHEET, TERM, Columns, Locations
from .projection import Projection
from .requirements import FILE, Contracts, destination

# Restrict the shortcut to a literal, single-field request. In particular,
# do not discard qualifiers when reducing the task to a few tokens.
OUTPUT = re.compile(r"\b(?:write|save|copy|export|list|output)\s+", re.I)
TOKEN = re.compile(r"[\w][\w./:+-]{0,127}")
ORDER = re.compile(
    r"\bin (?:their |the )?(?:(?:source|input|original|file|record) order|"
    r"order (?:of|in) (?:the )?(?:source|records|rows|file|input))\b",
    re.I,
)
PREFIX = r"(?:(?:just|only|the|both|each|all|exact|literal|printed|original|matching)\s+){0,6}"
DESCRIPTOR = r"(?:\s+(?:code|letter|label|number|name|entry|value|field|identifier)s?)?"
LITERAL = (
    r"(?:\s+(?:alone|only|verbatim|exactly as (?:printed|shown|recorded)|including leading zeros))?"
)
OMIT = re.compile(
    r"no (?:other )?(?:header|heading|labels?|text|commentary)"
    r"(?:[, ]+(?:(?:and|or) )?(?:other )?(?:headers?|headings?|labels?|text|commentary)){0,5}"
    r"(?: in (?:the |that )?(?:file|output))?"
)
KEEP = re.compile(
    r"(?:keep|leave) (?:the )?(?:source|input|original|file)(?: file)? (?:unchanged|intact)"
)
PLAIN = re.compile(
    r"(?:and )?(?:with )?(?:nothing else|no other text|without (?:a )?(?:header|heading))"
)


def _instructions(tail, field, count):
    """Require unambiguous cardinality and ordering. Consume the entire suffix."""
    remarks = [p.strip(" ,") for p in re.split(r"[.;!]", tail.casefold()) if p.strip(" ,")]
    line = re.compile(
        rf"\bone(?: (?:{re.escape(field.casefold())}|value|record|entry|code|label))? per line\b"
    )
    layout = []
    for text in remarks:
        if any(p.fullmatch(text) for p in (KEEP, OMIT, PLAIN)):
            continue
        layout.append(text)
    ordering = " ".join(layout)
    ordered, orders = ORDER.subn(" ", ordering)
    rest, lines = line.subn(" ", ordered)
    return (
        orders <= 1
        and lines <= 1
        and (count == 1 or orders == lines == 1)
        and re.fullmatch(r"[\s,]*(?:and)?[\s,]*", rest) is not None
    )


def _names(body, tail, names, count):
    commands = list(OUTPUT.finditer(body))
    if len(commands) != 1:
        return []
    cmd = commands[0]
    intent = body[: cmd.start()].strip(" ,.;")
    request = body[cmd.end() :].strip()
    found = []
    for name in names:
        if not re.fullmatch(r"[\w-]+(?: [\w-]+){0,3}", name):
            continue
        ref = rf"(?:the )?(?:column |field )?['\"]?{re.escape(name)}['\"]?{DESCRIPTOR}"
        if not re.fullmatch(rf"{PREFIX}{ref}{LITERAL}\s+(?:to|in|into|as)", request, re.I):
            continue
        if re.search(r"\bboth\b", request, re.I) and count != 2:
            continue
        if intent:
            # A second reference to the same field may ask to identify all
            # alternatives. It may never be used to select a winning reading.
            phrase = r"(?:identify|find|extract|show|report) (?:the )?(?P<amount>both|two|all|each)? ?"
            phrase += rf"(?:(?:competing|conflicting|listed|matching|printed|different) )?{ref}"
            phrase += r"(?:[.;] (?:do not|never) (?:select|pick|choose) (?:a |the )?(?:winner|one|preferred (?:value|record)))?"
            match = re.fullmatch(phrase, intent, re.I)
            if not match or ((match["amount"] or "").lower() in {"both", "two"} and count != 2):
                continue
        if _instructions(tail, name, count):
            found.append(name)
    return found


def _meaning(c, loc, source, grid):
    text = " ".join(c.instruction.split())
    src, out = list(FILE.finditer(text))
    origin, target = [destination(next(v for v in m.groups() if v), c.workdir) for m in (src, out)]
    if (
        origin != source
        or target != loc.output
        or not target.lower().endswith(".txt")
        or c.permit(target) != target
        or c.outputs[target].strength != "hard"
        or not INSPECT.fullmatch(text[: src.start()].strip())
    ):
        return None
    (term,) = TERM.finditer(text)
    if not src.end() <= term.start() < out.start():
        return None
    lead = text[src.end() : term.start()]
    if source.lower().endswith(".xlsx"):
        # The sheet, its relation to the source, and the evidence packet
        # must agree. A different active worksheet is never a default.
        (sheet,) = SHEET.finditer(lead)
        if lead[: sheet.start()].strip(" ,;.").casefold() not in {"", "on", "in", "from"}:
            return None
        name = next(value for value in sheet.groups() if value)
        (register,) = json.loads(loc.packet)["sources"]
        if register["path"] != source or register.get("sheet") != name:
            return None
        lead = lead[sheet.end() :]
    elif SHEET.search(lead):
        return None
    else:
        lead = PAGE.sub("", lead)
    if not re.fullmatch(
        r"[ ,.;]*(?:for|find|locate|look up)(?: (?:the|asset|part|item))?[ ]*", lead, re.I
    ):
        return None
    kind = term[0].split()[0].rstrip(":=#").casefold()
    aliases = (
        {"id", "identifier", "serial", "serial number"} if kind in {"id", "identifier"} else {kind}
    )
    if kind == "serial":
        aliases.add("serial number")
    (identifier,) = [s for s in grid.headings if s.casefold() in aliases]
    key = term[1]
    body = text[term.end() : out.start()]
    names = _names(body, text[out.end() :], grid.headings, len(grid.matches))
    if len(names) != 1 or names[0] == identifier:
        return None
    return key, identifier, names[0]


@dataclass(frozen=True)
class FieldProjection(Projection):
    grid: Columns
    subject: str
    selector: str
    field: str

    def literal_request(self, c: Contracts, loc: Locations) -> bool:
        """Rebind a literal request without replacing the accepted evidence graph."""
        if (
            type(self) is not FieldProjection
            or loc.columns != self.grid
            or loc.output != self.path
            or loc.versions != {self.source: self.version}
            or loc.graph is not self.graph
            or c.excluded
            or c.denied
            or c.conditions
            or c.members
            or c.apps
            or c.ambiguous
        ):
            return False
        try:
            return _meaning(c, loc, self.source, self.grid) == (self.subject, self.selector, self.field)
        except (ValueError, TypeError, KeyError, IndexError):
            return False

    def render(self):
        return ("\n".join(row[0] for row in self.table) + "\n").encode()

    def verify(self, raw: bytes | None) -> Check:
        # Re-select from retained observations by heading, independent of the
        # positional proposed cells and the renderer. No trimming or reordering.
        start = perf_counter()
        good = False
        if raw and len(raw) <= 4096:
            try:
                lines = raw.decode("utf-8").replace("\r\n", "\n").removesuffix("\n").split("\n")
                records = [dict(zip(self.grid.headings, row, strict=True)) for row in self.grid.matches]
                good = (
                    bool(lines)
                    and len(lines) == len(records)
                    and all(
                        row[self.selector] == self.subject and row[self.field] == line
                        for row, line in zip(records, lines, strict=True)
                    )
                )
            except (UnicodeError, ValueError, KeyError):
                pass
        return compare(
            "field/" + self.path,
            good,
            "same source values" if good else "missing, changed or reordered lines",
            "exact named field in source order",
            start=start,
            outputs=(self.path,),
            evidence=self.graph.nodes[self.node].dependencies,
            reason="Compare each saved line to the named field of its original record.",
        )

    def preview(self):
        return json.dumps(
            dict(
                source=self.source,
                match={self.selector: self.subject},
                column=self.field,
                path=self.path,
                lines=[r[0] for r in self.table],
            ),
            ensure_ascii=False,
            separators=(",", ":"),
        )


def field_offer(c: Contracts, loc: Locations, clean) -> FieldProjection | None:
    """Bind an optional preview without mutating any project file."""
    if (
        not loc.columns
        or len(loc.versions) != 1
        or len(c.instruction) > 1800
        or c.excluded
        or c.denied
        or c.conditions
        or c.members
        or c.apps
        or clean(loc.packet) != loc.packet
    ):
        return None
    grid = loc.columns
    (source,) = loc.versions
    try:
        binding = _meaning(c, loc, source, grid)
        if binding is None:
            return None
        key, selector, field = binding
        i, j = grid.headings.index(selector), grid.headings.index(field)
        chosen = []
        for row in grid.matches:
            value = row[j]
            if (
                row[i] != key
                or row.count(key) != 1
                or not isinstance(value, str)
                or not TOKEN.fullmatch(value)
            ):
                return None
            chosen.append((value,))
        graph = loc.graph
        refs = tuple(k for k, v in graph.nodes.items() if isinstance(v, Source) and v.path == source)
        if len(refs) != len(chosen) or len(chosen) != loc.count:
            return None
        node = stable("field", source, key, field, loc.output)
        offer = FieldProjection(
            loc.output,
            source,
            loc.versions[source],
            "\n",
            tuple(chosen),
            graph,
            node,
            grid,
            key,
            selector,
            field,
        )
        display = offer.preview()
        if len((display + loc.packet).encode()) > 5400 or clean(display) != display:
            return None
        graph.put(Deliverable(node, loc.output, ".txt", (field,), refs))
        graph.link(node, "satisfies", graph.put(c.outputs[loc.output]))
        for k in refs:
            graph.link(k, "written-to", node)
        return offer
    except (ValueError, TypeError, KeyError, IndexError):
        # A failed fast path must leave the general reader and original evidence usable.
        return None
