"""Compile a user-specified, unit-labelled table into an ordinary linked project.

The model supplies the engineering method. A small call surface is useful only
when the field names and output formats are explicit. Default to the full
worker whenever an input or a constraint cannot be represented safely.
"""

from __future__ import annotations

import ast
import asyncio
import csv
import io
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

import taskbridge

from .checks.sources import ACTIVE, TITLE_FIELDS, issue_ids, read_series, resolve
from .evidence import expression, key_name, unit
from .io import sha
from .requirements import Contracts, destination, extract_paths
from .upstream import tool

EXTENSIONS = {".txt", ".md", ".csv", ".tsv"}
ENTITY = {
    "id",
    "tag",
    "part",
    "member",
    "item",
    "code",
    "ref",
    "element",
    "asset",
    "component",
    "mark",
    "reference",
}
ATTRIBUTE = {
    "name",
    "field",
    "dimension",
    "measure",
    "attribute",
    "parameter",
    "property",
    "quantity",
    "metric",
    "axis",
    "type",
}
RECORD = re.compile(r"[\w][\w./-]{0,49}")
COLUMN = re.compile(r"([A-Za-z][A-Za-z0-9 _-]{0,39}?)\s*(?:\[([^\]]+)\]|\((.+)\))")
FILENAME = re.compile(
    r"\b(?:sheet|tab|worksheet)\s+(?:(?:must\s+be|is)\s+)?(?:named|called|titled)\s+['\"\x60]?([\w-]{1,31})(?![\w/\\-])",
    re.I,
)
DIRECT = re.compile(r"^\s*(?:please\s+)?(?:read|use|given|inputs?|sources?|refer to)\b", re.I)
BLOCK = re.compile(
    r"\b(?:never|avoid|without|do not|don't|must not|only if|unless)\s+(?:\w+\s+){0,3}(?:read|use|inspect|access|open|load|retrieve|consider|process|consult)\b",
    re.I,
)
SINGLE = re.compile(r"\b(?:one|a single|single|1)\s+(?:data\s+)?row\s+for\s+([\w./-]+)", re.I)
SHOW = tool(
    "show_tools",
    "Use the full set of project tools instead, including file reads, scripts, and detailed checks.",
    [],
)


def extension(path):
    return PurePosixPath(path).suffix.lower()


def positive_inputs(c: Contracts) -> bool:
    """Only prefetch from explicit, affirmative read lists. Unclear text stays manual."""
    if (
        not 1 <= len(c.sources) <= 6
        or c.ambiguous
        or c.denied
        or c.apps
        or c.conditions
        or c.members
        or c.outputs.keys() & c.sources
        or BLOCK.search(c.instruction)
        or len(c.instruction) > 12000
        or any(extension(p) not in EXTENSIONS for p in c.sources)
    ):
        return False
    confirmed = set()
    for line in re.split(r"(?:\n+|(?<=[.!?])\s+)", c.instruction):
        if not DIRECT.match(line) or re.search(
            r"\b(?:if|unless|after|before|until|except|ignore|only|when|exclude|without|not|avoid|instead|but|never)\b",
            line,
            re.I,
        ):
            continue
        for _, path in extract_paths(line):
            confirmed.add(destination(path, c.workdir))
    return c.sources <= confirmed


@dataclass
class Layout:
    headings: list[str]
    columns: dict[str, tuple[str, str]]
    record: str
    sheet: str


