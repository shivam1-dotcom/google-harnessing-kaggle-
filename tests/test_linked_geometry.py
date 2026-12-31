"""Engineering controls for the optional rectangular envelope output."""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import io
import math
from dataclasses import asdict, replace
from decimal import Decimal

import pytest

import taskbridge
from axiom import envelope_writer, envelopes
from axiom.checks import State
from axiom.checks.envelope_geometry import inspect
from axiom.checks.geometry import model_report
from axiom.envelopes import HELP, Envelope, Layouts, confirm, identity, layout
from axiom.evidence import Quantity
from axiom.project import complete
from axiom.repair import Regression
from axiom.tools import LIVE, TOOLS, catalog
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

PLAN = "/app/plot.dxf"
IFC = "/app/frame.ifc"
AREA = "/app/floor.csv"
RISE = "/app/height.txt"
BOTH = (PLAN, IFC)


def scenario(clean=False, *, frames=("SITE-2", "SITE-2")):
    files = {
        "/app/base.csv": b"id,value,unit,status,revision,supersedes,frame\ng,4000,mm,superseded,I1,,SITE-2\n",
        "/app/current.csv": b"id,value,unit,status,revision,supersedes,frame\ng,5,m,approved,I2,I1,SITE-2\n",
        "/app/offsets.csv": (
            "id,value,unit,frame\n"
            f"east,1050,cm,{frames[0]}\n"
            f"north,-1500,mm,{frames[1]}\n"
            "breadth,200,cm,SITE-2\n"
            "rise,1700,mm,SITE-2\n"
            "base,125,mm,SITE-2\n"
        ).encode(),
    }
    task = (
        "Read base.csv, current.csv and offsets.csv. Use the resulting dimensions to create a "
        "rectangular gross equipment envelope in the declared local frame. Bottom centre at east, "
        "north, base. Rotate 30 degrees counterclockwise. Tag M-31. Save the footprint in plot.dxf, "
        "the proxy in frame.ifc, the footprint area in floor.csv, and the independent rise in height.txt."
    )
    inputs = [
        dict(
            key="run",
            unit="m",
            value=5 if clean else 4,
            sources=[
                dict(path=p, field="value", match=dict(id="g")) for p in ("base.csv", "current.csv")
            ],
        ),
        *[
            dict(
                key=k,
                unit=u,
                value=v,
                sources=[dict(path="offsets.csv", field="value", match=dict(id=k))],
            )
            for k, u, v in [
                ("east", "cm", 1050),
                ("north", "m", -1.5),
                ("breadth", "cm", 200),
                ("rise", "mm", 1700),
                ("base", "mm", 125),
            ]
        ],
    ]
    a = ["M-31", "{{east}}", "{{north}}"]
    sides = ["{{run}}", "{{breadth}}"]
    outputs = [
        dict(path="plot.dxf", rows=[[*a, *sides, "30"]]),
        dict(path="frame.ifc", rows=[[*a, "{{base}}", *sides, "{{rise}}", "30"]]),
        dict(path="floor.csv", rows=[["area_m2"], ["{{floor_space}}"]]),
        dict(path="height.txt", text="{{rise}} mm\n"),
    ]
    plan = dict(
        inputs=inputs,
        calculations=[dict(key="floor_space", unit="m2", expression="run*breadth")],
        outputs=outputs,
    )
    return files, task, plan


def facts():
    _, _, m = scenario(True)
    return {x["key"]: Quantity(x["key"], Decimal(str(x["value"])), x["unit"], "m") for x in m["inputs"]}


def spec(path):
    k = 0 if path == PLAN else 1
    return {**scenario()[2]["outputs"][k], "path": path}


def measured(path, items):
    return envelope_writer.build(path=path, items=[asdict(x) for x in items])


def known(path):
    if path == PLAN:
        return (Envelope("M-31", 10.5, -1.5, 5, 2, 30),)
    return (Envelope("M-31", 10.5, -1.5, 5, 2, 30, 0.125, 1.7),)


def descriptor(tools):
    return next(
        x["function"]["description"] for x in tools if x["function"]["name"] == "linked_outputs"
    )


def test_catalog_keeps_original_contract():
    old = copy.deepcopy(TOOLS)
    for task in ["", "Read log.xlsx.", "A footprint sketch.", "Tape.dxfx", "untitled.iff"]:
        assert catalog(task) == old
    assert HELP not in descriptor(TOOLS)
    for task in ["Make x.ifc.", "Save the plan in r.DXF."]:
        new = catalog(task)
        assert len(new) == len(old) and HELP in descriptor(new)
        assert descriptor(new).removesuffix(HELP) == descriptor(old)
    live = catalog("Save x.ifc and a.xlsx with live formulas.")
    assert HELP in descriptor(live) and LIVE in descriptor(live)
    assert old == TOOLS


