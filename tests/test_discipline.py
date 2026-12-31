"""Known answers and independent mutations. Synthetic exercises, no design guidance."""

import csv
import io

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.engineering import METHODS, invariant
from axiom.project import complete
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server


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


# Distinct printed frames and signed loads in saved tables.
GRID = dict(frame="pier-E", frame_column="grid")
FORCE = "vertical_equilibrium"
BEAM = "two_support_actions"
SITE = "rectangular_clearance"
AREA = "linear_accumulation"
TIME = "power_integral"
MASS = "mass_balance"
POSITIONAL = (FORCE, BEAM, SITE, AREA)
TYPES = ("csv", "xlsx")


def rows(case):
    if case == FORCE:
        return (
            dict(x="point [mm]", force="load [N]"),
            [["P", 1000, 15], ["Q", 4000, -30], ["R", 7000, 15]],
        )
    if case == SITE:
        tags = "west east south north x_min x_max y_min y_max setback".split()
        return {name: name + " [m]" for name in tags}, [["pad", 0, 8, 0, 6, 1, 7, 1, 4, 1]]
    if case == BEAM:
        tags = "a b start end line_from line_to at point couple left right".split()
        units = "m m m m N/m N/m m N N*m N N".split()
        return (
            {k: f"{k} [{u}]" for k, u in zip(tags, units, strict=True)},
            [["stage", 0, 6, 0, 6, -5, -5, 3, 0, 0, 15, 15]],
        )
    if case == AREA:
        return (
            dict(x="path [m]", rate="area [m2]", total="cut [m3]"),
            [["I", 0, 5, 1], ["II", 10, 3, 41]],
        )
    if case == TIME:
        return (
            dict(x="time [s]", rate="power [W]", total="work [J]"),
            [["A", 0, 4, 7], ["B", 5, 6, 32]],
        )
    assert case == MASS
    return (
        dict(
            time="trigger [s]",
            sample_time="actual [s]",
            inflow="input [kg/s]",
            outflow="out [kg/s]",
            storage_rate="stored [kg/s]",
        ),
        [["tap", 30, 30, 8, 2, 6]],
    )


def saved(case=FORCE, kind="csv", *, grid="pier-E", last=None, order=False, edit=None):
    mapping, table = rows(case)
    if edit:
        edit(table)
    if order:
        table.reverse()
    cells = [["id", "grid", *mapping.values()], *[[key, grid, *values] for key, *values in table]]
    if last is not None:
        cells[-1][1] = last
    options = dict(
        path="station." + kind,
        method=AREA if case == TIME else case,
        applicable=True,
        id_column="id",
        columns=mapping,
        expected_ids=[x[0] for x in rows(case)[1]],
    )
    if kind == "xlsx":
        import openpyxl

        book = openpyxl.Workbook()
        try:
            book.active.title = "Review"
            options["sheet"] = "Review"
            for record in cells:
                book.active.append(record)
            target = io.BytesIO()
            book.save(target)
            return target.getvalue(), options
        finally:
            book.close()
    out = io.StringIO(newline="")
    csv.writer(out, delimiter="\t" if kind == "tsv" else ",").writerows(cells)
    return out.getvalue().encode(), options


def uncertain(blob, options, **scope):
    seen = invariant(blob, **{**options, **scope})
    assert seen and {x.state for x in seen} == {State.UNKNOWN}
    assert all(c.hard and c.outputs == (options["path"],) for c in seen)


