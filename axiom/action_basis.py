"""Bind one numeric application argument to a verified, saved project cell."""

from __future__ import annotations

import asyncio
import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import PurePosixPath

import taskbridge

from .checks import State
from .checks.sources import common_frame
from .evidence import Deliverable, Requirement, Source, evaluate_exact, exact_convert, number, stable
from .io import sha


def require(ok, reason):
    if not ok:
        raise ValueError("measurement reference: " + reason)


def labelled(field: str, unit: str) -> bool:
    """Require an explicit unit, never just the tail of a compound unit."""
    return bool(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9]*_" + re.escape(unit), field)
        or re.fullmatch(r"[^()\r\n]{1,80} \(" + re.escape(unit) + r"\)", field)
    )


def numeric(obj):
    require(type(obj) in (int, float, Decimal), "expected a JSON number")
    return Fraction(number(obj))


def saved_cell(project, path, quantity):
    suffix = PurePosixPath(path).suffix.lower()
    require(suffix in {".csv", ".tsv"}, "use a linked CSV or TSV")
    spec = project.specs[path]
    cells = spec.get("rows", [])
    marker = "{{" + quantity.id + "}}"
    slots = [(i, j) for i, row in enumerate(cells) for j, text in enumerate(row) if text == marker]
    require(len(slots) == 1 and slots[0][0] > 0, "need one direct, unrounded value cell")
    i, j = slots[0]
    raw = project.saved[path]
    require(len(raw) <= 1_000_000, "table exceeds the measurement limit")
    try:
        rows = list(
            csv.reader(
                io.StringIO(raw.decode("utf-8-sig"), newline=""),
                delimiter="\t" if suffix == ".tsv" else ",",
                strict=True,
            )
        )
    except (csv.Error, UnicodeError) as exc:
        raise ValueError("measurement reference: cannot read table") from exc
    require(
        len(rows) == len(cells)
        and len(rows[0]) > j
        and all(len(r) == len(rows[0]) for r in rows)
        and len(set(rows[0])) == len(rows[0])
        and rows[0] == cells[0]
        and labelled(rows[0][j], quantity.unit),
        "missing or ambiguous table unit",
    )
    text = rows[i][j]
    require(
        bool(re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,2})?", text))
        and Fraction(number(text)) == quantity.magnitude,
        "saved value differs or was rounded",
    )
    return i + 1, j + 1


def authority(project, key):
    """Validate the selected quantity's exact arithmetic and its primary observations."""
    results, decisions = project.source_checks()
    require(results and all(c.state == State.PASS for c in results), "unresolved primary evidence")
    if key in project.calcs:
        require(
            key in project.identity_routes
            and any(c.key == "identity/" + key and c.state == State.PASS for c in project.identities()),
            "calculation needs an independent identity",
        )
    todo = [key]
    seen = set()
    leaves = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        q = project.facts[name]
        require(
            q.id == name
            and q == project.graph.nodes.get(name)
            and q.value is not None
            and not q.frame
            and q.uncertainty is None
            and q.lineage,
            "unconfirmed value, frame or uncertainty",
        )
        if name in project.calcs:
            spec = project.calcs[name]
            calc = project.graph.nodes.get("calc/" + name)
            require(
                q.kind == "inferred"
                and not spec.get("assumptions")
                and calc is not None
                and calc.expression == spec["expression"]
                and calc.inputs == q.lineage
                and evaluate_exact(spec["expression"], project.facts, spec["unit"]) == q.magnitude
                and q.unit == spec["unit"],
                "unverified arithmetic or assumption",
            )
            todo.extend(q.lineage)
        else:
            # A blank proposal cannot remove the frame printed on a primary
            # record, including when that record feeds an intermediate value.
            require(
                common_frame(project.evidence.get(name, [])) == ""
                and all(
                    isinstance(project.graph.nodes.get(i), Source) and not project.graph.nodes[i].frame
                    for i in q.lineage
                ),
                "the application cannot establish the primary coordinate frame",
            )
            decision = decisions.get(name)
            require(
                q.kind == "observed"
                and decision is not None
                and decision.exact == q.magnitude
                and tuple(decision.proven) == tuple(q.lineage)
                and all(i in project.graph.upstream[name] for i in q.lineage),
                "unconfirmed governing source",
            )
            leaves.add(name)
    require(bool(leaves), "no primary evidence")
    return leaves


