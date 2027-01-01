"""Coordinate names can also be prepositions. Require evidence of an axis set."""

from fractions import Fraction
from itertools import permutations

import pytest

from axiom.checks.vector import Vector, axis_order
from tests.test_quantity_contract import accept, offer

SRC = "/app/positions.txt"
OUT = "/app/delta.txt"
TASK = "Read positions.txt. Find the distance between ({}) and ({}). Write the distance in m to delta.txt as a number and unit."


def request(a, b):
    return TASK.format(", ".join(a), ", ".join(b))


def matrix(a, b):
    numeric = dict(zip("xyz", [(1, 4), (-2, 2), (3, 15)], strict=True))
    lines = ["frame: local-fixture"]
    for column, labels in enumerate((a, b)):
        for label in labels:
            letter = label[-1].lower()
            lines.append(f"{label}: {numeric[letter][column]} m")
    return {SRC: ("\n".join(lines) + "\n").encode()}


@pytest.mark.asyncio
@pytest.mark.parametrize("a,b", [("A", "B"), ("a", "b"), ("b", "T")])
@pytest.mark.parametrize("order", list(permutations("xyz")) + list(permutations("xy")))
async def test_vector_names_are_preserved(a, b, order):
    first, second = [tuple(stem + k for k in order) for stem in (a, b)]
    assert axis_order(first) == axis_order(second) == order
    data = matrix(first, second)
    q, mem = await offer(request(first, second), data)
    assert q and set(q.fields) == set(first + second)
    assert all(v["frame"] == "local-fixture" for v in q.fields.values())
    await accept(q)
    assert mem.files[OUT] == (b"13 m\n" if len(order) == 3 else b"5 m\n")
    assert mem.files[SRC] == data[SRC] and q.receipt()


@pytest.mark.parametrize("pattern", ["x{}", "{}Z", "{}", "{}_q", "z_{}", "{}_8"])
def test_common_stem(pattern):
    for order in permutations("xyz"):
        assert axis_order([pattern.format(k) for k in order]) == order


@pytest.mark.parametrize(
    "names",
    [
        (),
        ("by",),
        ("by", "height"),
        ("x1", "y2"),
        ("Ax", "ax"),
        ("x", "", "z"),
        ("xx", "xz", "xy", "xa"),
    ],
)
def test_no_coherent_stem(names):
    assert not axis_order(names)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,second",
    [
        (("ax", "ay"), ("by", "bx")),
        (("ax", "ay"), ("bx", "bz")),
        (("y1", "z1"), ("x2", "y2")),
        (("x", "y", "z"), ("end_y", "end_x", "end_z")),
        (("a", "c"), ("delta", "by")),
        (("ay", "ax"), ("by", "cy")),
        (("ax", "ay"), ("then", "by")),
        (("ay", "ax"), ("six", "siy")),
    ],
)
async def test_refuse_conflict_without_reordering(first, second):
    data = {SRC: "".join(f"{k}: 1 m\n" for k in first + second).encode()}
    q, m = await offer(request(first, second), data)
    assert q is None and not m.promoted


def test_coincidental_equal_answer_cannot_waive_axis_conflict():
    method = Vector(("p_x", "p_y"), ("q_y", "q_x"), "displacement")
    fields = {k: dict(value="3", unit="m", files=[SRC]) for k in method.names}
    assert not method.aligned()
    assert not method.confirms(fields, "m", Fraction(0))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "items,ok",
    [
        ("(Bx, By)", True),
        ("By and Bz", True),
        ("(m, by)", False),
        ("by and Q", False),
    ],
)
async def test_perpendicular_magnitude_requires_label_context(items, ok):
    first, second = items.strip("()").replace(" and ", ", ").split(", ")
    source = {SRC: f"{first}: 3 N\n{second}: 4 N\n".encode()}
    text = f"Read positions.txt. Calculate the magnitude of perpendicular force components {items}. Write the result in N to delta.txt as a number and unit."
    q, m = await offer(text, source)
    assert bool(q) is ok and not m.promoted
    if ok:
        assert q.expected == b"5 N\n"