@pytest.mark.parametrize("path", BOTH)
def test_unit_bound_records(path):
    assert layout(spec(path), facts()) == known(path)
    row = spec(path)["rows"][0]
    row[1] = row[2] = "0"
    assert layout(dict(path=path, rows=[row]), facts())[0].x == 0
    assert identity(path, "M-31") != identity(path, "_project")
    assert identity(path, "M-31") != identity("/app/other.ifc", "M-31")


@pytest.mark.parametrize(
    "error",
    [
        "unsourced",
        "angle",
        "angle_units",
        "scale",
        "missing",
        "null",
        "bad_ref",
        "tag",
        "reserved",
        "title",
        "extra",
        "partial",
        "negative",
        "tiny",
        "far",
        "huge",
        "duplicate",
        "count",
        "blank",
        "unsupported",
        "inline",
        "raw",
        "yaw_range",
        "unresolved",
        "collision",
        "nonfinite",
        "escaped",
        "height",
    ],
)
def test_invalid_layout(error):
    body = spec(IFC)
    r = body["rows"][0]
    f = facts()
    if error == "unsourced":
        r[4] = "5"
    if error == "angle":
        r[-1] = "nan"
    if error == "angle_units":
        r[-1] = "1 rad"
    if error == "scale":
        f["run"] = replace(f["run"], unit="kN")
    if error == "missing":
        f.pop("north")
    if error == "null":
        f["rise"] = replace(f["rise"], value=None)
    if error == "bad_ref":
        r[1] = "{{east:fixed0}}"
    if error == "tag":
        r[0] = "B?1"
    if error == "reserved":
        r[0] = "DefPoints"
    if error == "title":
        body["sheet"] = "ignored"
    if error == "extra":
        body["text"] = "unverified"
    if error == "partial":
        r.pop()
    if error == "negative":
        f["rise"] = replace(f["rise"], value=Decimal("-1"))
    if error == "tiny":
        f["run"] = replace(f["run"], value=Decimal("1e-4"))
    if error == "far":
        f["north"] = replace(f["north"], value=Decimal("1000000.01"))
    if error == "huge":
        f["run"] = replace(f["run"], value=Decimal("1e6"))
    if error == "duplicate":
        body["rows"].append(["m-31", *r[1:]])
    if error == "count":
        body["rows"] = [[f"k{i}", *r[1:]] for i in range(25)]
    if error == "blank":
        body["rows"] = []
    if error == "unsupported":
        body["path"] = "s.stl"
    if error == "inline":
        r[2] = "0.0"
    if error == "raw":
        r[1] = 0
    if error == "yaw_range":
        r[-1] = "360.01"
    if error == "unresolved":
        r[1] = "{{foo}}"
    if error == "collision":
        r[0] = "_site"
    if error == "nonfinite":
        f["east"] = replace(f["east"], value=Decimal("NaN"))
    if error == "escaped":
        r[0] = "a\n0\nENDSEC"
    if error == "height":
        r[6] = "0"
    with pytest.raises(ValueError):
        layout(body, f)


@pytest.mark.parametrize("reason", ["missing", "constant", "unlinked", "bad-member", "archive"])
def test_references_and_scope_before_any_write(reason):
    files, task, plan = scenario(True)
    if reason == "missing":
        plan["inputs"][1]["sources"] = []
    elif reason == "constant":
        plan["outputs"][0]["rows"][0][1] = "1"
    elif reason == "unlinked":
        plan["outputs"][1]["rows"][0][4] = "{{unknown}}"
    elif reason == "bad-member":
        plan["outputs"][0]["members"] = []
    else:
        plan["archive"] = "envelopes.zip"
    obj, mem = project(files, task)
    with pytest.raises(ValueError):
        obj.plan(**plan)
    assert mem.files == files and not mem.promoted


@pytest.mark.parametrize("path", BOTH)
def test_uninspected_or_altered_bytes_never_certify(path):
    book = Layouts()
    shape = spec(path)
    data = facts()
    before = b"unit test marker"
    assert book.verify(shape, data, before)[0].state == State.UNKNOWN
    assert book.verify(shape, data, None)[0].state == State.FAIL
    book.accepted[path] = [(hashlib.sha256(before).digest(), known(path))]
    assert book.verify(shape, data, before)[0].state == State.PASS
    assert book.verify(shape, data, before + b".")[0].state == State.FAIL
    data["run"] = replace(data["run"], value=Decimal("6"))
    assert book.verify(shape, data, before)[0].state == State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["timeout", "wrong-file", "empty", "crash", "version", "cancel"])