@dataclass(frozen=True)
class Basis:
    path: str
    quantity: str
    argument: str
    unit: str
    cell: tuple[int, int]
    version: str
    sources: tuple[tuple[str, str | None], ...]
    amount: Fraction
    source_unit: str

    @property
    def key(self):
        return stable("basis", self.path, self.quantity, self.argument, self.unit)

    @property
    def signature(self):
        return stable(
            "version", self.key, self.cell, self.version, self.sources, self.amount, self.source_unit
        )

    def public(self):
        return dict(path=self.path, quantity=self.quantity, argument=self.argument, unit=self.unit)

    @classmethod
    def resolve(cls, projects, storage, spec, arguments, target, schema, *, reviewing=False):
        require(
            isinstance(spec, dict)
            and set(spec) == {"path", "quantity", "argument", "unit"}
            and all(isinstance(s, str) and 0 < len(s) <= 256 and s.strip() == s for s in spec.values()),
            "expected path, quantity, argument and unit",
        )
        require(storage is not None, "missing task storage")
        field = spec["argument"]
        unit = spec["unit"]
        key = spec["quantity"]
        path = storage.path(spec["path"])
        matches = [p for p in projects if path in p.specs]
        require(len(matches) == 1, "need one matching linked project")
        p = matches[0]
        require(
            p.io is storage
            and path in p.saved
            and path in storage.contracts.outputs
            and key in p.facts,
            "quantity or delivery not in this session",
        )
        require(
            p.policy in {"C", "D", "E"}
            and p.audit_complete
            and p.checks
            and all(c.state == State.PASS for c in p.checks if c.hard)
            and not p.incomplete
            and not p.graph.stale
            and (reviewing or not p.graph.unconfirmed),
            "current independent checks are required",
        )
        output = stable("file", path)
        file = p.graph.nodes.get(output)
        req = p.graph.nodes.get(stable("req", path))
        require(
            isinstance(file, Deliverable)
            and file.path == path
            and file.read_back == "PASS"
            and key in file.dependencies
            and key in p.graph.upstream[output]
            and file.version == storage.written.get(path) == sha(p.saved[path])
            and isinstance(req, Requirement)
            and req.status == "PASS",
            "unconfirmed file dependency",
        )
        require(
            field in arguments
            and len(arguments) == 2
            and any(k != field and isinstance(v, str) and v == target for k, v in arguments.items())
            and labelled(field, unit)
            and len(unit) <= 32,
            "require one labelled numeric field and the target identifier",
        )
        declared = schema.get("properties", {}).get(field)
        require(
            isinstance(declared, dict) and declared.get("type") in ("number", "integer"),
            "unadvertised numeric argument",
        )
        amt = numeric(arguments[field])
        for name in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"):
            if name in declared:
                bound = numeric(declared[name])
                require(
                    {
                        "minimum": amt >= bound,
                        "maximum": amt <= bound,
                        "exclusiveMinimum": amt > bound,
                        "exclusiveMaximum": amt < bound,
                        "multipleOf": bound > 0 and amt % bound == 0,
                    }[name],
                    "outside the advertised numeric constraints",
                )
        leaves = authority(p, key)
        q = p.facts[key]
        require(
            exact_convert(q.magnitude, q.unit, unit) == amt, "argument differs from verified quantity"
        )
        cell = saved_cell(p, path, q)
        needed = {name for name, keys in p.observers.items() if keys & leaves}
        require(
            needed
            and needed <= p.source_versions.keys()
            and all(
                name in p.observers.get(reading.source.path, ())
                and p.source_versions.get(reading.source.path)
                for name in leaves
                for reading in p.evidence[name]
            )
            and all(
                p.graph.nodes[id].path in needed and p.source_versions[p.graph.nodes[id].path]
                for name in leaves
                for id in p.facts[name].lineage
            ),
            "missing source version",
        )
        # Keep alternate records and issue witnesses, including paths with a recorded absence.
        versions = tuple(sorted((name, p.source_versions[name]) for name in needed))
        require(len(versions) <= 32 and path not in needed, "too many or overlapping evidence paths")
        return cls(path, key, field, unit, cell, file.version, versions, amt, q.unit)

    def valid(self, app, item, *, reviewing=False):
        tool = item.server + "/" + item.name
        return self == self.resolve(
            app.projects,
            app.io,
            self.public(),
            item.args,
            item.target,
            app.catalog[tool].get("inputSchema", {}),
            reviewing=reviewing,
        )

    async def verify(self, app, item, *, editing=False, reviewing=False):
        require(self.valid(app, item, reviewing=reviewing), "the linked measurement changed")
        project = next(p for p in app.projects if self.path in p.specs)
        budget = project.budget
        cancelled = getattr(app.session, "cancelled", None)

        def room():
            require(cancelled is None or not cancelled.is_set(), "cancelled")
            remaining = budget.left - (budget.reserve if editing else 0)
            require(remaining > 0, "insufficient time")
            return min(10.0, remaining)

        versions = dict(self.sources)
        versions[self.path] = self.version
        try:
            async with asyncio.timeout(room()):
                actual = await app.io.read_set(versions, missing=True)
        except (taskbridge.TaskError, OSError, TimeoutError) as exc:
            raise ValueError("measurement reference: could not confirm current files") from exc
        room()
        require(
            {p: sha(v) for p, v in actual.items()} == versions
            and self.valid(app, item, reviewing=reviewing),
            "source, quantity or saved file changed",
        )
