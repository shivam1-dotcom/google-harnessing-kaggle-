"""Check the arithmetic and graph of a linked project before each publication.

Only a successful proof can be reused. Its scope is one project, one fixed
expression and an exact tuple of immutable operands and answer. A source
change therefore invalidates just the proofs whose inputs change. Primary
evidence checks and independent physical relations remain separate.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from time import perf_counter

from ..evidence import Calculation, Graph, Quantity, describe
from . import Check, State, result
from .arithmetic import evaluate_terms


@dataclass
class Derivation:
    method: Calculation
    unit: str
    verified: tuple[tuple[Decimal | None, Fraction | None, str], ...] = ()
    paths: tuple[str, ...] | None = None
    evaluations: int = 0

    def inspect(self, graph: Graph, facts: dict[str, Quantity], plan: dict | None) -> Check:
        start = perf_counter()
        node = self.method
        (key,) = node.outputs
        if self.paths is None:
            self.paths = graph.outputs(key)

        def report(state, observation, expected):
            return result(
                "arithmetic/" + key,
                state,
                observation,
                expected,
                start=start,
                outputs=self.paths,
                evidence=(node.id, *node.inputs),
                unit=self.unit,
                reason="Recalculate from the recorded expression and its exact inputs.",
            )

        answer = facts.get(key)
        if (
            not plan
            or plan.get("key") != key
            or plan.get("expression") != node.expression
            or plan.get("unit") != self.unit
            or graph.nodes.get(node.id) != node
            or graph.upstream.get(node.id) != set(node.inputs)
            or graph.upstream.get(key) != {node.id}
            or answer is None
            or answer.unit != self.unit
            or answer.lineage != node.inputs
        ):
            return report(State.FAIL, "changed derivation", "original expression, inputs and unit")

        try:
            inputs = tuple(facts[k] for k in node.inputs)
            quantities = (*inputs, answer)
            if any(
                q.id != k or q != graph.nodes.get(k)
                for k, q in zip((*node.inputs, key), quantities, strict=True)
            ):
                return report(State.FAIL, "inconsistent graph", "same quantities in plan and graph")
            # A new citation still needs its source check. It cannot change
            # arithmetic if every unit and exact operand remained identical.
            signature = tuple((q.value, q.exact, q.unit) for q in quantities)
            if self.verified != signature:
                self.evaluations += 1
                values = {q.id: (q.magnitude, q.unit) for q in inputs}
                if node.root_places is None:
                    expected = evaluate_terms(node.expression, values, self.unit)
                else:
                    expected = evaluate_terms(
                        node.expression, values, self.unit, root_places=node.root_places
                    )
                if answer.magnitude != expected:
                    return report(State.FAIL, describe(answer.magnitude), describe(expected))
                self.verified = signature
        except (ArithmeticError, KeyError, ValueError, TypeError, RecursionError):
            return report(State.UNKNOWN, "unresolved expression", "exact calculation")
        return report(
            State.PASS,
            "agrees",
            "exact calculation" if node.root_places is None else "verified display rounding",
        )
