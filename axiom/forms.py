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
from functools import cached_property
from pathlib import PurePosixPath

import taskbridge

from .cell_scope import directions, literal_only
from .checks import State, result
from .checks.continuity import bind_continuity
from .checks.disagreement import contradicts
from .checks.point_load import bind_point
from .checks.ramps import bind_ramps
from .checks.relations import ASSUMPTION, BeamResult, rectangle, simple_supports
from .checks.sources import ACTIVE, SUBJECTS, TITLE_FIELDS, issue_ids, read_series, resolve, subject
from .checks.steady import bind_steady
from .evidence import Deliverable, Graph, exact_convert, expression, key_name, stable, unit
from .io import sha
from .render import display
from .requirements import (
    EXAMPLE,
    FILE,
    ORDER_REFERENCE,
    Contracts,
    destination,
    extract_paths,
    physical_scope,
    prohibited,
)
from .symbols import bind, choices, symbols
from .upstream import tool
from .worksheet import requested as wants_formulas

EXTENSIONS = {".txt", ".md", ".csv", ".tsv"}
ENTITY = SUBJECTS | {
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
INPUT_VERB = r"\b(?:read|use|inspect|access|open|load|retrieve|consider|process|consult|examine)\b"
BLOCK = re.compile(
    r"\b(?:never|avoid|without|do\s+not|don['’]t|must\s+not|only\s+(?:if|when)|unless)"
    r"\b[,\s]+(?:\w+[,\s]+){0,5}" + INPUT_VERB,
    re.I,
)
CONDITIONAL_READ = re.compile(INPUT_VERB + r"[^!?;\n]{0,200}?\bonly\s+(?:if|when|after|once)\b", re.I)
SINGLE = re.compile(r"\b(?:one|a single|single|1)\s+(?:data\s+)?row\s+for\s+([\w./-]+)", re.I)
SHOW = tool(
    "show_tools",
    "Use the full set of project tools instead, including file reads, scripts, and detailed checks.",
    [],
)
RECEIPT = tool(
    "finish_table",
    "Recheck the source versions and all saved files. Finish with their computed results, formulas, and source references.",
    [],
)
SAVE_NOTICE = tool(
    "save_discrepancy",
    "Write the requested plain disagreement report with the exact part ID, both issue IDs, any required hold status and no measurement.",
    [],
)
PROSE = re.compile(
    r"\b(?:explain|compare|justify|discuss|recommend\w*|rationale|reasoning|derivation|assumptions?|"
    r"respond|reply|answer|demonstrate|elaborate|provide (?:a |the )?(?:summary|analysis)|"
    r"describe|show (?:your |all )?(?:work|calculations|steps))\b",
    re.I,
)
HOLD_STATUS = re.compile(
    r"\b(?i:state|mark|label|say|write|indicate|status(?: is)?)\b\s*(?::|=)?\s*['\"]?"
    r"(PENDING|HOLD|ON HOLD|CONFLICT|DEFER|BLOCKED|UNRESOLVED|DISPUTED|UNKNOWN)\b"
)
_PROTECT_PAIR = re.compile(
    r"^\s*(?:(?:please\s+)?(?:do not|don['’]t|never|must not) "
    r"(?:edit|modify|overwrite|alter|change|replace|delete) either (?:original |input |source )?"
    r"(?:file|record|document|register)|leave either (?:input |source )?file unchanged)"
    r"\s*(?:[.!](?=\s|$)|\r?\n|$)",
    re.I,
)
SPECIAL_REPORT = re.compile(
    r"\b(?:template|exact (?:string|line|format|phrase|contents?|wording)|format(?:ted)? as|"
    r"no other (?:text|words)|begin with|start with|end with|formatting|verbatim|"
    r"justify|recommend\w*|compare|table|conditional|either|depending|instead of|"
    r"(?:less than|at (?:least|most)|under|exactly)\s+(?:\w+\s+)?(?:words?|sentences?|lines?|characters?))\b",
    re.I,
)


# A conditional calculation must qualify its figures in a human-readable memo.
# Keep file- and sheet-only format constraints local to their own instructions.
FIXED_MEMO = re.compile(
    r"\b(?:no (?:other|more|extra|additional|further) (?:lines?|text|words?|remarks?|comments?|narrative|notes?|explanations?)"
    r"|(?:do not|never|must not|without) (?:include |add |append |write )?(?:any )?(?:extra |other |additional )?(?:lines?|text|comments?|notes?|assumptions?|explanations?)"
    r"|nothing (?:else|more)|verbatim|byte.for.byte|exact (?:format|wording|text)|"
    r"(?:exactly|only|just|at most|limited to|restricted to) (?:the |these )?(?:(?:listed|specified|following|requested|given) )?"
    r"(?:(?:\d+|one|two|three|four|five|six|seven|eight) )?(?:lines?|statements?|entries|values?|numbers?|text|results?|fields?|words?)"
    r"|(?:one|two|three|four|five|six|seven|eight|\d+) lines? (?:total|only))\b",
    re.I,
)


def fixed_memo(text, path):
    name = PurePosixPath(path).name.casefold()
    scoped = False
    for sentence in re.split(r"(?:\n+|(?<=[.!?])\s+)", text):
        refs = {PurePosixPath(v).name.casefold() for _, v in extract_paths(sentence)}
        explicit = bool(
            re.search(r"\b(?:memo|text report|plain text|note|text file|markdown)\b", sentence, re.I)
        )
        if refs:
            scoped = name in refs or explicit
        if refs and not scoped:
            continue
        if FIXED_MEMO.search(sentence):
            return True
        if (scoped or explicit) and re.search(
            r"\b(?:only|exactly|solely|nothing else|template|fixed format|no commentary|no explanation|no prose)\b",
            sentence,
            re.I,
        ):
            return True
    return False


def extension(path):
    return PurePosixPath(path).suffix.lower()


def positive_inputs(c: Contracts, *, extensions=EXTENSIONS, direct=DIRECT) -> bool:
    """Only prefetch from explicit, affirmative read lists. Unclear text stays manual."""
    if (
        not 1 <= len(c.sources) <= 6
        or c.ambiguous
        or c.denied
        or c.apps
        or c.conditions
        or c.members
        or c.outputs.keys() & c.sources
        or blocked_input(c.instruction)
        or len(c.instruction) > 12000
        or any(extension(p) not in extensions for p in c.sources)
    ):
        return False
    confirmed = set()
    if c.opening_list:
        if not c.opening_list.automatic:
            return False
        if direct is DIRECT or direct.match(c.instruction):
            confirmed.update(c.opening_list.paths)
    for line in re.split(r"(?:\n+|(?<=[.!?])\s+)", c.instruction):
        if not direct.match(line) or re.search(
            r"\b(?:if|unless|after|before|until|except|ignore|only|when|exclude|without|not|avoid|instead|but|never|may|might|could|optional)\b",
            line,
            re.I,
        ):
            continue
        for start, path in extract_paths(line):
            # The ordering clause protects its source. It cannot grant an
            # automatic read by itself, even in a sentence beginning "Use".
            if ORDER_REFERENCE.search(line[max(0, start - 128) : start]):
                continue
            try:
                confirmed.add(destination(path, c.workdir))
            except ValueError:
                return False
    return c.sources <= confirmed


def blocked_input(text: str) -> bool:
    if any(CONDITIONAL_READ.search(s) for s in re.split(r"(?<=\.)\s+", text)):
        return True
    if not BLOCK.search(text):
        return False
    # Keep file prohibitions separate from an unqualified "do not use
    # formulas". Always parse permissions from the unmodified instruction.
    if not literal_only(text):
        return True
    # Check matches on the original text. A file restriction can span a
    # newline or include a second sentence. It must survive this exception.
    bans = []
    offset = 0
    for sentence, ban in directions(text):
        start = text.index(sentence, offset)
        offset = start + len(sentence)
        if ban:
            bans.append((start, offset))
    return any(
        not any(start <= m.start() and m.end() <= end for start, end in bans)
        for m in BLOCK.finditer(text)
    )


@dataclass
class Layout:
    headings: list[str]
    columns: dict[str, tuple[str, str]]
    record: str
    sheet: str


def describe(c: Contracts, *, schedule=False) -> Layout | None:
    kinds = [extension(p) for p in c.outputs]
    counts = re.sub(
        r"\b(?:two|2)\s+rows(?:\s+total)?[\s,(]+(?:including|with)\s+"
        r"(?:(?:one|the|a|1)\s+)?(?:headers?|headings?)\b",
        "one data row including a heading",
        c.instruction,
        flags=re.I,
    )
    if (
        not positive_inputs(
            c, extensions={".csv", ".tsv", ".json", ".xlsx"} if schedule else EXTENSIONS
        )
        or not 1 <= len(kinds) <= 3
        or any(r.strength != "hard" for r in c.outputs.values())
        or not set(kinds) <= EXTENSIONS | {".xlsx"}
        or sum(k in {".csv", ".tsv"} for k in kinds) != 1
        or sum(k in {".txt", ".md"} for k in kinds) > 1
        or kinds.count(".xlsx") > 1
        or not schedule
        and re.search(
            r"\b(?:several|multiple|each|many|two|three|four|five|six|seven|eight|nine|ten|[2-9]|\d{2,})"
            r"\s+(?:data\s+)?rows?\b|\b(?:per|each)\s+(?:item|element|id|member)\b|\b(?:email|publish|upload)\b",
            counts,
            re.I,
        )
    ):
        return None
    sheet = ""
    if ".xlsx" in kinds:
        if wants_formulas(c.instruction):
            # The static compact form cannot fulfill a live workbook requirement.
            return None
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
        if not 2 <= len(row) <= 13 or (
            row[0].strip().casefold() not in ENTITY and not (schedule and subject(row[0]))
        ):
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
    if schedule:
        return Layout(*choices[0], "", sheet)
    rows = {match.rstrip(".") for match in SINGLE.findall(c.instruction)}
    if len(rows) > 1 or any(not RECORD.fullmatch(x) for x in rows):
        return None
    return Layout(*choices[0], next(iter(rows), ""), sheet)


def selectors(path, raw, *, identity=""):
    """Enumerate locators from the original labels, never a chosen numeric answer."""
    text = raw.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError("binary data")
    if extension(path) in {".txt", ".md"}:
        for line in text.splitlines():
            parts = re.split(r"[:=]", line, maxsplit=1)
            if (
                len(parts) == 2
                and parts[0].strip().casefold() not in TITLE_FIELDS
                and not subject(parts[0])
            ):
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
    # Certain column names can denote either identifiers or quantities.
    # The instruction, never the printed values, can disambiguate the name.
    keys = [
        n
        for k, n in lower.items()
        if k in ENTITY | ATTRIBUTE or subject(k) or (identity and k == identity)
    ]
    measures = [n for k, n in lower.items() if n not in keys and k not in TITLE_FIELDS | {"unit"}]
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
                    **({"unit_field": lower["unit"]} if "unit" in lower else {}),
                }
            seen.add(signature)
    if not seen:
        raise ValueError("empty register")


