"""A compact calculation approval applies to one selection of evidence.

Capture the checked plan and independently read observations before the
proposal is exposed. Recheck the same binding during publication and
read-back. This records a small amount of metadata, never the file bodies.
The separate source scans and comparisons against the current file digests
still establish freshness.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..evidence import DEPENDENCY, Calculation, Deliverable, Quantity, Requirement, stable
from ..io import sha
from .derivations import Derivation
from .relations import PhysicalRelation
from .sources import Reading

if TYPE_CHECKING:
    from ..project import Project
    from ..quantity_request import Offer, Request


def _selection(fields, project):
    # No callbacks or string coercion. These structures contain literal
    # metadata, including every issue, locator and rendered output slot.
    return json.dumps(
        (fields, project.readings, project.calcs, project.specs),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def checked_links(graph):
    # The dependency index is used by selective repairs. It must agree in
    # both directions with the actual relationships being reported.
    expected = set()
    proofs = set()
    for first, role, last in graph.links:
        if role in DEPENDENCY:
            expected.add((last, first) if role == "derived-from" else (first, last))
        elif role == "checked-by":
            proofs.add((last, first))
    forward = {(x, y) for x, children in graph.downstream.items() for y in children}
    reverse = {(x, y) for y, parents in graph.upstream.items() for x in parents}
    checked = {(x, y) for x, subjects in graph.checked.items() for y in subjects}
    if expected != forward or expected != reverse or proofs != checked:
        raise ValueError("inconsistent calculation dependencies")
    return frozenset(graph.links)


@dataclass(frozen=True)
class Operand:
    quantity: Quantity
    readings: tuple[Reading, ...]
    proven: tuple[str, ...]

    def matches(self, project):
        q = self.quantity
        current = project.facts[q.id]
        # The closing audit enriches an inferred quantity with its verified
        # lineage. That annotation must keep the same governing records.
        if current == q:
            if project.audit_complete:
                return False
        elif current != replace(
            q,
            kind="observed",
            lineage=self.proven,
            alternatives=tuple(
                f"{r.value} {r.unit} @ {r.source.id}"
                for r in sorted(self.readings, key=lambda row: row.source.id)
                if r.source.id not in self.proven
            ),
        ):
            return False
        graph = project.graph
        return (
            graph.nodes.get(q.id) == current
            and tuple(project.evidence[q.id]) == self.readings
            and all(graph.nodes.get(row.source.id) == row.source for row in self.readings)
        )


def _derivations(project):
    # The project records definitions in topological order. Start at the
    # approved output and walk back to exactly the named primary readings.
    leaves = {"result"}
    derived = []
    for key in reversed(project.calcs):
        if key not in leaves:
            raise ValueError("unrelated calculation")
        leaves.remove(key)
        node = project.graph.nodes["calc/" + key]
        quantity = project.facts[key]
        proof = project.derivations[key]
        if (
            not isinstance(node, Calculation)
            or not isinstance(quantity, Quantity)
            or not isinstance(proof, Derivation)
            or node != proof.method
            or node.outputs != (key,)
            or proof.unit != quantity.unit
            or node.expression != project.calcs[key]["expression"]
            or quantity != project.graph.nodes.get(key)
        ):
            raise ValueError("inconsistent calculation step")
        leaves.update(node.inputs)
        derived.append((node, quantity))
    if not derived or not leaves or leaves != project.readings.keys():
        raise ValueError("unbound input")
    return tuple(derived)


@dataclass(frozen=True)
class ReviewBinding:
    instruction: str
    request: Request
    versions: tuple[tuple[str, str], ...]
    selection: str
    derived: tuple[tuple[Calculation, Quantity], ...]
    relations: tuple[PhysicalRelation, ...]
    operands: tuple[Operand, ...]
    links: frozenset[tuple[str, str, str]]
    destination: Deliverable
    requirement: Requirement
    expected: bytes

    @classmethod
    def capture(cls, project: Project, request, versions, fields, decisions, expected):
        graph = project.graph

        return cls(
            project.io.contracts.instruction,
            request,
            tuple(sorted(versions.items())),
            _selection(fields, project),
            _derivations(project),
            project.relations,
            tuple(
                Operand(project.facts[key], tuple(project.evidence[key]), decisions[key].proven)
                for key in sorted(project.readings)
            ),
            checked_links(graph),
            graph.nodes[stable("file", request.path)],
            graph.nodes[stable("req", request.path)],
            expected,
        )

    def _delivery_matches(self, project):
        destination, requirement = self.destination, self.requirement
        if project.saved:
            if project.saved != {self.request.path: self.expected}:
                return False
            destination = replace(destination, read_back="PASS", version=sha(self.expected))
            requirement = replace(requirement, status="PASS")
        elif project.audit_complete:
            return False
        nodes = project.graph.nodes
        return nodes.get(destination.id) == destination and nodes.get(requirement.id) == requirement

    def matches(self, offer: Offer, *, review: bool):
        project = offer.project
        graph = project.graph
        # begin_review marks *every* node unconfirmed before any task I/O.
        # A closing read can test its own bytes in that state. Only reconcile
        # may restore confirmation after all source and output reads finish.
        if graph.unconfirmed and not (
            review and project.audit_complete and graph.unconfirmed == graph.nodes.keys()
        ):
            return False
        return (
            self.instruction == project.io.contracts.instruction
            and self.request == offer.spec
            and self.expected == offer.expected
            and self.versions == tuple(sorted(offer.versions.items()))
            and project.source_versions == offer.versions
            and project.relations == self.relations
            and not project.incomplete
            and not graph.stale
            and project.evidence.keys() == project.readings.keys()
            and project.facts.keys() == project.readings.keys() | project.calcs.keys()
            and project.derivations.keys() == project.calcs.keys()
            and self.selection == _selection(offer.fields, project)
            and self.derived == _derivations(project)
            and self._delivery_matches(project)
            and self.links == checked_links(graph)
            and all(entry.matches(project) for entry in self.operands)
        )
