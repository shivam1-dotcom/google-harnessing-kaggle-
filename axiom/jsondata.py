"""Common JSON boundary for file evidence, tool arguments and app state."""

from __future__ import annotations

import json
import math
import sys
from decimal import Decimal


class InexactNumber(ValueError):
    """A normal JSON float would change the observation on reserialization."""


def wire_float(token: str) -> float:
    value = float(token)
    # Compare the shortest decimal emitted by the JSON encoder. This accepts
    # ordinary 0.1 and 1e-6 while distinguishing adjacent source identifiers.
    if not math.isfinite(value) or Decimal(str(value)) != Decimal(token):
        raise InexactNumber("use source text for a decimal that cannot round-trip")
    return value


def _reject(_):
    raise ValueError("nonstandard JSON number")


def _unique(items):
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError("duplicate object key")
    return obj


def _nesting(value, headroom):
    """Leave stack space for recursive field comparison and application reads.

    Some native decoders accept deeper containers than Python can traverse.
    Use one iterator per level so a wide array needs no auxiliary copy.
    """
    stack = [iter((value,))]
    while stack:
        for item in stack[-1]:
            if isinstance(item, (dict, list)):
                if len(stack) > headroom:
                    raise ValueError("unsupported JSON nesting")
                stack.append(iter(item.values() if isinstance(item, dict) else item))
                break
        else:
            stack.pop()


def decode(raw: bytes | str, *, parse_float=wire_float):
    try:
        value = json.loads(
            raw, object_pairs_hook=_unique, parse_float=parse_float, parse_constant=_reject
        )
    except (ArithmeticError, RecursionError) as exc:
        raise ValueError("unsupported JSON range or nesting") from exc
    # Each generator-based recursive consumer uses several frames per level.
    headroom = sys.getrecursionlimit() // 5
    left, obj = ("[", "{") if isinstance(raw, str) else (b"[", b"{")
    if len(raw) > 2 * headroom and raw.count(left) + raw.count(obj) > headroom:
        _nesting(value, headroom)
    return value


def _app_float(token):
    try:
        return wire_float(token)
    except InexactNumber:
        value = Decimal(token)
        if not value.is_finite():
            raise ValueError("unsupported JSON number") from None
        return value


def application_data(raw: bytes | str):
    """Application arguments and observations have a decimal-aware transport."""
    return decode(raw, parse_float=_app_float)


def application_json(value, *, sort_keys=False) -> str:
    """Serialize JSON numbers without quoting, silently replacing or rounding one.

    Fast path for ordinary calls. On a high precision call, keep the JSON
    library in charge of all string escaping. Only finite Decimal objects can
    contribute a numeric token directly. Never interpolate a server string.
    """

    def standard(v):
        return json.dumps(v, ensure_ascii=False, allow_nan=False, sort_keys=sort_keys)

    try:
        return standard(value)
    except TypeError:
        pass

    def encode(v):
        if type(v) is Decimal:
            if not v.is_finite():
                raise ValueError("non-finite JSON number")
            return str(v)
        if isinstance(v, dict):
            if not all(type(k) is str for k in v):
                raise ValueError("non-string JSON key")
            keys = sorted(v) if sort_keys else v
            return "{" + ", ".join(standard(k) + ": " + encode(v[k]) for k in keys) + "}"
        if isinstance(v, (list, tuple)):
            return "[" + ", ".join(encode(x) for x in v) + "]"
        return standard(v)

    return encode(value)


def same(actual, expected, *, numeric=False) -> bool:
    """Require each value's type recursively. JSON numbers can share one type."""
    if numeric and type(expected) in (int, Decimal, float):
        return type(actual) in (int, Decimal, float) and actual == expected
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            same(actual[k], v, numeric=numeric) for k, v in expected.items()
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            same(a, b, numeric=numeric) for a, b in zip(actual, expected, strict=True)
        )
    return actual == expected