def index(blocks, *, identity=""):
    groups = {}
    cache = {}
    for path, raw in blocks.items():
        for loc in selectors(path, raw, identity=identity):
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
    workdir: str

    @cached_property
    def symbols(self):
        return symbols(self.catalog, self.layout.columns, self.layout.record, ENTITY, ATTRIBUTE)

    @cached_property
    def relations(self):
        text = physical_scope(self.instructions, (*self.outputs, *self.versions), self.workdir)
        args = (text, self.layout, self.catalog, self.symbols)
        return (
            rectangle(*args)
            or simple_supports(*args)
            or (
                bind_point(text, self.catalog, self.symbols, self.layout.columns)
                or bind_ramps(text, self.catalog, self.symbols, self.layout.columns)
                or bind_steady(text, self.catalog, self.symbols, self.layout.columns)
                or bind_continuity(text, self.catalog, self.symbols, self.layout.columns)
                if self.layout.record
                else ()
            )
        )

    @property
    def assumptions(self):
        return sorted({r.assumption for r in self.relations if r.assumption})

    def preview(self):
        """Lead with the variables so formulas stay linked to future readings."""
        data = {}
        for name, key in self.symbols.items():
            entry = self.catalog[key]
            data[name] = {
                "unit": entry["unit"],
                "field": entry["field"],
                "selector": entry["match"],
                "issues": entry["issues"],
                "sources": entry["files"],
            }
        view = {"row": self.layout.record, "symbols": data}
        if ASSUMPTION in self.assumptions:
            view["conditional_calculation"] = {
                "unknown": "loaded length",
                "condition": ASSUMPTION,
                "if_justified": "Set assume_full_span to true for this disclosed case. "
                "The resultant then acts at midspan. Balance its moment about the opposite support.",
                "otherwise": "Use show_tools. Check the actual extent or report the missing information.",
            }
        return view

    def receipt(self, project):
        """Use the actual accepted project. Revalidate it at the point of use."""
        if (
            project.policy == "B"
            or not project.audit_complete
            or set(project.saved) != set(self.outputs)
            or project.report()["unresolved"]
            or PROSE.search(self.instructions)
        ):
            return ""
        reverse = {key: name for name, key in self.symbols.items()}
        lines = ["Calculated results"]
        for assumption in self.assumptions:
            lines.append("Assumption. " + assumption)
        for key, (name, _) in self.layout.columns.items():
            fact = project.facts[key]
            method = bind(project.calcs[key]["expression"], reverse)
            lines.append(f"{name} = {display(fact)} {fact.unit} using {method}")
        lines.append("Governing inputs")
        for key in sorted(project.readings):
            q = project.facts[key]
            if q.kind != "observed" or not q.lineage:
                return ""
            notes = []
            for item in project.evidence.get(key, []):
                s = item.source
                if s.id in q.lineage:
                    where = f"{s.path} {s.locator}"
                    if s.revision:
                        where += f" (revision {s.revision})"
                    notes.append(where)
            if not notes:
                return ""
            lines.append(f"{reverse[key]} = {display(q)} {q.unit} from " + ", ".join(sorted(notes)))
        lines.append("Source and file checks passed. The engineering method remains subject to review.")
        receipt = "\n".join(lines)
        return receipt if len(receipt) <= 5000 else ""

    @property
    def schema(self):
        props = {}
        if ASSUMPTION in self.assumptions:
            props["assume_full_span"] = {
                "type": "boolean",
                "description": "Set true only for a justified conditional calculation. "
                + ASSUMPTION
                + " Otherwise use show_tools.",
            }
        if not self.layout.record:
            props["record"] = {
                "type": "string",
                "description": "Exact ID for this row as stated by the task.",
            }
        available = {name: self.catalog[k]["unit"] for name, k in self.symbols.items()}
        constrained = {r.target: r for r in self.relations}
        for key, (name, label) in self.layout.columns.items():
            examples = choices(available, label)
            hint = ""
            if key in constrained and constrained[key].method_hint:
                hint = " Check " + constrained[key].reason + "."
            elif examples:
                hint = " Same dimensions: " + ", ".join(examples) + ". Check the method and factors."
            props[key] = {
                "type": "string",
                "description": f"Expression for {name} in {label}." + hint,
            }
            available[key] = label
        return tool(
            "fill_table",
            "Calculate and save the requested table and related files. "
            "Use formulas with the listed variables. All units convert automatically.",
            list(props),
            **props,
        )

    def replacement(self, args, failed):
        """Return one symbolic change to a previously chosen static model."""
        options = [r for r in self.relations if r.key == failed.key and isinstance(r, BeamResult)]
        if failed.state != State.FAIL or not failed.outputs or len(options) != 1:
            return None
        law = options[0]
        if law.assumption and (
            law.assumption != ASSUMPTION or args.get("assume_full_span") is not True
        ):
            return None
        if tuple(k for _, k in law.factors) != tuple(failed.evidence) or any(
            self.symbols.get(role) != key for role, key in law.factors
        ):
            return None
        source = law.candidate()
        if not source or not self.versions or law.target not in args:
            return None
        reverse = {k: name for name, k in self.symbols.items()}
        proposed = bind(source, reverse)
        if bind(proposed, self.symbols) != source or proposed == args[law.target].strip():
            return None
        return law.target, proposed, law.assumption

    def compile(self, args):
        if ASSUMPTION in self.assumptions and args.get("assume_full_span") is not True:
            raise ValueError(
                "confirm the full-span assumption explicitly or use show_tools for a different load model"
            )
        if "assume_full_span" in args and ASSUMPTION not in self.assumptions:
            raise ValueError("the load coverage must be grounded in this task")
        row_id = self.layout.record or args.get("record", "")
        if not RECORD.fullmatch(row_id) or not re.search(
            r"(?<![\w-])" + re.escape(row_id) + r"(?![\w-])", self.instructions
        ):
            raise ValueError("use an exact ID stated by the task")
        calculations, used = self.program(args)
        cells = [row_id]
        lines = [self.layout.headings[0].strip() + " = " + row_id]
        for key, (name, label) in self.layout.columns.items():
            cells.append("{{" + key + "}}")
            lines.append(name + " = " + cells[-1] + " " + label)
        for k in sorted(used):
            item = self.catalog[k]
            ids = {v for col, v in item["match"].items() if col.casefold() in ENTITY}
            if ids and row_id not in ids:
                raise ValueError("source record and output ID disagree")
            if item["issues"]:
                lines.append(item["field"] + " revision = {{" + k + ":revision}}")
        outputs = []
        disclosure = ["Assumption. " + condition for condition in self.assumptions]
        for path in self.outputs:
            if extension(path) in {".txt", ".md"}:
                if disclosure and fixed_memo(self.instructions, path):
                    raise ValueError(
                        "The required report format might exclude the load assumption. "
                        "Use show_tools to check the loading before relying on these results."
                    )
                report = dict(path=path, text="\n".join([*lines, *disclosure]) + "\n")
                if disclosure:
                    report["required"] = disclosure.copy()
                outputs.append(report)
            else:
                record = dict(path=path, rows=[self.layout.headings, cells])
                if extension(path) == ".xlsx":
                    record["sheet"] = self.layout.sheet
                outputs.append(record)
        return dict(
            inputs=[self.inputs[k] for k in sorted(used)],
            calculations=calculations,
            outputs=outputs,
            relations=self.relations,
        )

    def program(self, args):
        """Resolve expressions only within the current row's symbol table."""
        used = set()
        calculations = []
        for key, (_, label) in self.layout.columns.items():
            formula = bind(args[key].strip(), self.symbols)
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
            assumptions = [r.assumption for r in self.relations if r.target == key and r.assumption]
            calculations.append(dict(key=key, unit=label, expression=formula, assumptions=assumptions))
        if not used:
            raise ValueError("include a primary source variable")
        for relation in self.relations:
            used.update(k for _, k in relation.factors)
        return calculations, used


