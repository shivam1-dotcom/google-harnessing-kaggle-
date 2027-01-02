"""Independent invariants on saved table rows, with explicit method applicability.

Each mapping supplies column names, not worker-computed totals. Optional limits
are taken from the rows. Nothing here certifies a standard or a safe design.
"""

from __future__ import annotations

import csv
from fractions import Fraction
from functools import lru_cache
from time import perf_counter

from ..evidence import exact_unit, number, unit
from . import Check, State, compare, feeder, result
from .accumulation import SIGNALS, segment
from .recalculation import RecalculationError, recalculate
from .sheet_view import StoredNumber
from .sources import (
    Computed,
    Formula,
    heading_unit,
    identifier,
    measurement_rows,
    rows_from,
    table_records,
    workbook,
)
from .statics import reduce_loads

METHODS = {
    "linear_accumulation": {"x": "coordinate", "rate": "per x", "total": "accumulated"},
    "vertical_equilibrium": {"x": "m", "force": "N"},
    "two_support_actions": {
        "a": "m",
        "b": "m",
        "start": "m",
        "end": "m",
        "line_from": "N/m",
        "line_to": "N/m",
        "at": "m",
        "point": "N",
        "couple": "N*m",
        "left": "N",
        "right": "N",
    },
    "rectangular_clearance": {
        "west": "m",
        "east": "m",
        "south": "m",
        "north": "m",
        "x_min": "m",
        "x_max": "m",
        "y_min": "m",
        "y_max": "m",
        "setback": "m",
    },
    "two_wire_dc": {
        "current": "A",
        "length": "m",
        "resistance_per_m": "ohm/m",
        "nominal": "V",
        "drop": "V",
        "limit": "%",
        "ampacity": "A",
        "factor": "1",
    },
    "balanced_three_phase": feeder.FIELDS,
    "steady_sensible_heat": {
        "time": "s",
        "sample_time": "s",
        "mass_flow": "kg/s",
        "specific_heat": "J/kg/K",
        "temperature_rise": "K",
        "heat": "W",
    },
    "mass_balance": {
        "time": "s",
        "sample_time": "s",
        "inflow": "kg/s",
        "outflow": "kg/s",
        "storage_rate": "kg/s",
    },
}
EXPLANATIONS = {
    "linear_accumulation": "Signed piecewise linear rate over strictly increasing x. Checks total changes only. Print units. Supply frame for spatial x. Use expected_ids in sequence.",
    "two_support_actions": "Per case supports a < b, reactions left/right. One linear load from start to end, point force at x=at, external couple. Use signed upward forces and CCW moments, zeros for absent loads. Require common frame.",
    "vertical_equilibrium": "signed vertical forces at x positions, including support reactions. Use resultants at centroids for distributed loads. No other applied moments.",
    "rectangular_clearance": "axis-aligned rectangular site and object in the same project frame, uniform setback.",
    "two_wire_dc": "resistive equal outgoing and return conductors. One-way length, single-conductor resistance per length at operating temperature, project-supplied derating and percent limit.",
    "balanced_three_phase": "Sinusoidal lagging load. Total active power, line current, line-to-line nominal and projected drop, one-way length, series r and x. Project limits only.",
    "steady_sensible_heat": "single-phase, constant specific heat, same-time signed temperature difference in K, no other heat terms.",
    "mass_balance": "same-time rates on a common control volume, signed rate of storage.",
}


def printed_unit(row: dict, column: str) -> str:
    value = row.get(column + "_unit")
    return "" if value is None else str(value).strip()


def _label(column: str, printed: str, scalar: bool) -> str:
    caption = heading_unit(column)
    if printed and caption and exact_unit(printed) != exact_unit(caption):
        raise ValueError("unit labels disagree")
    if not printed and not caption and not scalar:
        raise ValueError("missing dimensional label")
    return printed or caption or "1"


def label(row: dict, column: str, *, scalar: bool = False) -> str:
    """Require printed units in the header (or an adjacent explicit unit column)."""
    return _label(column, printed_unit(row, column), scalar)


def _scale(column: str, printed: str, target: str) -> Fraction:
    measured = _label(column, printed, target == "1")
    scale, dim, _ = exact_unit(measured)
    wanted, required, _ = exact_unit(target)
    if dim != required:
        raise ValueError("incompatible dimensions")
    return scale / wanted


