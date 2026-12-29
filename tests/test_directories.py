"""Directory headings qualify only the requested files in the current scope."""

import pytest

from axiom.requirements import Contracts, directory_clause
from tests import test_live_workbooks as live
from tests.simulator import Evaluator, Model, call, server
from tests.test_readback_exit import Register


@pytest.mark.parametrize("word", ["task", "working", "current"])
@pytest.mark.parametrize("noun", ["directory", "folder"])
def test_session_directory_preserves_root_and_distinguishes_quoted_subfolders(word, noun):
    root = "/case/issue"
    text = f"Outputs in batch/:\n- old.md\n- Save note.txt in the {word} {noun}."
    c = Contracts.parse(text, root)
    assert set(c.outputs) == {root + "/batch/old.md", root + "/note.txt"}
    assert c.permit("note.txt") == root + "/note.txt"
    for path in (word + "/note.txt", "batch/note.txt", "extra.txt"):
        with pytest.raises(ValueError):
            c.permit(path)
    for name in (f"the {noun} {word}", f"the '{word}' {noun}", word + "/"):
        c = Contracts.parse(f"Save note.txt in {name}.", root)
        assert set(c.outputs) == {root + "/" + word + "/note.txt"}
        with pytest.raises(ValueError):
            c.permit("note.txt")


@pytest.mark.asyncio
async def test_write_to_current_workdir_without_touching_named_decoy():
    text = "Read params.txt. Save note.txt in the task folder."
    initial = {"/app/params.txt": b"record: 19", "/app/task/note.txt": b"old"}
    script = [
        [call("read_file", dict(path="params.txt"), "source")],
        [call("write_file", dict(path="note.txt", content="19"), "record")],
        "Saved the requested note.",
    ]
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator(initial, text, model, real_storage=True)
        message = await ev.run(url)
    published = {k: v for k, v in ev.memory.files.items() if k.startswith("/app/")}
    assert published == {**initial, "/app/note.txt": b"19"}
    assert all(
        k.startswith("/tmp/axiom-") and k.endswith((".journal", ".next"))
        for k in ev.memory.files.keys() - published.keys()
    )
    assert len(ev.memory.promoted) == 1 and ev.logs[-1]["check_failures"] == 0
    assert "/app/note.txt" in message


@pytest.mark.parametrize(
    "folder",
    ["release/", "/case/release", "the directory release", "the release folder", "`/case/release/`"],
)
@pytest.mark.parametrize(
    "prompt",
    [
        "Place these files under {}:\n1) sub/map.dxf\n2) log.md",
        "Save sub/map.dxf and log.md in {}.",
        "Inside {}, generate sub/map.dxf and log.md.",
    ],
)
def test_restrict_expansion_to_requested_files(folder, prompt):
    text = prompt.format(folder)
    c = Contracts.parse(text, "/case")
    assert c.instruction == text
    assert set(c.outputs) == {"/case/release/sub/map.dxf", "/case/release/log.md"}
    assert c.permit("release/log.md") == "/case/release/log.md"
    for name in ("log.md", "release/extra.md", "release/sub/second.dxf", "release/../extra.md"):
        with pytest.raises(ValueError):
            c.permit(name)


def test_unrelated_sections_do_not_qualify_absolute_paths_sources_and_zip_members():
    instruction = (
        "## Inputs in the directory 'field records':\n- sketch.dxf\n- survey.csv\n"
        "### Outputs under /app/Issue/:\n"
        "- packet.zip containing memo.md and sheets/table.csv\n"
        "- /app/control/readme.txt\n- sketch.dxf using template.dxf\n"
        "Read approval.txt. Create final.txt."
    )
    c = Contracts.parse(instruction, "/app")
    assert c.sources == {
        "/app/field records/sketch.dxf",
        "/app/field records/survey.csv",
        "/app/template.dxf",
        "/app/approval.txt",
    }
    assert set(c.outputs) == {
        "/app/Issue/packet.zip",
        "/app/control/readme.txt",
        "/app/Issue/sketch.dxf",
        "/app/final.txt",
    }
    assert c.members == {"/app/Issue/packet.zip": {"memo.md", "sheets/table.csv"}}
    for path in c.sources:
        with pytest.raises(ValueError):
            c.permit(path)