def catalogued(c, groups, *, printed_units=False):
    catalog = {}
    inputs = {}
    for i, ((field, entity), (locs, rows)) in enumerate(sorted(groups.items()), 1):
        if not re.fullmatch(r"[\w][\w. /()-]{0,63}", field):
            return None
        label = unit(rows[0].unit)[2]
        choice = resolve(rows, label)
        if choice.value is None:
            return None
        if printed_units:
            # A decimal in the printed unit can be a repeating fraction in
            # the canonical unit. Retain the original before computing.
            selected = next((r for r in rows if r.source.id in choice.proven), None)
            if selected is None:
                return None
            label = selected.unit
            original = resolve(rows, label)
            if original.value is None or original.proven != choice.proven:
                return None
            choice = original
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
        if any(r.count_from_label and r.source.id in choice.proven for r in rows):
            catalog[key]["unit_basis"] = "integer count established by the printed label"
        components = [
            {"file": r.source.path, "printed": r.components}
            for r in rows
            if r.components and r.source.id in choice.proven
        ]
        if components:
            catalog[key]["components"] = components
    return catalog, inputs


def assemble(c, layout, blocks):
    prepared = catalogued(c, index(blocks))
    if not prepared:
        return None
    catalog, inputs = prepared
    if not inputs or len(json.dumps(catalog)) > 5400:
        return None
    form = Form(
        layout,
        c.instruction,
        catalog,
        inputs,
        tuple(c.outputs),
        {p: sha(raw) for p, raw in blocks.items()},
        workdir=c.workdir,
    )
    return form if form.symbols else None


