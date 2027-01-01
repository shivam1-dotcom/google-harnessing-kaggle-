"""Task-side discovery should return useful evidence even in large directories."""

import asyncio
import json
import shlex
import subprocess
import sys

import pytest

from axiom.inventory import PROGRAM, Listing
from axiom.io import TaskIO
from axiom.requirements import Contracts


class Directory:
    def __init__(self, path):
        self.path = path
        self.calls = []

    async def exec(self, command, seconds):
        args = shlex.split(command)
        self.calls.append(args)
        assert args[:4] == ["python3", "-I", "-c", PROGRAM] and len(args) == 5
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, *args[1:]],
            cwd=self.path,
            capture_output=True,
            timeout=seconds,
            check=True,
        )
        return dict(exit_code=0, output=proc.stdout.decode("ascii"))


def task(tmp_path, sources=(), excluded=()):
    c = Contracts.parse("Inspect the project files.", "/app")
    c.workdir = str(tmp_path)
    c.sources = {str(tmp_path / path) for path in sources}
    c.excluded = {str(tmp_path / path) for path in excluded}
    return TaskIO(Directory(tmp_path), c)


@pytest.mark.asyncio
async def test_requested_drawing_survives_a_large_project(tmp_path):
    for i in range(233):
        (tmp_path / f"record-{i:03}.csv").touch()
    (tmp_path / "west").mkdir()
    (tmp_path / "west" / "r-04.pdf").write_bytes(b"confidential content")
    io = task(tmp_path, ["west/r-04.pdf"])
    listed = await io.inventory()
    assert listed["files"][0] == ["./west/r-04.pdf", 20]
    assert "confidential content" not in json.dumps(listed)
    assert listed["matching_files"] == 234
    assert len(io.session.calls) == 1


@pytest.mark.asyncio
async def test_paginate_when_names_fill_a_page_before_the_row_limit(tmp_path):
    names = [f"柱_{i:03}_" + ("M" * 72) + ".pdf" for i in range(175)]
    # Keep the absolute name within the Windows profile limit.
    for name in reversed(names):
        (tmp_path / name).touch()
    io = task(tmp_path, names[::7], names[::9])
    first = await io.inventory()
    assert first["limit_reached"] and not first["partial_tree"]
    assert 1 < first["next"] < len(names)
    observed = []
    page = first
    for _ in range(8):
        assert len(json.dumps(page)) <= 12000
        assert page["start"] == len(observed) + 1
        assert page["sha256"] == first["sha256"]
        observed.extend(n for n, size in page["files"])
        if not page["next"]:
            break
        assert page["next"] == len(observed) + 1
        page = await io.inventory(start=page["next"], sha256=page["sha256"])
    assert not page["limit_reached"]
    expected = sorted(set(names) - set(names[::9]), key=lambda x: (x not in names[::7], x))
    assert observed == ["./" + x for x in expected]
    assert first["named_files"] == len(set(names[::7]) - set(names[::9]))
    assert first["matching_files"] == len(expected)
    assert first == await io.inventory()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["scope", "size", "remove", "new", "exclusion", "priority", "stamp"])
async def test_different_snapshot_cannot_supply_the_next_page(tmp_path, change):
    a = tmp_path / "report.A.csv"
    a.write_bytes(b"3")
    (tmp_path / "report.B.csv").touch()
    io = task(tmp_path)
    snap = await io.inventory()
    options = {"sha256": snap["sha256"], "start": 2}
    assert (await io.inventory(**options))["files"] == [["./report.B.csv", 0]]
    if change == "scope":
        options["find"] = "report"
    elif change == "size":
        a.write_bytes(b"14")
    elif change == "remove":
        a.unlink()
    elif change == "new":
        (tmp_path / "a.txt").touch()
    elif change == "exclusion":
        io.contracts.excluded.add(str(a))
    elif change == "priority":
        io.contracts.sources.add(str(a))
    else:
        options["sha256"] = "1" * 64
    with pytest.raises(ValueError, match="restart"):
        await io.inventory(**options)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arg",
    [
        {"folder": 140},
        {"folder": "/var"},
        {"folder": "/"},
        {"folder": ".."},
        {"folder": "../a"},
        {"folder": "a/../b"},
        {"folder": "a\\b"},
        {"folder": "a//b"},
        {"folder": "b/.git"},
        {"folder": "forbidden/documents"},
        {"folder": "FORBIDDEN/../d"},
        {"folder": "hidden\\x00"},
        {"folder": "a/.b"},
        {"folder": "a/logs/private"},
        {"folder": "a:root"},
        {"folder": " "},
        {"folder": "a" * 641},
        {"folder": "q/.env"},
        {"find": "a\nb"},
        {"find": "b" * 97},
        {"find": True},
        {"find": "  "},
        {"start": False},
        {"start": 1.0},
        {"start": 0},
        {"start": 2},
        {"start": 2, "sha256": 1},
        {"sha256": ""},
        {"start": 50100, "sha256": "a" * 64},
        {"sha256": "z" * 64},
        {"sha256": "dea1"},
        {"sha256": "A" * 64},
    ],
)
async def test_invalid_scope_never_reaches_the_relay(tmp_path, arg):
    io = task(tmp_path, excluded=["forbidden"])
    with pytest.raises(ValueError):
        await io.inventory(**arg)
    assert not io.session.calls


