"""Test ordered axes, mixed units, frame authority and a second geometric proof."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.vector import Vector, fits_square
from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_contract import accept, offer

SRC = "/app/axes.txt"
END = "/app/gap.txt"
TEXT = (
    "Read axes.txt. Find the distance between (xa, ya) and (xb, yb). "
    "Write the distance in metres to gap.txt as a bare number."
)
DATA = {SRC: b"xa: -15 m\nya: 10 m\nxb: -1200 cm\nyb: 6 m\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,output,data,want",
    [
        (
            "Find the straight-line separation of (x1, y1) and (x2, y2)",
            "Write only the number in m to gap.txt",
            "x1: 0 m\ny1: 1 m\nx2: 0 m\ny2: 1 m",
            None,
        ),
        (
            "Determine the Euclidean distance between points (east,north) and (east2,north2)",
            "Write the result in ft to gap.txt as a number and unit",
            "east: 12 in\nnorth: -2 ft\neast2: 4 ft\nnorth2: 24 in",
            "5 ft",
        ),
        (
            "Find the straight-line distance from point (west,down,near) to point (east,up,far)",
            "Save the distance in millimetres to gap.txt as a bare number",
            "west: -1 m\ndown: 5 m\nnear: 0 cm\neast: 2 m\nup: 1 m\nfar: -12000 mm",
            "13000",
        ),
        (
            "Calculate distance from (sx, sy) to (ex, ey)",
            "Write the number in cm to gap.txt rounded to 3 decimal places",
            "sx: 1 m\nsy: -1 m\nex: 1 cm\ney: -1 cm",
            "140.007",
        ),
        (
            "Calculate the Cartesian separation between (a, b) and (c, d)",
            "Save the Cartesian separation in m to gap.txt as a number only",
            "a: -1 m\nb: 10 cm\nc: -100 cm\nd: 100 mm",
            "0",
        ),
        (
            "Compute the magnitude of perpendicular force components Fx and Fy",
            "Write the number and unit in N to gap.txt rounded to 3 decimal places",
            "Fx: -1 kN\nFy: 1 kN",
            "1414.214 N",
        ),
        (
            "Determine the resultant of mutually perpendicular components (fa,fb,fc)",
            "Save the resultant in kN to gap.txt as a bare number",
            "fa: 5 kN\nfb: -12 kN\nfc: 0 N",
            "13",
        ),
        (
            "Find the vector magnitude from Cartesian velocity components vx, vy, and vz",
            "Write the magnitude in km/h to gap.txt as a number and unit",
            "vx: 3 m/s\nvy: -4 m/s\nvz: 12 m/s",
            "46.8 km/h",
        ),
        (
            "Compute the resultant magnitude of orthogonal components (left, up)",
            "Store the result in ft to gap.txt as a bare number",
            "left: 3 ft\nup: 48 in",
            "5",
        ),
        (
            "Find the magnitude of the perpendicular acceleration components ax and ay",
            "Write only the number in m/s2 to gap.txt to 2 decimal places",
            "ax: 10 m/s2\nay: 0 m/s2",
            "10.00",
        ),
        (
            "Determine the magnitude of orthogonal displacement components u, v and w",
            "Save the result in mm to gap.txt as a number only",
            "u: 10 mm\nv: 0.01 m\nw: -5 mm",
            "15",
        ),
    ],
)
async def test_ordered_geometries(method, output, data, want):
    q, m = await offer(f"Read axes.txt. {method}. {output}.", {SRC: (data + "\n").encode()})
    if want is None:
        assert q is None
        return
    assert not m.promoted and q.expected == (want + "\n").encode()
    assert q.verify(q.expected).state is State.PASS
    preview = json.loads(q.preview())
    assert "frame" in preview["basis"] and preview["quantity"] in {"magnitude", "distance"}
    await accept(q)
    assert m.files[END] == q.expected and "squared magnitude" in q.receipt()


@pytest.mark.parametrize(
    "first,last,ok",
    [
        ("site-1", "site-1", True),
        ("R", "S", False),
        ("G", "", False),
        ("", "", False),
        ("", "G", False),
        ("TBD", "TBD", False),
        ("site-1", "site-2", False),
        ("draft", "draft", False),
    ],
)
@pytest.mark.asyncio
async def test_multi_file_positions_require_same_explicit_frame(first, last, ok):
    def frame(x):
        return "frame: " + x + "\n" if x else ""

    source = {
        "/app/start.txt": (frame(first) + "xa: 4 m\nya: -10 m\n").encode(),
        "/app/end.txt": (frame(last) + "xb: 100 cm\nyb: -600 cm\n").encode(),
    }
    q, m = await offer(TEXT.replace("axes.txt", "start.txt and end.txt"), source)
    assert bool(q) == ok and not m.promoted
    if ok:
        assert first in q.preview()
        assert q.expected == b"5\n"
        mixed = {**q.fields, "xb": dict(q.fields["xb"], frame="shifted")}
        assert replace(q, fields=mixed).verify(q.expected).state is State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    [
        "Find the distance between (xa, ya) to (xb, yb)",
        "Find the separation from (xa, ya) and (xb, yb)",
        "Find the minimum distance from (xa, ya) to (xb, yb)",
        "Find the distance along the curve from (xa, ya) to (xb, yb)",
        "Find the distance between (xa, ya) and (xb, yb) plus 1",
        "Find the distance between (xa, ya) and (xb, yb) unless draft",
        "Find the distance between (xa, ya, za) and (xb, yb)",
        "Find the distance between (xa, ya) and (xa, yb)",
        "Find the distance between (xa, ya) and (xb, YA)",
        "Find the distance from (xa, ya) to (xb, yy)",
        "Find the distance between (xa) and (xb)",
        "Find the distance between (xa, ya, x, z) and (xb, yb, y, w)",
        "Do not find the distance between (xa, ya) and (xb, yb)",
        "Find the spherical distance between (xa, ya) and (xb, yb)",
        "Calculate the bearing between (xa, ya) and (xb, yb)",
        "Find the magnitude of perpendicular components (xa, ya, xb, yb)",
    ],
)
async def test_ambiguous_point_orders_never_implied(method):
    q, m = await offer(
        f"Read axes.txt. {method}. Save the result in m to gap.txt as a number only.", DATA
    )
    assert q is None and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "components",
    [
        "parallel",
        "opposing",
        "perpendicular force",
        "unknown",
        "horizontal",
        "potentially perpendicular",
        "not orthogonal",
        "Cartesian velocity",
        "perpendicular acceleration",
        "coincident",
        "at 60 degrees",
        "coplanar",
        "aligned",
        "non-orthogonal",
    ],
)
async def test_no_magnitude_from_dimension_alone(components):
    text = f"Read axes.txt. Calculate the magnitude of {components} components a and b. Save the result in m to gap.txt as a bare number."
    q, m = await offer(text, {SRC: b"a: 3 m\nb: 4 m\n"})
    assert not q and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values",
    [
        DATA[SRC] + b"zc: 10 m\n",
        DATA[SRC] + b"ya: -10 m\n",
        DATA[SRC].replace(b"10 m", b"10 s"),
        DATA[SRC].replace(b"10 m", b"10 km/h"),
        DATA[SRC].replace(b"6 m", b"5 m"),
        b"frame: TBD\n" + DATA[SRC],
        b"revision: Draft\n" + DATA[SRC],
        DATA[SRC] + b"Check the datum first.\n",
    ],
)
async def test_incomplete_role_evidence_or_unrequested_approximation(values):
    q, m = await offer(TEXT, {SRC: values})
    assert q is None and not m.promoted


@pytest.mark.parametrize(
    "n,places,square,ok",
    [
        (0, 0, "0", True),
        (0, 0, "0.25", True),
        (0, 0, "0.250000001", False),
        (1, 0, "0.25", False),
        (1, 0, "2.25", False),
        (2, 0, "2.25", True),
        (2, 0, "6.25", True),
        (3, 0, "6.25", False),
        (3, 0, "6.25000000001", True),
        ("0.1", 1, "0.0225", False),
        ("0.2", 1, "0.0225", True),
        ("0.2", 1, "0.0625", True),
        ("0.2", 1, "0.0625001", False),
        (2, None, "4", True),
        (2, None, "4.00001", False),
        (2, 0, "-1", False),
        (-2, 0, "4", False),
        ("0.42", 1, "0.1764", False),
        (0, True, "0", False),
    ],
)
def test_inverse_uses_the_actual_display_bin(n, places, square, ok):
    assert fits_square(Fraction(square), Fraction(n), places) is ok


@pytest.mark.asyncio
async def test_reject_transposed_axis_and_inconsistent_dot_product():
    q, _ = await offer(TEXT, DATA)
    r = q.spec.reduction
    assert r.confirms(q.fields, "m", 5)
    assert not r.confirms(q.fields, "m", 4)
    transposed = replace(r, second=r.second[::-1])
    assert not transposed.confirms(q.fields, "m", 5)
    assert replace(q, spec=replace(q.spec, reduction=transposed)).verify(q.expected).state is State.FAIL
    assert not Vector(("xa", "ya"), ("xb",), "displacement").confirms(q.fields, "m", 5)
    assert not r.confirms({}, "m", 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["save", "wrong", "source"])
async def test_version_bound_geometric_result(event):
    def action(request):
        if event == "source":
            runner.backing_file(SRC).write_bytes(DATA[SRC].replace(b"6 m", b"8 m"))
        return [call("show_tools" if event == "wrong" else "save_result", {}, "review")]

    def follow(request):
        if event == "wrong":
            return [call("write_file", {"path": "gap.txt", "content": "7\n"}, "wrong")]
        return "Hold."

    async with Model([action, follow, "Done.", "Stop."]) as m, server(m, "E") as url:
        runner = Evaluator(dict(DATA), TEXT, m, real_storage=True)
        await runner.run(url)
    assert [x["function"]["name"] for x in m.seen[0]["tools"]] == ["save_result", "show_tools"]
    if event == "save":
        assert runner.memory.files[END] == b"5\n" and runner.logs[-1]["quantity_verified"]
    else:
        assert END not in runner.memory.files and not runner.memory.promoted
