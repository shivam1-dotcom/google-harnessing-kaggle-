"""Full coverage and selected proofs are separate from a bounded visual sample."""

from types import SimpleNamespace

import numpy as np
import pytest

from axiom.checks import State
from axiom.checks.geometry import model_report
from axiom.checks.meshes import triangulation
from axiom.parsers import CadReviews
from axiom.project import complete
from tests.prisms import pair_file


def mesh(points=((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)), faces=((0, 1, 2),)):
    return SimpleNamespace(
        verts_buffer=np.array(points, dtype=np.float64).tobytes(),
        faces_buffer=np.array(faces, dtype=np.int32).tobytes(),
    )


def test_bounds_are_3d_and_not_a_volume_claim():
    low, high, _, _ = triangulation(mesh())
    assert low == (0.0, 0.0, 0.0) and high == (1.0, 1.0, 0.0)


@pytest.mark.parametrize(
    "bad",
    [
        mesh(faces=[]),
        mesh(faces=[[0, 1]]),
        mesh(faces=[[0, 2, 3]]),
        mesh(faces=[[-1, 0, 1]]),
        mesh(points=[[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [2.0, 2.0, 2.0]]),
        mesh(points=[[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [0.0, float("nan"), 1.0]]),
        mesh(points=[[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [0.0, float("inf"), 1.0]]),
        mesh(faces=[(0, 1, 2)] * 8192 + [(0, 0, 2)]),
        mesh(faces=[(0, 1, 2)] * 8192 + [(0, 1, 7)]),
        mesh(points=[1.0, 2.0]),
    ],
)
def test_bad_surface_never_counts_toward_coverage(bad):
    with pytest.raises(ValueError):
        triangulation(bad)


@pytest.mark.parametrize("prefix", [0, 6, 7, 14, 30])
def test_sample_and_full_review_are_distinct(prefix):
    raw, pair = pair_file(angle=31, prefix=prefix)
    opts = dict(clearances=[dict(pair, minimum_m=0.4)])
    n = prefix + 2
    few, checks = model_report("plant.ifc", raw, **opts)
    assert complete(checks) and few["mesh_read"] == min(n, 10)
    data, checks = model_report("plant.ifc", raw, require_mesh=True, **opts)
    assert complete(checks)
    assert data["mesh_attempted"] == data["mesh_read"] == n
    assert len(data["meshes"]) == min(n, 10)
    assert data["mesh_omitted"] == max(n - 10, 0)
    assert set(data["confirmed_prisms"]) == set(pair.values())
    assert float(checks[-1].observed) == pytest.approx(0.75)


def test_cut_short_preserves_requested_pair(monkeypatch):
    import axiom.checks.geometry as geometry

    raw, pair = pair_file(angle=-43, prefix=16)
    monkeypatch.setattr(geometry, "perf_counter", lambda: -500.0)
    data, checks = model_report(
        "retrofit.ifc", raw, require_mesh=True, clearances=[dict(pair, minimum_m=0.4)]
    )
    assert not complete(checks)
    assert data["mesh_interrupted"] and data["mesh_read"] == 10
    assert next(c.state for c in checks if c.key.endswith("/mesh")) == State.UNKNOWN
    assert checks[-1].state == State.PASS and float(checks[-1].observed) == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_repeated_full_review_is_bound_to_file_and_requested_scope():
    import ifcopenshell as lib

    raw, _ = pair_file(prefix=12)
    local = CadReviews()
    path = "/app/saved.ifc"
    first, checks = await local.inspect(path, raw)
    assert complete(checks) and first["mesh_read"] == 8
    full, checks = await local.inspect(path, raw, require_mesh=True)
    assert complete(checks) and full["mesh_read"] == 14 and local.reused == 0
    full["mesh_read"] = 0
    again, checks = await local.inspect(path, raw, require_mesh=True)
    assert complete(checks) and again["mesh_read"] == 14 and local.reused == 1
    model = lib.file.from_string(raw.decode())
    model.by_type("IfcWall")[-1].Representation = None
    changed, checks = await local.inspect(path, model.to_string().encode(), require_mesh=True)
    assert not complete(checks) and changed["mesh_read"] == 13 and local.reused == 1
