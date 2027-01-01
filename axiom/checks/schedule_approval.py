"""An approval covers the reviewed register, its method and one delivery."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, is_dataclass, replace
from decimal import Decimal
from fractions import Fraction

from ..io import sha
from ..repair import Regression
from . import State, result
from .review_binding import checked_links


def _encode(value):
    # Include the relation type as well as its operands and units. Two
    # different laws can share a set of fields.
    if is_dataclass(value) and not isinstance(value, type):
        return [type(value).__module__, type(value).__qualname__, asdict(value)]
    if isinstance(value, Decimal) and value.is_finite():
        return ["decimal", str(value)]
    if isinstance(value, Fraction):
        return ["fraction", value.numerator, value.denominator]
    raise ValueError("unrecognized schedule metadata")


def digest(*fields):
    # Preserve iteration order. It determines the headings, symbol table
    # and row presentation even when unordered dictionaries compare equal.
    data = json.dumps(fields, default=_encode, allow_nan=False, separators=(",", ":"))
    return sha(data.encode())


def plan_digest(project, *, preview=None):
    graph = project.graph
    if (
        graph.stale
        or graph.unconfirmed
        or project.saved
        or any(q != graph.nodes.get(k) for k, q in project.facts.items())
    ):
        raise ValueError("schedule plan changed before publication")
    nodes = dict(graph.nodes)
    if preview is not None:
        # The writer re-reads cited records before rendering. Predict the
        # issue labels from the independent register used in the preview.
        # During delivery use the actual versions, never this prediction.
        from ..render import citations

        issues = {k: tuple(item["issues"]) for row in preview.forms for k, item in row.catalog.items()}
        for key in {k for spec in project.specs.values() for k in citations(spec)}:
            if not issues[key]:
                raise ValueError("no reviewed issue for a citation")
            nodes[key] = replace(nodes[key], revisions=issues[key])
    return digest(
        project.policy,
        project.io.contracts.instruction,
        project.readings,
        project.calcs,
        project.specs,
        project.relations,
        sorted(nodes.items()),
        sorted(checked_links(graph)),
    )


@dataclass(frozen=True)
class ScheduleDelivery:
    instruction: str
    sources: tuple[tuple[str, str], ...]
    outputs: tuple[tuple[str, str], ...]

    @classmethod
    def capture(cls, instruction, versions, proposed):
        return cls(
            instruction,
            tuple(sorted(versions.items())),
            tuple(sorted((p, sha(data)) for p, data in proposed.items())),
        )

    def require(self, proposed):
        # Subsequent jobs can use unrelated paths. Neither an ordinary
        # write nor a later source correction can change the approved files.
        if any(p in proposed for p, _ in self.sources):
            raise Regression("preserve the approved schedule sources")
        overlap = False
        for path, expected in self.outputs:
            if path in proposed:
                if sha(proposed[path]) != expected:
                    raise Regression("schedule changed after approval, review again")
                overlap = True
        return dict(self.sources) if overlap else {}

    def check(self, instruction, sources, outputs):
        valid = (
            self.instruction == instruction
            and all(sources.get(k) == v for k, v in self.sources)
            and all(outputs.get(k) == v for k, v in self.outputs)
        )
        return result(
            "schedule/approval",
            State.PASS if valid else State.UNKNOWN,
            "current" if valid else "changed or incomplete",
            "same reviewed schedule, source versions and saved files",
            outputs=tuple(k for k, _ in self.outputs),
            reason="" if valid else "Reopen the schedule and review current inputs before use.",
        )
