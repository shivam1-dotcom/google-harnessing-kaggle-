"""Use one explicit method across independently verified records.

Only a named ordering register supplies the row identities. Every input in
every row needs a printed selector, an unambiguous governing observation
and a physical role. Expanding an expression makes ordinary Project nodes.
There is no alternate writer or authority rule in this module.
"""

from __future__ import annotations

import asyncio
import csv
import json
import re
from dataclasses import asdict, dataclass, replace
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import taskbridge

from .checks.registers import read_tables
from .checks.relations import Product
from .checks.schedule_approval import ScheduleDelivery, digest, plan_digest
from .checks.schedule_sheet import inspected_rows
from .checks.sources import TITLE_FIELDS, Formula, identifier, read_series, subject
from .columns import Columns, separate
from .forms import FILE, PROSE, RECORD, Form, catalogued, describe, extension
from .io import sha
from .project import Project
from .render import display
from .requirements import ORDER_REFERENCE, destination
from .symbols import bind

_ROWS = re.compile(
    r"\b(?:(?:one|a single|1)\s+)?(?:data\s+)?row\s+(?:per|for each|for every)\s+"
    r"(?P<column>(?:(?:asset|item|element|member|part|component|circuit|record)[ _-])?id|tag|asset|member|component|element)\b",
    re.I,
)
_ORDER = re.compile(r"\b(?:in\s+(?:the\s+)?)?(?:row\s+)?order\s+(?:of|from|in)\s*$", re.I)
_QUALIFIED = re.compile(
    r"\b(?:if|unless|when|until|after approval|conditional|except|ignore|only|skip|exclude|subset|filter\w*|"
    r"sort\w*|ascending|descending|highest|lowest|rank\w*|aggregate\w*|summary|subtotals?|"
    r"(?:one|\d+)\s+row\s+for\s+(?!each|every)|average|grand total|totals row|mean of|"
    r"formulas?|formatting|raw inputs?|references?|plots?|charts?|figures?|images?|macros?|"
    r"templates?|append\w*|update in place|instead|without permission|never|do not|don['’]t|"
    r"email|publish|upload|send|round(?:ing|ed)?|decimal places?|significant (?:digits?|figures?)|"
    r"additional (?:columns?|rows?)|different sheets?|separate sheets?|pivot|group(?:ed|ing)? by)\b",
    re.I,
)


def repeated(text: str) -> bool:
    return bool(_ROWS.search(text))


def ordered_file(c, layout):
    text = c.instruction
    requests = list(_ROWS.finditer(text))
    if (
        len(requests) != 1
        or PROSE.search(text)
        or _QUALIFIED.search(FILE.sub(" ", text))
        or subject(requests[0]["column"]) != subject(layout.headings[0])
    ):
        return None
    matches = []
    for m in FILE.finditer(text):
        before = text[max(0, m.start() - 128) : m.start()]
        if _ORDER.search(before) or ORDER_REFERENCE.search(before):
            matches.append(destination(next(x for x in m.groups() if x), c.workdir))
    if (
        not matches
        and len(c.sources) == 1
        and re.search(r"\b(?:source|input|file|original) order\b", text, re.I)
    ):
        return next(iter(c.sources))
    return matches[0] if len(matches) == 1 and matches[0] in c.sources else None


