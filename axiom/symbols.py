"""Task-local shorthand for a calculator, without guessing a physical law.

Keep the underlying graph identifiers and source locators unchanged. A unit
match is necessary, never sufficient. Generate a few terms using dimensions
alone, independent of numerical observations or any expected result.
"""

from __future__ import annotations

import keyword
import re
from itertools import combinations

from .evidence import ZERO, unit

PHYSICAL = {
    "m": "length",
    "m2": "area",
    "m3": "volume",
    "kg": "mass",
    "s": "time",
    "Hz": "frequency",
    "A": "current",
    "V": "voltage",
    "ohm": "resistance",
    "N": "force",
    "Pa": "pressure",
    "W": "power",
    "m/s": "speed",
    "m/s2": "acceleration",
    "kg/m3": "density",
}
VARIABLE = re.compile(r"(?<![\w.])[a-zA-Z][a-zA-Z_0-9]*\b")


def symbols(catalog, columns, record, identifiers, attributes):
    """Name only eligible records. Deduplicate after normalization."""
    reserved = {"record", *columns, *catalog, *keyword.kwlist}
    result = {}
    for key, item in catalog.items():
        match = item["match"]
        ids = {v for k, v in match.items() if k in identifiers}
        if record and ids and record not in ids:
            continue
        label = item["field"]
        if label in {"value", "reading", "amount", "measurement", "number"}:
            fields = [v for k, v in match.items() if k in attributes]
            label = fields[0] if len(fields) == 1 else PHYSICAL.get(item["unit"], label)
        name = re.sub("[^a-z0-9]+", "_", label.lower()).strip("_")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", name):
            name = "quantity"
        if name in reserved or re.fullmatch(r"v\d+", name):
            name = "input_" + name
        base = name
        suffix = 1
        while name in reserved:
            suffix += 1
            name = f"{base}_{suffix}"
        reserved.add(name)
        result[name] = key
    return result


def bind(text: str, aliases: dict[str, str]) -> str:
    """Substitute whole ASCII identifiers. The ordinary AST allowlist still applies."""
    if len(text) > 512 or not text.isascii():
        raise ValueError("use a short arithmetic expression with named symbols")
    return VARIABLE.sub(lambda m: aliases.get(m[0], m[0]), text)


def choices(operands: dict[str, str], target: str) -> list[str]:
    """Find the shortest matching dimensions in distinct terms, with bounded search.

    Do not suggest cancellations, arbitrary scale factors, or products with
    dimensionless inputs. A coefficient still depends on the physical model.
    """
    if not 1 <= len(operands) <= 10:
        return []
    want = unit(target)[1]
    if want == ZERO:
        return []
    dims = {k: unit(u)[1] for k, u in operands.items()}
    items = [k for k, dim in dims.items() if dim != ZERO]
    for size in range(1, min(4, len(items)) + 1):
        hits = []
        for subset in combinations(items, size):
            powers = tuple(sum(dims[k][i] for k in subset) for i in range(len(ZERO)))
            if powers == want:
                hits.append("*".join(subset))
            elif size > 1:
                for denom in subset:
                    if all(a - 2 * b == c for a, b, c in zip(powers, dims[denom], want, strict=True)):
                        hits.append("*".join(k for k in subset if k != denom) + "/" + denom)
            if len(hits) > 4:
                return []
        if hits:
            return hits
    return []
