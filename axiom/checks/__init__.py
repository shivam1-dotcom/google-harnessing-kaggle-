"""Verification results. Unknowns remain visible even when a file opens."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from time import perf_counter
from typing import Any


class State(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"
    NA = "NOT_APPLICABLE"


@dataclass(frozen=True)
class Check:
    key: str
    state: State
    observed: str
    expected: str
    unit: str = ""
    tolerance: str = ""
    evidence: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    elapsed_s: float = 0
    cost_usd: float | None = 0
    hard: bool = True
    reason: str = ""

    def public(self) -> dict[str, Any]:
        return asdict(self)


def result(
    key: str,
    state: State,
    observed: object = "",
    expected: object = "",
    *,
    start: float | None = None,
    **kwargs,
) -> Check:
    return Check(
        key,
        state,
        str(observed)[:512],
        str(expected)[:512],
        elapsed_s=perf_counter() - start if start is not None else 0,
        **kwargs,
    )


def compare(key: str, condition: bool | None, observed: object, expected: object, **kwargs) -> Check:
    state = State.UNKNOWN if condition is None else State.PASS if condition else State.FAIL
    return result(key, state, observed, expected, **kwargs)
