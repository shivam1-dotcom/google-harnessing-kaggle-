"""Cross-check a saved numeric claim even when a script or app generated the file."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import perf_counter

import taskbridge

from ..evidence import (
    Calculation,
    Deliverable,
    Graph,
    Quantity,
    convert,
    evaluate,
    expression,
    key_name,
    number,
    stable,
    unit,
)
from ..io import MAX_PROJECT, TaskIO
from . import Check, State, compare, result
from .sources import read_primary, resolve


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
) -> ClaimAudit:
    """No draft value enters the source parser. Read the saved output last."""
    start = perf_counter()
    graph = Graph()
    path = io.path(output["path"])
    key = stable("claim", output, formula)
    meta = {"outputs": (path,), "unit": unit_label, "start": start}

    def unknown(msg):
        return ClaimAudit(
            result(key, State.UNKNOWN, msg, "independent primary evidence", **meta), graph
        )

    if not 1 <= len(inputs) <= 24 or not 0 <= number(tolerance):
        raise ValueError("invalid inputs or tolerance")
    try:
        names = expression(formula)[1]
        facts = {}
        evidence = []
        lineages = set()
        blocks = {}
        for field in inputs:
            name = key_name(field["key"])
            if name in facts or not 1 <= len(field["sources"]) <= 12:
                return unknown("ambiguous IDs or sources")
            readings = []
            for loc in field["sources"]:
                source_path = io.path(loc["path"])
                if (
                    source_path == path
                    or source_path in io.written
                    or source_path in io.contracts.outputs
                ):
                    return unknown("output cannot be primary evidence")
                if source_path not in blocks:
                    blocks[source_path] = await io.read(source_path)
                    if sum(map(len, blocks.values())) > MAX_PROJECT:
                        return unknown("source budget")
                reading = await asyncio.to_thread(
                    read_primary, blocks[source_path], {**loc, "path": source_path}
                )
                readings.append(reading)
                graph.put(reading.source)
                lineages.add(reading.source.lineage)
                io.contracts.sources.add(source_path)
            expected = resolve(readings, field["unit"], field.get("frame", frame))
            if expected.state != State.PASS:
                return unknown(expected.reason)
            q = Quantity(
                name,
                expected.value,
                field["unit"],
                unit(field["unit"])[2],
                frame=field.get("frame", frame),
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
        calculated = evaluate(formula, facts, unit_label)
        calc = graph.put(Calculation(stable("calc", formula), formula, names, 10, (), (key,)))
        for name in names:
            graph.link(calc, "derived-from", name)
        actual = await asyncio.to_thread(read_primary, await io.read(path), {**output, "path": path})
        if actual.source.lineage in lineages:
            return unknown("output reuses the same source lineage")
        if frame and actual.source.frame != frame:
            return unknown("output frame mismatch")
        value = convert(actual.value, actual.unit, unit_label)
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
                abs(value - calculated) <= number(tolerance),
                value,
                calculated,
                evidence=tuple(evidence),
                tolerance=str(tolerance),
                **meta,
            ),
            graph,
        )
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
