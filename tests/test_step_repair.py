"""A changed observation invalidates review even when a difference cancels."""

from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.evidence import stable
from axiom.quantity_request import prepare_quantity
from axiom.repair import Regression
from tests.test_calculation_steps import SOURCE, TARGET, output, task
from tests.test_quantity_contract import accept, offer

DESCRIPTION = task(
    "Compute span = right - left in m. Compute stripe = span * width in m2. "
    "Compute loss = length * rise in m2. Calculate net = stripe - loss",
    output("m2", 3),
)
ORIGINAL = dict(left=12, right=32, width=25, length=4, rise=1)
UNITS = dict(left="m", right="m", width="cm", length="m", rise="cm")

# List the expected dependency closure in original variable names.
VARIANTS = [
    ("new start", dict(left=16), "span stripe net"),
    ("new finish", dict(right=35), "span stripe net"),
    ("common shift", dict(left=17, right=37), "span"),
    ("width only", dict(width=35), "stripe net"),
    ("length only", dict(length=3), "loss net"),
    ("rise only", dict(rise=3), "loss net"),
    ("two branches", dict(width=35, rise=2), "stripe loss net"),
    ("shift and width", dict(left=17, right=37, width=35), "span stripe net"),
    ("both station and loss", dict(right=38, length=6), "span stripe loss net"),
    ("cancelling product", dict(length=2, rise=2), "loss"),
]


def readings(row):
    return "".join(f"{name}: {value} {UNITS[name]}\n" for name, value in row.items()).encode()


def area(row):
    # Work directly in centimetre-metres. Independent of the worker's
    # expression parser, source resolver, graph aliases and conversion tables.
    return Fraction((row["right"] - row["left"]) * row["width"] - row["length"] * row["rise"], 100)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("title,change,needed", VARIANTS, ids=[v[0] for v in VARIANTS])
async def test_recompute_only_affected_steps(policy, title, change, needed):
    q, m = await offer(DESCRIPTION, {SOURCE: readings(ORIGINAL)}, policy)
    assert q and q.expected == b"4.960\n"
    p = q.project
    aliases = {key: step.name for key, step in q.spec.reduction.keyed()}
    assert set(aliases.values()) == {"span", "stripe", "loss", "net"}
    row = {**ORIGINAL, **change}
    m.files[SOURCE] = readings(row)
    # Exercise the correction calculations in memory, never republish from
    # a stale review. A new version needs a new read and approval below.
    await p.scan()
    checks, decisions = p.source_checks()
    assert not any(c.state == State.UNKNOWN for c in checks)
    cause = {c.key.split("/", 1)[1] for c in checks if c.state == State.FAIL}
    assert {p.readings[k][0]["field"] for k in cause} == change.keys()
    affected = p.apply_corrections(cause, decisions)
    expected = set(aliases.values()) if policy == "C" else set(needed.split())
    assert {aliases[key] for key in p.recomputed} == expected, title
    assert len(p.recomputed) == len(expected)
    # Even an unchanged number carries a new source version. Only publication
    # of the approved file can discharge the final obligation.
    assert p.graph.stale == {stable("file", TARGET)}
    assert p.facts["result"].magnitude == area(row)
    assert affected == ({TARGET} if area(row) != area(ORIGINAL) else set())

    async def no_commit(_):
        raise AssertionError("a stale approval must be rejected first")

    with pytest.raises(Regression):
        await q.guard({TARGET: q.expected}, no_commit)
    assert not m.promoted and TARGET not in m.files
    new = await prepare_quantity(p.io, p.budget, policy)
    assert new and new.versions != q.versions and Fraction(new.expected.decode()) == area(row)
    await accept(new)
    assert new.receipt() and m.promoted == [(1, TARGET, new.expected)]
    assert m.files[SOURCE] == readings(row)
