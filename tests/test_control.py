from decimal import Decimal

import pytest

from axiom.checks import State, result
from axiom.control import Action, Budget, Exhausted, Scheduler, StopRule, Usage
from axiom.repair import prefer


@pytest.mark.parametrize("mode", [True, False])
@pytest.mark.parametrize(
    "elapsed,cost", [(float("nan"), 1), (float("inf"), 1), (-1, 1), (2, -1), (1, True), (2, 1.1)]
)
def test_invalid_measurement_does_not_change_allocation(mode, elapsed, cost):
    scheduler = Scheduler(mode)
    action = Action("a", "file", ("a",), 0.5, 0.75, 0.1)
    with pytest.raises(ValueError):
        scheduler.observe(action, elapsed, cost)
    assert not scheduler.done and not scheduler.costs and not scheduler.covered


@pytest.mark.parametrize("mode", [True, False])
def test_mandatory_priority_never_depends_on_an_optional_candidate(mode):
    scheduler = Scheduler(mode)
    base = Action("base", "file", ("old",), 1, 1, 1)
    first = Action("a", "file", ("new", "new"), 1, 1, 100, mandatory=True)
    duplicate = Action("a", "file", ("new", "new"), 1, 1, 100, mandatory=True)
    scheduler.observe(base, 2, 5)
    assert scheduler.choose([base, first, duplicate], 10, 100) is first
    assert scheduler.log[-1]["priority"] == 10
    assert scheduler.log[-1]["mandatory"]
    assert first.seconds == 100 and first.tokens == 0


def test_fixed_policy_only_scores_the_selected_required_action(monkeypatch):
    inspected = []
    original = Action.priority

    def track(self, *args, **kwargs):
        inspected.append(self.key)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Action, "priority", track)
    queue = [Action(str(i), "test", ("out",), 1, 1, 5, mandatory=i > 20) for i in range(100)]
    s = Scheduler(False)
    assert s.choose(queue, 10, 500) is queue[21]
    assert inspected == ["21"] and s.log[-1]["priority"] == 4


def test_provider_normalization_and_rates():
    inclusive = Usage.parse(
        {
            "prompt_tokens": 1000000,
            "prompt_tokens_details": {"cached_tokens": 800000},
            "completion_tokens": 50000,
        }
    )
    exclusive = Usage.parse(
        {
            "input_tokens": 150000,
            "cache_creation_input_tokens": 50000,
            "cache_read_input_tokens": 800000,
            "output_tokens": 50000,
        }
    )
    other = Usage.parse(
        {
            "input_tokens": 1000000,
            "input_tokens_details": {"cached_tokens": 800000},
            "output_tokens": 50000,
        }
    )
    assert inclusive == exclusive == other
    assert inclusive.total == 1050000
    assert inclusive.estimated_usd("google-cloud/gemini-4-neon") == Decimal("1.47")
    assert inclusive.estimated_usd("unpriced") is None


@pytest.mark.parametrize("args", [(1, 2, 0), (0, 0, -1), (True, 0, 2), (1.0, 0, 0), (2**53, 0, 0)])
def test_impossible_usage(args):
    with pytest.raises(ValueError):
        Usage(*args)


def test_budget_ceiling_and_missing_usage():
    b = Budget(50, 1000)
    b.admit(500)
    with pytest.raises(ValueError):
        b.admit(3)
    b.finish(Usage(100, 50, 100), 1)
    assert b.spent == 200
    b.admit(700)
    b.finish(None, 2)
    assert b.unreported == 700 and b.spent == 900 and b.calls == 2
    with pytest.raises(Exhausted):
        b.admit(101)
    b.started -= 16
    assert b.save_due
    b.started -= 34
    with pytest.raises(Exhausted):
        b.admit(5)
    assert Budget(40000, 500_000_000).token_cap == 100_000_000


def test_priority_cost_floor_and_ties():
    a = Action("A", "table", ("X", "X", "Y", "Z"), 1, 1, 0)
    b = Action("B", "drawing", ("X", "Y", "Z"), 1, 1, 0)
    assert a.priority(10, 1000) == 300
    s = Scheduler(True)
    assert s.choose([b, a], 10, 1000) == a
    assert Scheduler(False).choose([b, a], 10, 1000) == b
    assert Action("k", "f", ("x",), 1, 1, 1, 300, 0.5).priority(10, 1000, 1) == 4
    with pytest.raises(ValueError):
        Action("k", "x", (), 1.1, 1, 0)
    assert Action.risk(True, True, 0, 0) == pytest.approx(1)


def test_mandatory_and_starvation():
    required = Action("hard", "table", ("A",), 0, 0.1, 999, 9999, mandatory=True)
    expensive = Action("risk", "plan", ("B",), 0.7, 0.9, 7)
    cheap = Action("cheap", "table", ("A",), 1, 1, 0.01)
    s = Scheduler(True, family_cap=2)
    assert s.choose([cheap, required], -1, 0) == required
    assert s.choose([cheap, expensive], 10, 1) == cheap
    s.observe(cheap, 0.01)
    assert s.choose([cheap, expensive], 10, 1) == expensive
    s.observe(cheap, 0.01)
    assert s.choose([cheap], 10, 1) is None
    assert s.choose([required], 1, 0) == required
    assert s.choose([expensive], 0.1, 10) is None


def test_change_after_resolution_and_cost_update():
    high = Action("first", "table", ("A",), 0.9, 0.8, 0.01)
    resolved = Action("first", "table", ("A",), 0, 0.8, 0.01)
    medium = Action("second", "doc", ("A",), 0.5, 0.8, 0.02)
    s = Scheduler(True)
    assert s.choose([medium, high], 2, 1) == high
    s.observe(high, 1.2)
    assert s.choose([medium, resolved], 2, 1) == medium
    assert s.choose([medium, high], 2, 1) == medium


def test_repair_stop():
    stop = StopRule()
    assert not stop.update("x", True)
    assert stop.update("x", False)
    assert not stop.update("y", True)
    assert not stop.update("y", False, new_evidence=True)
    assert stop.update("z", False)


def test_acceptance_requires_preservation():
    before = [result("hard", State.PASS), result("wrong", State.FAIL)]
    after = [result("hard", State.PASS), result("wrong", State.PASS)]
    assert prefer(before, after)
    assert not prefer(before, [after[-1]])
    for state in [State.FAIL, State.UNKNOWN, State.NA]:
        assert not prefer(before, [result("hard", state), after[-1]], improved=True)
    assert not prefer(before, [*after, result("new", State.UNKNOWN)])
    assert not prefer(before, [*after, result("new", State.FAIL)])
    assert not prefer(after, after)
    assert prefer(after, after, improved=True)
    assert not prefer(before, [after[0], result("wrong", State.UNKNOWN)])
