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


class TestQuotedLocations:
    """A section may locate specific outputs, never a whole writable subtree."""

    @pytest.mark.parametrize(
        "title",
        [
            "Deliverables",
            "Required deliverables",
            "## Outputs",
            "Output files",
            "Optional outputs",
            "Results",
            "###### Result files",
            "Final results",
        ],
    )
    @pytest.mark.parametrize("join", ["inside", "under", "in", "within", "beneath", "into"])
    @pytest.mark.parametrize("phrase", ["'Phase North'", '"Bâtiment 4"', "`Bay-17`"])
    def test_equivalent_noun(self, title, join, phrase):
        items = "\n1. Read survey.csv.\n2. Write flow.tsv.\n3. Never write pending.txt.\nSeparately save seal.md."
        c = Contracts.parse(f"{title} {join} {phrase}:" + items, ROOT)
        ref = Contracts.parse(f"{title} {join} the folder {phrase}:" + items, ROOT)
        root = ROOT + "/" + phrase[1:-1]
        assert c.outputs.keys() == {root + "/flow.tsv", ROOT + "/seal.md"}
        assert c.sources == {ROOT + "/survey.csv"}
        assert c.scoped == ref.scoped and c.denied == ref.denied
        assert c.outputs[root + "/flow.tsv"].strength == (
            "soft" if title.startswith("Optional") else "hard"
        )
        assert c.permit(root + "/flow.tsv") == root + "/flow.tsv"
        assert c.permit("seal.md") == ROOT + "/seal.md"
        for name in [
            "flow.tsv",
            "survey.csv",
            "pending.txt",
            root + "/pending.txt",
            root + "/other.tsv",
            root + "/survey.csv",
        ]:
            with pytest.raises(ValueError):
                c.permit(name)

    @pytest.mark.parametrize("heading", ["Results", "Final result files", "## Results"])
    def test_location_alone_does_not_order_a_write(self, heading):
        c = Contracts.parse(f"{heading} within 'South Annex':\n- trace.md\n- notes.csv", ROOT)
        assert not c.outputs and not c.scoped
        assert c.ambiguous == {ROOT + "/trace.md", ROOT + "/notes.csv"}

    @pytest.mark.parametrize("sub", ["A", "East side", "10", "tools/sub", "./out/", "測定 2"])
    def test_sibling_locators_and_authorized_override(self, sub):
        c = Contracts.parse(
            f"Outputs inside '{sub}':\n- plan.pdf\n- Save keep.csv in the folder Field.\n- Save {ROOT}/manifest.md.\n"
            "Deliverables under 'Phase III':\n* list.txt\n* notes.md",
            ROOT,
        )
        first = ROOT + "/" + sub.removeprefix("./").rstrip("/")
        assert c.outputs.keys() == {
            first + "/plan.pdf",
            ROOT + "/Field/keep.csv",
            ROOT + "/manifest.md",
            ROOT + "/Phase III/list.txt",
            ROOT + "/Phase III/notes.md",
        }
        for name in (
            "plan.pdf",
            "list.txt",
            "notes.md",
            first + "/keep.csv",
            "Phase III/plan.pdf",
            first + "/manifest.md",
        ):
            with pytest.raises(ValueError):
                c.permit(name)

    @pytest.mark.parametrize(
        "value",
        [
            "'../out'",
            "'/foreign'",
            "'logs'",
            "'verifier'",
            "'.git'",
            "'C:\\root'",
            "'dir/../job'",
            "''",
            "'  '",
            "'a' or 'b'",
            "'open",
            "\"different'",
        ],
    )
    @pytest.mark.parametrize("title", ["Output files", "## Results", "Required deliverables"])
    def test_reject_unavailable_locations(self, value, title):
        c = Contracts.parse(
            f"{title} inside {value}:\n- Read base.txt.\n- Write load.csv.\nSeparately write note.md.",
            ROOT,
        )
        assert c.outputs.keys() == {ROOT + "/note.md"}
        assert c.sources == {ROOT + "/base.txt"}
        assert c.permit("note.md") == ROOT + "/note.md"
        assert "load.csv" in str(c.brief())
        for name in ["load.csv", "a/load.csv", "b/load.csv", "base.txt", "../out/load.csv"]:
            with pytest.raises(ValueError):
                c.permit(name)

    @pytest.mark.parametrize(
        "bad", ["folder 'logs'", "'../north' directory", "'Q1' and 'Q2'", "'a' or 'b'", "'/outside'"]
    )
    def test_single_invalid_assignment(self, bad):
        c = Contracts.parse(f"Deliverables under {bad}:\n- request.md", ROOT)
        assert not c.outputs
        for name in ["request.md", "north/request.md", "Q1/request.md"]:
            with pytest.raises(ValueError):
                c.permit(name)

    @pytest.mark.parametrize("prefix", ["in 'Outbox'", "under 'East floor'", "inside 'Flat'"])
    def test_preserve_archive_members(self, prefix):
        folder = prefix.split("'")[1]
        c = Contracts.parse(
            f"Deliverables {prefix}:\n- Write set.zip containing result.txt and diagram.pdf.", ROOT
        )
        key = ROOT + "/" + folder + "/set.zip"
        assert c.outputs.keys() == {key} and c.members == {key: {"result.txt", "diagram.pdf"}}
        with pytest.raises(ValueError):
            c.permit(folder + "/diagram.pdf")

    @pytest.mark.parametrize(
        "unit_name", ["A", "N", "mm", "kW", "L", "kg", "s", "CSV", "PDF", "JSON", "Markdown", "XLSX"]
    )
    def test_scale_or_format_without_folder_noun(self, unit_name):
        c = Contracts.parse(f"Results in '{unit_name}':\n- Write total.txt.", ROOT)
        assert c.outputs.keys() == {ROOT + "/total.txt"}
        explicit = Contracts.parse(f"Results in the directory '{unit_name}':\n- Write total.txt.", ROOT)
        assert explicit.outputs.keys() == {ROOT + "/" + unit_name + "/total.txt"}

    @pytest.mark.parametrize(
        "text",
        [
            "Write mode.txt in 'compact' mode.",
            "Write status.md with the label 'Press Room'.",
            "Write list.csv for teams in 'Zone 3'.",
            "Write note.txt in 'the original language'.",
        ],
    )
    def test_plain_prose(self, text):
        c = Contracts.parse(text, ROOT)
        assert c.outputs.keys() == {ROOT + "/" + text.split()[1]} and not c.scoped

    @pytest.mark.parametrize("title", ["Outputs", "Results"])
    def test_alias_on_two_folder_lists(self, title):
        c = Contracts.parse(
            f"{title} in 'Stage East':\n- Write map.csv.\n{title} in 'Stage West':\n- Write map.csv.",
            ROOT,
        )
        assert c.outputs.keys() == {ROOT + "/Stage East/map.csv", ROOT + "/Stage West/map.csv"}
        with pytest.raises(ValueError):
            c.permit("map.csv")

    @pytest.mark.parametrize("clause", ["'unclosed", "'logs'", "'../other'", "'A' or 'B'"])
    def test_hold_affects_only_the_unresolved_request(self, clause):
        c = Contracts.parse(f"Outputs inside {clause}:\n- queue.csv", ROOT)
        assert c.brief().get("confirm_output_folder") == ["queue.csv"]
        for path in ("a/queue.csv", "queue.csv", "unrelated.csv"):
            with pytest.raises(ValueError):
                c.permit(path)
        other = Contracts.parse(
            f"Outputs inside {clause}:\n- queue.csv\nDeliverables inside 'West hall':\n- queue.csv\nSeparately save handover.md.",
            ROOT,
        )
        assert other.permit("West hall/queue.csv") == ROOT + "/West hall/queue.csv"
        assert other.permit("handover.md") == ROOT + "/handover.md"
        with pytest.raises(ValueError):
            other.permit("queue.csv")

    @pytest.mark.parametrize(
        "heading,expected",
        [("'North hall'", ROOT + "/North hall/inspection.txt"), ("'../past'", None), ("'logs'", None)],
    )
    def test_file_condition_respects_held_location(self, heading, expected):
        c = Contracts.parse(
            f"Outputs within {heading}:\n- inspection.txt\nOnly if inspection.txt is missing, call sensor_reference.",
            ROOT,
        )
        (gate,) = c.conditions["sensor_reference"]
        assert gate.path == expected and not gate.exists

    @pytest.mark.parametrize("folder", [".", "./", ROOT, ROOT + "/"])
    def test_explicit_root(self, folder):
        c = Contracts.parse(f"Deliverables under '{folder}':\n- receipt.md", ROOT)
        assert set(c.outputs) == {ROOT + "/receipt.md"}
        assert c.permit("receipt.md") == ROOT + "/receipt.md"
        with pytest.raises(ValueError):
            c.permit("other.md")

    def test_separately_authorized_root_copy(self):
        c = Contracts.parse(
            "Outputs under '../missing':\n- Write item.md.\nSeparately write item.md in the current folder.",
            ROOT,
        )
        assert c.permit("item.md") == ROOT + "/item.md"
        assert c.brief().get("confirm_output_folder") == ["item.md"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["guided", "full"])
    @pytest.mark.parametrize("policy", ["C", "D", "E"])
    async def test_served_scoped(self, mode, policy):
        text = "Read station.txt.\n## Deliverables inside 'Canal works':\n- Save summary.txt."
        key = "/app/Canal works/summary.txt"
        initial = {
            "/app/station.txt": b"east\n",
            "/app/summary.txt": b"keep",
            "/app/Canal works/other.txt": b"protected",
        }
        script = [
            [call("read_file", dict(path="station.txt"), "read")],
            [call("write_file", dict(path="summary.txt", content="wrong"), "decoy")],
            [call("write_file", dict(path="Canal works/summary.txt", content="east"), "save")],
            "Saved the specified summary.",
            "Preserve the named files.",
            "Inspect the stored result.",
        ]
        async with (
            Model(script) as model,
            server(model, policy, injected={"AXIOM_INTERFACE": mode}) as url,
        ):
            ev = Evaluator(initial, text, model, real_storage=True)
            await ev.run(url)
        assert not model.errors and len(ev.completed) == 1
        assert {p: v for p, v in ev.memory.files.items() if p.startswith("/app/")} == {
            **initial,
            key: b"east",
        }
        assert len(ev.memory.promoted) == 1 and ev.memory.requests.count(("read", key)) >= 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["C", "D", "E"])
    async def test_served_no_fallback(self, policy):
        text = "Deliverables under '../else':\n- Save sketch.txt.\nSeparately create status.md."
        original = {"/app/sketch.txt": b"preserve"}
        script = [
            [call("write_file", dict(path="sketch.txt", content="new"), "decoy")],
            [call("write_file", dict(path="status.md", content="check location"), "allowed")],
            "Confirm the drawing destination.",
            "Only the status is available.",
            "Keep the original file intact.",
        ]
        async with Model(script) as model, server(model, policy) as url:
            ev = Evaluator(original, text, model, real_storage=True)
            await ev.run(url)
        assert not model.errors and len(ev.completed) == 1
        assert {p: v for p, v in ev.memory.files.items() if p.startswith("/app/")} == {
            **original,
            "/app/status.md": b"check location",
        }
        assert len(ev.memory.promoted) == 1

    @pytest.mark.parametrize("prefix", ["Optional results", "## Optional result files"])
    @pytest.mark.parametrize(
        "location", ["in 'Design set'", "inside the folder 'Design set'", "under Design/"]
    )
    def test_optional_results(self, prefix, location):
        c = Contracts.parse(
            f"{prefix} {location}:\n- Write current.md.\n- citation.md\nSeparately save index.txt.",
            ROOT,
        )
        key = ROOT + (
            "/Design/current.md" if location.startswith("under") else "/Design set/current.md"
        )
        assert c.outputs.keys() == {key, ROOT + "/index.txt"}
        assert c.brief()["optional"] == [key]
        assert ROOT + "/citation.md" in c.ambiguous
        with pytest.raises(ValueError):
            c.permit("current.md")

    @pytest.mark.parametrize("indent", ["", "* ", "1. "])
    @pytest.mark.parametrize("section", ["under 'Day 3'", "inside the directory 'Day 3'", "under Day/"])
    def test_gate_never_adds_an_output(self, indent, section):
        c = Contracts.parse(
            f"Outputs {section}:\n- flag.txt\n{indent}Only if flag.txt is absent, call sensor_reference.",
            ROOT,
        )
        key = ROOT + ("/Day/flag.txt" if section == "under Day/" else "/Day 3/flag.txt")
        assert c.outputs.keys() == {key}
        (gate,) = c.conditions["sensor_reference"]
        assert gate.path == key
        with pytest.raises(ValueError):
            c.permit("flag.txt")

    @pytest.mark.parametrize("folder", ["Issue 1", "Data", "Fase 5"])
    def test_later_ban_binds_alias(self, folder):
        c = Contracts.parse(
            f"Output files in '{folder}':\n1. Write raw.csv.\nDo not overwrite raw.csv.", ROOT
        )
        for name in ("raw.csv", folder + "/raw.csv"):
            with pytest.raises(ValueError):
                c.permit(name)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "where,present,reads", [("Field kit", True, 0), ("Field kit", False, 1), ("../old", False, 0)]
    )
    async def test_served_file_condition(self, where, present, reads):
        from tests.test_readback_exit import Register

        text = (
            f"Outputs inside '{where}':\n- tag.txt\nOnly if tag.txt is absent, call sensor_reference."
        )
        app = Register(["station K"])
        files = {"/app/Field kit/tag.txt": b"present"} if present else {}
        script = [
            [call("sensor_reference", {}, "first")],
            "Review the named record.",
            "No change.",
            "Keep the original.",
        ]
        async with Model(script) as model, server(model, "E") as url:
            ev = Evaluator(dict(files), text, model, real_storage=True, apps=app)
            await ev.run(url)
        assert not model.errors and len(ev.completed) == 1
        assert app.reads == reads and ev.memory.files == files
