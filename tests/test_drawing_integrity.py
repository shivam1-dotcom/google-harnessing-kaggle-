"""Generic drawing checks must not silently repair the submitted geometry."""

import io
import json
import re
import secrets

import pytest

from axiom.checks import State
from axiom.checks.geometry import model_report
from axiom.project import complete
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.simulator import Evaluator, Model, call, server
from tests.test_setbacks import model


def edited(raw, key, value):
    rows = raw.decode().splitlines()
    index = rows.index(key)
    before = rows[index + 2]
    assert before != value
    rows[index + 2] = value
    return ("\n".join(rows) + "\n").encode()


def duplicate(raw, key, new=None):
    rows = raw.decode().splitlines()
    index = rows.index(key)
    item = rows[index - 1 : index + 3]
    if new is not None:
        item[-1] = new
    rows[index - 1 : index - 1] = item
    return ("\n".join(rows) + "\n").encode()


def with_value(raw, value):
    return re.sub(rb"\n9000\.0\n", b"\n" + value + b"\n", raw, count=1)


@pytest.mark.parametrize(
    "value", [b"NaN", b"+inf", b"-Infinity", b"1E9999", b"1E-9999", b"6_000", b"1e+"]
)
def test_a_bad_measurement_cannot_disappear_from_resolved_extents(value):
    raw, options = model()
    bad = with_value(raw, value)
    assert bad != raw
    for args in ({}, dict(setbacks=[options])):
        data, checks = model_report("shed.dxf", bad, **args)
        assert not data and not complete(checks)
        assert any(c.state == State.FAIL and c.key.endswith("/records") for c in checks)
        json.dumps([data, [c.public() for c in checks]], allow_nan=False)


@pytest.mark.parametrize("key", ["$ACADVER", "$INSUNITS"])
def test_both_identical_and_conflicting_duplicate_declarations_block_approval(key):
    raw, _ = model()
    for new in (None, "AC1024" if key == "$ACADVER" else "1"):
        data, checks = model_report("zone.dxf", duplicate(raw, key, new))
        assert not data and checks[0].state == State.FAIL


@pytest.mark.parametrize("value", ["-1", "25", "99999999", "4.0", "1_0", "NaN"])
def test_unit_code_cannot_index_from_the_end_of_a_conversion_table(value):
    raw, _ = model()
    data, checks = model_report("zone.dxf", edited(raw, "$INSUNITS", value))
    assert not data and not complete(checks)


def test_nominal_dxf_without_scale_is_not_a_physical_measurement():
    raw, _ = model(units=0)
    data, checks = model_report("zone.dxf", raw)
    assert not complete(checks) and data.get("extents_m") is None
    assert any(c.key.endswith("/units") and c.state == State.UNKNOWN for c in checks)


def test_equivalent_printing_and_repeated_block_references_have_valid_handles():
    import ezdxf

    doc = ezdxf.new("R2013", units=6)
    doc.layers.add("inf")
    block = doc.blocks.new("LOCAL")
    block.add_line((1, 0), (1, 2))
    m = doc.modelspace()
    m.add_blockref("LOCAL", (1, 1), dxfattribs={"layer": "inf"})
    m.add_blockref("LOCAL", (5, 5), dxfattribs={"rotation": 90})
    buf = io.StringIO()
    doc.write(buf)
    raw = buf.getvalue().encode()
    for data in (raw, raw.replace(b"\n", b"\r\n"), b"\xef\xbb\xbf" + raw):
        report, checks = model_report("parts.dxf", data, classes=["INSERT"])
        assert complete(checks)
        assert report["products"] == 2
        assert report["extents_m"][0] == pytest.approx([2, 1, 0])
        assert report["extents_m"][1] == pytest.approx([5, 6, 0])


def test_physical_handles_are_unique_even_when_a_hex_number_has_leading_zeroes():
    raw, pair = model()
    before = b"\n  5\n" + pair["footprint"].encode() + b"\n"
    replacement = b"\n  5\n0" + pair["boundary"].lower().encode() + b"\n"
    assert raw.count(before) == 1
    _, checks = model_report("model.dxf", raw.replace(before, replacement))
    assert any(c.state == State.FAIL for c in checks)


@pytest.mark.parametrize("suffix", [b"  0\nLINE\n", b"  0\nEOF\n", b" 10\n"])
def test_data_after_eof_is_not_part_of_a_valid_file(suffix):
    raw, _ = model()
    assert not complete(model_report("zone.dxf", raw + suffix)[1])


@pytest.mark.asyncio
async def test_changed_geometry_does_not_replace_an_earlier_verified_delivery(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "offline")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    m = Memory({})
    m.workdir = "/app"
    m.instruction = "Create parcel.dxf showing the site boundary."
    m.mcp_servers = []
    m.time_left = lambda: 120
    w = Worker(m)
    target = "/app/parcel.dxf"
    try:
        raw, _ = model()
        invalid = duplicate(raw, "$INSUNITS", "6")
        with pytest.raises(Regression):
            await w.save({target: invalid})
        assert not m.promoted and target not in m.files
        await w.save({target: raw})
        with pytest.raises(Regression):
            await w.save({target: with_value(raw, b"NaN")})
        assert m.files[target] == raw and len(m.promoted) == 1
        await w.audit()
        assert complete(w.checks)
    finally:
        await w.gateway.close()


@pytest.mark.asyncio
async def test_conflicting_scale_is_reported_by_the_actual_service():
    raw, _ = model()
    path = "/app/review.dxf"
    bad = duplicate(raw, "$INSUNITS", "6")
    script = [
        [call("inspect_cad", dict(path=path), "read")],
        "Inspection passed.",
        "Inspection passed.",
    ]
    async with Model(script) as worker, server(worker, "E") as url:
        ev = Evaluator(
            {path: bad}, "Inspect review.dxf. Leave the original unchanged.", worker, real_storage=True
        )
        final = await ev.run(url)
    assert len(ev.completed) == 1 and not ev.memory.promoted
    assert "FAIL" in final and path in final and "Inspection passed." not in final
    assert ev.memory.files[path] == bad
