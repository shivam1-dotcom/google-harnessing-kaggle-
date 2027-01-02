"""Single-session pipeline for evidence-backed, linked deliverables."""

from __future__ import annotations

import asyncio
import copy
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from time import perf_counter

from . import envelopes, render, report, workbook_template, worksheet
from .archive import names_unique
from .cell_scope import requires_literals
from .checks import Check, State, compare, result
from .checks.continuity import bind_continuity
from .checks.derivations import Derivation
from .checks.interval import bind_interval
from .checks.point_load import bind_point
from .checks.ramps import bind_ramps
from .checks.reading import Reader, primary_path
from .checks.relations import PhysicalRelation, linked_rectangle
from .checks.remainder import bind_remainder
from .checks.sources import (
    ACTIVE,
    Reading,
    common_frame,
    evidence_ids,
    issue_ids,
    resolve,
    verify_source,
)
from .checks.steady import bind_steady
from .control import Action, Budget, ReviewHistory, Scheduler, StopRule
from .evidence import (
    Calculation,
    Deliverable,
    Finding,
    Graph,
    Quantity,
    Requirement,
    Source,
    describe,
    evaluate_exact,
    evaluate_result,
    exact_convert,
    expression,
    key_name,
    number,
    same_expression,
    stable,
    unit,
    within,
)
from .io import MAX_PROJECT, TaskIO, sha
from .repair import Regression, RejectedMethod, Transaction, merge_versions, prefer
from .requirements import physical_scope


def complete(checks: list[Check]) -> bool:
    return bool(checks) and all(c.state == State.PASS for c in checks if c.hard)


@dataclass
class MethodHolds:
    """A failed physical check follows the affected file across menu changes."""

    pending: dict[str, set[PhysicalRelation]] = field(default_factory=dict)

    @staticmethod
    def identity(law: PhysicalRelation) -> PhysicalRelation:
        # The binder recognized the process, units and ordered roles from the
        # brief. Local symbols are replaceable, including the name of the result.
        slots = tuple((str(i), str(i)) for i in range(len(law.factors)))
        return replace(law, target="", factors=slots, related=("",) * len(law.related))

    def remember(self, project: Project, check: Check) -> None:
        if check.state != State.FAIL or not check.outputs:
            return
        matches = [law for law in project.relations if law.key == check.key]
        if len(matches) != 1 or matches[0].assumption:
            return
        law = matches[0]
        if any(not project.readings.get(k) for _, k in law.factors):
            return
        identity = self.identity(law)
        for path in set(check.outputs).intersection(project.specs):
            self.pending.setdefault(path, set()).add(identity)

    def require(self, paths, project: Project | None = None) -> None:
        """Call only after a new plan has passed its full physical preflight."""
        for path in paths:
            if path not in self.pending:
                continue
            checked = set()
            if project is not None:
                for law in project.relations:
                    if path in project.relation_outputs(law) and all(
                        project.readings.get(k) for _, k in law.factors
                    ):
                        checked.add(self.identity(law))
            if not self.pending[path] <= checked:
                raise Regression(
                    f"Physical check pending for {path}. Use linked_outputs with a corrected "
                    "calculation, its source fields and this output linked to the result."
                )

    def committed(self, project: Project) -> None:
        # Once accepted, ordinary linked-project ownership protects the file.
        for path in project.saved:
            self.pending.pop(path, None)

    def outstanding(self) -> list[Check]:
        return [
            result(
                "method/" + stable("method", path, law.caption, law.unit),
                State.FAIL,
                "method rejected",
                "rechecked calculation linked to this file",
                reason=law.caption,
                outputs=(path,),
                unit=law.unit,
            )
            for path, laws in sorted(self.pending.items())
            for law in sorted(laws, key=lambda r: (r.caption, r.unit))
        ]


