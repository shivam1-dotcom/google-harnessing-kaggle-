"""A named access restriction must survive a second mention and a manual opening."""

import pytest

from axiom.requirements import Contracts
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

FILE = "/app/reports/east line.csv"
NAMED = '"reports/east line.csv"'
OTHER = "/app/week.txt"
FILES = {FILE: b"factor\n33\n", OTHER: b"approved", "/app/east line.csv": b"other"}
READ = f"Read {NAMED} and week.txt."


@pytest.mark.asyncio
@pytest.mark.parametrize("primary", [True, False])
@pytest.mark.parametrize(
    "instruction",
    [
        "Never, under any circumstances, read {}.",
        "You must not, even for reference, open {}.",
        "Do not\nconsult {}.",
        "Do not inspect\n{}.",
        "Do not read either {} or scratch.tsv.",
        "Only if explicitly authorized, consult {}.",
        "You must get my permission before inspecting {}.",
        "Check week.txt. Wait for clearance before using {}.",
        "Access to {} requires prior written consent.",
        "My authorization is required to use {}.",
        "Permission is pending for access to {}.",
        "Only when I agree, read {}.",
        "Open {} only if I grant permission.",
        "Read {} only with my written permission.",
        "Inspect {} only after receiving approval.",
        "Refer to {} only when given approval.",
        "Please use {} only after I authorize it.",
        "Do not use {} as evidence.",
        "Do not read or use {} as the destination.",
    ],
)
async def test_clearance_needed_for_specific_file(instruction, primary):
    parts = [READ, instruction.format(NAMED)]
    p, m = project(FILES, "\n".join(parts if primary else reversed(parts)))
    assert FILE in p.io.contracts.excluded and FILE not in p.io.contracts.sources
    with pytest.raises(ValueError):
        await p.io.read(FILE)
    with pytest.raises(ValueError):
        p.io.contracts.permit(FILE, explicit_update=True)
    for path in (OTHER, "/app/east line.csv"):
        assert await p.io.read(path) == FILES[path]
    assert m.requests == [("read", OTHER), ("read", "/app/east line.csv")]


@pytest.mark.parametrize(
    "instruction",
    [
        "You have permission to read {}.",
        "You may inspect {}.",
        "Only if I authorize it, modify {}.",
        "Only when approved, issue the result computed from {}.",
        "Never use {} as the output file.",
        "Do not use {} as a destination.",
        "Do not publish {} without permission.",
        "Read {} only if it exists.",
        "Read {}. File access is authorized.",
        "Read {}. The result can be released only if I agree.",
        "Use {} to check whether the permissions are in place.",
        "Never use information from another source instead of {}.",
        "Do not copy {} onto a different sheet.",
        "Authorization is required to open previous.csv. Independently read {}.",
        "Do not use formulas.\nRead {}.",
        "The review is pending. Read {}.",
    ],
)
def test_read_is_different_from_change_issue_and_other_access(instruction):
    c = Contracts.parse(READ + "\n" + instruction.format(NAMED), "/app")
    assert FILE in c.sources and FILE not in c.excluded
    assert OTHER in c.sources and OTHER not in c.excluded
    with pytest.raises(ValueError):
        c.permit(FILE)


@pytest.mark.asyncio
@pytest.mark.parametrize("menu", ["guided", "full"])
@pytest.mark.parametrize("consecutive", [True, False])
async def test_permission_pending_on_list_never_reaches_the_bridge(menu, consecutive):
    text = (
        READ
        + f"\nOnly if I give permission, consult {NAMED} and guide.txt.\nKeep the supplied files unchanged."
    )
    steps = [
        [call("read_file", {"path": FILE}, "first")],
        [call("read_file", {"path": "guide.txt"}, "second")],
        [call("read_file", {"path": OTHER}, "ordinary")],
        "Only the other input was available.",
        "Finished.",
    ]
    files = {**FILES, "/app/guide.txt": b"pending"}
    if not consecutive:
        steps[1], steps[2] = steps[2], steps[1]
    async with Model(steps) as m, server(m, "E", injected={"AXIOM_INTERFACE": menu}) as url:
        ev = Evaluator(dict(files), text, m, real_storage=True)
        await ev.run(url)
    observed = [f["path"] for f in ev.frames if f["type"] == "read_file"]
    if consecutive:
        assert ev.logs[-1]["stop_reason"] == "stalled" and len(m.seen) == 2
        assert not observed
    else:
        assert observed == [OTHER] and len(m.seen) >= 3
    assert ev.memory.files == files and not ev.memory.promoted


@pytest.mark.parametrize(
    "clause",
    [
        "Use red.csv and blue.csv only after receiving consent.",
        "Open red.csv, blue.csv only if I agree.",
        "Only if I agree, inspect red.csv and blue.csv.",
        "Access to red.csv and blue.csv requires permission.",
        "Do not\nread\nred.csv and blue.csv.",
        "Wait for my approval before opening\nred.csv and blue.csv.",
    ],
)
def test_condition_applies_to_the_named_list_only(clause):
    text = "Read red.csv, green.csv and blue.csv.\n" + clause + "\nOpen week.txt."
    c = Contracts.parse(text, "/app")
    assert c.excluded == {"/app/red.csv", "/app/blue.csv"}
    assert {"/app/green.csv", OTHER}.isdisjoint(c.denied)


def test_prohibited_destination_is_not_an_access_prohibition():
    c = Contracts.parse(READ + f"\nNever use {NAMED} as the destination.", "/app")
    assert FILE not in c.excluded and FILE in c.denied
    assert FILE in c.sources
    with pytest.raises(ValueError):
        c.permit(FILE, explicit_update=True)


def test_several_wrapped_prohibitions_do_not_merge_or_capture_a_new_read():
    c = Contracts.parse(("Do not\n" * 80) + "open data.csv and two.csv.\nRead final.csv.", "/app")
    assert c.excluded == {"/app/data.csv", "/app/two.csv"}
    assert "/app/final.csv" in c.sources