def collect(path, raw, identity):
    tables = read_tables(raw, path)
    if len(tables) != 1 or not tables[0].rows:
        raise ValueError("a single complete input register is required")
    table = tables[0]
    names = tuple(table.rows[0])
    ids = [k for k in names if subject(k)]
    if len(ids) != 1 or subject(ids[0]) != identity:
        raise ValueError("the register identity is not unique")
    fields = [k for k in names if k != ids[0] and k.casefold() not in TITLE_FIELDS | {"unit"}]
    if (
        not fields
        or len(names) > 32
        or len({s.casefold() for s in names}) != len(names)
        or len(table.rows) * len(fields) > 100
    ):
        raise ValueError("use explicit locators for a complex source")
    addresses = {}
    locators = []
    for row in table.rows:
        if row.keys() != table.rows[0].keys() or any(isinstance(x, Formula) for x in row.values()):
            raise ValueError("incomplete or computed source row")
        value = identifier(row[ids[0]])
        if not RECORD.fullmatch(value) or value != str(row[ids[0]]) or value in addresses:
            raise ValueError("invalid or repeated printed ID")
        addresses[value] = None
        for field in fields:
            loc = dict(path=path, match={ids[0]: value}, field=field)
            if table.method == "worksheet":
                loc["sheet"] = table.selector
            if table.method == "json":
                loc["json_path"] = list(table.json_path)
            locators.append(loc)
    return list(addresses), locators


def assemble_schedule(c, layout, origin, blocks, headings=()):
    target = subject(layout.headings[0])
    order, locators = collect(origin, blocks[origin], target)
    if len(order) < 2 or len(order) * len(layout.columns) > 200:
        return None
    counts = re.findall(r"\b([0-9]+)\s+(?:data\s+)?(?:rows|records)\b", c.instruction, re.I)
    if any(int(n) != len(order) for n in counts):
        return None
    for path, raw in blocks.items():
        if path == origin:
            continue
        names, extra = collect(path, raw, target)
        if set(names) - set(order):
            return None
        locators.extend(extra)
    cache = {}
    groups = {}
    for loc in locators:
        rows = read_series(blocks[loc["path"]], loc, cache=cache)
        if len(rows) != 1 or len(rows[0].entity) != 1:
            return None
        measured = rows[0]
        group = groups.setdefault((measured.field, measured.entity), ([], []))
        group[0].append(loc)
        group[1].extend(rows)
        if len(groups) > 100 or len(group[0]) > 16:
            return None
    prepared = catalogued(c, groups)
    if not prepared:
        return None
    catalog, inputs = prepared
    versions = {p: sha(raw) for p, raw in blocks.items()}
    by_id = {name: {} for name in order}
    for key, data in catalog.items():
        by_id[data["match"][target]][key] = data
    forms = []
    template = None
    for name, observations in by_id.items():
        local = {k: inputs[k] for k in observations}
        if len({v["frame"] for v in local.values()}) > 1:
            return None
        form = Form(
            replace(layout, record=name),
            c.instruction,
            observations,
            local,
            tuple(c.outputs),
            versions,
            workdir=c.workdir,
        )
        if (
            form.assumptions
            or not form.relations
            or {r.target for r in form.relations} != layout.columns.keys()
            or len(form.relations) != len(layout.columns)
            or {key for r in form.relations for _, key in r.factors} != observations.keys()
        ):
            return None
        signature = (
            [(s, observations[k]["field"], observations[k]["unit"]) for s, k in form.symbols.items()],
            [(type(r), r.target, r.caption, tuple(s for s, _ in r.factors)) for r in form.relations],
        )
        if template is not None and signature != template:
            return None
        template = signature
        issues = {tuple(entry["issues"]) for entry in observations.values()}
        if len(issues) != 1 or len(next(iter(issues))) > 1:
            return None
        if not next(iter(issues)) and re.search(r"\b(?:issues?|revisions?)\b", c.instruction, re.I):
            return None
        forms.append(form)
    columns = Columns.resolve(forms[0], headings)
    if columns and len(forms) * len(layout.columns) > 128:
        return None
    result = Schedule(tuple(forms), versions, columns)
    if len(json.dumps(result.preview())) > 6400:
        return None
    return result