async def test_native_failure_never_leaves_a_receipt(why, monkeypatch):
    async def refused(*args):
        if why == "cancel":
            raise asyncio.CancelledError
        if why == "timeout":
            raise TimeoutError
        if why == "crash":
            raise OSError
        blob = b"ok" if why != "empty" else b""
        return dict(
            file=base64.b64encode(blob).decode(),
            reviewed_sha256=hashlib.sha256(blob if why == "version" else b"other").hexdigest(),
            observed={"schema": "IFC2X3"},
        )

    monkeypatch.setattr(envelopes, "isolated", refused)
    book = Layouts()
    with pytest.raises(asyncio.CancelledError if why == "cancel" else ValueError):
        await book.compose(spec(IFC), facts(), 20)
    with pytest.raises(ValueError):
        await book.compose(spec(PLAN), facts(), 0)
    assert not book.accepted


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", ["SITE-7", "TBD", "?"])
async def test_disagreeing_frames_stop_before_construction(frame):
    files, task, plan = scenario(frames=("SITE-2", frame))
    obj, mem = project(files, task, "E")
    with pytest.raises(ValueError, match="frame"):
        await obj.run(**plan)
    assert not mem.promoted and mem.files == files


@pytest.mark.parametrize(
    "fault", ["width", "angle", "centre", "height", "identity", "height_only", "gone"]
)
def test_disagreeing_cross_file_projections(fault):
    first, second = spec(PLAN), spec(IFC)
    third = {**copy.deepcopy(second), "path": "/app/second.ifc"}
    geometry = [first, second, third]
    f = facts()
    first["rows"][0][-1] = "-330"
    assert envelopes.agreement(geometry, f).state == State.PASS
    row = third["rows"][0]
    idx, alter = {
        "width": (4, "{{breadth}}"),
        "angle": (-1, "-30"),
        "centre": (1, "0"),
        "height": (3, "0"),
        "identity": (0, "m-31"),
        "height_only": (6, "{{run}}"),
        "gone": (2, "{{unknown}}"),
    }[fault]
    row[idx] = alter
    observed = envelopes.agreement(geometry, f)
    assert observed.state == (State.UNKNOWN if fault == "gone" else State.FAIL)
    assert set(observed.outputs) == {PLAN, IFC, third["path"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["ambiguous", "mixed", "different"])
async def test_disagreeing_geometry_inputs_are_never_issued(cause):
    files, instruction, plan = scenario()
    if cause == "ambiguous":
        files["/app/base.csv"] = files["/app/base.csv"].replace(b"superseded", b"approved")
        files["/app/current.csv"] = files["/app/current.csv"].replace(b"I2,I1", b"I2,")
    elif cause == "mixed":
        files["/app/base.csv"] = (
            files["/app/base.csv"].replace(b"mm,", b"kg,").replace(b"superseded", b"approved")
        )
        files["/app/current.csv"] = files["/app/current.csv"].replace(b"I2,I1", b"I2,")
    else:
        plan["outputs"][0]["rows"][0][-1] = "120"
    obj, mem = project(files, instruction, "E")
    with pytest.raises(ValueError, match="geometry"):
        await obj.run(**plan)
    assert not mem.promoted and mem.files == files and not obj.layouts.accepted


@pytest.mark.parametrize("path", BOTH)
def test_native_models_with_assorted_positions_rotations_and_scales(path):
    things = tuple(
        Envelope(
            "R" + str(n),
            -10.0 * n,
            n + 0.25,
            0.25 + n / 2,
            0.05 * (n + 1),
            yaw,
            **({"z": float(n) - 3, "dz": 0.5 + 0.02 * n} if path == IFC else {}),
        )
        for n, yaw in enumerate([0, 30, -60, 90, 128.75, 180, -225, 270, 360])
    )
    reply = measured(path, things)
    raw = base64.b64decode(reply["file"], validate=True)
    assert hashlib.sha256(raw).hexdigest() == reply["reviewed_sha256"]
    reopened = inspect(path, raw)
    confirm(path, things, reopened)
    info, checks = model_report(path, raw, require_mesh=path == IFC)
    assert complete(checks) and info["products"] == len(things)
    if path == IFC:
        import ifcopenshell
        import ifcopenshell.validate

        model = ifcopenshell.file.from_string(raw.decode("ascii"))
        log = ifcopenshell.validate.json_logger()
        ifcopenshell.validate.validate(model, log)
        assert not log.statements
        assert info["mesh_read"] == len(things)
        assert len({obj.GlobalId for obj in model.by_type("IfcRoot")}) == len(model.by_type("IfcRoot"))
    else:
        import ezdxf

        doc = ezdxf.read(io.StringIO(raw.decode()))
        audit = doc.audit()
        assert not audit.has_errors and not audit.has_fixes
        assert all(o["closed"] for o in info["outline_sample"])
    for fault in (
        replace(things[0], tag="Z7"),
        replace(things[0], x=things[0].x + 0.1),
        replace(things[0], y=things[0].y - 0.1),
        replace(things[0], dx=things[0].dx + 0.2),
        replace(things[0], dy=things[0].dy + 0.2),
        replace(things[0], yaw=things[0].yaw + 180),
    ):
        with pytest.raises(ValueError):
            confirm(path, (fault, *things[1:]), reopened)
    with pytest.raises(ValueError):
        confirm(path, things[1:], reopened)
    with pytest.raises(ValueError):
        inspect(path, raw[:124])


@pytest.mark.parametrize(
    "change",
    [
        "tag",
        "unit",
        "width",
        "turn",
        "move",
        "depth",
        "guid",
        "class",
        "storey",
        "delete",
        "copy",
        "axis",
    ],
)
def test_native_ifc_independent_mutations(change):
    import ifcopenshell

    items = known(IFC)
    obj = ifcopenshell.file.from_string(envelope_writer.solid(IFC, items).decode("ascii"))
    (part,) = obj.by_type("IfcElement")
    (profile,) = obj.by_type("IfcRectangleProfileDef")
    pose = part.ObjectPlacement.RelativePlacement
    if change == "tag":
        part.Tag = "B12"
    elif change == "unit":
        obj.by_type("IfcSIUnit")[0].Prefix = "MILLI"
    elif change == "width":
        profile.XDim += 0.23
    elif change == "turn":
        pose.RefDirection.DirectionRatios = (1.0, 0.0, 0.0)
    elif change == "move":
        pose.Location.Coordinates = (10.5, -1.4, 0.125)
    elif change == "depth":
        obj.by_type("IfcExtrudedAreaSolid")[0].Depth = 1.69
    elif change == "guid":
        part.GlobalId = ifcopenshell.guid.new()
    elif change == "class":
        part.ObjectType = "Unrelated"
    elif change == "storey":
        obj.by_type("IfcSite")[0].ObjectPlacement.RelativePlacement.Location.Coordinates = (
            1.0,
            0.0,
            0.0,
        )
    elif change == "delete":
        obj.remove(part)
    elif change == "copy":
        obj.create_entity("IfcBuildingElementProxy", GlobalId=part.GlobalId)
    elif change == "axis":
        pose.Axis.DirectionRatios = (0.0, 0.0, -1.0)
    raw = obj.to_string().encode()
    with pytest.raises(ValueError):
        confirm(IFC, items, inspect(IFC, raw))


@pytest.mark.parametrize(
    "change",
    [
        "bulge",
        "visible",
        "move",
        "transpose",
        "turn",
        "unit",
        "width",
        "tag",
        "missing",
        "unwanted",
        "height",
        "hidden",
    ],
)
def test_native_plan_independent_mutations(change):
    import ezdxf

    things = known(PLAN)
    doc = ezdxf.read(io.StringIO(envelope_writer.plan(things).decode("ascii")))
    m = doc.modelspace()
    (part,) = m
    if change == "bulge":
        x, y, *_ = part[0]
        part[0] = (x, y, 0.0, 0.0, 0.1)
    elif change == "visible":
        part.dxf.invisible = 1
    elif change == "move":
        part.translate(0, 0.01, 0)
    elif change == "transpose":
        part[1], part[2] = tuple(part[2]), tuple(part[1])
    elif change == "turn":
        part.rotate_z(math.pi / 4)
    elif change == "unit":
        doc.units = 4
    elif change == "width":
        part.dxf.const_width = 0.12
    elif change == "tag":
        doc.layers.add("other")
        part.dxf.layer = "other"
    elif change == "missing":
        m.delete_entity(part)
    elif change == "unwanted":
        m.add_line((0.0, 0.0), (1.0, 1.0))
    elif change == "height":
        part.dxf.elevation = 0.20
    elif change == "hidden":
        doc.layers.get(part.dxf.layer).off()
    buffer = io.StringIO()
    doc.write(buffer)
    with pytest.raises(ValueError):
        confirm(PLAN, things, inspect(PLAN, buffer.getvalue().encode("ascii")))


@pytest.mark.asyncio
@pytest.mark.parametrize("clean", [False, True])
async def test_real_propagation_through_the_three_engines(clean):
    files, task, plan = scenario(clean)
    obj, mem = project(files, task, "E")
    report = await obj.run(**plan)
    assert report["repairs"] == int(not clean) and not report["unresolved"] and not report["stale"]
    changed = {PLAN, IFC, AREA} if not clean else set()
    assert set(report["changed"]) == changed and set(report["regenerated"]) == changed
    assert set(obj.graph.outputs("run")) == {PLAN, IFC, AREA}
    assert set(obj.graph.outputs("rise")) == {IFC, RISE}
    assert all(mem.files[k] == v for k, v in files.items())
    assert mem.files[AREA] == b"area_m2\n10\n" and mem.files[RISE] == b"1700 mm\n"
    assert [x for x in mem.promoted if x[1] == RISE] == [(1, RISE, mem.files[RISE])]
    for p in BOTH:
        raw = mem.files[p]
        confirm(p, known(p), inspect(p, raw))
        assert ("read", p) in mem.requests and mem.files[p] == obj.saved[p]
        if not clean:
            (earlier,) = [v for n, k, v in mem.promoted if n == 1 and k == p]
            with pytest.raises(ValueError):
                confirm(p, known(p), inspect(p, earlier))
            if p == IFC:
                assert (
                    inspect(IFC, earlier)["objects"]["M-31"]["uuid"]
                    == inspect(IFC, raw)["objects"]["M-31"]["uuid"]
                )
        damaged = {**obj.saved, p: raw[:-1]}
        assert not complete(obj.validate(damaged))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["fail_index", "corrupt"])