def measure(row: dict, column: str, target: str, *, scale_for=_scale) -> Fraction:
    ratio = scale_for(column, printed_unit(row, column), target)
    raw = row[column]
    value = raw if isinstance(raw, Fraction) else Fraction(number(raw))
    return value if ratio == 1 else value * ratio


def invariant(
    raw: bytes,
    path: str,
    method: str,
    columns: dict[str, str],
    *,
    applicable: bool | None,
    id_column: str,
    expected_ids: list[str] | None = None,
    sheet: str = "",
    frame: str = "",
    frame_column: str = "",
    tolerance: float | str = 1e-6,
    evidence: tuple[str, ...] = (),
    truncated: bool = False,
) -> list[Check]:
    start = perf_counter()
    base = {"outputs": (path,), "evidence": tuple(evidence), "start": start}
    prefix = "engineering/" + path + "/" + method

    def unknown(why):
        return [result(prefix, State.UNKNOWN, why, "sufficient applicable data", **base)]

    if applicable is False:
        return [result(prefix, State.NA, "inapplicable", "", **base)]
    if applicable is not True or method not in METHODS or truncated or not raw:
        return unknown("method not established or incomplete file")
    outcomes = []
    try:
        tol = Fraction(number(tolerance))
        if not 0 <= tol <= Fraction(1, 100):
            raise ValueError("tolerance must be a fraction <= 0.01")
        required = METHODS[method]
        if (
            set(required) - columns.keys()
            or len({columns[k] for k in required}) != len(required)
            or id_column in columns.values()
        ):
            return unknown("missing or aliased columns")
        if path.lower().endswith(".xlsx"):
            with workbook(raw) as book:
                sheet = sheet or book.worksheets[0].title
                rows, visibility = measurement_rows(raw, book, sheet)
            records = table_records(rows)
            # The balance uses these identities, units and frames even when
            # none of their cells appear in a spreadsheet formula.
            quantities = {columns[k] for k in required}
            material = {id_column, *quantities, *(name + "_unit" for name in quantities)}
            if frame_column:
                material.add(frame_column)
            used = [i for i, name in enumerate(records[0], 1) if name in material]
            try:
                visibility.require(range(1, len(rows) + 1), used)
            except ValueError:
                return unknown("a measurement, identifier, unit or frame is concealed")
        else:
            records = table_records(rows_from(raw, path, sheet))
        if method == "balanced_three_phase" and any(
            label(row, columns["phases"], scalar=True) != "1" for row in records
        ):
            return unknown("phase count must be unscaled")
        if any(
            isinstance(r.get(id_column), Formula) or str(r.get(id_column, "")).lstrip().startswith("=")
            for r in records
        ):
            return unknown("a calculated ID needs independent evaluation")
        ids = [str(r.get(id_column) if r.get(id_column) is not None else "").strip() for r in records]
        if not records or len(records) > 10000:
            return unknown("empty or excessive rows")
        if (
            not all(ids)
            or len(ids) != len(set(ids))
            or (
                expected_ids is not None
                and (
                    not isinstance(expected_ids, list)
                    or len(expected_ids) != len(ids)
                    or set(ids) != set(map(str, expected_ids))
                    or (method == "linear_accumulation" and ids != list(map(str, expected_ids)))
                )
            )
        ):
            return [result(prefix + "/coverage", State.FAIL, ids, expected_ids or "unique IDs", **base)]
        outcomes.append(
            result(
                prefix + "/coverage",
                State.PASS if expected_ids is not None else State.UNKNOWN,
                len(ids),
                len(expected_ids) if expected_ids is not None else "required ID list missing",
                **base,
            )
        )
        spatial = method in {"rectangular_clearance", "two_support_actions", "vertical_equilibrium"}
        if method == "linear_accumulation":
            if len(records) < 2:
                return unknown("need two or more samples")
            keys = ("x", "rate", "total")
            axes = tuple(unit(label(records[0], columns[k]))[2] for k in keys)
            if axes not in SIGNALS:
                return unknown("unsupported coordinate, rate and total dimensions")
            spatial = axes[0] != "s"
            required = dict(zip(keys, axes, strict=True))
        if spatial or frame != "" or frame_column != "":
            # A moment can balance numerically across unrelated origins. Require
            # a real project reference, independent of row IDs, values and units.
            try:
                if not isinstance(frame, str) or identifier(frame) != frame:
                    raise ValueError
            except ValueError:
                return unknown("specify an established common project frame")
            reserved = {id_column, *columns.values(), *(columns[k] + "_unit" for k in required)}
            if (
                not isinstance(frame_column, str)
                or not frame_column.strip()
                or frame_column in reserved
                or any(r.get(frame_column) != frame for r in records)
            ):
                return unknown("missing, reused or inconsistent project frame column")
        # Derive exact ratios from the supplied decimal lexemes. Neither measuring
        # a small difference nor comparing a hard limit may round a reading.
        # Only repeated unit metadata can be reused. Include the row's own
        # companion unit in the key and discard the cache with this one audit.
        scale_for = lru_cache(maxsize=128)(_scale)
        mapped = [columns[k] for k in required]
        formulas = [r[key] for r in records for key in mapped if isinstance(r[key], Formula)]
        replay = recalculate(raw, sheet, formulas) if formulas else {}
        if sheet:
            for row in records:
                for key in mapped:
                    cell = row[key]
                    if isinstance(cell, StoredNumber):
                        replay[cell.position] = Computed.literal(cell, sheet)

        def measurements(version):
            for original in records:
                row = original
                if replay:
                    row = original.copy()
                    for col in mapped:
                        f = original[col]
                        if isinstance(f, (Formula, StoredNumber)):
                            value = replay[f.position]
                            observed = getattr(value, version)
                            row[col] = value.exact if observed is None else observed
                yield {k: measure(row, columns[k], u, scale_for=scale_for) for k, u in required.items()}

        def assess(version):
            return _evaluate(list(measurements(version)), method, required, ids, prefix, base, tol)

        initial = assess("exact")
        if replay:
            # Relative closeness of the numerical values is insufficient for a
            # hard boundary. Repeat the physical test without softening its limits.
            expected = [(c.key, c.state) for c in initial]
            for version in ("binary", "display"):
                if any(getattr(v, version) not in (None, v.exact) for v in replay.values()):
                    if [(c.key, c.state) for c in assess(version)] != expected:
                        return unknown("a physical decision changes under workbook rounding or cache")
            review = {
                **base,
                "evidence": (
                    *base["evidence"],
                    *(path + "#" + v.address for v in list(replay.values())[:16]),
                ),
            }
            outcomes.append(
                result(
                    prefix + "/recalculation",
                    State.PASS,
                    len(replay),
                    "supported saved calculations with stable checks",
                    **review,
                )
            )
        outcomes.extend(initial)
    except RecalculationError as exc:
        return unknown(str(exc))
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        ArithmeticError,
        ImportError,
        OSError,
        csv.Error,
    ) as exc:
        return unknown(type(exc).__name__ + " while reading units or quantities")
    return outcomes