@pytest.mark.asyncio
async def test_metadata_filters_subtrees_and_treats_filters_as_data(tmp_path):
    names = [
        "north/o'neil/Exp.Dxf",
        "north/o'neil/sub/q.dxf",
        "north/o'neil/notes.md",
        "south/x.DXF",
        "north/restricted/hint.dxf",
        "north/revoked.dxf",
        ".config/hide.csv",
        "north/.log",
        "logs/output.txt",
        "evaluator/tool.py",
        "node_modules/data",
        "__pycache__/run.pyc",
    ]
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"3")
    io = task(
        tmp_path,
        ["north/revoked.dxf", "north/o'neil/Exp.Dxf"],
        ["north/revoked.dxf", "north/restricted"],
    )
    result = await io.inventory()
    assert result["matching_files"] == 4 and result["named_files"] == 1
    assert all(p[2:] in names[:4] for p, size in result["files"])
    selected = await io.inventory(folder="./north/o'neil/", find=".dxf")
    assert selected["files"] == [["./" + n, 1] for n in names[:2]]
    assert (await io.inventory(find="*.dxf"))["files"] == []
    assert (await io.inventory(find="'")).get("matching_files") == 3
    assert all(call[3] == io.session.calls[0][3] for call in io.session.calls)


@pytest.mark.asyncio
async def test_hidden_changes_do_not_invalidate_a_page(tmp_path):
    (tmp_path / "drawing.dxf").write_bytes(b"11")
    io = task(tmp_path, excluded=["a.txt"])
    first = await io.inventory()
    (tmp_path / "a.txt").write_bytes(b"unavailable")
    (tmp_path / ".tmp").touch()
    assert first == await io.inventory(sha256=first["sha256"])


@pytest.mark.parametrize(
    "key,invalid",
    [
        ("matching_files", False),
        ("matching_files", 1),
        ("matching_files", 50001),
        ("matching_files", 1.0),
        ("named_files", 0),
        ("named_files", 2),
        ("partial_tree", 0),
        ("partial_tree", True),
        ("limit_reached", 1),
        ("limit_reached", True),
        ("sha256", "g" * 64),
        ("sha256", None),
        ("sha256", "111"),
        ("start", True),
        ("start", 2),
        ("start", None),
        ("next", True),
        ("next", 3),
        ("files", []),
        ("available", ["one"]),
        ("available", ["numpy", "numpy"]),
        ("extra", 0),
    ],
)
def test_malformed_pages_are_rejected(page_sample, key, invalid):
    request, page = page_sample
    with pytest.raises(ValueError):
        request.read(json.dumps({**page, key: invalid}))


@pytest.fixture
def page_sample():
    c = Contracts.parse("Use book/area.txt.", "/app")
    c.sources = {"/app/book/area.txt"}
    c.excluded = {"/app/book/other.txt"}
    req = Listing.prepare(c, folder="book", find=".TXT")
    page = dict(
        files=[["./book/area.txt", 5], ["./book/a.txt", 345]],
        start=1,
        matching_files=2,
        named_files=1,
        partial_tree=False,
        limit_reached=False,
        next=None,
        sha256="2" * 64,
        available=[],
    )
    assert req.read(json.dumps(page)) == page
    return req, page


@pytest.mark.parametrize(
    "wrong",
    [
        ["./book/other.txt", 2],
        ["./book/area.txt", 5],
        ["./book/../other.txt", 3],
        ["./book/.env.txt", 0],
        ["./book/.git/a.txt", 3],
        ["./book/a.csv", 1],
        ["./sibling/a.txt", 1],
        ["book/a.txt", 12],
        ["./book/a.txt", False],
        ["./book/a.txt", -1],
        ["./book/a.txt", 2**63],
        ["./book/a.txt", 4.0],
        ["./book/a.txt", 1, 2],
        [7, 2],
        None,
    ],
)
def test_untrusted_rows_never_become_facts(page_sample, wrong):
    req, page = page_sample
    page["files"][1] = wrong
    with pytest.raises(ValueError):
        req.read(json.dumps(page))


