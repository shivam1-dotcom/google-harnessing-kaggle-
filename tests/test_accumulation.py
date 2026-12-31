"""Known piecewise-linear changes, independently constructed witness and mutants."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO

import pytest
from openpyxl import Workbook

from axiom.checks import State
from axiom.checks.engineering import invariant
from tests.simulator import Evaluator, Model, call, server


def arguments():
    return dict(
        method="linear_accumulation",
        columns=dict(x="time [s]", rate="net [kW]", total="work [kJ]"),
        applicable=True,
        id_column="reading",
        expected_ids=["p0", "p1", "p2", "p3"],
    )


TIME = b"reading,time [s],net [kW],work [kJ]\np0,0,0,3\np1,2,8,11\np2,5,-4,17\np3,6,-8,11\n"


def audit(raw=TIME, **options):
    path = options.pop("path", "a.csv")
    return invariant(raw, path, **{**arguments(), **options})


def validate(checks):
    assert checks and all(c.state == State.PASS for c in checks), [
        (c.key, c.state, c.reason) for c in checks
    ]


def test_signed_and_nonzero_datum():
    seen = audit()
    validate(seen)
    changes = [c for c in seen if "/delta/" in c.key]
    assert len(changes) == 3
    assert [float(c.expected) for c in changes] == [8000, 6000, -6000]
    assert all(c.evidence == () and c.outputs == ("a.csv",) and c.unit == "J" for c in changes)
    for version in [b"0,0,13\np1,2,8,21\np2,5,-4,27\np3,6,-8,21"]:
        validate(audit(TIME[: TIME.index(b"0,0,3")] + version + b"\n"))


def test_roundoff_cannot_hide_nonzero_integral_or_tiny_mismatch():
    baseline = 10**39
    head = b"reading,time [s],net [kW],work [kJ]\n"
    rows = f"p0,0,1,{baseline}\np1,1,1,{baseline + 1}\n".encode()
    validate(audit(head + rows, expected_ids=["p0", "p1"]))
    wrong = head + b"p0,0,0,0\np1,1,0,1e-21\n"
    assert any(c.state == State.FAIL for c in audit(wrong, expected_ids=["p0", "p1"]))


def test_competing_scales_in_a_single_caption():
    args = arguments()
    args["columns"]["rate"] = "net (W) [kW]"
    assert audit(TIME.replace(b"net [kW]", b"net (W) [kW]"), **args)[0].state == State.UNKNOWN


@pytest.mark.parametrize(
    "source,wanted",
    [
        (b"0,0,3", b"0,0,-3"),
        (b"p1,2,8,11", b"p1,2,8,19"),
        (b"p1,2,8,11", b"p1,2,8,11.02"),
        (b"p1,2,8,11", b"p1,2,-8,11"),
        (b"p2,5,-4,17", b"p2,5,-4,16"),
        (b"p3,6,-8,11", b"p3,6,-8,23"),
        (b"p2,5,-4,17", b"p2,2,-4,17"),
        (b"p2,5,-4,17", b"p2,-1,-4,17"),
        (b"p2,5,-4,17", b"p2,5,-4,17\np2,5,-4,17"),
        (b"p3,6,-8,11\n", b""),
        (b"p3,6,-8,11", b"p7,6,-8,11"),
    ],
)
def test_mutated_series_rejected(source, wanted):
    assert any(c.state == State.FAIL for c in audit(TIME.replace(source, wanted)))


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(applicable=None),
        dict(truncated=True),
        dict(expected_ids=None),
        dict(columns={"x": "time [s]", "rate": "net [kW]", "total": "net [kW]"}),
        dict(columns={"x": "time [s]", "rate": "net [kW]"}),
        dict(expected_ids=["p0", "p1", "p2", "p3", "p3"]),
        dict(expected_ids=["p2", "p3", "p0", "p1"]),
        dict(tolerance=1.0),
    ],
)
def test_uncertain_or_inconsistent_assumptions_do_not_pass(kwargs):
    assert any(c.state != State.PASS for c in audit(**kwargs))


def test_inapplicable():
    assert audit(applicable=False)[0].state == State.NA


@pytest.mark.parametrize(
    "x,rate,total,coords,y,val,frame",
    [
        ("s", "W", "J", (0, 20), (50, 100), 1500, ""),
        ("min", "kg/s", "kg", (0, 2), (2, 1), 180, ""),
        ("s", "L/s", "m3", (1, 5), (-5, 15), "0.020", ""),
        ("s", "m/s", "mm", (0, 5), (8, -2), 15000, ""),
        ("s", "m/s2", "m/s", (1, 6), (-4, 10), 15, ""),
        ("mm", "kN", "kJ", (50, 450), (3, 11), "2.8", "axis-2"),
        ("m", "kN/m", "kN", (0, 3), (0, -8), -12, "axis-2"),
        ("mm", "m2", "m3", (0, 12000), (3, 5), 48, "axis-2"),
        ("m2", "kPa", "kN", (0, 20), (3, 6), 90, "axis-2"),
        ("m", "N", "J", (0, 15), (150, -150), 0, "frame-C"),
    ],
)
def test_known_series_and_scale_twins(x, rate, total, coords, y, val, frame):
    cells = dict(x=f"u [{x}]", rate=f"v [{rate}]", total=f"y [{total}]")
    out = StringIO(newline="")
    writer = csv.writer(out, delimiter="\t")
    writer.writerow(["id", *cells.values(), "frame"])
    writer.writerow(["start", coords[0], y[0], 0, frame])
    writer.writerow(["end", coords[1], y[1], val, frame])
    opts = dict(
        columns=cells,
        id_column="id",
        expected_ids=["start", "end"],
        path="a.tsv",
        frame=frame,
        frame_column="frame" if frame else "",
    )
    raw = out.getvalue().encode()
    validate(audit(raw, **opts))
    assert any(
        c.state == State.FAIL for c in audit(raw.replace((f"\t{val}\t").encode(), b"\t999\t"), **opts)
    )
    if frame:
        assert any(c.state == State.UNKNOWN for c in audit(raw, **{**opts, "frame": ""}))
        assert any(
            c.state == State.UNKNOWN for c in audit(raw.replace(frame.encode(), b"other", 1), **opts)
        )


@pytest.mark.parametrize("bad", ["mA", "kg", "s", "N", "%", "K", "x", "kWh", ""])
def test_rate_dimension(bad):
    args = arguments()
    label = "rate" + (" [" + bad + "]" if bad else "")
    args["columns"]["rate"] = label
    assert any(
        c.state == State.UNKNOWN for c in audit(TIME.replace(b"net [kW]", label.encode()), **args)
    )


def test_mixed_units_reopen_workbook_and_independently_check_cell_formula():
    book = Workbook()
    sheet = book.active
    sheet.append(["id", "x", "x_unit", "supply", "supply_unit", "change", "change_unit"])
    sheet.append(["0", 0, "s", 0, "kg/s", 2, "kg"])
    sheet.append(["1", 1, "min", 4000, "g/s", "122000", "g"])
    sheet.append(["2", 120, "s", -1, "kg/s", 212, "kg"])
    args = dict(
        id_column="id",
        columns={"x": "x", "rate": "supply", "total": "change"},
        expected_ids=["0", "1", "2"],
        path="a.xlsx",
        sheet=sheet.title,
    )

    def saved():
        out = BytesIO()
        book.save(out)
        return audit(out.getvalue(), **args)

    validate(saved())
    sheet["D3"] = "=2*2000"
    computed = saved()
    validate(computed)
    proof = next(c for c in computed if c.key.endswith("/recalculation"))
    assert any("D3" in ref for ref in proof.evidence)
    sheet["D3"] = "=2*1999"
    assert {c.key.rsplit("/", 1)[1] for c in saved() if c.state == State.FAIL} == {"1", "2"}
    sheet["D3"] = "=NOW()"
    assert any(c.state == State.UNKNOWN for c in saved())
    sheet["D3"] = 4000
    for cell, bad in [("G3", "J"), ("F3", "122"), ("C3", "h"), ("A4", '="2"')]:
        old = sheet[cell].value
        sheet[cell] = bad
        assert any(c.state != State.PASS for c in saved())
        sheet[cell] = old
    validate(saved())


def test_explicit_units_and_scales_disagree():
    head, *data = TIME.decode().splitlines()
    for extra in ["kWh", "J", "m", "unknown"]:
        rows = [head + ",work [kJ]_unit", *(line + "," + extra for line in data)]
        assert audit("\n".join(rows).encode())[0].state == State.UNKNOWN


@pytest.mark.asyncio
async def test_check_saved_series_over_wire_then_reject_damaging_edit():
    actions = [
        [call("write_file", dict(path="record.csv", content=TIME.decode()), "put")],
        [call("check_table", dict(path="record.csv", **arguments()), "validate")],
        [
            call(
                "write_file",
                dict(path="record.csv", content=TIME.replace(b"-8,11", b"-8,23").decode()),
                "edit",
            )
        ],
        "Reviewed.",
        "Reviewed.",
    ]
    async with Model(actions) as model, server(model, "E") as url:
        ev = Evaluator({}, "Write record.csv and check the stored work.", model)
        await ev.run(url)
    assert ev.memory.files["/app/record.csv"] == TIME
    assert len(ev.memory.promoted) == 1
    assert ev.logs[-1]["check_failures"] == 0
    assert "delta" in model.seen[2]["messages"][-1]["content"]
