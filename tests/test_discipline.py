"""Known answers and independent mutations. Synthetic exercises, no design guidance."""

import csv
import io

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.engineering import METHODS, invariant
from axiom.project import complete
from tests.memory import project


def data(method, rows, *, units=None, mutate=None):
    units = units or {}
    columns = {k: f"{k} [{units.get(k, u)}]" for k, u in METHODS[method].items()}
    writer = io.StringIO(newline="")
    w = csv.writer(writer)
    w.writerow(["ID", "frame", *columns.values()])
    for key, values in rows.items():
        v = dict(zip(columns, values, strict=True))
        if mutate and key == mutate[0]:
            v[mutate[1]] = mutate[2]
        w.writerow([key, "site", *v.values()])
    return writer.getvalue().encode(), columns


EXERCISES = {
    "vertical_equilibrium": ({"A": [0, 26], "W": [3.25, -52], "B": [6.5, 26]}, {"force": "kN"}),
    "rectangular_clearance": ({"pad": [0, 10, 0, 20, 2, 8, 4, 18, 2]}, {}),
    "two_wire_dc": ({"C": [10, 100, 2, 100, 4, 5, 15, 0.8]}, {"resistance_per_m": "ohm/km"}),
    "steady_sensible_heat": (
        {"run": [60, 60, 2, 4.2, 5, 42]},
        {"heat": "kW", "specific_heat": "kJ/kg/K"},
    ),
    "mass_balance": ({"tank": [0, 0, 10, 2, 8]}, {}),
}
MUTATIONS = [
    ("vertical_equilibrium", "W", "force", -53, "vertical"),
    ("vertical_equilibrium", "W", "x", 3.2, "moment"),
    ("rectangular_clearance", "pad", "x_min", 1.999, "containment"),
    ("rectangular_clearance", "pad", "north", 15, "containment"),
    ("rectangular_clearance", "pad", "x_max", 1, "containment"),
    ("two_wire_dc", "C", "factor", 0.5, "derated"),
    ("two_wire_dc", "C", "factor", 1.01, "range"),
    ("two_wire_dc", "C", "length", 150, "limit"),
    ("two_wire_dc", "C", "drop", 4.01, "drop"),
    ("two_wire_dc", "C", "resistance_per_m", 20, "drop"),
    ("steady_sensible_heat", "run", "sample_time", 59, "synchronous"),
    ("steady_sensible_heat", "run", "heat", 24, "energy"),
    ("steady_sensible_heat", "run", "mass_flow", -1, "range"),
    ("mass_balance", "tank", "storage_rate", 7, "mass"),
    ("mass_balance", "tank", "sample_time", 1, "synchronous"),
]


def run(method, mutation=None, **opts):
    rows, units = EXERCISES[method]
    raw, columns = data(method, rows, units=units, mutate=mutation)
    cfg = dict(
        expected_ids=list(rows), id_column="ID", applicable=True, frame="site", frame_column="frame"
    )
    cfg.update(opts)
    return invariant(raw, "schedule.csv", method, columns, **cfg)


@pytest.mark.parametrize("method", EXERCISES)
def test_clean(method):
    assert complete(run(method))


@pytest.mark.parametrize(("method", "key", "field", "wrong", "suffix"), MUTATIONS)
def test_violations(method, key, field, wrong, suffix):
    checks = run(method, (key, field, wrong))
    assert any(c.key.endswith("/" + suffix) and c.state == State.FAIL for c in checks)


def test_missing_scope_is_unknown():
    assert run("mass_balance", applicable=None)[0].state == State.UNKNOWN
    assert run("mass_balance", applicable=False)[0].state == State.NA
    assert not complete(run("mass_balance", expected_ids=None))
    assert not complete(run("mass_balance", expected_ids=["tank", "missing"]))
    assert not complete(run("mass_balance", truncated=True))
    assert not complete(run("rectangular_clearance", frame="other"))
    assert not complete(run("rectangular_clearance", frame=""))


@pytest.mark.asyncio
async def test_independent_claim_and_units():
    files = {
        "/app/a.csv": b"id,value,unit\nbay,6500,mm\n",
        "/app/b.txt": b"force: 20 kN\n",
        "/app/report.md": b"moment: 130 kN*m\n",
    }
    obj, mem = project(files, "Read a.csv and b.txt. Write report.md.")
    args = dict(
        inputs=[
            {
                "key": "L",
                "unit": "m",
                "sources": [{"path": "a.csv", "field": "value", "match": {"id": "bay"}}],
            },
            {"key": "P", "unit": "N", "sources": [{"path": "b.txt", "field": "force"}]},
        ],
        formula="L*P",
        output={"path": "report.md", "field": "moment"},
        unit_label="kN*m",
    )
    good = await audit_claim(obj.io, **args)
    assert good.check.state == State.PASS and good.graph.outputs("L") == ("/app/report.md",)
    mem.files["/app/report.md"] = b"moment: 130 N*m\n"
    assert (await audit_claim(obj.io, **args)).check.state == State.FAIL
    mem.files["/app/report.md"] = b"moment: 130 kN\n"
    assert (await audit_claim(obj.io, **args)).check.state == State.UNKNOWN
    args["inputs"][0]["sources"][0]["path"] = "report.md"
    assert (await audit_claim(obj.io, **args)).check.state == State.UNKNOWN
