"""Check changes driven by a single rate ramp starting at zero.

Bind the question and printed roles before inspecting the worker's expression.
Do not infer linearity from dimensions alone. Other loading histories require
explicit samples and the independent linear_accumulation register check.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from ..evidence import convert, number, unit
from .accumulation import segment
from .relations import PhysicalRelation


@dataclass(frozen=True)
class AccumulatedChange(PhysicalRelation):
    coordinate: str = ""
    source_unit: str = ""
    slope: bool = False
    signed: bool = False

    def candidate(self):
        # A closed form using the named slope or endpoint. The independent
        # check integrates the transformed endpoints in canonical units.
        x, y = (key for _, key in self.factors)
        return f"{y}*{x}*{x}/2" if self.slope else f"{y}*{x}/2"

    def expected(self, facts):
        x, y = (facts[k] for _, k in self.factors)
        if x.frame and y.frame and x.frame != y.frame:
            raise ValueError("different coordinate references")
        extent = convert(x.value, x.unit, self.coordinate)
        level = convert(y.value, y.unit, self.source_unit)
        if extent <= 0 or not level or (level < 0 and not self.signed):
            raise ValueError("invalid extent or unsupported sign convention")
        endpoint = level * extent if self.slope else level
        zero = Decimal(0)
        return segment(zero, extent, zero, endpoint)


@dataclass(frozen=True)
class Process:
    quantity: str
    coordinate: str
    rate: str
    required: tuple[str, ...]
    axes: tuple[str, str, str]
    slope: bool = False


TIME = r"time|elapsed_time|duration|interval|period|elapsed|time_interval|t"
ENERGY = r"energy|work|electrical_energy|energy_used|energy_supplied"
ZERO = r"\s+(?:from|starting (?:at|from))\s+(?:zero|0)\b"
RAMP = (
    r"\s+(?:(?:rises?|increases?|falls?|decreases?|varies|changes?|ramps?)\s+linearly|(?:is )?linearly (?:increasing|decreasing|varying))"
    + ZERO
)
PROCESSES = (
    Process(
        r"work|energy|potential_energy|stored_energy|strain_energy|elastic_energy|spring_energy",
        r"compression|extension|deflection|stroke|displacement|travel|elongation",
        r"spring_constant|stiffness|spring_stiffness",
        (
            r"\blinear\s+(?:elastic\s+)?spring\b",
            r"\b(?:initially unloaded|unloaded (?:linear )?spring|zero initial (?:load|force)|initial (?:load|force) (?:is |of )?zero)\b",
            r"\b(?:strain energy|stored (?:elastic )?energy|elastic (?:potential )?energy|energy stored)\b",
        ),
        ("m", "N/m", "J"),
        True,
    ),
    Process(
        r"translation|displacement|travel|distance|distance_travelled|distance_traveled",
        TIME,
        r"acceleration|constant_acceleration|accel",
        (
            r"\b(?:from rest|initially (?:stationary|at rest)|zero initial (?:velocity|speed)|initial (?:speed|velocity) (?:is |of )?zero)\b",
            r"\b(?:constant|uniform) (?:linear )?acceleration\b",
            r"\b(?:straight(?:[- ]line)? (?:path|track|line|road|motion)|rectilinear|one[- ]dimensional)\b",
            r"\b(?:distance|translation|travel|displacement)\b",
        ),
        ("s", "m/s2", "m"),
        True,
    ),
    Process(
        ENERGY,
        TIME,
        r"final_power|end_power|power_end|terminal_power",
        (r"\bpower" + RAMP, r"\b(?:energy|work)\b"),
        ("s", "W", "J"),
    ),
    Process(
        r"volume|net_volume|total_volume|fluid_volume",
        TIME,
        r"(?:final|end|terminal)_(?:volumetric_)?flow(?:_rate)?|flow_end",
        (r"\b(?:volumetric|volume) flow(?: rate)?" + RAMP, r"\bvolume\b"),
        ("s", "m3/s", "m3"),
    ),
    Process(
        r"mass|net_mass|total_mass|fluid_mass",
        TIME,
        r"(?:final|end|terminal)_mass_flow(?:_rate)?|mass_flow_end",
        (r"\bmass flow(?: rate)?" + RAMP, r"\bmass\b"),
        ("s", "kg/s", "kg"),
    ),
)

QUALIFIED = re.compile(
    r"\b(?:non[- ]?linear|non[- ]?uniform|piecewise|varying acceleration|intermittent|"
    r"several|multiple|simultaneous|additional|combination|combined|sequence|phase [1-9]|"
    r"springs|series|parallel|pre[- ]?load\w*|hyster\w*|damp\w*|friction\w*|loss\w*|efficien\w*|"
    r"offset\w*|pre[- ]?compress\w*|stages?|delay\w*|decay\w*|plateau\w*|cycle\w*|"
    r"rotat\w*|torsion\w*|curved|slope\w*|reversal|reverses?|round[- ]?trip|"
    r"until|piece\w*|partial\w*|part of|rest of|initial segment|first half|then (?:stops|holds|remains|falls|accelerates|decelerates)|"
    r"except|instead|assum\w+ (?:a |an )?(?:non|variable)|non[- ]?zero initial|"
    r"(?:not|no|never|ignore|without|reject|incorrect|avoid)\s+(?:(?:a|an|use|the|assume|assumption|of|initially)\s+){0,4}"
    r"(?:linear|unloaded|zero|constant|uniform|from rest))\b|"
    r"\b\d+(?:\.\d+)?\s*(?:%|seconds?|minutes?|minutes? into|hours?|m/s|k?w|k?n|mm)\b",
    re.I,
)


def normal(term):
    return re.sub(r"[\s-]+", "_", term.strip().casefold())


def bind_ramps(instruction, catalog, aliases, columns) -> tuple[AccumulatedChange, ...]:
    """Only a unique stated process, coordinate, rate and requested change qualify."""
    if len(instruction) > 14000 or not catalog or not columns:
        return ()
    text = " ".join(instruction.casefold().split())
    if QUALIFIED.search(text):
        return ()
    possible = [p for p in PROCESSES if all(re.search(pattern, text) for pattern in p.required)]
    if len(possible) != 1:
        return ()
    process = possible[0]
    xunit, yunit, output = process.axes

    def roles(pattern, canonical):
        return [
            (name, k)
            for name, k in aliases.items()
            if re.fullmatch(pattern, normal(name)) and unit(catalog[k]["unit"])[2] == canonical
        ]

    x, y = roles(process.coordinate, xunit), roles(process.rate, yunit)
    target = [
        k
        for k, (label, units) in columns.items()
        if re.fullmatch(process.quantity, normal(label)) and unit(units)[2] == output
    ]
    if len(x) != 1 or len(y) != 1 or len(target) != 1 or x[0][1] == y[0][1]:
        return ()
    xv, yv = (number(catalog[b[0][1]]["value"]) for b in (x, y))
    signed = (
        bool(re.search(r"\b(?:signed|net)\b", text))
        and output in {"kg", "m3", "m", "J"}
        and xunit == "s"
    )
    if xv <= 0 or not yv or (yv < 0 and not signed):
        return ()
    if output == "m" and yv < 0 and not re.search(r"\bdisplacement\b", text):
        return ()
    caption = "integrate the linear rate from zero using its midpoint value" + (
        " after computing the endpoint from the constant slope" if process.slope else ""
    )
    return (
        AccumulatedChange(
            target[0],
            caption,
            (x[0], y[0]),
            output,
            coordinate=xunit,
            source_unit=yunit,
            slope=process.slope,
            signed=signed,
        ),
    )
