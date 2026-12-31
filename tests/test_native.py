import io

import pytest

from axiom.checks import State
from axiom.checks.geometry import clearance, model_report, world
from axiom.checks.sources import document
from axiom.document import page_crop
from axiom.parsers import cad
from axiom.project import complete


def ifc():
    import numpy as np
    from ifcopenshell.api import context, geometry, project, root, unit

    m = project.create_file(version="IFC4")
    root.create_entity(m, ifc_class="IfcProject", name="Synthetic")
    unit.assign_unit(m)
    master = context.add_context(m, context_type="Model")
    body = context.add_context(
        m, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=master
    )
    wall = root.create_entity(m, ifc_class="IfcWall", name="Fixture")
    rep = geometry.add_wall_representation(m, context=body, length=4.0, height=3.0, thickness=0.2)
    geometry.assign_representation(m, product=wall, representation=rep)
    matrix = np.eye(4)
    matrix[:3, 3] = [2, 3, 1]
    geometry.edit_object_placement(m, product=wall, matrix=matrix)
    return m.to_string().encode()


@pytest.mark.asyncio
async def test_real_ifc_placement_and_mesh():
    raw = ifc()
    data, checks = await cad("wall.ifc", raw, schema="IFC4", classes=["IfcWall"], require_mesh=True)
    assert complete(checks), checks
    assert data["origins"][0]["origin_m"] == pytest.approx([2, 3, 1])
    assert data["length_scale_m"] == pytest.approx(0.001)
    assert data["meshes"][0]["bounds_m"][1] == pytest.approx([6, 3.2, 4])
    assert not complete(model_report("wall.ifc", raw, schema="IFC2X3")[1])
    assert not complete(model_report("wall.ifc", raw, classes=["IfcBeam"])[1])
    assert not complete(model_report("wall.ifc", raw[:-60])[1])


def test_real_dxf():
    import ezdxf

    model = ezdxf.new("R2010", units=ezdxf.units.MM)
    model.modelspace().add_line((10.0, 1000.0), (4000.0, 2000.0))
    out = io.StringIO()
    model.write(out)
    raw = out.getvalue().encode()
    info, checks = model_report("line.dxf", raw, classes=["LINE"])
    assert complete(checks)
    assert info["extents_m"][1] == pytest.approx([4, 2, 0])
    assert not complete(model_report("line.dxf", raw, classes=["ARC"])[1])
    assert not complete(model_report("line.dxf", b"not a DXF")[1])


def test_candidates_and_transform():
    a = ((0, 0, 0), (1, 1, 1))
    b = ((0.5, 0.5, 0.5), (1.5, 1.5, 1.5))
    c = ((2, 0, 0), (3, 1, 1))
    opts = {"frame": "project", "other_frame": "project"}
    assert clearance(a, b, **opts).state == State.UNKNOWN
    assert clearance(a, b, **opts, boxes_proven=True).state == State.FAIL
    assert clearance(a, c, **opts, minimum=1).state == State.PASS
    assert clearance(a, c, **opts, boxes_proven=True, minimum=1.01).state == State.FAIL
    assert clearance(a, c, frame="local", other_frame="geodetic").state == State.UNKNOWN
    m = [[0, -1, 0, 1], [1, 0, 0, 2], [0, 0, 1, 3], [0, 0, 0, 1]]
    assert world([2, 1, 4], m) == (0, 4, 7)
    with pytest.raises(ValueError):
        world([1, 2, 3], m[:3])


def pdf_data():
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    pdf.cell(text="Elevation: 7.5 m")
    pdf.line(50, 90, 110, 110)
    return bytes(pdf.output())


def test_pdf_text_and_crop():
    from PIL import Image

    raw = pdf_data()
    assert "Elevation: 7.5 m" in document(raw, "plan.pdf")
    cropped = page_crop(raw, 1, [0, 0, 0.5, 0.4], 600)
    with Image.open(io.BytesIO(cropped)) as im:
        assert im.format == "PNG" and abs(max(im.size) - 600) <= 2
        assert min(im.convert("L").getextrema()) < 255
    with pytest.raises(ValueError):
        page_crop(raw, 2)
    with pytest.raises(ValueError):
        page_crop(raw, 1, [0.8, 0.1, 0.2, 0.3])
