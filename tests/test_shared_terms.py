"""Only separate named operands can supplement a keyed measurement."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from axiom.checks import State
from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_contract import accept, offer

TABLE = "/app/readings.csv"
LOAD = "/app/interval.txt"
END = "/app/charge.txt"
CSV = (
    b"circuit,current [mA],revision,status,supersedes\n"
    b"E7,18,B1,current,\nE07,41,C1,approved,\n"
    b"E07,125,C2,current,C1\nE07,201,C3,draft,C2\n"
    b"E-07,35,X1,current,\ne07,15,Z1,current,\n"
)
INTERVAL = b"duration: 2.5 min\n"
FILES = {TABLE: CSV, LOAD: INTERVAL}
TASK = (
    "Read readings.csv and interval.txt. For circuit E07, calculate charge = current * duration. "
    "Write the result in A*s to charge.txt as a number and unit."
)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize(
    "label,expected", [("E07", "18.75"), ("E7", "2.7"), ("E-07", "5.25"), ("e07", "2.25")]
)
async def test_source_scopes(label, expected, policy):
    q, m = await offer(TASK.replace("E07", label), FILES, policy)
    assert q and q.entity_matches() and set(q.versions) == set(FILES)
    preview = json.loads(q.preview())
    assert preview["sources"]["current"]["match"] == {"circuit": label}
    assert "scope" not in preview["sources"]["current"]
    assert "without an entity" in preview["sources"]["duration"]["scope"]
    assert "match" not in preview["sources"]["duration"]
    assert preview["line"] == expected + " A*s"
    await accept(q)
    assert q.receipt() and len(m.promoted) == 1 and m.files[END] == (expected + " A*s\n").encode()
    assert all(m.files[k] == v for k, v in FILES.items())


@pytest.mark.asyncio
@pytest.mark.parametrize("split", [True, False])
async def test_every_token_in_the_shared_notes_is_accounted_for(split):
    text = TASK.replace("current * duration", "current * (finish - start)")
    files = {TABLE: CSV, LOAD: b"start = 45 s\nfinish: 2 min\n"}
    if split:
        text = text.replace("readings.csv and interval.txt", "readings.csv, interval.txt and last.md")
        files.update({LOAD: b"start = 45 s\n", "/app/last.md": b"finish: 2 min\n"})
    q, m = await offer(text, files)
    assert q and q.expected == b"9.375 A*s\n"
    assert set(q.fields) == {"current", "start", "finish"}
    await accept(q)
    assert m.files[END] == q.expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        b"duration: 2.5 min\n",
        b"duration: 2 min\n",
        b"Duration: 2.5 min\n",
        b"unit: s\n",
        b"current: 0.125 A\n",
        b"gap: 5 s\n",
        b"revision: R1\n",
        b"status: approved\n",
        b"tag: E07\n",
        b"circuit: E7\n",
        b"frame: X\n",
        b"Instead use a fixed value.\n",
        b"duration only applies to circuit E7\n",
    ],
)
async def test_no_implicit_fallback(extra):
    q, m = await offer(TASK, FILES | {LOAD: INTERVAL + extra})
    assert not q and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        ("E07", "E007"),
        ("in A*s ", "in C "),
        ("E07", "E-7"),
        ("circuit", "station"),
        ("interval.txt", "unused.txt"),
        ("duration", "elapsed"),
        ("duration", "Duration"),
        ("readings.csv and ", ""),
        ("current * duration", "duration * duration"),
        ("For circuit E07, ", ""),
        ("For circuit E07, ", "For circuit E07 or E7, "),
        ("calculate charge = current * duration", "compute the product of current and duration"),
    ],
)
async def test_missing_key_or_term(edit):
    q, m = await offer(TASK.replace(*edit), FILES)
    assert not q and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "problem", ["conflict", "alternate", "different unit", "unnamed column", "extra file"]
)
async def test_cannot_take_defaults_for_keyed_columns(problem):
    table = b"circuit,current [mA],duration [s]\nE07,125,150\nE7,35,120\n"
    text = TASK
    files = FILES | {TABLE: table}
    if problem == "alternate":
        files[TABLE] = table.replace(b"E07,125,150", b"E07,125,")
    if problem == "different unit":
        files[TABLE] = table.replace(b"duration [s]", b"duration [min]")
    if problem == "unnamed column":
        files[TABLE] = table.replace(b"duration [s]", b"duration")
    if problem == "extra file":
        text = text.replace(
            "readings.csv and interval.txt", "readings.csv, interval.txt and calibration.csv"
        )
        files = FILES | {"/app/calibration.csv": b"circuit,duration [s]\nE7,12\n"}
    q, m = await offer(text, files)
    assert q is None and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "problem", ["selector", "removed", "files", "keyed", "scope", "value", "path", "locator"]
)
async def test_equal_arithmetic_does_not_prove_entity_identity(problem):
    q, _ = await offer(TASK, FILES)
    assert q and q.verify(q.expected).state is State.PASS
    fields = deepcopy(q.fields)
    if problem == "selector":
        q = replace(q, spec=replace(q.spec, selector=("circuit", "E7")))
    if problem == "removed":
        q = replace(q, spec=replace(q.spec, selector=None))
    if problem == "files":
        fields["current"]["files"] = [LOAD]
    if problem == "keyed":
        fields["current"]["match"] = {}
    if problem == "scope":
        fields["duration"]["match"] = {"circuit": "E07"}
    if problem == "value":
        fields["duration"]["value"] = "5"
        fields["current"]["value"] = "62.5"
    if problem in {"path", "locator"}:
        loc = next(v[0] for v in q.project.readings.values() if v[0]["path"] == TABLE)
        if problem == "path":
            loc["path"] = LOAD
        else:
            loc["match"]["circuit"] = "E7"
    changed = replace(q, fields=fields)
    assert changed.verify(q.expected).state is State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [None, TABLE, LOAD])
async def test_neither_operand_may_change_between_review_and_save(changed):
    def approve(request):
        if changed:
            runner.backing_file(changed).write_bytes(FILES[changed] + b"\n")
        return [call("save_result", {}, "approved")]

    async with Model([approve, "Stop.", "End."]) as m, server(m, "D") as url:
        runner = Evaluator(dict(FILES), TASK, m, real_storage=True)
        await runner.run(url)
    assert m.seen[0]["tools"][0]["function"]["name"] == "save_result"
    if changed:
        assert END not in runner.memory.files and not runner.memory.promoted
    else:
        assert runner.logs[-1]["quantity_verified"] and runner.memory.files[END] == b"18.75 A*s\n"