def test_source_and_write_prohibitions_are_applied_to_previously_scoped_names():
    text = (
        "Inputs in sources/:\n- table.csv\nDo not open table.csv.\n"
        "Outputs in results/:\n- response.txt\nDo not overwrite response.txt."
    )
    c = Contracts.parse(text, "/app")
    assert "/app/sources/table.csv" in c.excluded and "/app/sources/table.csv" not in c.sources
    assert "/app/results/response.txt" in c.denied
    for path in c.denied | c.excluded:
        with pytest.raises(ValueError):
            c.permit(path)


@pytest.mark.parametrize(
    "reference, expected",
    [
        ("tag.txt", None),
        ("east/tag.txt", "/app/east/tag.txt"),
        ("/app/tag.txt", "/app/tag.txt"),
    ],
)
def test_conditions_keep_explicit_paths_and_do_not_choose_between_directories(reference, expected):
    text = (
        "Inputs in east/:\n- tag.txt\nInputs in west/:\n- tag.txt\n"
        f"Only if {reference} is missing, call sensor_reference."
    )
    c = Contracts.parse(text, "/app")
    (gate,) = c.conditions["sensor_reference"]
    assert gate.path == expected and not gate.exists


@pytest.mark.asyncio
async def test_scoped_existing_file_prevents_a_conditional_service_request():
    text = (
        "Input files in /app/existing/:\n- tag.txt\nOnly if tag.txt is absent, call sensor_reference."
    )
    app = Register(["unused"])
    files = {"/app/existing/tag.txt": b"present"}
    script = [[call("sensor_reference", {}, "first")], "Done.", "No call required."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(dict(files), text, model, real_storage=True, apps=app)
        await ev.run(url)
    assert app.reads == 0 and ev.memory.files == files


@pytest.mark.parametrize(
    "line",
    [
        "Save a.txt under ../out/.",
        "Save a.txt to /tmp/out/.",
        "Create a.txt in /app/.git/.",
        "Save a.txt in https://example.invalid/out/.",
        "Create a.txt in the design standard.",
        "Use data.csv and save a file in a separate location.",
        "Read data.csv in order.",
        "Save a.txt in building-1/ or building-2/.",
        "Optionally include a.txt, for example in /app/copies/.",
        "Write a.txt in /another/project/.",
        "Save a.txt in /app/one/, not in /app/two/.",
    ],
)
def test_directory_does_not_follow_vague_unrelated_or_external_locations(line):
    assert directory_clause(line, "/app") == (line, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("qualified", [True, False])
async def test_real_storage_revision_repair_uses_the_two_folder_headings(qualified):
    text = (
        "Input files under /app/Survey/:\n- survey.csv\n- width.txt\n"
        "Use the approved revision. Save these files in the directory 'Issue A':\n"
        "- areas.xlsx with live formulas on sheet Area\n- summary.md"
    )
    files = {p.replace("/app/", "/app/Survey/"): raw for p, raw in live.FILES.items()}
    files["/app/summary.md"] = b"Unrelated record"
    spec = live.request()
    for t in spec["inputs"]:
        t["sources"][0]["path"] = "Survey/" + t["sources"][0]["path"]
    if qualified:
        for t in spec["outputs"]:
            t["path"] = "Issue A/" + t["path"]
    script = [[call("linked_outputs", spec, "plan")], "Finished."]
    if not qualified:
        script.append("Paths were incomplete.")
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator(files, text, model, real_storage=True)
        message = await ev.run(url)
    assert all(ev.memory.files[k] == v for k, v in files.items())
    assert "/app/areas.xlsx" not in ev.memory.files
    if qualified:
        assert live.rows(ev.memory.files["/app/Issue A/areas.xlsx"], cached=True)[1] == (
            "04",
            420,
            0.75,
            0.315,
            354375,
        )
        assert ev.memory.files["/app/Issue A/summary.md"] == b"Adjusted 354375 mm2\n"
        assert ev.logs[-1]["repairs"] == 1 and ev.logs[-1]["check_failures"] == 0
        assert "/app/Issue A/summary.md" in message
    else:
        assert not ev.memory.promoted
        assert "/app/Issue A/summary.md" not in ev.memory.files and "Unresolved" in message
