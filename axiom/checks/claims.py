"""Cross-check a saved numeric claim even when a script or app generated the file."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import perf_counter

import taskbridge

from ..control import Budget
from ..evidence import (
    Calculation,
    Deliverable,
    Graph,
    Quantity,
    describe,
    evaluate_exact,
    exact_convert,
    expression,
    key_name,
    number,
    stable,
    unit,
)
from ..io import TaskIO
from . import Check, State, compare, result
from .reading import Reader, primary_path
from .recalculation import RecalculationError, saved_reading
from .sources import common_frame, evidence_ids, pdf_series, resolve


@dataclass
class ClaimAudit:
    check: Check
    graph: Graph


async def audit_claim(
    io: TaskIO,
    inputs: list[dict],
    formula: str,
    output: dict,
    unit_label: str,
    tolerance: float = 0,
    frame: str = "",
    *,
    budget: Budget | None = None,
) -> ClaimAudit:
    """No draft value enters the source parser. Read the saved output last."""
    start = perf_counter()
    graph = Graph()
    path = io.path(output["path"])
    key = stable("claim", output, formula)
    meta = {"outputs": (path,), "unit": unit_label, "start": start}

    def unknown(msg, *, sources=()):
        return ClaimAudit(
            result(
                key,
                State.UNKNOWN,
                msg,
                "independent primary evidence",
                evidence=sources,
                reason=msg if sources else "",
                **meta,
            ),
            graph,
        )

    if not 1 <= len(inputs) <= 24 or not 0 <= number(tolerance):
        raise ValueError("invalid inputs or tolerance")
    try:
        names = expression(formula)[1]
        facts = {}
        evidence = []
        lineages = set()
        if any(not 1 <= len(field["sources"]) <= 12 for field in inputs):
            return unknown("ambiguous IDs or sources")
        required = frozenset(
            primary_path(io, loc["path"], path) for field in inputs for loc in field["sources"]
        )
        reader = Reader(
            io, budget, output=path, required_paths=required, parsed=getattr(io, "parsed", {})
        )
        reader.plan_pages(loc for field in inputs for loc in field["sources"])
        for field in inputs:
            name = key_name(field["key"])
            if name in facts:
                return unknown("ambiguous IDs or sources")
            readings, incomplete = await reader.gather(field["sources"], (path,))
            for reading in readings:
                reading.record(graph)
                for notice in reading.notices:
                    io.contracts.sources.add(notice.path)
                lineages.add(reading.source.lineage)
                io.contracts.sources.add(reading.source.path)
            binding = field.get("frame") or frame
            if frame and binding != frame:
                return unknown("input frame contradicts the required frame")
            expected = resolve(readings, field["unit"], binding, incomplete=incomplete)
            if expected.state != State.PASS:
                return unknown(expected.reason, sources=evidence_ids(readings))
            # The binding's dimensions and every active issue were checked
            # above. Evaluate from the original printed value so a repeating
            # unit ratio is never truncated before a later multiplication.
            primary = next(r for r in readings if r.source.id == expected.proven[0])
            q = Quantity(
                name,
                primary.value,
                primary.unit,
                unit(primary.unit)[2],
                frame=primary.source.frame,
                kind="observed",
                lineage=expected.proven,
            )
            graph.put(q)
            for source in expected.proven:
                graph.link(name, "derived-from", source)
            facts[name] = q
            evidence.extend(expected.proven)
        if set(names) != facts.keys():
            return unknown("operand list does not match calculation")
        frames = {q.frame for q in facts.values() if q.frame}
        if len(frames) > 1:
            return unknown("primary readings use incompatible coordinate frames")
        calculated = evaluate_exact(formula, facts, unit_label)
        calc = graph.put(Calculation(stable("calc", formula), formula, names, 10, (), (key,)))
        for name in names:
            graph.link(calc, "derived-from", name)
        raw = await io.read(path)
        if path.lower().endswith(".pdf"):
            (actual,) = await pdf_series(
                raw,
                {**output, "path": path},
                cache=reader.pdf_cache(),
                seconds=budget.left if budget else 12,
            )
        else:
            actual = await asyncio.to_thread(
                saved_reading, raw, {**output, "path": path}, cache=reader.parsed
            )
        if actual.source.lineage in lineages:
            return unknown("output reuses the same source lineage")
        printed = common_frame([actual], frame)
        if printed is None or (printed and frames and printed not in frames):
            return unknown("output frame mismatch")
        # A number may agree while its printed issue explicitly disqualifies it.
        # Keep unmarked, unique results valid. Do not treat the output as a
        # second independent primary source or let it set the expected value.
        issue = resolve([actual], unit_label, frame)
        if issue.state != State.PASS:
            return unknown("saved observation unresolved. " + issue.reason)
        value = exact_convert(actual.value, actual.unit, unit_label)
        matches = abs(value - calculated) <= number(tolerance)
        if actual.computed:
            evidence.append(path + "#" + actual.computed.address)
            for variant in (actual.computed.binary, actual.computed.display):
                if variant is None:
                    continue
                other = exact_convert(variant, actual.unit, unit_label)
                if (abs(other - calculated) <= number(tolerance)) != matches:
                    return unknown("claim decision depends on workbook precision or cache")
        dest = graph.put(
            Deliverable(
                key,
                path,
                path.rsplit(".", 1)[-1],
                (actual.source.locator,),
                (calc,),
                version=actual.source.lineage,
                read_back="PASS",
            )
        )
        graph.link(calc, "written-to", dest)
        return ClaimAudit(
            compare(
                key,
                matches,
                describe(value),
                describe(calculated),
                evidence=tuple(evidence),
                tolerance=str(tolerance),
                **meta,
            ),
            graph,
        )
    except RecalculationError as exc:
        return unknown(str(exc))
    except (
        ValueError,
        OSError,
        KeyError,
        IndexError,
        TypeError,
        ArithmeticError,
        ImportError,
        taskbridge.TaskError,
    ) as exc:
        return unknown(type(exc).__name__ + " or unsupported claim format")