@dataclass(frozen=True)
class Schedule:
    forms: tuple[Form, ...]
    versions: dict[str, str]
    columns: Columns | None = None

    @property
    def schema(self):
        result = self.forms[0].schema
        result["function"]["description"] = (
            "Use the same expressions independently for every listed record. "
            "Save the requested files in source order. Units convert automatically."
        )
        return result

    def preview(self):
        head = self.forms[0]
        view = dict(
            id_field=head.layout.headings[0],
            symbols={n: head.catalog[key]["unit"] for n, key in head.symbols.items()},
            rows=[
                [
                    row.layout.record,
                    *[row.catalog[k]["value"] for k in row.symbols.values()],
                    next(iter(row.catalog.values()))["issues"],
                ]
                for row in self.forms
            ],
            row_columns=[head.layout.headings[0], *head.symbols, "revisions"],
            deliverables=head.outputs,
            sources=list(self.versions),
        )
        if self.columns:
            view["worksheet_headers"] = self.columns.headers
            view["live_formulas"] = [key for key, label in self.columns.entries if not label]
        return view

    def replacement(self, args, failed):
        # An amendment across several records needs the worker to resubmit
        # the common method, not just the first failing instance.
        return None

    def compile(self, args):
        head = self.forms[0]
        if set(args) != head.layout.columns.keys():
            raise ValueError("provide one expression for each requested result column")
        inputs, calculations, relations, lines, common = [], [], [], [], []
        table = [head.layout.headings]
        active = [list(self.columns.headers)] if self.columns else []
        for i, form in enumerate(self.forms):
            program, used = form.program(args)
            if used != form.inputs.keys():
                raise ValueError("preserve every governing input")
            inputs.extend(form.inputs.values())
            names = {k: f"row{i}_{k}" for k in head.layout.columns}
            cells = [form.layout.record]
            lines.append(form.layout.headings[0] + " = " + form.layout.record)
            for calc in program:
                key = calc["key"]
                name, label = form.layout.columns[key]
                expression = bind(calc["expression"], names)
                calculations.append({**calc, "key": names[key], "expression": expression})
                cells.append("{{" + names[key] + "}}")
                lines.append(name + " = " + cells[-1] + " " + label)
            relations.extend(
                replace(r, target=names[r.target], related=tuple(names[k] for k in r.related))
                for r in form.relations
            )
            first = next(iter(form.catalog))
            if form.catalog[first]["issues"]:
                common.append(tuple(form.catalog))
                lines.append("Revision = {{" + first + ":revision}}")
            table.append(cells)
            if self.columns:
                active.append(self.columns.row(form, names))
        outputs = []
        for path in head.outputs:
            ext = extension(path)
            if ext in {".txt", ".md"}:
                outputs.append(dict(path=path, text="\n".join(lines) + "\n", common_issues=common))
            elif ext == ".xlsx":
                outputs.append(dict(path=path, rows=active or table, sheet=head.layout.sheet))
            else:
                outputs.append(dict(path=path, rows=table))
        return dict(
            inputs=inputs, calculations=calculations, relations=tuple(relations), outputs=outputs
        )

    def receipt(self, project):
        if project.policy == "B" or project.report()["unresolved"] or not project.audit_complete:
            return ""
        head = self.forms[0]
        lines = ["Verified schedule in the requested order"]
        for i, form in enumerate(self.forms):
            values = []
            for k, (name, unit) in form.layout.columns.items():
                q = project.facts[f"row{i}_{k}"]
                values.append(f"{name} = {display(q)} {unit}")
            lines.append(form.layout.record + " • " + ", ".join(values))
        lines.append("Source registers • " + ", ".join(sorted(self.versions)))
        lines.append("Independent checks covered the stated physical relations and saved values.")
        text = "\n".join(lines)
        return text if len(text) <= 4000 and set(project.saved) == set(head.outputs) else ""

    def _method(self):
        """Use only the explicit physical roles already established for each row."""
        common = None
        for row in self.forms:
            formulas = {}
            reverse = {k: name for name, k in row.symbols.items()}
            for relation in row.relations:
                if relation.assumption or any(
                    row.symbols.get(role) != key for role, key in relation.factors
                ):
                    return None
                proposed = relation.candidate()
                if isinstance(relation, Product):
                    proposed = "*".join(key for _, key in relation.factors)
                if not proposed:
                    return None
                formula = bind(proposed, reverse)
                if bind(formula, row.symbols) != proposed:
                    return None
                formulas[relation.target] = formula
            if common is not None and common != formulas:
                return None
            common = formulas
        return common

    def proposal(self, io, budget, policy):
        """Evaluate a disposable, unsaved project before offering any approval."""
        if policy == "B" or budget.left - budget.reserve < 3 or io.written:
            return None
        try:
            method = self._method()
            if not method:
                return None
            check = Project(io, budget, policy)
            check.plan(**self.compile(method))
            head = self.forms[0]
            if (
                len(check.relations) != len(self.forms) * len(head.layout.columns)
                or set(check.specs) != set(head.outputs)
                or budget.left <= budget.reserve
            ):
                return None
            results = [
                [
                    row.layout.record,
                    *[display(check.facts[f"row{i}_{key}"]) for key in row.layout.columns],
                ]
                for i, row in enumerate(self.forms)
            ]
            review = {
                **self.preview(),
                "expressions": method,
                "headers": head.layout.headings,
                "calculated_rows": results,
                "worksheet": head.layout.sheet,
            }
            if self.columns:
                review["worksheet_rows"] = inspected_rows(self, check)
            data = json.dumps(review, ensure_ascii=False, separators=(",", ":"))
            if len(data.encode()) > 8400 or budget.left <= budget.reserve:
                return None
            formulas = tuple(method.items())
            plan = plan_digest(check, preview=self)
            bound = digest(self.fingerprint(), formulas, data, plan)
            return ProposedSchedule(bound, formulas, data, plan)
        except (ArithmeticError, KeyError, IndexError, TypeError, ValueError, RuntimeError):
            return None

    def fingerprint(self):
        # Cached symbol assignments and relations are consumed by compile()
        # but are absent from the dataclass fields.
        return digest(asdict(self), [(row.symbols, row.relations) for row in self.forms])


