"""Deadline, token ledger and deterministic resource allocation for one session."""

from __future__ import annotations

import math
import time
from collections import Counter, OrderedDict
from collections.abc import Hashable
from dataclasses import dataclass, field
from decimal import Decimal


def count(n: int) -> int:
    if type(n) is not int or n < 0 or n > 2**53 - 1:
        raise ValueError("invalid usage count")
    return n


@dataclass(frozen=True)
class Usage:
    inclusive: int
    cached: int
    output: int

    def __post_init__(self):
        if count(self.cached) > count(self.inclusive):
            raise ValueError("cache exceeds total input")
        count(self.output)

    @classmethod
    def parse(cls, raw: dict) -> Usage:
        if "prompt_tokens" in raw:
            return cls(
                count(raw["prompt_tokens"]),
                count((raw.get("prompt_tokens_details") or {}).get("cached_tokens", 0)),
                count(raw["completion_tokens"]),
            )
        if "cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw:
            cached = count(raw.get("cache_read_input_tokens", 0))
            return cls(
                count(raw["input_tokens"]) + cached + count(raw.get("cache_creation_input_tokens", 0)),
                cached,
                count(raw["output_tokens"]),
            )
        return cls(
            count(raw["input_tokens"]),
            count(
                (raw.get("input_tokens_details") or {}).get(
                    "cached_tokens", raw.get("cache_read_tokens", 0)
                )
            ),
            count(raw["output_tokens"]),
        )

    @property
    def total(self) -> int:
        return self.inclusive + self.output

    def estimated_usd(self, model: str) -> Decimal | None:
        """Provisional locked rates from brief. No judge or actual invoice."""
        if model.removeprefix("google-cloud/") != "gemini-4-neon":
            return None
        return (
            (self.inclusive - self.cached) * 3 + self.cached * Decimal("0.15") + self.output * 15
        ) / 1_000_000


class Exhausted(Exception):
    """Finish with confirmed state only."""


@dataclass
class Budget:
    seconds: float
    token_cap: int
    started: float = field(default_factory=time.monotonic)
    usage: Usage = field(default_factory=lambda: Usage(0, 0, 0))
    calls: int = 0
    unreported: int = 0
    reserved: int = 0
    tools: int = 0
    first_valid: float | None = None
    generation_s: float = 0.0

    def __post_init__(self):
        if self.seconds <= 0 or not math.isfinite(self.seconds) or not count(self.token_cap):
            raise ValueError("empty budget")
        self.seconds = min(21600.0, self.seconds)
        self.token_cap = min(self.token_cap, 100_000_000)

    @property
    def spent(self) -> int:
        return self.usage.total + self.unreported + self.reserved

    @property
    def elapsed(self) -> float:
        return max(0.0, time.monotonic() - self.started)

    @property
    def left(self) -> float:
        return max(0.0, self.seconds - self.elapsed)

    @property
    def reserve(self) -> float:
        return min(
            self.seconds * 0.30, max(min(180.0, self.seconds * 0.12), self.generation_s * 1.3 + 1)
        )

    @property
    def save_due(self) -> bool:
        return self.first_valid is None and self.elapsed >= self.seconds * 0.28

    def admit(self, projected: int) -> None:
        if self.reserved or not count(projected):
            raise ValueError("one positive reservation at a time")
        if self.spent + projected > self.token_cap or self.left <= self.reserve:
            raise Exhausted("remaining budget reserved for verification and commit")
        self.calls += 1
        self.reserved = projected

    def finish(self, usage: Usage | None, seconds: float) -> None:
        if not self.reserved:
            raise ValueError("no active call")
        if usage is None:
            self.unreported += self.reserved
        else:
            self.usage = Usage(
                self.usage.inclusive + usage.inclusive,
                self.usage.cached + usage.cached,
                self.usage.output + usage.output,
            )
        self.reserved = 0
        self.generation_s = max(self.generation_s * 0.8, seconds)


HIGH_RISK = 0.4


@dataclass(frozen=True)
class Action:
    key: str
    family: str
    outputs: tuple[str, ...]
    uncertainty: float
    impact: float
    seconds: float
    tokens: int = 0
    spend: float = 0
    mandatory: bool = False

    def __post_init__(self):
        if any(not 0 <= x <= 1 for x in (self.uncertainty, self.impact)):
            raise ValueError("action weights out of range")
        if any(n < 0 or not math.isfinite(n) for n in (self.seconds, self.tokens, self.spend)):
            raise ValueError("invalid action costs")

    @staticmethod
    def risk(disagreement: bool, assumption: bool, quality: float, independence: float) -> float:
        if not 0 <= quality <= 1 or not 0 <= independence <= 1:
            raise ValueError("quality fraction")
        return min(
            1.0,
            0.45 * disagreement + 0.25 * assumption + 0.2 * (1 - quality) + 0.1 * (1 - independence),
        )

    def priority(
        self,
        seconds: float,
        tokens: int,
        spend: float | None = None,
        *,
        forecast: tuple[float, int] | None = None,
        weight: float | None = None,
    ) -> float:
        if weight is None:
            weight = self.uncertainty
        if not 0 <= weight <= 1:
            raise ValueError("invalid uncertainty weight")
        duration, usage = forecast if forecast is not None else (self.seconds, self.tokens)
        if forecast is not None and (
            duration < 0 or usage < 0 or not math.isfinite(duration) or not math.isfinite(usage)
        ):
            raise ValueError("invalid action costs")
        cost = max(duration / max(seconds, 1e-9), usage / max(tokens, 1), 0.01)
        if spend is not None:
            cost = max(cost, self.spend / max(spend, 1e-9))
        return weight * self.impact * (1 + math.log2(1 + len(set(self.outputs)))) / cost


