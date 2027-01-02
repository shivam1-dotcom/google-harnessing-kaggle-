"""The task directory may differ from the conventional /app root."""

from pathlib import PurePosixPath

import pytest

from axiom.control import Budget
from axiom.forms import prepare
from axiom.io import TaskIO
from axiom.project import Project
from axiom.requirements import Contracts, physical_scope
from axiom.schedules import Schedule
from tests.memory import Memory
from tests.test_schedules import BASE, CORRECT, EXPECTED, TEXT, amended


@pytest.mark.asyncio
@pytest.mark.parametrize("root", ["/app", "/workspace", "/app/location-16", "/"])
@pytest.mark.parametrize("label", ["loads", "grid/series", "profile"])
@pytest.mark.parametrize("absolute", [False, True])
async def test_file_references_are_resolved_from_the_actual_task_directory(root, label, absolute):
    filename = label + ".csv"
    start = str(PurePosixPath(root) / filename)
    revision = str(PurePosixPath(root) / "amend.json")
    outputs = str(PurePosixPath(root) / "values.csv")
    instructions = TEXT.replace("readings.csv", start if absolute else filename)
    contract = Contracts.parse(instructions, root)
    initial = {start: BASE, revision: amended()}
    io = TaskIO(Memory(initial), contract)
    p = Project(io, Budget(60, 200000), "E")
    option = await prepare(io, p.budget)
    assert isinstance(option, Schedule)
    preview = option.proposal(io, p.budget, "E")
    assert preview is not None and preview.restore(option) == CORRECT
    assert not io.written
    p.plan(**option.compile(preview.restore(option)))
    await p.first_save(dependencies=option.versions)
    await p.audit()
    assert p.saved[outputs] == EXPECTED
    assert not p.report()["unresolved"]


@pytest.mark.parametrize("root", ["/app", "/app/nested", "/projects"])
def test_unknown_path_or_real_qualifier_is_never_dropped(root):
    paths = {root + "/loads.csv"}
    text = "Read loads.csv. Check the peak loads. Do not assume ideal conditions. Also see other/loads.csv."
    scope = physical_scope(text, paths, root)
    assert "Read [file]." in scope
    assert "peak loads" in scope and "Do not assume ideal conditions" in scope
    assert "other/loads.csv" in scope
