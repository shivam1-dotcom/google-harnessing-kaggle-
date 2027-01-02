"""Bind an explicitly labelled worksheet layout to one ordered result table."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, replace

from .evidence import unit
from .forms import COLUMN, extension, positive_inputs
from .worksheet import requested

HEADER = re.compile(
    r"(?:(?:the|exact)\s+)?(csv|tsv|table|excel|xlsx|sheet|worksheet|workbook|spreadsheet)\s+(?:column[s]?|headings?|headers?|header row)\s*[:.]?",
    re.I,
)
INSTRUCTION = re.compile(
    r"(?:please\s+)?(?:"
    r"(?:use|supply|write|enter|keep|use\s+editable)\s+(?:live\s+|excel\s+|cell\s+|spreadsheet\s+){0,2}formulas?"
    r"\s+(?:for|in)\s+(?:(?:the|all|every|each)\s+)?(?:calculated\s+|computed\s+)?(?:results?|outputs?|result\s+cells?|columns?)"
    r"|(?:calculate|derive|compute)\s+(?:the\s+|all\s+)?(?:results?|outputs?)\s+(?:with|using)\s+(?:excel\s+|live\s+|cell\s+){0,2}formulas?)"
    r"(?:\s+(?:using|from|referencing)\s+(?:the\s+)?(?:input\s+cells?|inputs?))?"
    r"(?:\s+(?:in|of|on|for)\s+(?:each|every|the same|that|its own)\s+row)?"
    r"(?:\s+(?:of|in|on)\s+(?:the\s+)?(?:workbook|worksheet|spreadsheet|sheet))?[.]?",
    re.I,
)
OTHER = re.compile(
    r"\b(?:approvals?|manually|manual|pending|defer|without|unless|static|hard[- ]?coded?|macros?|charts?|hidden|freeze|blank|cell\s+[A-Za-z]{1,3}\d+|sign[- ]?off|only|formats?|styled?|named\s+ranges?|color|colour|bold|template|different\s+(?:order|units?)|columns?\s+[A-Za-z]{1,3}\s*[:\-])\b",
    re.I,
)


def separate(c):
    """Recognize two distinct, explicitly labelled header lines and a live calculation request.

    No arbitrary substring is removed before the normal scope guards run. Each
    omitted line is either a validated column declaration or the entire directive.
    """
    if not requested(c.instruction):
        return c, ()
    kinds = [extension(p) for p in c.outputs]
    if (
        kinds.count(".xlsx") != 1
        or OTHER.search(c.instruction)
        or not positive_inputs(c, extensions={".csv", ".tsv", ".json", ".xlsx"})
    ):
        raise ValueError("a single unqualified worksheet is required")
    lines = [s.strip() for s in c.instruction.splitlines() if s.strip()]
    markers = [(i, m[1].lower()) for i, s in enumerate(lines) if (m := HEADER.fullmatch(s))]
    commands = [i for i, s in enumerate(lines) if INSTRUCTION.fullmatch(s)]
    if len(markers) != 2 or len(commands) != 1:
        raise ValueError("provide one complete header per file and one live formula directive")
    sep = "\t" if ".tsv" in kinds else ","
    roles = {}
    for i, name in markers:
        role = "table" if name in ("csv", "tsv", "table") else "sheet"
        if role in roles or i + 1 >= len(lines) or (name in ("csv", "tsv") and "." + name not in kinds):
            raise ValueError("ambiguous header scope")
        roles[role] = i
    j = roles["sheet"]
    if abs(roles["table"] - j) < 2 or len(lines[j + 1]) > 1100:
        raise ValueError("missing or oversized worksheet layout")
    fields = tuple(next(csv.reader([lines[j + 1]], delimiter=sep, strict=True)))
    table = next(csv.reader([lines[roles["table"] + 1]], delimiter=sep, strict=True))
    if len(table) < 2 or not fields or table[0] != fields[0] or not set(table) < set(fields):
        raise ValueError("the workbook must also contain every table column")
    if not 3 <= len(fields) <= 25 or any(not v or v.strip() != v for v in fields):
        raise ValueError("explicit unpadded worksheet headings required")
    if not all(COLUMN.fullmatch(name) for name in fields[1:]):
        raise ValueError("use a name and unit for every worksheet quantity")
    remaining = "\n".join(s for i, s in enumerate(lines) if i not in {commands[0], j, j + 1})
    return replace(c, instruction=remaining), fields


@dataclass(frozen=True)
class Columns:
    headers: tuple[str, ...]
    entries: tuple[tuple[str, str], ...]

    @classmethod
    def resolve(cls, head, headers):
        if not headers:
            return None
        if headers[0] != head.layout.headings[0]:
            raise ValueError("different ID columns")
        sources = {head.catalog[k]["field"].casefold(): alias for alias, k in head.symbols.items()}
        targets = dict(zip(head.layout.headings[1:], head.layout.columns, strict=True))
        if len(sources) != len(head.catalog) or len(targets) != len(head.layout.columns):
            raise ValueError("non-unique field")
        required = set(head.symbols) | set(head.layout.columns)
        entries = []
        for name in headers[1:]:
            if name in targets:
                entries.append((targets[name], ""))
                continue
            parts = COLUMN.fullmatch(name)
            if not parts or not (alias := sources.get(parts[1].strip().casefold())):
                raise ValueError("unresolved worksheet field")
            label = (parts[2] or parts[3]).strip()
            item = head.catalog[head.symbols[alias]]
            if not label or unit(item["unit"])[1] != unit(label)[1]:
                raise ValueError("worksheet field units disagree")
            entries.append((alias, label))
        if set(k for k, _ in entries) != required or len(entries) != len(required):
            raise ValueError("show every input and result exactly once")
        return cls(headers, tuple(entries))

    def row(self, form, results):
        data = [form.layout.record]
        for alias, label in self.entries:
            if label:
                data.append("{{" + form.symbols[alias] + ":as(" + label + ")}}")
            else:
                data.append("{{" + results[alias] + ":formula}}")
        return data