def describe(c: Contracts) -> Layout | None:
    kinds = [extension(p) for p in c.outputs]
    counts = re.sub(
        r"\b(?:two|2)\s+rows(?:\s+total)?[\s,(]+(?:including|with)\s+"
        r"(?:(?:one|the|a|1)\s+)?(?:headers?|headings?)\b",
        "one data row including a heading",
        c.instruction,
        flags=re.I,
    )
    if (
        not positive_inputs(c)
        or not 1 <= len(kinds) <= 3
        or any(r.strength != "hard" for r in c.outputs.values())
        or not set(kinds) <= EXTENSIONS | {".xlsx"}
        or sum(k in {".csv", ".tsv"} for k in kinds) != 1
        or sum(k in {".txt", ".md"} for k in kinds) > 1
        or kinds.count(".xlsx") > 1
        or re.search(
            r"\b(?:several|multiple|each|many|two|three|four|five|six|seven|eight|nine|ten|[2-9]|\d{2,})"
            r"\s+(?:data\s+)?rows?\b|\b(?:per|each)\s+(?:item|element|id|member)\b|\b(?:email|publish|upload)\b",
            counts,
            re.I,
        )
    ):
        return None
    sheet = ""
    if ".xlsx" in kinds:
        sheets = set(FILENAME.findall(c.instruction))
        if len(sheets) != 1:
            return None
        sheet = sheets.pop()
    delimiter = "," if ".csv" in kinds else "\t"
    choices = []
    for line in c.instruction.splitlines():
        if delimiter not in line or len(line) > 900:
            continue
        row = next(csv.reader([line.strip()], delimiter=delimiter, strict=True))
        if not 2 <= len(row) <= 13 or row[0].strip().casefold() not in ENTITY:
            continue
        columns = {}
        for heading in row[1:]:
            m = COLUMN.fullmatch(heading.strip())
            if not m:
                return None
            name = m[1].strip()
            key = key_name(re.sub(r"[ -]+", "_", name.lower()))
            if key in columns or key == "record" or re.fullmatch(r"v\d+", key):
                return None
            label = (m[2] or m[3]).strip()
            unit(label)
            if not label:
                return None
            columns[key] = (name, label)
        choices.append((row, columns))
    if len(choices) != 1:
        return None
    rows = {match.rstrip(".") for match in SINGLE.findall(c.instruction)}
    if len(rows) > 1 or any(not RECORD.fullmatch(x) for x in rows):
        return None
    return Layout(*choices[0], next(iter(rows), ""), sheet)


def selectors(path, raw):
    """Enumerate locators from the original labels, never a chosen numeric answer."""
    text = raw.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError("binary data")
    if extension(path) in {".txt", ".md"}:
        for line in text.splitlines():
            parts = re.split(r"[:=]", line, maxsplit=1)
            if len(parts) == 2 and parts[0].strip().casefold() not in TITLE_FIELDS:
                yield {"path": path, "field": parts[0].strip()}
        return
    reader = csv.DictReader(
        io.StringIO(text, newline=""), delimiter="\t" if extension(path) == ".tsv" else ",", strict=True
    )
    names = reader.fieldnames or []
    lower = {n.strip().casefold(): n for n in names}
    if (
        not 2 <= len(names) <= 32
        or len(names) != len(lower)
        or "" in lower
        or any(n.strip() != n for n in names)
    ):
        raise ValueError("ambiguous source header")
    keys = [n for k, n in lower.items() if k in ENTITY | ATTRIBUTE]
    measures = [n for k, n in lower.items() if k not in ENTITY | ATTRIBUTE | TITLE_FIELDS | {"unit"}]
    if not keys or not measures:
        raise ValueError("use explicit entity and field selectors")
    seen = set()
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("nonrectangular register")
        match = {k: row[k].strip() for k in keys}
        signature = tuple(sorted(match.items()))
        if signature not in seen:
            for field in measures:
                yield {
                    "path": path,
                    "field": field,
                    "match": match,
                    "unit_field": lower.get("unit", "unit"),
                }
            seen.add(signature)
    if not seen:
        raise ValueError("empty register")


def index(blocks):
    groups = {}
    cache = {}
    for path, raw in blocks.items():
        for loc in selectors(path, raw):
            readings = read_series(raw, loc, cache=cache)
            first = readings[0]
            locs, rows = groups.setdefault((first.field, first.entity), ([], []))
            locs.append(loc)
            rows.extend(readings)
            if len(groups) > 32 or len(rows) > 32 or len(locs) > 12:
                raise ValueError("large or ambiguous evidence set")
    return groups


