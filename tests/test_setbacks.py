"""Exact analytic controls, genuine ezdxf model space, isolated parser and real worker bridge."""

from __future__ import annotations

import io
import random
import secrets
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.geometry import model_report
from axiom.checks.setbacks import distance_squared, selection, validate
from axiom.parsers import cad
from axiom.project import complete
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.simulator import Evaluator, Model, call, server


def rectangle(x, y, w, h):
    return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))


def test_projected_distance_matches_independent_rectangle_inequalities():
    rng = random.Random(387911)
    passed = failed = 0
    for _ in range(2500):
        x, y = rng.randrange(-(10**9), 10**9), rng.randrange(-(10**9), 10**9)
        w, h = rng.randrange(6, 200), rng.randrange(6, 200)
        west, east, south, north = [rng.randrange(-3, m // 2) for m in (w, w, h, h)]
        outer = rectangle(x, y, w, h)
        inner = rectangle(x + west, y + south, w - west - east, h - south - north)
        if rng.randrange(2):
            outer = tuple(reversed(outer))
        if rng.randrange(2):
            inner = tuple(reversed(inner))
        validate(outer)
        validate(inner)
        gap = min(west, east, south, north)
        result = distance_squared(outer, inner)
        if gap < 0:
            assert result is None
            failed += 1
        else:
            assert result == gap * gap
            passed += 1
    assert failed > 300 and passed > 300


@pytest.mark.parametrize("t", [-2, 0, 1200007])
def test_angled_edge_distance_is_exact_at_large_offsets(t):
    triangle = tuple((x + t, y - t) for x, y in [(0, 0), (30, 0), (0, 30)])
    small = tuple((x + t, y - t) for x, y in rectangle(7, 10, 3, 7))
    # The closest point is the projection of (10,17) on x+y=30.
    assert distance_squared(triangle, small) == Fraction(9, 2)


def test_a_footprint_can_escape_a_concavity_with_all_its_vertices_on_the_boundary():
    fence = ((0, 0), (9, 0), (9, 9), (8, 9), (8, 2), (3, 2), (3, 9), (0, 9))
    assert distance_squared(fence, rectangle(3, 2, 5, 5)) is None
    assert distance_squared(fence, rectangle(1, 0, 7, 2)) == 0
    assert distance_squared(fence, rectangle(1, 1, 1, 6)) == 1
    assert distance_squared(fence, rectangle(1, 5, 7, 3)) is None


@pytest.mark.parametrize(
    "first,second,threshold",
    [
        ("1", "1", 0),
        ("b", "B", 1),
        ("b", "abc", -1),
        ("b", "Z", 1),
        ("b", "123", True),
        ("b", "abc", 1e12),
        ("b", "abc", float("nan")),
        ("a", "ab", "1"),
        ("a", "aa ", 0),
    ],
)
def test_repeated_handle_and_invalid_drawing_limit(first, second, threshold):
    with pytest.raises(ValueError):
        selection([dict(boundary=first, footprint=second, minimum_m=threshold)])


def model(kind="", units=4):
    import ezdxf

    doc = ezdxf.new("R2013", units=units)
    space = doc.modelspace()
    doc.layers.add("SITE")
    doc.layers.add("PLANT")
    fence = space.add_lwpolyline(rectangle(0, 0, 9000, 6000), close=True, dxfattribs={"layer": "SITE"})
    pad = space.add_lwpolyline(
        rectangle(1250, 2000, 3000, 2000), close=True, dxfattribs={"layer": "PLANT"}
    )
    if kind == "open":
        pad.closed = False
    if kind == "plane":
        pad.dxf.elevation = 0.5
    if kind == "hidden":
        doc.layers.get("PLANT").off()
    if kind == "frozen":
        doc.layers.get("PLANT").freeze()
    if kind == "arc":
        pad[0] = (1250, 2000, 0, 0, 1)
    if kind == "thick":
        pad.dxf.thickness = 1
    if kind == "duplicate":
        pad[1] = pad[0]
    if kind == "missing":
        space.unlink_entity(pad)
    if kind == "paper":
        space.move_to_layout(pad, doc.paperspace())
    if kind == "width":
        pad.dxf.const_width = 0.5
    if kind == "moved":
        pad.translate(-750, 0, 0)
    output = io.StringIO()
    doc.write(output)
    opts = dict(boundary=fence.dxf.handle, footprint=pad.dxf.handle, minimum_m=1.25)
    return output.getvalue().encode(), opts


@pytest.mark.parametrize(
    "units,scale", [(1, 0.0254), (2, 0.3048), (4, 0.001), (5, 0.01), (6, 1), (7, 1000)]
)
def test_real_issued_units_and_directed_clearance(units, scale):
    raw, pair = model(units=units)
    for ok, limit in [(True, float(Fraction(str(scale)) * 1250)), (False, 1251 * scale)]:
        pair["minimum_m"] = limit
        info, checks = model_report("site.dxf", raw, setbacks=[pair])
        assert checks[-1].state == (State.PASS if ok else State.FAIL), checks[-1]
        assert checks[-1].evidence == (pair["boundary"], pair["footprint"])
        assert float(checks[-1].observed) == pytest.approx(1250 * scale)
        assert [item["layer"] for item in info["outline_sample"]] == ["SITE", "PLANT"]


@pytest.mark.parametrize(
    "kind",
    ["open", "plane", "hidden", "frozen", "arc", "thick", "duplicate", "missing", "paper", "width"],
)
def test_complex_or_unconfirmed_outlines_need_review(kind):
    raw, pair = model(kind)
    info, checks = model_report("site.dxf", raw, setbacks=[pair])
    assert not complete(checks)
    assert checks[-1].state == State.UNKNOWN and "/setback/" in checks[-1].key, checks[-1]


def test_mixed_pair_batch_preserves_individual_decisions():
    raw, pair = model()
    other = dict(pair, footprint="FFEEDD")
    reversed_direction = dict(boundary=pair["footprint"], footprint=pair["boundary"], minimum_m=0)
    _, report = model_report("site.dxf", raw, setbacks=[pair, other, reversed_direction])
    assert [check.state for check in report[-3:]] == [State.PASS, State.UNKNOWN, State.FAIL]
    for opts in [dict(setbacks=[pair, pair]), dict(setbacks=[]), dict(require_mesh=True)]:
        assert model_report("site.dxf", raw, **opts)[1][-1].state == State.UNKNOWN
    for suffix in ("ifc", "txt"):
        assert model_report("site." + suffix, raw, setbacks=[pair])[1][-1].state == State.UNKNOWN


@pytest.mark.asyncio
async def test_selected_handles_survive_isolated_native_reader():
    raw, pair = model()
    report, checks = await cad("site.dxf", raw, setbacks=[pair])
    assert complete(checks) and report["products"] == 2
    assert checks[-1].evidence == (pair["boundary"], pair["footprint"])
    assert checks[-1].outputs == ("site.dxf",)


@pytest.mark.asyncio
async def test_worker_checks_a_saved_setback_and_reopens_without_any_edit():
    raw, pair = model()
    pair["minimum_m"] = 1.3
    args = dict(path="site.dxf", setbacks=[pair])
    script = [[call("inspect_cad", args, "check")], "The gap is short.", "Do not edit.", "End."]
    async with Model(script) as m, server(m, "E") as url:
        e = Evaluator(
            {"/app/site.dxf": raw},
            "Inspect site.dxf in model space. Report a conflict if the 1.3 metre setback fails. Do not edit.",
            m,
            real_storage=True,
        )
        await e.run(url)
    menu = next(
        t["function"]["parameters"]["properties"]
        for t in m.seen[0]["tools"]
        if t["function"]["name"] == "inspect_cad"
    )
    assert "setbacks" in menu
    observed = m.seen[1]["messages"][-1]["content"]
    assert "FAIL" in observed and "/setback/" in observed and "1.25" in observed
    assert e.memory.files["/app/site.dxf"] == raw and not e.memory.promoted
    assert e.logs[-1]["check_failures"] > 0


@pytest.mark.asyncio
async def test_promotion_keeps_the_verified_footprint_if_an_update_loses_separation(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "offline-no-inference")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    m = Memory({})
    m.instruction = "Create site.dxf showing the equipment pad and site boundary."
    m.workdir = "/app"
    m.mcp_servers = []
    m.time_left = lambda: 120
    worker = Worker(m)
    raw, limits = model()
    target = "/app/site.dxf"
    opts = dict(path=target, setbacks=[limits])
    try:
        await worker.save({target: raw})
        checked = await worker.dispatch("inspect_cad", opts)
        assert checked["checks"][-1]["state"] == "PASS"
        for kind in ("moved", "plane"):
            changed, pair = model(kind)
            assert pair == limits
            with pytest.raises(Regression):
                await worker.save({target: changed})
            assert m.files[target] == raw
        assert len(m.promoted) == 1
    finally:
        await worker.gateway.close()
