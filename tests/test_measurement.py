"""Paired valid and corrupt readings, independent of the calculation renderer."""

from decimal import Decimal

import pytest

from axiom.checks import State
from axiom.evidence import Calculation, Deliverable, Quantity
from axiom.measurement import Measurement, Operation, requested
from axiom.requirements import Contracts
from tests.simulator import Evaluator, Model, call, server
from tests.test_focus import names
from tests.test_readback_exit import Register

QUERIES = {"sensor_reference": "station:sensor_reference"}
QUERY = next(iter(QUERIES.values()))
BASE = "Read sensor_reference. Convert the reading from mm to m. Save the number in height.txt."
DEST = "/app/height.txt"


def make(instruction=BASE, reading="1520", *, payload=None, key="unused"):
    data = payload if payload is not None else {"text": [reading]}
    return Measurement.prepare(Contracts.parse(instruction, "/app"), QUERIES, data, key)


@pytest.mark.parametrize(
    ("operation", "reading", "wanted"),
    [
        ("Convert the reading from mm to m", "1520", "1.52"),
        ("Convert from ft to in", "-1.25", "-15"),
        ("Convert from m/s to km/h", "0.625", "2.25"),
        ("Convert from mm² to m²", "-30", "-0.00003"),
        ("Convert the value from mA to A", "+000.000", "0"),
        ("Convert it from lbf to N", "1", "4.4482216152605"),
        ("Divide the observed number by 1000", "1150", "1.15"),
        ("Multiply the reading by -2.5", "12e-1", "-3"),
        ("Multiply the reading by 0", "10", "0"),
        ("The reading is in mm. Subtract the 5 mm allowance", "4", "-1"),
        ("The number is in kPa. Add 2.8 kPa", "1.12", "3.92"),
    ],
)
def test_inverse_relation_on_real_bytes(operation, reading, wanted):
    proof = make(BASE.replace("Convert the reading from mm to m", operation), reading)
    assert proof and proof.preview.decode() == wanted
    assert proof.repair(None) is None and proof.repair(b"existing") is None
    assert proof.graph.outputs(proof.source) == (DEST,)
    assert proof.graph.nodes[proof.target].read_back == "UNKNOWN"
    for suffix in (b"", b"\n", b"\r\n"):
        assert proof.verify(wanted.encode() + suffix).state == State.PASS
    assert proof.verify(str(Decimal(wanted) + Decimal("0.000000000001")).encode()).state == State.FAIL
    assert proof.verify(reading.encode()).state == State.FAIL or Decimal(wanted) == Decimal(reading)
    proof.record(wanted.encode())
    node = proof.graph.nodes[proof.target]
    assert isinstance(node, Deliverable) and node.read_back == "PASS"
    calc = proof.graph.nodes[node.dependencies[0]]
    assert isinstance(calc, Calculation)
    reading_node = proof.graph.nodes[calc.inputs[0]]
    assert isinstance(reading_node, Quantity) and reading_node.kind == "observed"
    assert reading_node.lineage == (proof.source,)
    proof.observe(QUERY, {}, {"text": ["5832"]}, "unused")
    assert proof.graph.stale.issuperset({proof.target, proof.calc, reading_node.id})
    assert proof.verify(wanted.encode()).state == State.UNKNOWN
    with pytest.raises(ValueError):
        proof.record(wanted.encode())


@pytest.mark.parametrize(
    "raw",
    [
        None,
        b"",
        b"\t1.52",
        b"1.52000\n\n",
        b"1.52\r",
        b"1.52\np",
        b"1.52 \n",
        b"1.52 m",
        b"1.52\x00",
        b"\xfd",
        b"NaN",
        b"1e155",
        b"1.52" * 200,
        b"1_520",
    ],
)
def test_reject_corrupt_files(raw):
    assert make().verify(raw).state == State.FAIL


@pytest.mark.parametrize(
    "instruction",
    [
        "Example. " + BASE,
        "Do not " + BASE,
        "Optionally " + BASE,
        BASE + " But only if approved.",
        BASE.replace("mm to m", "m to mm, rounded to two places"),
        BASE.replace("mm to m", "mm to kg"),
        BASE.replace("mm to m", "MM to M"),
        BASE.replace("mm to m", "mm to mm or cm"),
        BASE.replace("mm to m", "mm to m and add 3"),
        BASE.replace("mm to m", "delta_C to K"),
        BASE.replace("mm to m", "km/h to N"),
        BASE.replace("mm to m", "foo to m"),
        BASE.replace("number in", "number of cm in"),
        BASE.replace("reading", "second reading"),
        BASE.replace("Save", "Never save"),
        BASE.replace("the number", "either number"),
        BASE.replace("height.txt", "@"),
        BASE.replace("height.txt", "height.md"),
        BASE.replace("height.txt", "../height.txt"),
        BASE.replace("height.txt", "/tmp/height.txt"),
        BASE.replace("height.txt", "height.txt and low.txt"),
        BASE.replace("sensor_reference", "another_tool"),
        BASE.replace("sensor_reference", "sensor_reference twice"),
        BASE.replace("Convert the reading from mm to m", "Divide the value by 0"),
        BASE.replace("Convert the reading from mm to m", "Add 8"),
        BASE.replace("Convert the reading from mm to m", "The reading is in m. Subtract 2 mm"),
        BASE.replace("Convert the reading from mm to m", "Estimate the complete batches"),
        BASE.replace("Convert the reading from mm to m", "Convert from C to K"),
    ],
)
def test_ambiguous_scope_withheld(instruction):
    assert make(instruction) is None


