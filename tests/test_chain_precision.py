"""Exercise rounding between nodes, source-driven recomputation and failed promotion."""

import json
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.evidence import Graph, Quantity, decimal_view, evaluate_exact
from axiom.render import display
from axiom.repair import Regression
from axiom.tools import catalog
from harness import arguments
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

BRIEF = "Read original.txt and count.txt. Save result.txt, second.txt and notes.txt."
INITIAL = {
    "/app/original.txt": b"distance: 1 m\nrevision: R1\nstatus: approved\n",
    "/app/count.txt": b"count: 2 1\n",
}
A = "/app/result.txt"
B = "/app/second.txt"
NOTE = "/app/notes.txt"


def job(value=1):
    return dict(
        inputs=[
            dict(
                key="x", unit="ft", value=value, sources=[dict(path="original.txt", field="distance")]
            ),
            dict(key="n", unit="1", value=2, sources=[dict(path="count.txt", field="count")]),
        ],
        calculations=[
            dict(key="part", unit="m", expression="x/3"),
            dict(key="answer", unit="m", expression="part*9", check="x*3", tolerance=0),
            dict(key="residual", unit="m", expression="(3*part-x)*1e30"),
        ],
        outputs=[
            dict(path="result.txt", text="{{answer}} m"),
            dict(path="second.txt", text="{{x:fixed3}} ft. Difference {{residual}} m"),
            dict(path="notes.txt", text="Count {{n}}"),
        ],
    )


@pytest.mark.parametrize("denominator", [3, 7, 11, 13, 30, 120, 381, 127, 31])
def test_partition_then_recombine(denominator):
    q = Quantity("p", None, "m", "m").with_exact(Fraction(1, denominator))
    assert q.exact == Fraction(1, denominator)
    assert evaluate_exact(f"p*{denominator}", {"p": q}, "m") == 1
    assert q.in_units("mm") == decimal_view(Fraction(1000, denominator))
    with pytest.raises(ValueError, match="inconsistent"):
        replace(q, value=Decimal("9"))
    with pytest.raises(ValueError, match="incompatible"):
        q.in_units("s")


def test_new_ratio_with_same_decimal_invalidates_children():
    old = Quantity("p", None, "m", "m").with_exact(Fraction(1, 3))
    new = old.with_exact(old.magnitude + Fraction(1, 10**50))
    g = Graph()
    assert old.value == new.value and old.magnitude != new.magnitude
    g.put(old)
    g.put(Quantity("total", Decimal(1), "m", "m"))
    g.link("total", "derived-from", "p")
    g.put(replace(old, kind="observed"))
    assert not g.stale
    g.put(new)
    assert g.stale == {"total"}
    assert g.compact()["facts"]["p"][0] == str(new.magnitude)


def test_numerator_and_denominator_bounds_are_enforced():
    q = Quantity("x", None, "m", "m")
    huge = 2**4097
    with pytest.raises(ValueError, match="precision"):
        q.with_exact(Fraction(huge + 1, huge))
    with pytest.raises(ValueError, match="extreme"):
        q.with_exact(Fraction(1, 10**91))


@pytest.mark.parametrize("sign", [-1, 1])
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_render_fixed_rounds_once_at_the_actual_boundary(sign, delta):
    v = sign * (Fraction(201, 200) + Fraction(delta, 3 * 10**40))
    q = Quantity("p", None, "m", "m").with_exact(v)
    assert display(q, 2, fixed=True) == ("-" if sign < 0 else "") + ("1.01" if delta > 0 else "1.00")


def test_zero_tolerance_is_independent_of_display_precision():
    p, _ = project({}, "Write result.txt.")
    p.plan(
        inputs=[dict(key="x", value=1, unit="m")],
        calculations=[dict(key="y", unit="m", expression="x/3", check="x/3+x/1e38", tolerance=0)],
        outputs=[dict(path="result.txt", text="{{y}} m")],
    )
    check = p.identities()[0]
    assert check.state == State.FAIL and check.observed != check.expected


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
async def test_conversion_recomputes_dependents_and_preserves_bytes(policy):
    p, m = project(INITIAL, BRIEF, policy)
    report = await p.run(**job())
    assert p.facts["x"].magnitude == Fraction(1250, 381)
    assert p.facts["part"].magnitude == Fraction(1, 3)
    assert p.facts["residual"].magnitude == 0
    assert m.files[A].strip() == b"3 m" and m.files[B].strip() == b"3.281 ft. Difference 0 m"
    assert not p.graph.stale and not report["unresolved"]
    assert p.changed == [A, B] and p.repairs == 1
    assert sum(path == NOTE for _, path, _ in m.promoted) == 1