async def prepare(io, budget):
    if budget.left - budget.reserve < 5:
        return None
    from .schedules import repeated, schedule

    if repeated(io.contracts.instruction):
        return await schedule(io, budget)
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


@dataclass
class Notice:
    """Link a requested discrepancy report to the two unresolved issues."""

    path: str
    graph: Graph
    labels: tuple[str, ...]
    versions: dict[str, str]
    details: list[dict]
    withhold_numbers: bool
    marker: str = ""
    offer: bool = True
    forbidden: tuple[str, ...] = ()

    def draft(self):
        if not self.offer:
            raise ValueError("use a custom report for this request")
        record, a, b = self.labels
        prefix = (self.marker + "\n") if self.marker else ""
        return (
            prefix + f"Record {record}\nRevisions {a} and {b} disagree.\n"
            "The governing measurement remains unresolved. Confirm the controlling issue before use.\n"
        ).encode()

    def citations(self, raw):
        content = (raw or b"").decode("utf-8-sig", errors="replace")
        if contradicts(content, self.labels[1:]):
            return result(
                "report/citations",
                State.FAIL,
                "claim of agreement, precedence or release",
                "unresolved measurements",
                evidence=tuple(self.versions),
                outputs=(self.path,),
                reason="Report the discrepancy without selecting an issue or authorizing release.",
            )
        missing = []
        if self.marker and not re.search(
            r"(?<![\w-])" + re.escape(self.marker) + r"(?![\w-])", content
        ):
            missing.append(self.marker)
        for label in sorted(self.labels, key=len, reverse=True):
            content, hits = re.subn(r"(?<![\w-])" + re.escape(label) + r"(?![\w-])", " ", content)
            if not hits:
                missing.append(label)
        forbidden = any(
            re.search(r"(?<![\w-])" + re.escape(label) + r"(?![\w-])", content)
            for label in self.forbidden
        )
        numbered = self.withhold_numbers and bool(
            re.search(r"(?<!\w)\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?", content)
        )
        return result(
            "report/citations",
            State.FAIL if missing or numbered or forbidden else State.PASS,
            "prohibited status" if forbidden else "unexpected numeric claim" if numbered else missing,
            self.labels + ((self.marker,) if self.marker else ()),
            evidence=tuple(self.versions),
            outputs=(self.path,),
            reason="Cite the requested identifiers exactly and withhold any prohibited measurement.",
        )

    async def current(self, io):
        try:
            data = await io.read_set(self.versions)
            state = State.PASS if {k: sha(v) for k, v in data.items()} == self.versions else State.FAIL
        except (taskbridge.TaskError, ValueError, OSError):
            state = State.UNKNOWN
        return result(
            "report/primary",
            state,
            state.value,
            "same primary versions",
            evidence=tuple(self.versions),
            outputs=(self.path,),
            reason="Recheck whether the disagreement still holds.",
        )