async def test_failure_on_last_delivery_restores_every_byte(failure):
    files, task, plan = scenario()
    obj, mem = project(files, task, "E")
    setattr(mem, failure, (2, 2))
    with pytest.raises((taskbridge.TaskError, Regression)):
        await obj.run(**plan)
    assert obj.tx.rollbacks == 1 and obj.tx.journal[-1]["status"] == "restored"
    assert not obj.repairs and set(obj.saved) == {PLAN, IFC, AREA, RISE}
    assert {p: mem.files[p] for p in obj.saved} == obj.saved
    assert mem.files[AREA] == b"area_m2\n8\n"
    assert complete(obj.validate(obj.saved)) and not obj.graph.stale
    assert all(mem.files[k] == v for k, v in files.items())


@pytest.mark.asyncio
async def test_concurrent_source_change_stops_correction():
    files, task, plan = scenario()
    obj, mem = project(files, task, "E")
    obj.plan(**plan)
    await obj.first_save()
    mem.files["/app/current.csv"] = files["/app/current.csv"].replace(b",5,m,", b",7,m,")
    with pytest.raises(Regression, match="geometry inputs"):
        await obj.audit()
    assert all(n == 1 for n, _, _ in mem.promoted)
    assert {p: mem.files[p] for p in obj.saved} == obj.saved


