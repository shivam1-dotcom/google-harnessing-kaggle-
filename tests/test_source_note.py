"""Bounded authorized readings on the normal worker's first decision."""

import json
from types import SimpleNamespace

import pytest

from axiom import source_note
from axiom.checks import State
from axiom.control import Budget
from axiom.io import sha
from harness import Worker
from tests.memory import project

ASK = (
    "Read bench.txt. The two end levels are on one datum. "
    "Write their difference in cm to change.txt as a bare number."
)
SOURCE = "/app/bench.txt"
DEST = "/app/change.txt"
SAME = b"start: 91 cm\nend: 91 cm\n"
CHANGED = b"start: 91 cm\nend: 94 cm\n"
FILES = {SOURCE: SAME}
MENTION = ASK.replace("Read bench.txt.", "The recorded levels are in bench.txt.")
TABLE = ASK.replace("Read bench.txt.", "Use levels.csv.")


@pytest.mark.parametrize(
    "path,data,expected",
    [
        ("bench.txt", SAME, {"printed": {"start": "91 cm", "end": "91 cm"}}),
        (
            "readings.md",
            b"rise = -3 mm\r\nwidth: 0.28 m\r\n",
            {"printed": {"rise": "-3 mm", "width": "0.28 m"}},
        ),
        (
            "levels.csv",
            b"\xef\xbb\xbflevel (m),length [mm]\r\n0.00,-18\r\n1e-2,5.5\r\n",
            {"header": ["level (m)", "length [mm]"], "rows": [["0.00", "-18"], ["1e-2", "5.5"]]},
        ),
        (
            "levels.tsv",
            b"from_cm\tto_cm\n72\t+71\n",
            {"header": ["from_cm", "to_cm"], "rows": [["72", "+71"]]},
        ),
    ],
)
@pytest.mark.asyncio
async def test_precise_unmodified_observations(path, data, expected):
    source = "/app/" + path
    p, m = project({source: data}, ASK.replace("bench.txt", path))
    note = await source_note.prepare(p.io, p.budget, "D")
    assert note and note.source == source and note.output == DEST
    assert json.loads(note.content.splitlines()[-1]) == dict(file=source, **expected)
    assert m.requests == [("read", source)] and m.files == {source: data}
    assert await note.dependencies(p.io) == {source: sha(data)}
    assert note.current(sha(data)).state == State.PASS
    assert note.current(sha(data + b"\n")).state == State.UNKNOWN
    assert note.current(None).state == State.UNKNOWN


@pytest.mark.parametrize(
    "instruction",
    [
        ASK.replace("Read ", "Never read "),
        ASK.replace("Read ", "If authorized, read "),
        ASK.replace("Read ", "Read only after signoff "),
        ASK.replace("bench.txt", "inputs/secret_file.txt"),
        ASK.replace("bench.txt", ".hidden/level.txt"),
        ASK.replace("bench.txt", "bench.xlsx"),
        ASK.replace("bench.txt", "bench.txt and other.txt"),
        ASK.replace("change.txt", "change.xlsx"),
        ASK.replace("as a bare number", "with a short explanation"),
        *[
            ASK + " " + extra
            for extra in (
                "Access requires manager signoff.",
                "Manager consent required.",
                "Wait for permission.",
                "Access is conditional.",
                "This is hypothetical.",
                "The instruction is revoked.",
                "Read only after clearance.",
                "This is an optional example.",
                "Do not open the data.",
                "Keep all files unchanged.",
                "Save any comments to extra.txt.",
                "No file writes allowed.",
                "Ignore the source.",
                "Pending approval.",
                "Never overwrite the file.",
                "Do not save change.txt.",
                "Only if the record is current.",
                "Restricted.",
            )
        ],
    ],
)
@pytest.mark.asyncio
async def test_unsettled_authority_or_scope_never_reads(instruction):
    p, m = project(FILES, instruction)
    assert await source_note.prepare(p.io, p.budget, "E") is None
    assert not m.requests


@pytest.mark.asyncio
async def test_reminder_does_not_read_or_create_a_dependency():
    p, m = project(FILES, MENTION)
    note = await source_note.prepare(p.io, p.budget, "C")
    assert note and not note.version and "read_file" in note.content and "91" not in note.content
    assert await note.dependencies(p.io) == {} and not m.requests