@dataclass
class Form:
    layout: Layout
    instructions: str
    catalog: dict
    inputs: dict
    outputs: tuple[str, ...]
    versions: dict

    @property
    def schema(self):
        props = {}
        if not self.layout.record:
            props["record"] = {
                "type": "string",
                "description": "Exact ID for this row as stated by the task.",
            }
        for key, (name, label) in self.layout.columns.items():
            props[key] = {
                "type": "string",
                "description": f"Expression for {name} in {label}. Use variable names.",
            }
        return tool(
            "fill_table",
            "Calculate and save the requested table and related files. "
            "Use formulas with the listed variables. All units convert automatically.",
            list(props),
            **props,
        )

    def compile(self, args):
        row_id = self.layout.record or args.get("record", "")
        if not RECORD.fullmatch(row_id) or not re.search(
            r"(?<![\w-])" + re.escape(row_id) + r"(?![\w-])", self.instructions
        ):
            raise ValueError("use an exact ID stated by the task")
        used = set()
        calculations = []
        cells = [row_id]
        lines = [self.layout.headings[0].strip() + " = " + row_id]
        for key, (name, label) in self.layout.columns.items():
            formula = args[key].strip()
            tree, deps = expression(formula)
            if not deps or set(deps) - self.inputs.keys() - self.layout.columns.keys():
                raise ValueError("use only the listed source variables and calculated columns")
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and (
                    type(node.value) not in (float, int) or not 0 < node.value < 100
                ):
                    raise ValueError(
                        "use named inputs and small dimensionless factors only. Units convert automatically"
                    )
            used.update(self.inputs.keys() & set(deps))
            calculations.append(dict(key=key, unit=label, expression=formula))
            cells.append("{{" + key + "}}")
            lines.append(name + " = " + cells[-1] + " " + label)
        if not used:
            raise ValueError("include a primary source variable")
        for k in sorted(used):
            item = self.catalog[k]
            ids = {v for col, v in item["match"].items() if col.casefold() in ENTITY}
            if ids and row_id not in ids:
                raise ValueError("source record and output ID disagree")
            if item["issues"]:
                lines.append(item["field"] + " revision = {{" + k + ":revision}}")
        outputs = []
        for path in self.outputs:
            if extension(path) in {".txt", ".md"}:
                outputs.append(dict(path=path, text="\n".join(lines) + "\n"))
            else:
                record = dict(path=path, rows=[self.layout.headings, cells])
                if extension(path) == ".xlsx":
                    record["sheet"] = self.layout.sheet
                outputs.append(record)
        return dict(
            inputs=[self.inputs[k] for k in sorted(used)], calculations=calculations, outputs=outputs
        )


def assemble(c, layout, blocks):
    catalog = {}
    inputs = {}
    for i, ((field, entity), (locs, rows)) in enumerate(sorted(index(blocks).items()), 1):
        if not re.fullmatch(r"[\w][\w. /()-]{0,63}", field):
            return None
        label = unit(rows[0].unit)[2]
        choice = resolve(rows, label)
        if choice.value is None:
            return None
        live = [r.source for r in rows if r.source.id in choice.proven]
        if re.search(r"\bapproved\b|\bapproval\b", c.instruction, re.I) and any(
            s.status not in ACTIVE for s in live
        ):
            return None
        issues = list(issue_ids(rows, choice.proven))
        if any(s.revision for s in live) and not issues:
            return None
        key = f"v{i}"
        inputs[key] = dict(
            key=key, value=str(choice.value), unit=label, sources=locs, frame=live[0].frame
        )
        catalog[key] = dict(
            field=field,
            match=dict(entity),
            value=str(choice.value),
            unit=label,
            issues=issues,
            files=sorted({s.path for s in live}),
        )
    if not inputs or len(json.dumps(catalog)) > 5400:
        return None
    return Form(
        layout,
        c.instruction,
        catalog,
        inputs,
        tuple(c.outputs),
        {p: sha(raw) for p, raw in blocks.items()},
    )


async def prepare(io, budget):
    if budget.left - budget.reserve < 5:
        return None
    try:
        layout = describe(io.contracts)
        if not layout:
            return None
        blocks = {}
        for path in sorted(io.contracts.sources):
            if budget.left - budget.reserve < 4 or path in io.written:
                return None
            raw = await io.read(path)
            if not raw or len(raw) > 64_000:
                return None
            blocks[path] = raw
        return await asyncio.to_thread(assemble, io.contracts, layout, blocks)
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        ArithmeticError,
        csv.Error,
        taskbridge.TaskError,
    ):
        return None