@pytest.mark.asyncio
async def test_concurrent_drawing_change_prohibits_repair():
    files, task, plan = scenario()
    obj, mem = project(files, task, "E")
    obj.plan(**plan)
    await obj.first_save()
    mem.files[PLAN] = b"revised externally"
    await obj.audit()
    assert mem.files[PLAN] == b"revised externally" and mem.files[AREA] == b"area_m2\n8\n"
    assert not complete(obj.checks)
    assert all(n == 1 for n, _, _ in mem.promoted)


@pytest.mark.asyncio
async def test_ordinary_served_tool_with_two_native_outputs():
    files, task, body = scenario()
    script = [
        [call("linked_outputs", body, "draw")],
        "Check the four deliverables.",
        "Done.",
        "Reviewed.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(files, task, model, limit=60, real_storage=True)
        final = await ev.run(url)
        assert final and len(ev.completed) == 1
        assert HELP in descriptor(model.seen[0]["tools"])
        assert all(ev.memory.files[k] == v for k, v in files.items())
        assert ev.memory.files[AREA] == b"area_m2\n10\n"
        for path in BOTH:
            confirm(path, known(path), inspect(path, ev.memory.files[path]))
            assert sum(q == ("read", path) for q in ev.memory.requests) >= 2
        (totals,) = [r for r in ev.logs if r.get("event") == "usage_summary"]
        assert totals["repairs"] == 1 and totals["check_failures"] == totals["unknown_checks"] == 0