@dataclass(frozen=True)
class ProposedSchedule:
    binding: str
    formulas: tuple[tuple[str, str], ...]
    preview: str
    plan: str

    def restore(self, schedule: Schedule):
        if self.binding != digest(schedule.fingerprint(), self.formulas, self.preview, self.plan):
            raise ValueError("reviewed schedule has changed")
        return dict(self.formulas)

    def delivery(self, schedule, project, proposed):
        self.restore(schedule)
        if self.plan != plan_digest(project) or proposed.keys() != project.specs.keys():
            raise ValueError("approved calculation or destinations changed")
        return ScheduleDelivery.capture(project.io.contracts.instruction, schedule.versions, proposed)


async def schedule(io, budget):
    """Preflight only explicitly requested schedules. The ordinary tools remain available."""
    try:
        scope, headings = separate(io.contracts)
        layout = describe(scope, schedule=True)
        if not layout or not (origin := ordered_file(scope, layout)):
            return None
        if any(len(k) > 39 for k in layout.columns):
            return None
        for path in io.contracts.outputs:
            if await io.read(path, missing=True) is not None:
                return None
        blocks = {}
        for path in sorted(io.contracts.sources):
            if budget.left - budget.reserve < 4 or path in io.written:
                return None
            raw = await io.read(path)
            if not raw or len(raw) > 1_000_000:
                return None
            blocks[path] = raw
        # "Each row" in a sheet directive does not add a physical factor.
        # Bind the verified layout separately from the engineering scope.
        prepared = await asyncio.to_thread(assemble_schedule, scope, layout, origin, blocks, headings)
        return prepared if budget.left > budget.reserve else None
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        ArithmeticError,
        csv.Error,
        taskbridge.TaskError,
        BadZipFile,
        ParseError,
        RecursionError,
        OSError,
    ):
        return None
