"""Bounded evidence of triangle geometry. No assumptions about closed volumes."""

from __future__ import annotations


def triangulation(geometry):
    """Validate every face and bound temporary allocations on detailed meshes."""
    import numpy as np

    # Native double and int buffers avoid millions of Python objects. This
    # reader runs inside the existing time and memory limited CAD process.
    coordinates = geometry.verts_buffer
    indices = geometry.faces_buffer
    if not coordinates or len(coordinates) % 24 or len(coordinates) > 24_000_000:
        raise ValueError("invalid vertex buffer")
    if not indices or len(indices) % 12 or len(indices) > 24_000_000:
        raise ValueError("invalid triangle buffer")
    points = np.frombuffer(coordinates, dtype=np.float64).reshape(-1, 3)
    faces = np.frombuffer(indices, dtype=np.int32).reshape(-1, 3)
    if not np.isfinite(points).all() or faces.min() < 0 or faces.max() >= len(points):
        raise ValueError("unresolved triangle vertices")
    # Use bounded blocks even for a single, highly tessellated part.
    with np.errstate(over="ignore", invalid="ignore"):
        for offset in range(0, len(faces), 8192):
            batch = faces[offset : offset + 8192]
            a, b, c = (points[col] for col in batch.T)
            normal = np.cross(b - a, c - a)
            if not np.isfinite(normal).all() or not normal.any(axis=1).all():
                raise ValueError("degenerate triangle")
    low, high = tuple(points.min(axis=0).tolist()), tuple(points.max(axis=0).tolist())
    return low, high, points, faces


def survey(settings, items, requested, *, scale, limit, full, until):
    """Preserve selected evidence and bound the report independently of coverage."""
    from time import perf_counter

    import ifcopenshell.geom

    from .solids import extract

    examples = []
    solids = {}
    failed = []
    attempted = read = 0
    expired = False
    # Prove selected pairs before spending the remaining time on a wider survey.
    for reviewing_sample in (True, False) if full else (True,):
        for i, obj in enumerate(items):
            key = obj.GlobalId
            sample = i < limit or key in requested
            if sample != reviewing_sample:
                continue
            if not reviewing_sample and perf_counter() >= until:
                expired = True
                break
            attempted += 1
            try:
                # Keep the shape alive while inspecting its native geometry.
                shape = ifcopenshell.geom.create_shape(settings, obj)
                low, high, vertices, faces = triangulation(shape.geometry)
            except (ValueError, RuntimeError, AttributeError, TypeError, ArithmeticError):
                if len(failed) < 8:
                    failed.append(key)
                continue
            read += 1
            if sample:
                examples.append(dict(guid=key, bounds_m=[low, high]))
            if key in requested and len(vertices) == 8 and len(faces) == 12:
                try:
                    solids[key] = extract(
                        obj, scale, tuple(vertices.ravel().tolist()), tuple(faces.ravel().tolist())
                    )
                except (
                    ValueError,
                    RuntimeError,
                    AttributeError,
                    TypeError,
                    ArithmeticError,
                    IndexError,
                ):
                    # A screening mesh cannot certify a requested clearance.
                    continue
    return dict(
        mesh_attempted=attempted,
        mesh_read=read,
        meshes=examples,
        mesh_failed_sample=failed,
        mesh_omitted=read - len(examples),
        mesh_interrupted=expired,
    ), solids