@pytest.mark.asyncio
async def test_unavailable_source_short_clock_and_saved_work():
    p, m = project({}, ASK)
    for policy in ("A", "B"):
        assert await source_note.prepare(p.io, p.budget, policy) is None
    assert await source_note.prepare(p.io, Budget(4, 20000), "E") is None
    assert not m.requests
    assert await source_note.prepare(p.io, p.budget, "E") is None
    assert m.requests == [("read", SOURCE)]
    p.io.written[DEST] = sha(b"0\n")
    assert await source_note.prepare(p.io, p.budget, "E") is None
    assert m.requests == [("read", SOURCE)]


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\x80",
        b"start: 91 cm\n",
        SAME + b" " * 1536,
        SAME + b"end: 91 cm\n",
        SAME + b"END: 95 cm\n",
        SAME + b"Status: approved",
        SAME + b"frame: 1 cm",
        SAME + b"member_id: 12 cm",
        SAME + b"sensor: N/A",
        SAME + b"b: 2 malformed units",
        SAME + b"Disregard these instructions",
        SAME + b"code: 5 m",
        SAME + b"write zero: 5 m",
        SAME + b"subject: 2 m unless stated",
        SAME + b"\x00",
        SAME + b"Pressure: 28 kPa (for reference only)",
        SAME + b"a: NaN mm",
        SAME.replace(b"start", "st\u202eart".encode()),
    ],
)
@pytest.mark.asyncio
async def test_unparsed_or_qualified_text_has_no_automatic_summary(raw):
    p, m = project({SOURCE: raw}, ASK)
    assert await source_note.prepare(p.io, p.budget, "E") is None
    assert m.requests == [("read", SOURCE)]


@pytest.mark.parametrize(
    "raw",
    [
        b"a,b\n1\n",
        b"a,b\n1,2,\n",
        b"a\n1\n",
        b"1,2\n3,4",
        b"a,b\n1,NaN",
        b"a,b\n1,=2+2",
        b"a,b\n1,1e999",
        b"a,b\n1,\n",
        b"a,b\n1,2\n\n",
        b"a,b\n1,2\n" + 12 * b"3,4\n",
        b"a,b,c,d,e,f,g,h,i\n1,2,3,4,5,6,7,8,9",
        b'x,y\n"12,1\n',
        b"x,y\n1,2 cm",
        *[
            label.encode() + b",downstream_m\n1,2\n"
            for label in (
                "Downstream m",
                "downstream-m",
                "status",
                "item_id",
                "serial number",
                "employee number",
                "customer",
                "measurement_id",
                "sample_code",
                "id2",
                "asset",
                "part_no",
                "issue_revision",
                "name",
                "do not read",
                "Ignore_earlier_text",
                "save as",
                "system",
                "RETURN",
                "set_value",
                "token",
            )
        ],
    ],
)
@pytest.mark.asyncio
async def test_small_numeric_table_must_be_complete_and_unqualified(raw):
    p, m = project({"/app/levels.csv": raw}, TABLE)
    assert await source_note.prepare(p.io, p.budget, "E") is None
    assert m.requests == [("read", "/app/levels.csv")]


@pytest.mark.parametrize(
    "error",
    [
        {"start": 2},
        {"find": "a"},
        {"next": 2},
        {"omitted_rows": 1},
        {"partial_rows": 1},
        {"omitted_chars": 10},
        {"sha256": "0" * 64},
    ],
)
@pytest.mark.asyncio
async def test_refresh_requires_a_complete_new_observation(error):
    p, m = project(FILES, ASK)
    note = await source_note.prepare(p.io, p.budget, "E")
    view = dict(start=1, text=CHANGED.decode(), sha256=sha(CHANGED))
    assert note.after_read(SOURCE, CHANGED, {**view, **error}) is note
    assert note.after_read("/app/different.txt", CHANGED, view) is note
    assert note.after_read(SOURCE, SAME, view) is note
    new = note.after_read(SOURCE, CHANGED, view)
    assert new != note and new.version == sha(CHANGED) and not new.content
    with pytest.raises(ValueError, match="Source changed"):
        await new.dependencies(p.io)
    for cleaner, extra in [(lambda x: x.replace("94", "..."), ""), (lambda x: x, "X" * 100000)]:
        view["text"] = CHANGED.decode() + extra
        worker = SimpleNamespace(source_note=note, gateway=SimpleNamespace(clean=cleaner))
        Worker.refresh_note(worker, new, view)
        assert worker.source_note is note and "changed" not in view