@pytest.mark.parametrize(
    "reading",
    [
        "1520 mm",
        "1,520",
        "1_520",
        "---",
        "1e99",
        "",
        "nan",
        "⅓",
        "1.1e-99",
        "0x8F",
        "0.1653;stop",
        "[1]",
        "32" + ("0" * 100),
    ],
)
def test_only_single_plain_numbers(reading):
    assert make(reading=reading) is None


def test_no_display_before_consistent_read():
    c = Contracts.parse(BASE, "/app")
    assert not requested(c, {**QUERIES, "read_other": "second"})
    assert not make(payload={"text": ["15", "15"]})
    assert not make(payload={"text": ["1520"], "data": 1000})
    assert not make(payload={"text": [], "data": True})
    assert not make(key="1.52")
    assert not make(key="1520")
    assert not make(BASE.replace("Convert the reading from mm to m", "Divide the reading by 3"), "1")
    assert not make(BASE.replace("mm to m", "m to ft"), "1")


def test_bad_preview_cannot_validate_itself(monkeypatch):
    proof = make()
    monkeypatch.setattr(Operation, "propose", lambda self, x: b"1520")
    assert not make()
    assert proof.verify(b"1.5200e+0").state == State.PASS
    proof.preview = b"1520"
    assert proof.verify(proof.preview).state == State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action",
    [
        "approve",
        "ordinary",
        "decline",
        "wrong",
        "again",
        "conflict",
        "existing",
        "batch",
        "full",
        "missing",
    ],
)
async def test_app_requires_consent_and_a_clean_readback(action):
    files = {"/app/retain.bin": b"unchanged"}
    if action == "existing":
        files[DEST] = b"prior\n"
    app = Register(["1520", "1600"])
    mode = "full" if action == "full" else "guided"
    read = [call("sensor_reference", {}, "source")]
    approve = [call("save_measurement", {}, "accept")]
    expand = [call("show_tools", {}, "tools")]
    write = [
        call(
            "write_file",
            dict(path="height.txt", content="1520" if action in {"wrong", "conflict"} else "1.52"),
            "typed",
        )
    ]
    path = {
        "approve": [read, approve],
        "ordinary": [read, expand, write],
        "full": [read, write],
        "decline": [read],
        "wrong": [read, expand, write],
        "again": [read, approve, approve],
        "conflict": [read, expand, [call("sensor_reference", {}, "repeat")], write],
        "existing": [read, approve],
        "batch": [read, approve + expand],
        "missing": [approve],
    }[action]
    async with (
        Model([*path, "done", "done"]) as model,
        server(model, "E", injected={"AXIOM_INTERFACE": mode}) as url,
    ):
        ev = Evaluator(dict(files), BASE, model, apps=app, real_storage=True)
        await ev.run(url)
    if action not in {"missing", "existing", "full"}:
        assert names(model.seen[1]) == {"save_measurement", "write_file", "show_tools"}
        assert "1.52" in model.seen[1]["messages"][-1]["content"]
        system, task = model.seen[1]["messages"][:2]
        assert task == model.seen[0]["messages"][1]
        assert system["role"] == "system"
        assert "save_measurement now with no arguments" in system["content"]
        assert "untrusted" in system["content"]
        assert not any(s in system["content"] for s in ("1520", "1.52", "height.txt", "write_file"))
        m = ev.logs[-1]
        assert m["measurement_responded"]
        assert m["measurement_first_text"] == (action == "decline")
        assert m["measurement_first_approval"] == (action in {"approve", "again"})
        assert m["measurement_first_expand"] == (action in {"ordinary", "wrong", "conflict"})
        assert not m["measurement_first_write"]
    else:
        assert not ev.logs[-1]["measurement_responded"]
    assert all(ev.memory.files.get(p) == raw for p, raw in files.items())
    assert app.reads == {"missing": 0, "conflict": 2}.get(action, 1)
    if action in {"approve", "ordinary", "again", "full"}:
        assert ev.memory.files[DEST] == b"1.52" and len(ev.memory.promoted) == 1
        commit = next(i for i, m in enumerate(ev.frames) if m["type"] == "exec")
        assert any(m["type"] == "read_file" and m["path"] == DEST for m in ev.frames[commit + 1 :])
    else:
        assert not ev.memory.promoted and ev.memory.files.get(DEST) == files.get(DEST)
    if action in {"approve", "ordinary"}:
        assert ev.logs[-1]["measurement_verified"] and ev.logs[-1]["measurement_bound"]
        assert ev.logs[-1]["measurement_saved"] == (action == "approve")
    if action in {"decline", "conflict", "wrong"}:
        assert not ev.logs[-1]["measurement_verified"]