def discrepancy(c, blocks):
    groups = index(blocks)
    if len(groups) != 1:
        return None
    (((field, entity), (_, rows)),) = groups.items()
    if len(rows) != 2 or any(r.source.status not in ACTIVE or r.source.supersedes for r in rows):
        return None
    if len({r.source.path for r in rows}) != 2 or len({r.source.frame for r in rows}) != 1:
        return None
    a, b = rows
    if exact_convert(a.value, a.unit, b.unit) == b.value or resolve(rows, a.unit).value is not None:
        return None
    ids = tuple(v for k, v in entity if k in ENTITY)
    sources = tuple(r.source.id for r in rows)
    issues = issue_ids(rows, sources)
    if len(ids) != 1 or len(issues) != 2 or not RECORD.fullmatch(ids[0]) or len(set(ids + issues)) != 3:
        return None
    if not re.search(r"(?<![\w-])" + re.escape(ids[0]) + r"(?![\w-])", c.instruction):
        return None
    text = FILE.sub(" ", c.instruction)
    markers, denied = set(), set()
    scope = text
    # A standalone no-edit clause refers to the two preceding originals.
    # It says nothing about alternative contents for the requested report.
    inputs = c.opening_list
    if inputs and inputs.automatic and len(inputs.paths) == 2 and set(inputs.paths) == c.sources:
        rest = c.instruction.lstrip().removeprefix(inputs.clause)
        guard = _PROTECT_PAIR.match(rest)
        if guard:
            scope = FILE.sub(" ", rest[guard.end() :])
    offer = not (EXAMPLE.search(text) or SPECIAL_REPORT.search(scope))
    for sentence in re.split(r"[.!?\n]+", text):
        for match in HOLD_STATUS.finditer(sentence):
            if prohibited(sentence[: match.start()]):
                denied.add(match[1])
                offer = False
            elif re.match(r"[\x22']?\s+(?:or|if|unless|when)\b", sentence[match.end() :], re.I):
                offer = False
            else:
                markers.add(match[1])
    if len(markers) > 1 or markers.intersection(ids + issues):
        offer = False
    marker = next(iter(markers), "") if offer else ""
    (rule,) = c.outputs.values()
    graph = Graph()
    graph.put(rule)
    spec = Deliverable(
        stable("notice", rule.destination),
        rule.destination,
        "text",
        ids + issues + ((marker,) if marker else ()),
        sources,
    )
    graph.put(spec)
    graph.link(spec.id, "satisfies", rule.id)
    for r in rows:
        graph.put(r.source)
        graph.link(r.source.id, "written-to", spec.id)
    graph.link(a.source.id, "conflicts-with", b.source.id)
    hold = bool(
        re.search(
            r"\b(?:do not|must not|never|without)\b[^.!?\n]{0,50}\b(?:quantit\w*|measurements?|calculations?|numbers?|numerical)\b",
            c.instruction,
            re.I,
        )
    )
    details = [
        dict(
            record=dict(entity),
            field=field,
            revision=r.source.revision,
            status=r.source.status,
            source=r.source.path,
            locator=r.source.locator,
        )
        for r in rows
    ]
    return Notice(
        rule.destination,
        graph,
        ids + issues,
        {k: sha(v) for k, v in blocks.items()},
        details,
        hold,
        marker,
        offer,
        tuple(sorted(denied)),
    )