@pytest.mark.asyncio
async def test_superseding_evidence_and_exact_reviewer_proposal():
    files = {
        **INITIAL,
        "/app/next.txt": b"distance: 7 m\nrevision: R2\nsupersedes: R1\nstatus: approved\n",
    }
    p, m = project(files, BRIEF, "E")
    await p.run(**job())
    change = dict(key="x", value="7", unit="m", sources=[dict(path="next.txt", field="distance")])
    with pytest.raises(Regression, match="governing evidence"):
        await p.reconsider([{**change, "value": str(decimal_view(Fraction(8750, 381))), "unit": "ft"}])
    assert m.files[A].strip() == b"3 m"
    newer = await p.reconsider([change])
    assert newer.facts["x"].magnitude == Fraction(8750, 381)
    assert newer.facts["part"].magnitude == Fraction(7, 3)
    assert m.files[A].strip() == b"21 m" and newer.changed == [A, B]
    assert not newer.graph.stale


@pytest.mark.asyncio
async def test_same_display_reconciles_evidence_without_counting_a_file_repair():
    p, m = project(INITIAL, BRIEF, "E")
    request = job(str(decimal_view(Fraction(1250, 381))))
    request["outputs"][0]["text"] = "{{answer:fixed2}} m"
    await p.run(**request)
    assert not p.repairs and p.changed == [] and len(m.promoted) == 3
    assert p.facts["x"].magnitude == Fraction(1250, 381)
    assert not p.graph.stale and all(c.state == State.PASS for c in p.checks)


@pytest.mark.asyncio
async def test_source_changes_during_same_byte_reconciliation():
    p, m = project(INITIAL, BRIEF, "E")
    request = job(str(decimal_view(Fraction(1250, 381))))
    request["outputs"][0]["text"] = "{{answer:fixed2}} m"
    p.plan(**request)
    await p.first_save()
    before = dict(p.saved)

    async def changed(_):
        m.files["/app/original.txt"] = b"distance: 8 m\nrevision: R4\nstatus: approved\n"

    with pytest.raises(Regression, match="stale"):
        await p.audit(changed)
    assert p.saved == before and p.facts["x"].exact is None
    assert not p.repairs and len(m.promoted) == 3


class LostReceipt(Evaluator):
    async def promote(self, command):
        reply = await super().promote(command)
        if self.memory.step == 2:
            assert reply["exit_code"] == 0
            return {**reply, "exit_code": 1, "output": "lost acknowledgement"}
        return reply


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["corrected", "contradiction", "interrupted"])
async def test_real_websocket_and_disk(case):
    inputs = dict(INITIAL)
    body = job()
    # The general tool exposes the default identity tolerance. The zero
    # tolerance API itself is exercised separately above.
    body["calculations"][1].pop("tolerance")
    if case == "contradiction":
        inputs["/app/other.txt"] = b"distance: 2 m\nrevision: R3\nstatus: approved\n"
        body["inputs"][0]["sources"].append(dict(path="other.txt", field="distance"))
    supplied = dict(name="linked_outputs", arguments=json.dumps(body))
    assert arguments(supplied, catalog(BRIEF)) == body
    steps = [[call("linked_outputs", body, "proposal")], "Finished.", "Reviewed.", "Finished."]
    async with Model(steps) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        cls = LostReceipt if case == "interrupted" else Evaluator
        ev = cls(inputs, BRIEF, model, real_storage=True)
        await ev.run(url)
    m = ev.memory
    assert all(m.files[k] == v for k, v in inputs.items())
    assert m.files[NOTE].strip() == b"Count 2"
    assert len(ev.completed) == 1
    if case == "corrected":
        assert m.files[A].strip() == b"3 m" and m.files[B].strip() == b"3.281 ft. Difference 0 m"
        assert ev.logs[-1]["repairs"] == 1 and not ev.logs[-1]["unknown_checks"]
    else:
        assert m.files[A].strip() == b"0.9144 m" and m.files[B].strip() == b"1.000 ft. Difference 0 m"
        assert not ev.logs[-1]["repairs"]
        if case == "contradiction":
            assert ev.logs[-1]["unknown_checks"] > 0 and m.step == 1
        else:
            assert m.step == 3
            assert any(i == 2 and k == A and v.strip() == b"3 m" for i, k, v in m.promoted)
