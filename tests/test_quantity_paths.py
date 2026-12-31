"""Bracket destination changes with engineering-unit and actual-folder controls."""

from __future__ import annotations

import pytest

from axiom.evidence import unit
from axiom.requirements import Contracts, directory_clause
from tests.simulator import Evaluator, Model, call, server

UNITS = (
    "m3/s",
    "L/s",
    "km/h",
    "kg/s",
    "m/s2",
    "mm/s",
    "ft/s",
    "kg/m3",
    "W/m2",
    "ohm/m",
    "N/mm2",
    "N/m",
    "kN/m",
    "N/m2",
    "J/kg/K",
    "m³/s",
    "m³/h",
    "m/s²",
    "MN/m2",
    "W/m²",
    "A/m²",
    "L/h",
    "N/mm",
    "ft/min",
    "kg/min",
    "m/h",
    "mW/m2",
    "kg/h",
    "W/cm2",
    "mΩ/m",
)
ROOT = "/case/delivery"


@pytest.mark.parametrize("mark", UNITS)
@pytest.mark.parametrize(
    "line",
    [
        "Write summary.md with the reading in {}.",
        "IN {}, provide summary.md.",
        "Create summary.md in {}",
        "Write summary.md and listing.csv in {}.",
        "Save the following files in {}:\n- summary.md\n- listing.csv",
    ],
)
def test_measurement_landings(mark, line):
    unit(mark)
    text = line.format(mark)
    c = Contracts.parse(text, ROOT)
    names = {"summary.md"}
    if "listing.csv" in line:
        names.add("listing.csv")
    assert set(c.outputs) == {f"{ROOT}/{name}" for name in names}
    for name in names:
        assert c.permit(name) == ROOT + "/" + name
        with pytest.raises(ValueError):
            c.permit(mark + "/" + name)


@pytest.mark.parametrize("mark", UNITS)
def test_read_permission_for_named_technical_input(mark):
    c = Contracts.parse(f"Read measurements.csv in {mark}. Write result.json.", ROOT)
    assert c.sources == {ROOT + "/measurements.csv"} and c.outputs.keys() == {ROOT + "/result.json"}
    with pytest.raises(ValueError):
        c.permit("measurements.csv")


@pytest.mark.parametrize("mark", ["m3/s", "kN/m", "kg/h", "m³/s", "ohm/m", "W/cm2"])
@pytest.mark.parametrize(
    "where",
    [
        "in {}/",
        "in the folder {}",
        "in the {} folder",
        "in '{}'",
        'in "{}"',
        "in \x60{}\x60",
        "in ./{}",
        "in " + ROOT + "/{}",
        "in the {}",
        "under {}",
        "inside {}",
        "beneath {}",
        "within {}",
        "into {}",
        "to {}",
    ],
)
def test_literal_locations_continue_to_win(mark, where):
    task = f"Save answer.txt {where.format(mark)}."
    c = Contracts.parse(task, ROOT)
    target = f"{ROOT}/{mark}/answer.txt"
    assert set(c.outputs) == {target} and c.permit(target) == target
    for forbidden in ("answer.txt", mark + "/other.txt", mark + "/sub/answer.txt"):
        with pytest.raises(ValueError):
            c.permit(forbidden)


@pytest.mark.parametrize(
    "path", ["lab/day", "lots/B", "test/pressure", "site/001", "release/current", "other/W/m2", "M3/S"]
)
def test_ordinary_directories_are_not_measurements(path):
    task = f"Write net.csv in {path}."
    assert directory_clause(task, ROOT)[1] == ROOT + "/" + path
    assert Contracts.parse(task, ROOT).outputs.keys() == {ROOT + "/" + path + "/net.csv"}


@pytest.mark.parametrize("mark", ["kg/h", "W/m²", "m3/s", "J/kg/K"])
def test_existing_scope_survives_a_local_unit(mark):
    c = Contracts.parse(f"Outputs under draft/:\n- Save answer.txt in {mark}.\n- log.csv", ROOT)
    assert set(c.outputs) == {ROOT + "/draft/answer.txt", ROOT + "/draft/log.csv"}
    with pytest.raises(ValueError):
        c.permit("answer.txt")


@pytest.mark.parametrize("mark", ["L/s", "kN/m", "mm/s", "kg/m3"])
def test_explicit_directory_and_scale_in_one_clause(mark):
    c = Contracts.parse(f"In release/set-1, write answer.txt with the value in {mark}.", ROOT)
    assert set(c.outputs) == {ROOT + "/release/set-1/answer.txt"}
    assert c.permit("release/set-1/answer.txt").endswith("/release/set-1/answer.txt")
    for forbidden in ("answer.txt", mark + "/answer.txt", "release/set-1/next.csv"):
        with pytest.raises(ValueError):
            c.permit(forbidden)


@pytest.mark.parametrize("mark", ["kN/m", "m3/s", "W/m²"])
@pytest.mark.parametrize(
    "rule", ["Do not create files.", "Do not write answer.txt.", "Never create answer.txt."]
)
def test_a_unit_does_not_overrule_prohibitions(mark, rule):
    c = Contracts.parse(f"{rule} Write answer.txt with the value in {mark}.", ROOT)
    for path in ("answer.txt", mark + "/answer.txt"):
        with pytest.raises(ValueError):
            c.permit(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["full", "guided"])