class TestTableFrames:
    """A balance is inconclusive until all positions use one identified frame."""

    @pytest.mark.parametrize("kind", TYPES)
    @pytest.mark.parametrize("case", POSITIONAL)
    def test_named_coordinate_frame(self, case, kind):
        blob, options = saved(case, kind)
        assert complete(invariant(blob, **options, **GRID))
        assert any(x.state == State.NA for x in invariant(blob, **(options | dict(applicable=False))))

    @pytest.mark.parametrize("case", POSITIONAL)
    @pytest.mark.parametrize(
        "scope",
        [{}, dict(frame="pier-E"), dict(frame_column="grid"), dict(frame="other", frame_column="grid")],
    )
    def test_incomplete_reference(self, case, scope):
        uncertain(*saved(case), **scope)

    @pytest.mark.parametrize("case", POSITIONAL)
    @pytest.mark.parametrize(
        "word", ["TBD", "pending", "?", "N/A", "unknown", "-", "none", "NULL", " "]
    )
    def test_repeating_a_placeholder_does_not_name_a_frame(self, case, word):
        uncertain(*saved(case, "tsv", grid=word), frame=word, frame_column="grid")

    @pytest.mark.parametrize("kind", TYPES)
    @pytest.mark.parametrize("mode", ["explicit", "partial", "omitted"])
    @pytest.mark.parametrize("word", ["pier-W", "", "pier-e", "TBD"])
    def test_one_row_has_no_matching_datum(self, kind, mode, word):
        scope = {"explicit": GRID, "partial": dict(frame_column="grid"), "omitted": {}}[mode]
        uncertain(*saved(kind=kind, last=word), **scope)

    @pytest.mark.parametrize("word", ["TBD", '="pier-E"', "unknown"])
    def test_no_calculated_or_unresolved_reference_in_workbook(self, word):
        uncertain(*saved(FORCE, "xlsx", grid=word), frame=word, frame_column="grid")

    @pytest.mark.parametrize("case", [TIME, MASS])
    @pytest.mark.parametrize("kind", TYPES)
    def test_no_coordinate_metadata_needed_for_nonspatial_checks(self, case, kind):
        blob, options = saved(case, kind)
        assert complete(invariant(blob, **options))
        assert complete(invariant(blob, **options, **GRID))
        uncertain(blob, options, frame_column="grid")
        uncertain(blob, options, frame="pier-E")

    @pytest.mark.parametrize("column,alias", [("id", "pad"), ("x_min [m]", "1"), ("west [m]", "0")])
    def test_coordinate_ref_cannot_reuse_a_measure_or_identifier(self, column, alias):
        uncertain(*saved(SITE), frame_column=column, frame=alias)

    def test_declared_dimension_is_not_a_datum(self):
        raw = b"id,station,station_unit,load [N]\nP,1,m,15\nQ,4,m,-30\nR,7,m,15\n"
        _, options = saved()
        options["columns"]["x"] = "station"
        uncertain(raw, options, frame_column="station_unit", frame="m")

    @pytest.mark.parametrize("kind", ["csv", "tsv", "xlsx"])
    @pytest.mark.parametrize("order", [False, True])
    @pytest.mark.parametrize("shift", [-80000, 0, 25000])
    def test_common_translation_preserves_moment_but_moving_one_force_breaks_it(
        self, kind, order, shift
    ):
        def shift_all(table):
            for row in table:
                row[1] += shift

        def move_one(table):
            shift_all(table)
            table[1][1] += 1000

        raw, opts = saved(kind=kind, order=order, edit=shift_all)
        assert complete(invariant(raw, **opts, **GRID))
        raw, opts = saved(kind=kind, order=order, edit=move_one)
        checked = invariant(raw, **opts, **GRID)
        assert [c.key.split("/")[-1] for c in checked if c.state != State.PASS] == ["moment"]
        assert checked[-1].state == State.FAIL and checked[-1].observed == "-30"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["C", "D", "E"])
    @pytest.mark.parametrize("scenario", ["valid", "mismatch", "unbound", "placeholder"])
    async def test_served_grid_evidence_visible_at_close(self, policy, scenario):
        label = "TBD" if scenario == "placeholder" else "pier-E"
        raw, opts = saved(grid=label, last="pier-W" if scenario in {"unbound", "mismatch"} else None)
        if scenario != "unbound":
            opts.update(frame=label, frame_column="grid")
        actions = [
            [call("check_table", opts, "review")],
            "Report the balance.",
            "Preserve unresolved findings.",
        ]
        async with Model(actions) as model, server(model, policy) as url:
            ev = Evaluator(
                {"/app/station.csv": raw},
                "Review the signed vertical forces in station.csv. Confirm a common project grid before checking the moment. Leave the file intact.",
                model,
                real_storage=True,
            )
            final = await ev.run(url)
        assert not model.errors and len(ev.completed) == 1
        response = model.seen[1]["messages"][-1]["content"]
        uncertain_scope = scenario != "valid"
        assert "vertical_equilibrium" in response and ("UNKNOWN" in response) == uncertain_scope
        assert ("Unresolved checks:" in final) == uncertain_scope
        assert ev.memory.files["/app/station.csv"] == raw and not ev.memory.promoted

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["C", "D", "E"])
    async def test_mixing_grids_in_a_verified_table_withdraws_edit(self, policy):
        raw, opts = saved()
        other, _ = saved(last="pier-W")
        actions = [
            [call("write_file", dict(path=opts["path"], content=raw.decode()), "save")],
            [call("check_table", {**opts, **GRID}, "check")],
            [call("write_file", dict(path=opts["path"], content=other.decode()), "change")],
            "Preserve the version with a common reference.",
            "Review the stored table.",
        ]
        async with Model(actions) as model, server(model, policy) as url:
            ev = Evaluator(
                {},
                "Write station.csv in a single declared grid and verify the saved balance.",
                model,
                real_storage=True,
            )
            await ev.run(url)
        assert not model.errors and len(ev.completed) == 1
        assert "PASS" in model.seen[2]["messages"][-1]["content"]
        assert ev.memory.files["/app/station.csv"] == raw and ev.logs[-1]["check_failures"] == 0