@dataclass
class Project:
    io: TaskIO
    budget: Budget
    policy: str = "E"
    graph: Graph = field(default_factory=Graph)
    facts: dict[str, Quantity] = field(default_factory=dict)
    readings: dict[str, list[dict]] = field(default_factory=dict)
    calcs: dict[str, dict] = field(default_factory=dict)
    specs: dict[str, dict] = field(default_factory=dict)
    saved: dict[str, bytes] = field(default_factory=dict)
    initial: list[Check] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    evidence: dict[str, list[Reading]] = field(default_factory=dict)
    incomplete: set[str] = field(default_factory=set)
    source_versions: dict[str, str] = field(default_factory=dict)
    template_versions: dict[str, str] = field(default_factory=dict)
    observers: dict[str, set[str]] = field(default_factory=dict)
    audit_complete: bool = False
    repairs: int = 0
    recomputed: list[str] = field(default_factory=list)
    regenerated: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    stop: StopRule = field(default_factory=StopRule)
    relations: tuple[PhysicalRelation, ...] = ()
    identity_issues: dict[str, str] = field(default_factory=dict)
    identity_routes: dict[str, tuple[str, ...]] = field(default_factory=dict)
    layouts: envelopes.Layouts = field(default_factory=envelopes.Layouts)
    reports: report.Reports = field(default_factory=report.Reports)
    drawing_inputs: dict[str, set[str]] = field(default_factory=dict)
    position_inputs: dict[str, tuple[frozenset[str], ...]] = field(default_factory=dict)
    drawing_sources: dict[str, str] = field(default_factory=dict)
    derivations: dict[str, Derivation] = field(default_factory=dict)

    def __post_init__(self):
        if self.policy not in {"B", "C", "D", "E"}:
            raise ValueError("invalid verification policy")
        self.schedule = Scheduler(self.policy == "D")
        self.tx = Transaction(self.io, self.budget)

    def plan(
        self,
        inputs: list[dict],
        calculations: list[dict],
        outputs: list[dict],
        archive: str = "",
        *,
        relations: tuple[PhysicalRelation, ...] = (),
        root_places: int | None = None,
    ) -> None:
        if not 0 < len(inputs) <= 100 or len(calculations) > 200 or not 0 < len(outputs) <= 32:
            raise ValueError("invalid project dimensions")
        if self.specs or self.facts:
            raise ValueError("new plans require a fresh project")
        if root_places is not None:
            # A displayed root is a reporting decision. Never use it in a
            # downstream derivation, alternate proof, drawing or source cell.
            if type(root_places) is not int or not 0 <= root_places <= 9:
                raise ValueError("invalid root precision")
            amount = "{{result:fixed" + str(root_places) + "}}"
            if (
                self.policy == "B"
                or relations
                or archive
                or len(calculations) != 1
                or len(outputs) != 1
                or set(calculations[0]) != {"key", "expression", "unit"}
                or calculations[0]["key"] != "result"
                or set(outputs[0]) != {"path", "text"}
                or not outputs[0]["path"].lower().endswith((".txt", ".md"))
                or outputs[0]["text"] not in (amount, amount + " {{result:unit}}")
            ):
                raise ValueError("a rounded root requires one final scalar display")
        self.relations = relations if self.policy != "B" else ()
        # A proposed plan is speculative. Keep its paths local until the first
        # version survives promotion. Check every path against the same permissions.
        prospective = copy.deepcopy(self.io.contracts)
        if any("members" in item for item in outputs):
            raise ValueError("use archive to create a single package")
        if archive:
            if any({"template", "bindings", "_form"} & set(child) for child in outputs):
                raise ValueError("use workbook forms as standalone project files")
            if any(report.applies(o["path"]) for o in outputs):
                raise ValueError("linked PDF reports require standalone destinations")
            if any(envelopes.applies(o["path"]) for o in outputs):
                raise ValueError("deliver linked geometry as separate files")
            if PurePosixPath(archive).suffix.lower() != ".zip":
                raise ValueError("expected ZIP archive destination")
            names_unique(o["path"] for o in outputs)
            if any(not render.dependencies(child) for child in outputs):
                raise ValueError("each linked package member must reference a quantity")
            outputs = [{"path": archive, "members": outputs, "required": [o["path"] for o in outputs]}]
        for item in inputs:
            name = key_name(item["key"])
            if name in self.facts:
                raise ValueError("duplicate input")
            label = item["unit"]
            locs = copy.deepcopy(item.get("sources", []))
            if not isinstance(locs, list) or len(locs) > 16:
                raise ValueError("too many locators")
            for loc in locs:
                loc["path"] = primary_path(self.io, loc["path"])
                prospective.sources.add(loc["path"])
            self.readings[name] = locs
            q = Quantity(
                name,
                number(item["value"]),
                label,
                unit(label)[2],
                frame=item.get("frame", ""),
                kind="inferred" if locs else "assumption",
            )
            self.graph.put(q)
            self.facts[name] = q
        pending = {}
        for item in calculations:
            name = key_name(item["key"])
            if name in pending or name in self.facts:
                raise ValueError("duplicate result")
            deps = expression(item["expression"])[1]
            if not deps:
                raise ValueError("calculation needs at least one input")
            pending[name] = (item, deps)
        if self.policy != "B" and not self.relations:
            primary = {item["key"]: item for item in inputs if item.get("sources")}
            contracts = self.io.contracts
            criteria = (
                physical_scope(
                    contracts.instruction, (*contracts.sources, *contracts.outputs), contracts.workdir
                ),
                primary,
                {key: key for key in primary},
                {key: (key, spec["unit"]) for key, (spec, _) in pending.items()},
            )
            self.relations = (
                linked_rectangle(criteria[0], primary, criteria[3])
                or bind_point(*criteria)
                or bind_ramps(*criteria)
                or bind_steady(*criteria)
                # This parser requires complete source and destination
                # clauses. Its full matches consume the paths as paths,
                # separately from the declaration of constant rate.
                or bind_interval(contracts.instruction, *criteria[1:])
                or bind_remainder(contracts, self.readings, *criteria[1:])
                or bind_continuity(*criteria)
            )
            if root_places is not None and self.relations:
                raise ValueError("a rounded root cannot be a physical input")
        while pending:
            ready = sorted(k for k, (_, deps) in pending.items() if set(deps) <= self.facts.keys())
            if not ready:
                raise ValueError("cyclic calculation or unknown operand")
            for key in ready:
                spec, deps = pending.pop(key)
                self.calcs[key] = spec
                calc = Calculation(
                    "calc/" + key,
                    spec["expression"],
                    deps,
                    root_places if root_places is not None else int(spec.get("precision", 6)),
                    tuple(spec.get("assumptions", ())),
                    (key,),
                    tuple([spec["check"]] if spec.get("check") else ())
                    + tuple(r.key for r in self.relations if key in r.targets),
                    root_places=root_places,
                )
                self.graph.put(calc)
                for k in deps:
                    self.graph.link(calc.id, "derived-from", k)
                self.calculate(key)
                self.graph.link(key, "derived-from", calc.id)
                if self.policy != "B":
                    self.derivations[key] = Derivation(calc, spec["unit"])
        self.bind_identities()
        # Couple the review of a pair without introducing a false arithmetic
        # dependency. Changes to density recheck both rates but cannot alter
        # the volume calculation or force its file to be regenerated.
        for law in self.relations:
            if law.related:
                operands = tuple(k for _, k in law.factors) + law.targets
                proof = Calculation(
                    "constraint/" + law.target, law.caption, operands, 0, (), law.targets, (law.key,)
                )
                self.graph.put(proof)
                for operand in operands:
                    self.graph.link(proof.id, "derived-from", operand)
                for target in law.targets:
                    self.graph.link(target, "checked-by", proof.id)
        for spec in copy.deepcopy(outputs):
            path = spec["path"] = self.io.contracts.permit(spec["path"])
            if path in self.specs or path in prospective.sources:
                raise ValueError("output overlaps source or another output")
            if path in self.io.written:
                raise Regression("existing session output protected against a change of producer")
            req = prospective.declare(path, "present, parseable and consistent with linked claims")
            self.graph.put(req)
            workbook_template.declare(self.io, spec, render.TOKEN)
            deps = render.dependencies(spec)
            if not set(deps) <= self.facts.keys():
                raise ValueError("unknown output dependency")
            if not deps:
                raise ValueError("use write_file for an unlinked output")
            if report.applies(path):
                contract = self.io.contracts
                if path not in report.destinations(contract.instruction, contract.workdir):
                    raise ValueError("name the PDF destination in the original task")
            if envelopes.applies(path):
                envelopes.layout(spec, self.facts)
                inputs_used = {k: {k} for k in self.readings}
                for name in self.calcs:
                    refs = self.graph.nodes["calc/" + name].inputs
                    inputs_used[name] = set().union(*(inputs_used[k] for k in refs))
                if any(not inputs_used[k] for k in deps):
                    raise ValueError("use sourced dimensions for each envelope")
                primary = set().union(*(inputs_used[k] for k in deps))
                if not all(self.readings[k] for k in primary):
                    raise ValueError("reference each envelope input to a primary record")
                self.drawing_inputs[path] = primary
                self.position_inputs[path] = tuple(
                    frozenset(inputs_used[k]) for k in sorted(envelopes.positions(spec))
                )
            worksheet.bind(spec, self.facts, self.calcs, render.TOKEN)
            if spec.get("_links") and requires_literals(self.io.contracts, path):
                raise ValueError(
                    "This workbook requires literal values. Keep the calculation and "
                    "use {{result}} instead of {{result:formula}} for each computed cell."
                )
            self.specs[path] = spec
            d = Deliverable(
                stable("file", path),
                path,
                PurePosixPath(path).suffix,
                tuple(spec.get("required", [])),
                deps,
            )
            self.graph.put(d)
            self.graph.link(d.id, "satisfies", req.id)
            for k in deps:
                self.graph.link(k, "written-to", d.id)
        for check in self.physical(probe=True):
            if check.state != State.PASS:
                raise RejectedMethod(check)

    def relation_outputs(self, relation):
        if not relation.related:
            return self.graph.outputs(relation.target)
        return tuple(sorted({p for k in relation.targets for p in self.graph.outputs(k)}))

    @property
    def check_limits(self):
        return sorted({r.limitation for r in self.relations if r.limitation})

    def contributing(self, relation):
        """Replay only the compared quantities and their ancestors, in calculation order."""
        if any(key in self.calcs for _, key in relation.factors):
            # Let the independent check report an unbound physical reference.
            return self.calcs
        needed = set(relation.targets)
        for key in reversed(self.calcs):
            if key in needed:
                needed.update(self.graph.nodes["calc/" + key].inputs)
        return {k: v for k, v in self.calcs.items() if k in needed}

    def physical(self, *, probe=False):
        return [
            relation.inspect(
                self.facts,
                self.contributing(relation) if probe else self.calcs,
                self.relation_outputs(relation),
                probe=probe,
            )
            for relation in self.relations
        ]

    def calculate(self, key: str) -> None:
        spec = self.calcs[key]
        label = spec["unit"]
        method = self.graph.nodes["calc/" + key]
        try:
            if method.root_places is None:
                value = evaluate_exact(spec["expression"], self.facts, label)
            else:
                value = evaluate_result(
                    spec["expression"], self.facts, label, root_places=method.root_places
                )
        except ValueError as exc:
            raise ValueError(f"{key} ({label}): {exc}") from exc
        deps = method.inputs
        frame = next((self.facts[k].frame for k in deps if self.facts[k].frame), "")
        q = Quantity(
            key, None, label, unit(label)[2], frame=frame, kind="inferred", lineage=deps
        ).with_exact(value)
        self.graph.put(q)
        self.facts[key] = q

    def conditions(self, path: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    law.assumption
                    for law in self.relations
                    if law.assumption and path in self.relation_outputs(law)
                }
            )
        )

    def validate(self, files: dict[str, bytes]) -> list[Check]:
        checks = self.physical()
        if len(self.drawing_inputs) > 1:
            checks.append(envelopes.agreement([self.specs[p] for p in self.drawing_inputs], self.facts))
        for path, spec in self.specs.items():
            if path in self.drawing_inputs:
                checks.extend(self.layouts.verify(spec, self.facts, files.get(path)))
                continue
            if report.applies(path):
                checks.extend(
                    self.reports.verify(spec, self.facts, self.conditions(path), files.get(path))
                )
                continue
            checks.extend(render.verify(spec, files.get(path), self.facts))
            if PurePosixPath(path).suffix.lower() not in {".txt", ".md"}:
                continue
            # Derive the condition from the physics and the dependency graph.
            # A matching file and template can both omit the qualification.
            conditions = self.conditions(path)
            if conditions:
                lines = (files.get(path) or b"").decode("utf-8-sig", errors="replace").splitlines()
                counts = [lines.count("Assumption. " + condition) for condition in conditions]
                checks.append(
                    compare(
                        "assumption/" + path,
                        all(n == 1 for n in counts),
                        "one line per applicable assumption",
                        "counts " + ", ".join(map(str, counts)),
                        outputs=(path,),
                        evidence=tuple(conditions),
                        reason="conditions of the reported calculation",
                    )
                )
        checks.extend(self.identities())
        if self.policy != "B" and self.derivations.keys() != self.calcs.keys():
            checks.append(
                result(
                    "arithmetic-coverage",
                    State.UNKNOWN,
                    "missing calculation or proof",
                    "one independent check per calculation",
                    outputs=tuple(sorted(self.specs)),
                    reason="Recover the original plan before publication.",
                )
            )
        checks.extend(
            proof.inspect(self.graph, self.facts, self.calcs.get(key))
            for key, proof in self.derivations.items()
        )
        return checks

    def independent_route(self, key: str, names: tuple[str, ...]):
        """Resolve downstream terms from their own alternative formulas, if any.

        A balance may refer to reactions computed from the load being tested.
        Evaluate the reactions again from their alternative expressions and
        original observations. A copy with no such route cannot prove its parent.
        """
        dependent = self.graph.descendants(key)
        active = {key}
        roots = set()
        order = {}

        def visit(name):
            if name in active:
                return False
            if name not in dependent:
                roots.add(name)
                return True
            if name in order:
                return True
            other = self.calcs[name].get("check")
            if not other:
                return False
            active.add(name)
            if not all(visit(term) for term in expression(other)[1]):
                return False
            active.remove(name)
            order[name] = None
            return True

        if not all(visit(name) for name in names):
            return None
        return tuple(sorted(roots)), tuple(order)

    def bind_identities(self) -> None:
        """Attach the alternative route after every numerical result is known."""
        for key, spec in self.calcs.items():
            if not (alt := spec.get("check")):
                continue
            names = expression(alt)[1]
            if not set(names) <= self.facts.keys():
                raise ValueError("unknown identity operand")
            route = self.independent_route(key, names)
            roots = names
            if route is None:
                self.identity_issues[key] = "the alternative depends on the value being checked"
            elif same_expression(alt, spec["expression"]):
                self.identity_issues[key] = "the alternative repeats the calculation"
            else:
                roots, steps = route
                self.identity_routes[key] = steps
            proof = Calculation("identity/" + key, alt, roots, 0, (), (key,), ())
            self.graph.put(proof)
            for name in sorted({*names, *roots, key}):
                self.graph.link(proof.id, "derived-from", name)
            self.graph.link(key, "checked-by", proof.id)

    def identities(self) -> list[Check]:
        """Also usable on an unsaved program before offering a method change."""
        checks = []
        for key, spec in self.calcs.items():
            alt = spec.get("check")
            if not alt:
                continue
            q = self.facts[key]
            start = perf_counter()
            evidence = self.graph.nodes["identity/" + key].inputs
            if key in self.identity_issues:
                checks.append(
                    result(
                        "identity/" + key,
                        State.UNKNOWN,
                        self.identity_issues[key],
                        "distinct identity",
                        evidence=evidence,
                        outputs=self.graph.outputs(key),
                        start=start,
                    )
                )
                continue
            actual = evaluate_exact(alt, self.facts, q.unit)
            tol = number(spec.get("tolerance", "1e-9"))
            if tol < 0:
                raise ValueError("negative tolerance")
            v = actual
            steps = self.identity_routes[key]
            replayed = bool(steps) and within(q.magnitude, actual, tol)
            if replayed:
                fresh = dict(self.facts)
                for name in steps:
                    term = self.calcs[name]
                    value = evaluate_exact(term["check"], fresh, term["unit"])
                    fresh[name] = fresh[name].with_exact(value)
                v = evaluate_exact(alt, fresh, q.unit)
            checks.append(
                compare(
                    "identity/" + key,
                    within(q.magnitude, v, tol),
                    describe(q.magnitude),
                    describe(v),
                    unit=q.unit,
                    evidence=evidence,
                    reason="recomputed from alternative expressions" if replayed else "",
                    outputs=self.graph.outputs(key),
                    start=start,
                    tolerance=str(tol),
                )
            )
        return checks

    def primary_reader(self, keys) -> Reader:
        locations = [loc for key in keys for loc in self.readings.get(key, ())]
        required = frozenset(loc["path"] for loc in locations)
        reader = Reader(self.io, self.budget, self.schedule, required_paths=required)
        reader.form_versions = dict(self.template_versions)
        reader.plan_pages(locations)
        return reader

    async def bind_citations(self, versions: dict[str, str]) -> None:
        """Do not let a draft invent a revision or cite a fact it contradicts."""
        keys = {name for spec in self.specs.values() for name in render.citations(spec)}
        if not keys:
            return
        reader = self.primary_reader(keys)
        for key in sorted(keys):
            if not self.readings.get(key):
                raise ValueError("cite a primary input with a printed issue")
            q = self.facts[key]
            outputs = self.graph.outputs(key)
            rows, partial = await reader.gather(self.readings[key], outputs)
            check, choice = verify_source(q, rows, outputs, incomplete=partial)
            revisions = issue_ids(rows, choice.proven)
            if check.state != State.PASS or not revisions:
                raise ValueError(
                    "citation requires an exact, governing primary reading with a revision"
                )
            self.facts[key] = replace(q, revisions=revisions)
            self.graph.put(self.facts[key])
        for path, data in reader.blocks.items():
            version = sha(data)
            if versions.setdefault(path, version) != version:
                raise Regression("evidence changed before citation")

    def apply_corrections(self, cause, decisions) -> set[str]:
        """Use the same dependency invalidation before or after first publication."""
        changed = set()
        affected = set()
        already_stale = self.graph.stale.copy()
        for name in cause:
            choice = decisions[name]
            original = self.facts[name]
            if choice.exact is None:
                raise Regression("missing exact authority")
            if choice.exact != original.magnitude:
                changed.add(name)
            elif original.revisions:
                affected.update(p for p, spec in self.specs.items() if name in render.citations(spec))
            q = replace(
                original.with_exact(choice.exact),
                revisions=issue_ids(self.evidence[name], choice.proven) if original.revisions else (),
                kind="observed",
                lineage=choice.proven,
                alternatives=tuple(
                    str(r.value) + " " + r.unit
                    for r in self.evidence[name]
                    if r.source.id not in choice.proven
                ),
            )
            self.facts[name] = q
            self.graph.put(q)
        # Invalidate transitively for review, but propagate numerical changes
        # in topological order. Two corrected readings can have the same
        # difference. A second changed operand must still reach a later join.
        for key in self.calcs:
            step = "calc/" + key
            if step not in self.graph.stale and self.policy != "C":
                continue
            self.graph.confirm(step)
            if (
                self.policy == "C"
                or step in already_stale
                or not changed.isdisjoint(self.graph.upstream[step])
            ):
                before = self.facts[key]
                self.calculate(key)
                self.recomputed.append(key)
                if self.facts[key] != before:  # Includes the exact ratio behind the display.
                    changed.add(key)
            self.graph.confirm(key)
        for check in self.physical(probe=True):
            if check.state != State.PASS:
                raise Regression(
                    "method is unreliable at the corrected operating point. " + check.reason
                )
        return affected | self.graph.direct_outputs(changed)

    async def verify_issue(self):
        """Honor an explicit no-draft condition on the first real destination."""
        _, decisions = await self.scan()
        if self.coordinate_checks()[1]:
            raise ValueError("output withheld because coordinate frames are unresolved")
        linked = set()
        issued = False
        changes = []
        for key, decision in decisions.items():
            if not self.graph.review_outputs(key):
                continue
            if decision.state != State.PASS or decision.exact is None:
                raise ValueError(f"output withheld for {key}. {decision.reason}")
            rows = self.evidence[key]
            linked.update(r.source.path for r in rows)
            # An extra unversioned constant can support the calculation.
            # It cannot establish issue authority for a document or be
            # appended as an unrelated token of approval.
            if any(r.source.revision or r.source.status or r.source.supersedes for r in rows):
                current = [r.source for r in rows if r.source.id in decision.proven]
                if (
                    not current
                    or len({s.revision for s in current}) != 1
                    or any(not s.revision or s.status not in ACTIVE for s in current)
                ):
                    raise ValueError(f"output withheld for {key}. Governing revision is unresolved")
                issued |= bool(self.graph.outputs(key))
            if decision.exact != self.facts[key].magnitude:
                changes.append(key)
        if not issued or not self.io.contracts.sources <= linked:
            raise ValueError(
                "output withheld. Link the governing revision and each named primary source to the work"
            )
        if changes:
            self.apply_corrections(changes, decisions)
        checks, _ = self.source_checks()
        if not complete(checks) or self.coordinate_checks()[1]:
            raise ValueError("output withheld. The reviewed quantities could not all be confirmed")
        return self.source_versions

    def anchored(self, path: str, frames: dict[str, str | None]) -> bool:
        # A length difference can be unframed. A position alongside a named
        # frame needs an origin for each axis, even through a calculation.
        return all(any(frames.get(k) for k in refs) for refs in self.position_inputs[path])

    async def frame_guard(self) -> dict[str, str]:
        """A declared assembly cannot span incompatible source frames.

        Apply this guard equally across policies. Only the independent audit
        compares and repairs the actual dimension values on ordinary drafts.
        """
        keys = set().union(*self.drawing_inputs.values())
        if not keys:
            return {}
        reader = self.primary_reader(keys)
        frames = {}
        for key in sorted(keys):
            reader.touched.clear()
            readings, partial = await reader.gather(self.readings[key], self.graph.outputs(key))
            for path in reader.touched:
                self.observers.setdefault(path, set()).add(key)
            if partial or not readings:
                raise ValueError("incomplete geometry evidence")
            fact = self.facts[key]
            decision = resolve(readings, fact.unit, fact.frame)
            if decision.state != State.PASS or decision.exact is None:
                raise ValueError("unresolved geometry evidence. " + decision.reason)
            frames[key] = common_frame(readings, fact.frame)
        labels = set(frames.values()) - {""}
        if (
            None in labels
            or len(labels) > 1
            or (labels and any(not self.anchored(path, frames) for path in self.drawing_inputs))
        ):
            raise ValueError("resolve the primary geometry frame before publication")
        agreement = envelopes.agreement([self.specs[p] for p in self.drawing_inputs], self.facts)
        if agreement.state != State.PASS:
            raise ValueError("resolve inconsistent geometry across drawings")
        return {path: sha(data) for path, data in reader.blocks.items()}

    @contextmanager
    def publication(self):
        """A rejected set must never replace or evict a previous native inspection."""
        layouts = {path: versions.copy() for path, versions in self.layouts.accepted.items()}
        reports = self.reports.proposed.copy()
        try:
            yield
        except BaseException:
            self.layouts.accepted = layouts
            self.reports.proposed = reports
            raise

    async def compose(self, path, spec, previous=None):
        if report.applies(path):
            return await self.reports.compose(
                spec, self.facts, self.conditions(path), self.budget.left - self.budget.reserve
            )
        if path in self.drawing_inputs:
            return await self.layouts.compose(spec, self.facts, self.budget.left - self.budget.reserve)
        if previous is None:
            return await asyncio.to_thread(render.render, spec, self.facts)
        return await asyncio.to_thread(render.render, spec, self.facts, previous)

    async def first_save(self, guard=None, *, dependencies=None) -> None:
        versions = dict(dependencies or {})
        before = await self.io.read_set(self.specs, missing=True)
        for path, old in before.items():
            if old is not None or path in self.io.written:
                raise Regression("initial output already exists. Preserve original")
        await workbook_template.bind(self)
        if self.template_versions:
            versions = merge_versions(versions, self.template_versions)
            self.source_versions = dict(self.template_versions)
        if self.io.contracts.require_issue:
            versions = merge_versions(versions, await self.verify_issue())
        await self.bind_citations(versions)
        if self.drawing_inputs:
            self.drawing_sources = await self.frame_guard()
            versions = merge_versions(versions, self.drawing_sources)
            self.source_versions = merge_versions(self.source_versions, self.drawing_sources)
        with self.publication():
            proposed = {}
            for p, spec in self.specs.items():
                proposed[p] = await self.compose(p, spec)
                if sum(map(len, proposed.values())) > MAX_PROJECT:
                    raise ValueError("project exceeds memory budget")
            if guard:
                versions = merge_versions(versions, await guard(proposed))
            # The transaction validates proposed, staged and reopened bytes.
            # Keep only its last result and publish it only after success.
            verified: list[Check] = []

            def accepted(data):
                nonlocal verified
                verified = self.validate(data)
                return complete(verified)

            self.saved = await self.tx.replace(proposed, before, accepted, dependencies=versions)
        self.io.contracts.sources.update(
            loc["path"] for group in self.readings.values() for loc in group
        )
        for path in self.specs:
            req = self.graph.nodes[stable("req", path)]
            self.io.contracts.declare(path, req.predicate, soft=req.strength == "soft")
        self.record_files()
        self.checks = verified

    def record_files(self):
        self.reports.remember(self.saved)
        for proof in self.graph.checked:
            self.graph.confirm(proof)
        for path, raw in self.saved.items():
            key = stable("file", path)
            node = self.graph.nodes[key]
            self.graph.put(replace(node, version=sha(raw), read_back="PASS"))
            self.graph.confirm(key)
            req = stable("req", path)
            self.graph.put(replace(self.graph.nodes[req], status="PASS"))

    async def scan(self) -> tuple[list[Check], dict]:
        # A fresh read after saving. Only locators and bytes reach the primary parser.
        self.incomplete.clear()
        self.evidence.clear()
        reader = self.primary_reader(self.readings)
        self.observers.clear()
        reviews = {}
        history = ReviewHistory() if self.schedule.adaptive else None
        # The plan's inputs and output paths are fixed during this scan.
        # Costs, coverage and remaining resources still change after each read.
        pending = {}
        for key, locs in self.readings.items():
            outputs = self.graph.review_outputs(key)
            pending[key] = Action(
                key,
                "source",
                outputs,
                Action.risk(len(locs) > 1, not locs, 1, 0),
                1 if outputs else 0.4,
                0.2 * max(1, len(locs)),
                mandatory=True,
            )
        while pending:
            action = self.schedule.choose(
                list(pending.values()),
                self.budget.left - self.budget.reserve,
                self.budget.token_cap - self.budget.spent,
                history=history,
            )
            key = action.key
            del pending[key]
            start = perf_counter()
            reader.touched.clear()
            readings, incomplete = await reader.gather(self.readings[key], action.outputs)
            for name in reader.touched:
                self.observers.setdefault(name, set()).add(key)
            if incomplete:
                self.incomplete.add(key)
            observed = []
            for reading in readings:
                source = reading.source
                reading.record(self.graph)
                self.graph.link(key, "derived-from", source.id)
                for notice in reading.notices:
                    self.graph.link(key, "derived-from", notice.id)
                for other in observed:
                    if source.supersedes and other.source.revision == source.supersedes:
                        self.graph.link(source.id, "supersedes", other.source.id)
                    if other.source.supersedes and source.revision == other.source.supersedes:
                        self.graph.link(other.source.id, "supersedes", source.id)
                    try:
                        diff = exact_convert(reading.value, reading.unit, other.unit) != other.value
                    except ValueError:
                        diff = True
                    if diff or source.disputes_issue(other.source):
                        first, last = sorted([source.id, other.source.id])
                        self.graph.link(first, "conflicts-with", last)
                observed.append(reading)
            self.evidence[key] = observed
            # The value enters only after all primary reads for this action.
            check, decision = self.check_reading(key, action.outputs)
            reviews[key] = check, decision
            if history is not None and check.state in (State.PASS, State.FAIL):
                witnesses = {
                    (r.source.lineage, r.field, r.entity)
                    for r in observed
                    if r.source.id in decision.proven
                }
                history.record(action, disputed=check.state == State.FAIL, witnesses=witnesses)
            self.schedule.observe(action, perf_counter() - start)
        self.source_versions = {path: sha(data) for path, data in reader.blocks.items()}
        if self.template_versions:
            self.source_versions = merge_versions(self.source_versions, self.template_versions)
            for spec in self.specs.values():
                if "_form" in spec:
                    self.observers.setdefault(spec["template"], set()).add(spec["_form"].identity)
        # Report in plan order regardless of when each source was checked.
        return [reviews[k][0] for k in self.readings], {k: reviews[k][1] for k in self.readings}

    def begin_review(self) -> None:
        """Keep an interrupted review conservative until every read has returned."""
        self.graph.unconfirmed = set(self.graph.nodes)

    def reconcile(
        self,
        sources: dict[str, str | None],
        observed: dict[str, str | None],
        blocked: set[str],
        *,
        record_endings=None,
    ) -> list[Check]:
        """Reconcile current evidence without rewriting the original transaction."""
        if not self.audit_complete:
            self.begin_review()
            return []
        review = []
        affected = self.specs.keys() & blocked
        uncertain = set()
        for path, version in self.source_versions.items():
            current = sources.get(path)
            if current == version:
                continue
            dependencies = self.observers.get(path)
            paths = set()
            if dependencies:
                for key in dependencies:
                    uncertain.add(key)
                    uncertain.update(self.graph.descendants(key))
                    # A cross-check may depend on an observation that never
                    # supplies a displayed number.
                    paths.update(self.graph.review_outputs(key))
                uncertain.update(
                    key
                    for key, node in self.graph.nodes.items()
                    if isinstance(node, Source) and node.path == path
                )
            else:
                # Without provenance, no narrower attribution is justified.
                uncertain.update(self.graph.nodes)
                paths.update(self.specs)
            affected.update(paths)
            review.append(
                result(
                    "evidence/" + path,
                    State.UNKNOWN if current is None else State.FAIL,
                    current or "unavailable",
                    version,
                    evidence=(path,),
                    outputs=tuple(sorted(paths)),
                    reason="source changed or unreadable since review",
                )
            )
        for check in self.checks:
            if check.hard and check.state != State.PASS:
                affected.update(check.outputs or self.specs)
        for path in self.specs:
            key = stable("file", path)
            node = self.graph.nodes.get(key)
            requirement = self.graph.nodes.get(stable("req", path))
            if not (
                isinstance(requirement, Requirement)
                and requirement.status == "PASS"
                and isinstance(node, Deliverable)
                and node.path == path
                and node.read_back == "PASS"
                and node.version
                and node.version == self.io.written.get(path)
                and (
                    node.version == observed.get(path)
                    or (
                        record_endings
                        and path in record_endings
                        and record_endings[path].equivalent(self, path, observed.get(path))
                    )
                )
                and key not in self.graph.stale
            ):
                if path not in blocked:
                    review.append(
                        result(
                            "receipt/" + path,
                            State.UNKNOWN,
                            "unconfirmed",
                            "current original publication",
                            outputs=(path,),
                        )
                    )
                affected.add(path)
        for path in affected:
            uncertain.update((stable("file", path), stable("req", path)))
        self.graph.unconfirmed = uncertain
        return review

    def check_reading(self, key, outputs):
        return verify_source(
            self.facts[key],
            self.evidence.get(key, []),
            outputs,
            incomplete=key in self.incomplete,
        )

    def source_checks(self) -> tuple[list[Check], dict]:
        outcomes = []
        decisions = {}
        for key in self.readings:
            check, decision = self.check_reading(key, self.graph.review_outputs(key))
            decisions[key] = decision
            outcomes.append(check)
        return outcomes, decisions

    def coordinate_checks(self) -> tuple[list[Check], set[str]]:
        """Reconcile frames across the actual source ancestry of each formula.

        A worker can omit the frame on a quantity. The primary readings
        still constrain all its uses, including through intermediate results.
        Independent calculations may use different coordinate systems.
        """
        labels = {
            name: common_frame(self.evidence.get(name, []), self.facts[name].frame)
            for name in self.readings
        }
        if all(label == "" for label in labels.values()):
            return [], set()
        ancestry = {name: {name} for name in self.readings}
        for name in self.calcs:
            inputs = self.graph.nodes["calc/" + name].inputs
            ancestry[name] = set().union(*(ancestry[k] for k in inputs))
        checks = []
        blocked = set()
        for name, spec in self.calcs.items():
            start = perf_counter()
            used = ancestry[name].copy()
            if spec.get("check"):
                for key in self.graph.upstream["identity/" + name]:
                    used.update(ancestry[key])
            frames = {labels[k] for k in used} - {""}
            if not frames:
                continue
            consistent = len(frames) == 1 and None not in frames
            if not consistent:
                blocked.update(used)
            checks.append(
                result(
                    "frame/" + name,
                    State.PASS if consistent else State.UNKNOWN,
                    sorted(label or "unresolved" for label in frames),
                    "one compatible primary frame",
                    start=start,
                    outputs=self.graph.outputs(name),
                    evidence=tuple(
                        sorted({r.source.id for key in used for r in self.evidence.get(key, [])})
                    ),
                    reason="printed primary frames"
                    if consistent
                    else "resolve coordinates before repair",
                )
            )
        for path, used in self.drawing_inputs.items():
            frames = {labels.get(k) for k in used} - {""}
            if not frames:
                continue
            consistent = len(frames) == 1 and None not in frames and self.anchored(path, labels)
            if not consistent:
                blocked.update(used)
            checks.append(
                result(
                    "frame/" + path,
                    State.PASS if consistent else State.UNKNOWN,
                    sorted(f or "unresolved" for f in frames),
                    "one compatible local frame",
                    outputs=(path,),
                    evidence=tuple(sorted(used)),
                )
            )
        return checks, blocked

    def findings(self, checks: list[Check]) -> None:
        for c in checks:
            key = stable("finding", c.key)
            if c.state == State.PASS:
                if key in self.graph.nodes:
                    self.graph.put(replace(self.graph.nodes[key], state="closed"))
                continue
            self.graph.put(
                Finding(
                    key,
                    c.key,
                    "hard" if c.hard else "soft",
                    c.observed,
                    c.expected,
                    c.evidence,
                    "recompute descendants" if c.state == State.FAIL else "seek primary evidence",
                    1.0 if c.state == State.FAIL else 0.0,
                    c.reason if c.state == State.UNKNOWN else "",
                )
            )

    async def audit(self, guard=None) -> None:
        self.audit_complete = False
        with self.publication():
            await self._audit(guard=guard)
        self.audit_complete = True

    async def reconsider(self, changes, guard=None) -> Project:
        """A reviewer may add primary evidence, never remove it or dictate the answer.

        Work on a private copy and reuse only the single task I/O, budget and
        transaction journal. Callers replace the project on success only.
        """
        if not self.audit_complete or not 1 <= len(changes) <= 16:
            raise ValueError("use one to sixteen corrections on an audited project")
        if self.budget.left <= self.budget.reserve:
            raise Regression("verification reserve reached")
        fork = copy.deepcopy(self, {id(obj): obj for obj in (self.io, self.budget, self.tx)})
        fork.recomputed, fork.regenerated, fork.changed = [], [], []
        proposals = {}
        for change in changes:
            key = key_name(change["key"])
            if key in proposals or key not in self.readings or not self.graph.review_outputs(key):
                raise ValueError("review a distinct, influential source input")
            q = self.facts[key]
            if change.get("frame", q.frame) != q.frame:
                raise ValueError("review cannot change the coordinate frame")
            proposals[key] = exact_convert(change["value"], change["unit"], q.unit)
            old = fork.readings[key]
            additions = copy.deepcopy(change["sources"])
            if not additions:
                raise ValueError("cite the source for each proposed reading")
            for loc in additions:
                loc["path"] = primary_path(self.io, loc["path"])
                # Distinct assets must not silently share a revision series.
                if old and not any(
                    ref["field"] == loc["field"] and ref.get("match", {}) == loc.get("match", {})
                    for ref in old
                ):
                    raise ValueError("the primary data selector changed")
                if loc not in old:
                    old.append(loc)
                if len(old) > 16:
                    raise ValueError("too many primary locators")
        all_inputs = fork.readings
        if self.policy == "B":
            # The general reviewer must explicitly find the suspect input and
            # propose its value. Keep empty locators as known gaps without
            # opening any additional unproposed readings on its behalf.
            fork.readings = {
                k: v for k, v in all_inputs.items() if k in proposals or k in self.evidence or not v
            }
        await fork._audit(proposals, guard)
        fork.readings = all_inputs
        self.io.contracts.sources.update(loc["path"] for group in all_inputs.values() for loc in group)
        return fork

    async def _audit(self, proposals=None, guard=None) -> None:
        actual = await self.io.read_set(self.specs, missing=True)
        saved_checks = self.validate(actual)
        if self.template_versions:
            current = await self.io.read_set(self.template_versions, missing=True)
            if {k: sha(v) for k, v in current.items()} != self.template_versions:
                raise Regression("workbook template changed during review")
        if self.policy == "B" and not proposals:
            # General review does not select values. It still has to recheck
            # evidence already consulted for the drawing's coordinate frame.
            if self.drawing_sources:
                current = await self.io.read_set(self.drawing_sources, missing=True)
                if {k: sha(v) for k, v in current.items()} != self.drawing_sources:
                    raise Regression("geometry inputs changed after the initial observation")
            self.initial = self.checks = saved_checks
            return
        previous = self.checks
        old_sources = self.source_versions
        if proposals and (not complete(saved_checks) or actual != self.saved):
            raise Regression("review requires the previous verified files")
        sources, decisions = await self.scan()
        if self.drawing_sources:
            if any(self.source_versions.get(p) != h for p, h in self.drawing_sources.items()):
                raise Regression("geometry inputs changed after the initial observation")
        frames, blocked = self.coordinate_checks()
        if proposals:
            if blocked.intersection(proposals):
                raise Regression("review requires a common coordinate frame")
            if any(self.source_versions.get(path) != version for path, version in old_sources.items()):
                raise Regression("the original evidence has changed")
            for key, proposed in proposals.items():
                if decisions[key].exact != proposed or decisions[key].state != State.PASS:
                    raise Regression("proposed value lacks governing evidence")
            prior = {c.key: c.state for c in previous}
            # Filling a gap can release an earlier correction without another
            # proposal for it. Require exactly the same governing source IDs
            # (including locators and digests) and retain the manual B policy.
            proven = {c.key: c.evidence for c in previous if c.state == State.FAIL and c.evidence}
            for c in sources:
                if c.key.split("/", 1)[1] in proposals or c.state == State.PASS:
                    continue
                if c.state == State.FAIL and self.policy != "B" and proven.get(c.key) == c.evidence:
                    continue
                if c.state == State.FAIL or prior.get(c.key) in {State.PASS, State.FAIL}:
                    raise Regression("new evidence compromises another quantity")
        for c in sources:
            name = c.key.split("/", 1)[1]
            choice = decisions[name]
            readings = sorted(self.evidence[name], key=lambda r: r.source.id)
            # Keep both masked alternatives and primary locators through compaction.
            q = replace(
                self.facts[name],
                lineage=choice.proven if c.state == State.PASS else evidence_ids(readings),
                alternatives=tuple(
                    f"{r.value} {r.unit} @ {r.source.id}"
                    for r in readings
                    if c.state != State.PASS or r.source.id not in choice.proven
                ),
                kind="observed"
                if c.state == State.PASS
                else "unknown"
                if c.state == State.UNKNOWN
                else "inferred",
            )
            self.facts[name] = q
            self.graph.put(q)
        self.initial = self.checks = saved_checks + sources + frames
        self.findings(self.checks)
        if not complete(saved_checks):
            # Never silently discard a concurrent edit, even if a source correction is proven.
            return
        differences = [c.key.split("/", 1)[1] for c in sources if c.state == State.FAIL and c.outputs]
        missing = {c.key.split("/", 1)[1] for c in sources if c.state == State.UNKNOWN and c.outputs}
        held = self.graph.blocked_corrections(
            set(differences), missing | blocked.intersection(differences)
        )
        if proposals and held.intersection(proposals):
            raise Regression("resolve the other inputs to this calculation before repair")
        cause = [key for key in differences if key not in held]
        if not cause:
            if proposals and not any(prior.get("source/" + key) != State.PASS for key in proposals):
                raise Regression("no new evidence or correction")
            return
        if self.budget.left <= self.budget.reserve:
            if proposals:
                raise Regression("verification reserve reached")
            return
        before_graph, before_facts = copy.deepcopy((self.graph, self.facts))
        try:
            affected = self.apply_corrections(cause, decisions)
            new = dict(self.saved)
            for path, spec in self.specs.items():
                # A literal Office document can have new ZIP timestamps but
                # identical printed values. Templates and live formulas have
                # additional obligations beyond the materialized cells.
                if (
                    path in affected
                    and PurePosixPath(path).suffix.lower() in {".xlsx", ".docx"}
                    and "template" not in spec
                    and "_links" not in spec
                    and render.material(spec, before_facts) == render.material(spec, self.facts)
                ):
                    affected.remove(path)
                if path in affected or self.policy == "C":
                    raw = await self.compose(path, spec, self.saved[path])
                    self.regenerated.append(path)
                    if path in affected:
                        new[path] = raw
            corrected, _ = self.source_checks()
            corrected.extend(self.coordinate_checks()[0])

            verified: list[Check] = []

            def accepted(data):
                nonlocal verified
                verified = self.validate({**self.saved, **data}) + corrected
                return prefer(self.initial, verified)

            if any(new[k] != self.saved[k] for k in new.keys() - affected):
                raise Regression("unaffected output changed")
            # A check-only source can resolve a failed claim without changing
            # any output bytes. Still re-read its files and check all versions.
            reviewed = affected | {p for k in cause for p in self.graph.review_outputs(k)}
            # The transaction always checks its candidate. A guard needs
            # a separate check before it can inspect or alter the proposal.
            if not reviewed or (guard and not accepted(new)):
                raise Regression("no measurable improvement")
            candidate = {p: new[p] for p in sorted(reviewed)}
            retained = await guard(candidate) if guard else None
            saved = await self.tx.replace(
                candidate,
                {p: self.saved[p] for p in reviewed},
                accepted,
                dependencies=merge_versions(
                    self.source_versions,
                    {p: sha(raw) for p, raw in self.saved.items() if p not in reviewed},
                    retained,
                ),
            )
            # A source check can improve even if fixed-format output is
            # unchanged. The transaction re-reads those bytes and dependencies.
            self.changed = sorted(p for p in saved if saved[p] != self.saved[p])
            self.saved.update(saved)
            self.repairs += int(bool(self.changed))
            self.record_files()
            self.checks = verified
            self.findings(self.checks)
        except BaseException:
            self.graph, self.facts = before_graph, before_facts
            raise

    async def run(
        self, inputs: list[dict], calculations: list[dict], outputs: list[dict], archive: str = ""
    ) -> dict:
        self.plan(inputs, calculations, outputs, archive)
        await self.first_save()
        await self.audit()
        return self.report()

    def report(self) -> dict:
        return {
            "files": sorted(self.saved),
            "repairs": self.repairs,
            "changed": self.changed,
            "rollbacks": self.tx.rollbacks,
            "stale": self.graph.pending(),
            "failed_initially": [c.public() for c in self.initial if c.state == State.FAIL],
            "unresolved": [c.public() for c in self.checks if c.state != State.PASS],
            "facts": {k: render.display(q) + " " + q.unit for k, q in self.facts.items()},
            "checked": len(self.checks),
            "regenerated": self.regenerated,
            "recomputed": self.recomputed,
            **(
                {"arithmetic_evaluations": sum(p.evaluations for p in self.derivations.values())}
                if self.derivations
                else {}
            ),
            **({"verification_limits": self.check_limits} if self.check_limits else {}),
            "calculation_assumptions": sorted(
                {a for c in self.calcs.values() for a in c.get("assumptions", ())}
            ),
        }