@dataclass
class ReviewHistory:
    """Use verified disagreements to order this scan. Discard it after the scan."""

    seen: set[Hashable] = field(default_factory=set)
    checks: Counter = field(default_factory=Counter)
    conflicts: Counter = field(default_factory=Counter)

    @staticmethod
    def group(a: Action):
        return a.family, a.mandatory, a.uncertainty >= HIGH_RISK

    def record(self, a: Action, *, disputed: bool | None, witnesses: set[Hashable]) -> None:
        # Unreadable evidence supplies no verdict. A copied reading or the
        # same cell reached through another path supplies no fresh feedback.
        if disputed is None or not witnesses or not self.seen.isdisjoint(witnesses):
            return
        if type(disputed) is not bool:
            raise ValueError("expected a verified discrepancy or agreement")
        self.seen.update(witnesses)
        key = self.group(a)
        self.checks[key] += 1
        self.conflicts[key] += int(disputed)

    def weight(self, a: Action) -> float:
        # Smooth the observed yield of comparable checks with the prior
        # heuristic and one example of each outcome. This is a ranking weight.
        key = self.group(a)
        family, required, high = key
        if not a.uncertainty or not (self.checks[key] or self.checks[family, required, not high]):
            return a.uncertainty
        return (1 + a.uncertainty + self.conflicts[key]) / (3 + self.checks[key])


@dataclass
class Scheduler:
    adaptive: bool
    family_cap: int = 8
    costs: dict[str, tuple[float, int]] = field(default_factory=dict)
    done: Counter = field(default_factory=Counter)
    covered: set[str] = field(default_factory=set)
    log: list[dict] = field(default_factory=list)

    def choose(
        self,
        pending: list[Action],
        seconds: float,
        tokens: int,
        spend: float | None = None,
        *,
        history: ReviewHistory | None = None,
    ) -> Action | None:
        if not pending:
            return None
        selected = None
        best = None
        selected_priority = None
        for a in pending:
            # Fixed order only needs the first feasible option, unless a
            # mandatory action follows. Neither policy drops a mandatory read.
            if not a.mandatory and selected is not None and (not self.adaptive or selected.mandatory):
                continue
            predicted = self.costs.get(a.family)
            duration, usage = predicted if predicted is not None else (a.seconds, a.tokens)
            if not a.mandatory and (
                self.done[a.family] >= self.family_cap
                or seconds <= 0
                or duration > seconds
                or usage > tokens
                or (spend is not None and a.spend > spend)
            ):
                continue
            if not self.adaptive:
                selected = a
                if a.mandatory:
                    break
                continue
            priority = a.priority(
                seconds,
                tokens,
                spend,
                forecast=predicted,
                weight=history.weight(a) if history else None,
            )
            # Keep the original coverage guarantee for an unvisited deliverable.
            neglected = (
                a.impact >= 0.75
                and a.uncertainty >= HIGH_RISK
                and not self.covered.issuperset(a.outputs)
            )
            order = (not a.mandatory, not neglected, -priority, a.key)
            if best is None or order < best:
                selected, best, selected_priority = a, order, priority
        if selected is None:
            return None
        if selected_priority is None:
            selected_priority = selected.priority(
                seconds, tokens, spend, forecast=self.costs.get(selected.family)
            )
        self.log.append(
            {
                "action": selected.key,
                "priority": round(selected_priority, 6),
                "mandatory": selected.mandatory,
                "remaining_s": round(seconds, 4),
                "remaining_tokens": tokens,
            }
        )
        if history is not None and self.adaptive:
            self.log[-1].update(
                prior=round(selected.uncertainty, 6),
                weight=round(history.weight(selected), 6),
                observations=history.checks[history.group(selected)],
            )
        return selected

    def observe(self, a: Action, seconds: float, tokens: int = 0) -> None:
        if seconds < 0 or not math.isfinite(seconds) or type(tokens) is not int or tokens < 0:
            raise ValueError("invalid measured action costs")
        self.done[a.family] += 1
        self.covered.update(a.outputs)
        s, t = self.costs.get(a.family, (seconds, tokens))
        self.costs[a.family] = (
            min(3600.0, max(0.00001, 0.6 * s + 0.4 * seconds)),
            int(0.6 * t + 0.4 * tokens),
        )


@dataclass
class StopRule:
    """Track results within a project version, independent of turn encoding.

    The window contains short fingerprints only. It bounds the cost of
    detecting loops, never the number of distinct productive observations.
    """

    seen: OrderedDict[Hashable, None] = field(default_factory=OrderedDict)
    stalled: int = 0

    def _remember(self, key: Hashable) -> bool:
        if key in self.seen:
            self.seen.move_to_end(key)
            return False
        self.seen[key] = None
        if len(self.seen) > 8192:
            self.seen.popitem(last=False)
        return True

    def record(self, before: str, after: str, attempts: list[tuple[str, bool]]) -> bool:
        """Return True on a repeated state or two turns without new evidence."""
        self._remember(("version", before))
        changed = self._remember(("version", after))
        learned = False
        for action, ok in attempts:
            if ok and self._remember(("observation", before, action)):
                learned = True
        # A new companion error must not make an old success count again.
        state = ("step", before, tuple(sorted(set(attempts))))
        return self.update(state, changed or learned, new_evidence=changed)

    def update(self, state: Hashable, progress: bool, new_evidence: bool = False) -> bool:
        repeat = state in self.seen and not new_evidence
        self._remember(state)
        self.stalled = 0 if progress else self.stalled + 1
        return repeat or self.stalled >= 2
