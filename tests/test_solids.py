"""Known-answer coordinates and independent mesh integrity controls for IFC clearances."""

from __future__ import annotations

import math
import random
import secrets

import pytest

from axiom.checks import State
from axiom.checks.geometry import clearance, model_report
from axiom.checks.solids import selection, validate_mesh
from axiom.parsers import cad
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.prisms import pair_file, parallel_distance


def examine(offset, minimum=0.0, *, swap=False, **opts):
    raw, pair = pair_file(offset, **opts)
    if swap:
        pair["first"], pair["second"] = pair["second"], pair["first"]
    data, checks = model_report("fixture.ifc", raw, clearances=[dict(**pair, minimum_m=minimum)])
    (check,) = [c for c in checks if "/clearance/" in c.key]
    assert set(check.evidence) == set(pair.values()) and check.unit == "m"
    return data, check


@pytest.mark.parametrize("rotation", [-178.0, -42.0, 0.0, 15.0, 45.0, 78.0, 133.0, 178.0])
@pytest.mark.parametrize("metric", ["MILLI", None])
def test_known_clearance_in_world_even_when_world_boxes_intersect(rotation, metric):
    data, check = examine((0.0, 0.9, 0.0), 0.6, angle=rotation, metric=metric, zero=(17.4, -4.8, 2.0))
    assert check.state == State.PASS
    assert float(check.observed) == pytest.approx(0.65)
    if rotation == 45.0:
        boxes = [row["bounds_m"] for row in data["meshes"]]
        assert clearance(*boxes, minimum=0.6, frame="X", other_frame="X").state == State.UNKNOWN
        assert set(data["confirmed_prisms"]) == {v["guid"] for v in data["meshes"]}


@pytest.mark.parametrize(
    "delta,goal,want",
    [
        ((0, 0, 0), 0, State.FAIL),
        ((0, 0.01, 0), 0, State.FAIL),
        ((0, 0.25, 0), 0, State.UNKNOWN),
        ((0, 0.25, 0), 0.01, State.FAIL),
        ((0, 0.251, 0), 0.001, State.UNKNOWN),
        ((0, 0.251000001, 0), 0.001, State.UNKNOWN),
        ((0, 0.2511, 0), 0.001, State.PASS),
        ((0, 0.2509, 0), 0.001, State.FAIL),
        ((0, 0.4, 3), 0.3, State.PASS),
        ((8.3, 0.65, 2.5), 0.45, State.PASS),
        ((8.3, 0.65, 2.5), 0.55, State.FAIL),
        ((8.3, 0.65, 2.6), 0.52, State.FAIL),
        ((3, 0, 2.49), 0, State.FAIL),
        ((3, 0, -2.51), 0.009, State.PASS),
    ],
)
def test_thresholds_and_diagonal_separation(delta, goal, want):
    _, check = examine(delta, goal, angle=28, swap=True)
    assert check.state == want
    assert float(check.observed) == pytest.approx(parallel_distance(*delta), abs=1e-7)
    if want == State.FAIL and not goal:
        assert "interior overlap" in check.reason


@pytest.mark.parametrize("angle", [0.0, 33.0, 154.0])
def test_rotated_independent_objects_orthogonal_and_skew(angle):
    # Rotated second wall extends in +Y and back by its thickness in X.
    _, a = examine((4.0, 0.95, 0), 0.6, angle=angle, spin=90)
    assert a.state == State.PASS and float(a.observed) == pytest.approx(0.7)
    _, b = examine((8.55, 0.65, 0.6), 0.51, angle=angle, spin=90)
    assert b.state == State.FAIL and float(b.observed) == pytest.approx(0.5)
    _, c = examine((3.0, -1, 0), 0, angle=angle, spin=61)
    assert c.state == State.FAIL and "interior" in c.reason
    # Both coordinates on the second wall increase along the 30-degree length.
    _, d = examine((4, 1, 0), 0.8, angle=angle, spin=30)
    assert d.state == State.FAIL and float(d.observed) == pytest.approx(0.75)


def test_transformed_pairs_beyond_the_sample_are_inspected():
    data, check = examine((0, 1, 0), 0.4, prefix=10, angle=46, modification="rectangular")
    assert data["products"] == 12 and len(data["confirmed_prisms"]) == 2 and data["mesh_read"] == 10
    assert set(check.evidence) == set(data["confirmed_prisms"])
    assert check.state == State.PASS


def test_1000_fold_scale_change_is_observed_from_reopened_file():
    ordinary, a = examine((0, 0.35, 0), 0.4)
    changed, b = examine((0, 0.35, 0), 0.4, modification="scale")
    assert ordinary["length_scale_m"] == 0.001 and changed["length_scale_m"] == 1
    assert a.state == State.FAIL and b.state == State.PASS
    assert float(b.observed) == pytest.approx(float(a.observed) * 1000)