def _controlling_moment(
    points: list[tuple[Fraction, Fraction]], resultant: Fraction, total: Fraction
) -> tuple[Fraction, Fraction, Fraction]:
    """Return the origin, residual and scale at the worst relative moment.

    Use sorted, nonzero vertical loads at two or more distinct stations. Between
    stations, each of +/- residual minus tolerance times the absolute moment
    sum is linear. Outside the span neither can increase away from the span
    if the force test holds. It therefore suffices to test all loaded stations.
    """
    prev = points[0][0]
    moment = sum(f * (x - prev) for x, f in points)
    scale = sum(abs(f) * (x - prev) for x, f in points)
    pivot, worst, bound = prev, moment, scale
    left = Fraction(0)
    for x, f in points:
        # Moving the datum increases all left arms and decreases the right
        # arms. Update both sums once per station, including coincident loads.
        if x != prev:
            dx = x - prev
            moment -= resultant * dx
            scale += (2 * left - total) * dx
            prev = x
            # Compare exact ratios. For equal ratios report the tighter bound.
            a, b = abs(moment) * bound, abs(worst) * scale
            if a > b or (a == b and scale < bound):
                pivot, worst, bound = x, moment, scale
        left += abs(f)
    return pivot, worst, bound


def _evaluate(data, method, required, ids, prefix, base, tol):
    """Check one numerical interpretation of the saved, unit-normalized rows."""
    outcomes = []

    def unknown(why):
        return [result(prefix, State.UNKNOWN, why, "sufficient applicable data", **base)]

    def test(name, ok, obs, exp, unit="", allowed=0):
        outcomes.append(
            compare(prefix + "/" + name, ok, obs, exp, unit=unit, tolerance=str(allowed), **base)
        )

    def near(name, a, b, unit, scale=None):
        # Fractional tolerance has no implicit absolute floor in SI units.
        bound = tol * (max(abs(a), abs(b)) if scale is None else scale)
        test(name, abs(a - b) <= bound, a, b, unit, bound)

    if method == "linear_accumulation":
        for i, next_row in enumerate(data[1:], start=1):
            prev = data[i - 1]
            try:
                expected = segment(prev["x"], next_row["x"], prev["rate"], next_row["rate"])
            except ValueError:
                test(
                    "order/" + ids[i],
                    False,
                    next_row["x"],
                    "greater than " + str(prev["x"]),
                    required["x"],
                )
                continue
            change = next_row["total"] - prev["total"]
            near(
                "delta/" + ids[i],
                change,
                expected,
                required["total"],
                max(abs(change), abs(expected)),
            )
        return outcomes
    if method == "vertical_equilibrium":
        points = sorted((p["x"], p["force"]) for p in data if p["force"])
        if not points:
            return unknown("all-zero free body")
        if points[0][0] == points[-1][0]:
            return unknown("need at least two distinct loaded stations")
        resultant = sum(f for _, f in points)
        total = sum(abs(f) for _, f in points)
        near("vertical", resultant, 0, "N", total)
        pivot, moment, scale = _controlling_moment(points, resultant, total)
        bound = tol * scale
        outcomes.append(
            compare(
                prefix + "/moment",
                abs(moment) <= bound,
                moment,
                0,
                unit="N*m",
                tolerance=str(bound),
                reason=f"Controlling moment about x = {pivot} m in the common frame"[:512],
                **base,
            )
        )
        return outcomes
    for key, row in zip(ids, data, strict=True):
        if method == "two_support_actions":
            left, right = row["left"], row["right"]
            try:
                actions = reduce_loads(**{k: v for k, v in row.items() if k not in {"left", "right"}})
            except ValueError:
                test(
                    key + "/range",
                    False,
                    "invalid geometry",
                    "distinct ordered supports and a valid loaded segment",
                )
                continue
            moment = right * actions.distance
            near(
                key + "/vertical",
                actions.force + left + right,
                0,
                "N",
                actions.force_scale + abs(left) + abs(right),
            )
            near(
                key + "/moment",
                actions.moment + moment,
                0,
                "N*m",
                actions.moment_scale + abs(moment),
            )
        elif method == "rectangular_clearance":
            valid = (
                row["west"] < row["east"]
                and row["south"] < row["north"]
                and row["x_min"] < row["x_max"]
                and row["y_min"] < row["y_max"]
                and row["setback"] >= 0
            )
            clear = min(
                row["x_min"] - row["west"],
                row["east"] - row["x_max"],
                row["y_min"] - row["south"],
                row["north"] - row["y_max"],
            )
            test(key + "/containment", valid and clear >= row["setback"], clear, row["setback"], "m")
        elif method == "balanced_three_phase":
            feeder.verify(row, key, tol, test)
        elif method == "two_wire_dc":
            amps, length = row["current"], row["length"]
            if (
                min(amps, length, row["resistance_per_m"], row["ampacity"]) < 0
                or row["nominal"] <= 0
                or not 0 < row["factor"] <= 1
                or not 0 <= row["limit"] <= 100
            ):
                test(key + "/range", False, "invalid inputs", "valid conductor conditions")
                continue
            drop = 2 * amps * row["resistance_per_m"] * length
            near(key + "/drop", row["drop"], drop, "V")
            # Agreement can be approximate. The project maximum applies to
            # both the saved value and the independent calculation.
            percent = 100 * max(row["drop"], drop) / row["nominal"]
            test(key + "/limit", percent <= row["limit"], percent, row["limit"], "%")
            capacity = row["ampacity"] * row["factor"]
            test(key + "/derated", amps <= capacity, amps, capacity, "A")
        else:
            aligned = row["time"] == row["sample_time"]
            test(key + "/synchronous", aligned, row["sample_time"], row["time"], "s")
            if not aligned:
                continue
            if method == "steady_sensible_heat":
                if row["specific_heat"] <= 0 or row["mass_flow"] < 0:
                    test(key + "/range", False, "invalid flow or heat capacity", "physical inputs")
                    continue
                near(
                    key + "/energy",
                    row["heat"],
                    row["mass_flow"] * row["specific_heat"] * row["temperature_rise"],
                    "W",
                )
            elif method == "mass_balance":
                near(key + "/mass", row["inflow"] - row["outflow"], row["storage_rate"], "kg/s")
    return outcomes