async def prepare_notice(io, budget):
    c = io.contracts
    if (
        len(c.outputs) != 1
        or len(c.sources) != 2
        or extension(next(iter(c.outputs))) not in {".md", ".txt"}
        or next(iter(c.outputs.values())).strength != "hard"
        or budget.left - budget.reserve < 5
        or not re.search(r"\b(?:ID|identifier)\b", c.instruction, re.I)
        or re.search(
            r"\b(?:prefer\w*|follow|priority|takes? precedence|overrides?|governs?|authoritative|"
            r"later|earlier|newer|older|latest|largest|larger|smallest|smaller|conservative|"
            r"prevails?|supersed\w*|use (?:only |the )?(?:first|second))\b",
            c.instruction,
            re.I,
        )
        or not re.search(
            r"\b(?:both|two|all)\s+(?:\w+\s+){0,2}(?:revision|issue)(?:s|\s+(?:IDs|numbers|references|identifiers))\b",
            c.instruction,
            re.I,
        )
        or not re.search(
            r"\b(?:conflict\w*|disagree\w*|unresolved|uncertain\w*|disputed|ambiguous)\b",
            c.instruction,
            re.I,
        )
    ):
        return None
    try:
        if not positive_inputs(c) or io.written:
            return None
        blocks = await io.read_set(sorted(c.sources))
        if any(not raw or len(raw) > 64000 for raw in blocks.values()):
            return None
        return await asyncio.to_thread(discrepancy, c, blocks)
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