@pytest.mark.parametrize("qualified", [False, True])
@pytest.mark.parametrize("mark", ["m3/s", "N/m2", "L/s"])
async def test_served_only_named_path_changes(mark, qualified, mode):
    clause = "in the directory " + mark if qualified else "with the result in " + mark
    text = f"Read reading.txt. Save answer.txt {clause}."
    wanted = (mark + "/" if qualified else "") + "answer.txt"
    protected = ("" if qualified else mark + "/") + "answer.txt"
    initial = {
        "/app/reading.txt": f"flow: 7 {mark}\n".encode(),
        "/app/" + protected: b"Keep the original",
    }
    script = [
        [call("read_file", dict(path="reading.txt"), "read")],
        [call("write_file", dict(path=wanted, content="7"), "save")],
        "Wrote the result.",
        "The result is available.",
        "Inspect the saved file.",
    ]
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": mode}) as url:
        ev = Evaluator(initial, text, model, real_storage=True)
        message = await ev.run(url)
    retained = {p: b for p, b in ev.memory.files.items() if p.startswith("/app/")}
    assert retained == {**initial, "/app/" + wanted: b"7"}
    assert len(ev.memory.promoted) == 1
    assert ev.memory.requests.count(("read", "/app/" + wanted)) >= 2
    assert "/app/" + wanted in message and ev.logs[-1]["check_failures"] == 0


HEADINGS = ("Results", "## Results", "Required results", "Final results", "Result files")
SCALES = ("m³/min", "g/min", "N/cm", "mm/min", "ft³/s", "W/mm²")


@pytest.mark.parametrize("heading", HEADINGS)
@pytest.mark.parametrize("scale", SCALES)
def test_results_header_qualifies_only_directed_references(heading, scale):
    text = (
        f"{heading} under issue/:\n"
        f"- Write result.csv with the quantity in {scale}.\n"
        "- Read evidence.csv.\n"
        "- Save other.md in the folder sibling.\n"
        "- context.txt\n"
        "Separately save final.md."
    )
    c = Contracts.parse(text, ROOT)
    assert set(c.outputs) == {
        ROOT + "/issue/result.csv",
        ROOT + "/sibling/other.md",
        ROOT + "/final.md",
    }
    assert c.permit("issue/result.csv") == ROOT + "/issue/result.csv"
    assert c.sources == {ROOT + "/evidence.csv"}
    for prohibited in (
        "issue/other.md",
        "result.csv",
        scale + "/result.csv",
        "issue/evidence.csv",
        "evidence.csv",
        "issue/context.txt",
        "issue/notes.md",
        "issue/final.md",
    ):
        with pytest.raises(ValueError):
            c.permit(prohibited)


@pytest.mark.parametrize("heading", HEADINGS)
@pytest.mark.parametrize("scale", SCALES)
def test_explicit_prohibitions_and_literal_unit_folders(heading, scale):
    text = f"{heading} under {scale}/:\n- Save answer.txt.\n- Do not write draft.txt."
    c = Contracts.parse(text, ROOT)
    assert c.outputs.keys() == {ROOT + "/" + scale + "/answer.txt"}
    assert c.permit(scale + "/answer.txt") == ROOT + "/" + scale + "/answer.txt"
    for blocked in ("answer.txt", "draft.txt", scale + "/draft.txt", scale + "/unrelated.md"):
        with pytest.raises(ValueError):
            c.permit(blocked)
    # A location heading alone cannot infer that a listed file is writable.
    passive = Contracts.parse(f"{heading} in review/:\n- memo.txt\n- old.csv", ROOT)
    assert not passive.outputs and not passive.scoped


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["full", "guided"])
@pytest.mark.parametrize("mark", ["m³/min", "N/cm"])
async def test_served_scoped_unit_and_decoys(mode, mark):
    text = f"Read base.txt. Results under issue/:\n- Write answer.txt giving the reading in {mark}."
    initial = {
        "/app/base.txt": f"reading: 17 {mark}\n".encode(),
        "/app/answer.txt": b"Keep root",
        "/app/" + mark + "/answer.txt": b"Keep subdirectory",
    }
    name = "/app/issue/answer.txt"
    script = [
        [call("read_file", dict(path="base.txt"), "read")],
        [call("write_file", dict(path="issue/answer.txt", content="17"), "store")],
        "Saved the result.",
        "The file is ready.",
        "Check the declared path.",
    ]
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": mode}) as url:
        ev = Evaluator(initial, text, model, real_storage=True)
        message = await ev.run(url)
    assert {k: v for k, v in ev.memory.files.items() if k.startswith("/app/")} == {
        **initial,
        name: b"17",
    }
    assert len(ev.memory.promoted) == 1 and ev.memory.requests.count(("read", name)) >= 2
    assert name in message and ev.logs[-1]["check_failures"] == 0