def test_duplicate_json_keys_and_off_scope_context(page_sample):
    req, page = page_sample
    with pytest.raises(ValueError):
        req.read('{"files":[],' + json.dumps(page)[1:])
    with pytest.raises(ValueError):
        req.read(" " * 12001)
    page["files"].reverse()
    with pytest.raises(ValueError):
        req.read(json.dumps(page))


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["truncated", "timed_out"])
async def test_relay_failure_does_not_count_as_empty_inventory(page_sample, flag):
    import taskbridge

    class Broken:
        async def exec(self, command, seconds):
            return dict(exit_code=0, output=json.dumps(page_sample[1]), **{flag: True})

    io = TaskIO(Broken(), Contracts.parse("Inspect files.", "/app"))
    with pytest.raises(taskbridge.TaskError if flag == "truncated" else TimeoutError):
        await io.inventory()
    assert io.truncations == int(flag == "truncated")
    assert io.timeouts == int(flag == "timed_out")


@pytest.mark.parametrize("limit", ["MAX_DIRS", "MAX_ENTRIES", "MAX_DEPTH"])
def test_capped_walk_reports_partial_even_without_a_second_page(tmp_path, monkeypatch, limit):
    from axiom import directory_scan as scanner

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scanner, limit, 1)
    (tmp_path / "m" / "r").mkdir(parents=True)
    (tmp_path / "m" / "r" / "detail.dxf").touch()
    (tmp_path / "a.txt").touch()
    task_io = task(tmp_path, sources=["m/r/detail.dxf"])
    query = Listing.prepare(task_io.contracts)
    page = query.read(json.dumps(scanner.scan(query.query)))
    assert page["partial_tree"] and page["limit_reached"]
    assert page["next"] is None
    if limit == "MAX_DEPTH":
        narrow = Listing.prepare(task_io.contracts, folder="m")
        found = narrow.read(json.dumps(scanner.scan(narrow.query)))
        assert not found["partial_tree"] and found["files"] == [["./m/r/detail.dxf", 0]]


def test_skip_linked_names_and_folders(tmp_path, monkeypatch):
    import os
    import stat
    from types import SimpleNamespace

    from axiom import directory_scan as scanner

    assert scanner.link(SimpleNamespace(st_mode=stat.S_IFLNK))
    assert scanner.link(SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400))
    if os.name != "posix":
        return
    work = tmp_path / "work"
    private = tmp_path / "outside"
    work.mkdir()
    private.mkdir()
    (private / "unknown.txt").write_bytes(b"original")
    (work / "shortcut").symlink_to(private, target_is_directory=True)
    (work / "indirect.txt").symlink_to(private / "unknown.txt")
    monkeypatch.chdir(work)
    query = Listing.prepare(task(work).contracts)
    assert scanner.scan(query.query)["files"] == []
    query = Listing.prepare(task(work).contracts, folder="shortcut")
    with pytest.raises(OSError):
        scanner.scan(query.query)


def test_before_any_stat_on_excluded_name(monkeypatch, tmp_path):
    from contextlib import contextmanager

    from axiom import directory_scan as scanner

    monkeypatch.chdir(tmp_path)
    called = []

    class Denied:
        name = "nomatch.txt"

        def stat(self, **kwargs):
            called.append(kwargs)
            raise AssertionError("excluded file stat")

    @contextmanager
    def only_entry(path):
        yield [Denied()]

    monkeypatch.setattr(scanner, "listing", only_entry)
    c = task(tmp_path, excluded=["nomatch.txt"]).contracts
    query = Listing.prepare(c)
    assert scanner.scan(query.query)["matching_files"] == 0
    assert not called
    query.query["root"] = str(tmp_path / "other")
    with pytest.raises(ValueError):
        scanner.scan(query.query)


@pytest.mark.asyncio
async def test_worker_filter_reaches_the_fixed_task_program(tmp_path):
    from tests.simulator import Evaluator, Model, call, server

    class Routed(Evaluator):
        async def answer(self, msg):
            if msg["type"] != "exec":
                return await super().answer(msg)
            args = shlex.split(msg["command"])
            assert args[:4] == ["python3", "-I", "-c", PROGRAM] and len(args) == 5
            payload = json.loads(args[-1])
            assert payload["root"] == "/app" and payload["find"] == "rev/"
            payload["root"] = str(tmp_path)
            emulator = Directory(tmp_path)
            return await emulator.exec(shlex.join([*args[:4], json.dumps(payload)]), 20)

    (tmp_path / "rev").mkdir()
    (tmp_path / "rev" / "p92.dxf").write_bytes(b"123456")
    (tmp_path / "other.docx").touch()
    async with (
        Model([[call("inventory", {"find": "Rev/"}, "lookup")], "One visible drawing."]) as m,
        server(m, "E") as url,
    ):
        runner = Routed({}, "List the filenames inside rev using the project inventory.", m)
        await runner.run(url)
    data = m.seen[1]["messages"][-1]["content"]
    assert "./rev/p92.dxf" in data and "other.docx" not in data
    assert len([x for x in runner.frames if x["type"] == "exec"]) == 1
    assert not runner.memory.promoted