@pytest.mark.parametrize(
    "why", ["hole", "triangular", "curved", "tilted", "project", "other frame", "extra", "unplaced"]
)
def test_insufficient_solid_evidence_never_certifies_a_pair(why):
    _, check = examine((0, 1, 0), 0.4, modification=why)
    assert check.state == State.UNKNOWN


@pytest.mark.parametrize(
    "request_data",
    [
        [],
        [{}],
        [{"first": "A", "second": "A", "minimum_m": 0}],
        [
            {"first": "B", "second": "A", "minimum_m": 0.2},
            {"first": "A", "second": "B", "minimum_m": 0.1},
        ],
        *[
            [dict(first="X", second="Y", minimum_m=v)]
            for v in (math.nan, math.inf, -1, True, "2", None)
        ],
        *[[dict(first=v, second="Y", minimum_m=0)] for v in (True, 1, "", "   ", [])],
    ],
)
def test_ill_defined_requests_do_not_gain_permission(request_data):
    with pytest.raises(ValueError):
        selection(request_data)


def test_unknown_guid_and_duplicated_guid():
    raw, pair = pair_file()
    pair["second"] = "Z"
    _, checks = model_report("design.ifc", raw, clearances=[dict(pair, minimum_m=0.2)])
    assert checks[-1].state == State.UNKNOWN
    raw, _ = pair_file(modification="duplicate")
    _, checks = model_report("design.ifc", raw, clearances=[dict(pair, minimum_m=0.2)])
    assert checks[0].state == State.FAIL
    _, checks = model_report("design.txt", b"ok", clearances=[dict(pair, minimum_m=1)])
    assert checks[0].state == State.UNKNOWN


def test_missing_or_reused_shell_faces_are_rejected():
    foot = [(0, 0), (1, 0), (1, 1), (0, 1)]
    points = [(*p, z) for z in (0, 1) for p in foot]
    faces = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7]
    for a, b in [(0, 1), (1, 2), (2, 3), (3, 0)]:
        faces.extend([a, b, b + 4, a, b + 4, a + 4])
    validate_mesh(points, faces, foot, 0, 1, 1e-7)
    for broken in [
        faces[:-3],
        faces[:3] + faces[:3] + faces[6:],
        [0, 2, 8] + faces[3:],
        faces[::-1][:6] + faces[6:],
    ]:
        with pytest.raises(ValueError):
            validate_mesh(points, broken, foot, 0, 1, 1e-7)


def test_seeded_signed_offsets_across_frames():
    rng = random.Random(339)
    for n in range(25):
        d = (rng.uniform(-9, 9), rng.uniform(-1, 1), rng.uniform(-3, 3))
        target = parallel_distance(*d)
        _, check = examine(
            d, 0.2, angle=rng.uniform(-180, 180), swap=n % 2 == 0, zero=(10400, 32.0, 90)
        )
        assert float(check.observed) == pytest.approx(target, abs=1e-6)
        assert check.state == (State.PASS if target > 0.2 else State.FAIL)


@pytest.mark.asyncio
async def test_actual_saved_geometry_guarded_by_pair_and_file_version(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "offline-no-inference")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    store = Memory({})
    store.instruction = "Create scene.ifc showing the two separate walls."
    store.workdir = "/app"
    store.mcp_servers = []
    store.time_left = lambda: 120
    worker = Worker(store)
    source, ids = pair_file((0, 1, 0), angle=38)
    opts = dict(path="scene.ifc", clearances=[dict(ids, minimum_m=0.4)])
    try:
        captured = "/app/scene.ifc"
        await worker.save({captured: source})
        review = await worker.dispatch("inspect_cad", opts)
        assert review["checks"][-1]["state"] == State.PASS
        count = worker.geometry.reused
        saved, checks = await worker.review("inspect_cad", opts)
        assert saved == review["report"] and checks[-1].evidence == review["checks"][-1]["evidence"]
        assert worker.geometry.reused == count + 1
        for modification in ("", "triangular"):
            changed, names = pair_file((0, 0.24, 0), angle=38, modification=modification)
            for field, new in names.items():
                changed = changed.replace(new.encode(), ids[field].encode())
            _, checks = await cad("scene.ifc", changed, clearances=opts["clearances"])
            assert checks[-1].state == (State.UNKNOWN if modification else State.FAIL)
            with pytest.raises(Regression):
                await worker.save({captured: changed})
            assert store.files[captured] == source
        assert len(store.promoted) == 1
    finally:
        await worker.gateway.close()
