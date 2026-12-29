"""Adversarial twins for the exact, literal register projection."""

import csv
import io

import pytest
from openpyxl import Workbook

from axiom.checks import State
from axiom.checks.files import select_rows
from axiom.io import sha
from axiom.projection import Projection, focus, literal
from axiom.requirements import Contracts
from taskbridge import TaskError
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

RAW = b'Key,mark,revision,status,load,unit\n007,"West, E",S2,current,+0.023,kN\n7,South,S4,approved,-12.000,kN\n'
PATH = "/app/log.csv"
DEST = "/app/request.tsv"
TASK = "Read log.csv. Select Key IDs 7, 007 in that order. Write request.tsv with columns Key, load, mark, unit."
QUERY = dict(id_field="Key", ids=["7", "007"], columns=["Key", "load", "mark", "unit"])
EXPECTED = b"Key\tload\tmark\tunit\r\n7\t-12.000\tSouth\tkN\r\n007\t+0.023\tWest, E\tkN\r\n"


def binding(raw=RAW, text=TASK, **kw):
    query = {**QUERY, **kw}
    selection = select_rows(raw, PATH, literal=True, **query)
    return Projection.bind(
        Contracts.parse(text, "/app"), selection, DEST, query["columns"], query["ids"]
    )


def test_trace_revisions_independent_witness_and_reopening():
    p = binding()
    assert p.render() == EXPECTED
    good = p.verify(EXPECTED)
    assert good.state == State.PASS and len(set(good.evidence)) == 2
    assert [p.graph.nodes[k].revision for k in good.evidence] == ["S4", "S2"]
    assert all(p.graph.outputs(k) == (DEST,) for k in good.evidence)
    p.record(EXPECTED)
    assert p.graph.nodes[p.node].version == sha(EXPECTED)
    assert p.current(sha(RAW)).state == State.PASS
    assert not p.graph.stale
    assert p.current(sha(RAW + b"x")).state == State.FAIL
    assert p.node in p.graph.stale
    assert p.current(None).state == State.UNKNOWN


@pytest.mark.parametrize(
    "bad",
    [
        EXPECTED.replace(b"-12.000", b"-12"),
        EXPECTED.replace(b"007", b"7"),
        EXPECTED.replace(b"+0.023", b"-0.023"),
        EXPECTED.replace(b"kN", b"N"),
        EXPECTED.replace(b"load", b"Load"),
        EXPECTED.replace(b",", b";"),
        EXPECTED.replace(b"South", b""),
        EXPECTED.replace(b"South", b"\xff"),
        EXPECTED.replace(b"7\t-", b"7\tjunk\t-"),
        EXPECTED + EXPECTED,
        EXPECTED.splitlines()[0] + b"\n",
        b"\n" + EXPECTED,
        EXPECTED + b"\n",
        None,
        b"\n".join([EXPECTED.splitlines()[n] for n in [0, 2, 1]]),
    ],
)
def test_mutant_fails_readback(bad):
    item = binding()
    assert item.verify(bad).state == State.FAIL
    with pytest.raises(ValueError):
        item.record(bad)


@pytest.mark.parametrize(
    "options",
    [
        {"ids": ["007", "7"]},
        {"ids": ["7"]},
        {"columns": ["Key", "mark"]},
        {"columns": ["load"]},
        {"raw": RAW.replace(b"approved", b"proposed")},
        {"raw": RAW.replace(b"current", b"superseded")},
        {"raw": RAW.replace(b"load", b" load")},
        {"raw": RAW.replace(b"South", b"  ")},
        {"raw": RAW.replace(b"South", b"=2+9")},
        {"raw": RAW.replace(b"South", b"   @formula")},
        {"raw": RAW.replace(b"South", b"+2+3")},
        {"raw": RAW.replace(b"South", b"-SUM(X)")},
        {"raw": RAW.replace(b"South", b"\x00")},
        {"raw": RAW.replace(b"007,", b"7,")},
        {"raw": RAW.replace(b"007,", b"008,")},
        {"text": TASK.replace("log.csv", "other.csv")},
        {"text": TASK.replace("request.tsv", "report.tsv")},
        {"text": TASK.replace("Write", "Do not write")},
        {"text": TASK + " Convert to N."},
        {"text": TASK + " Sort by load."},
        {"text": TASK + " Round readings."},
        {"text": TASK.replace("007", "0007")},
        {"text": TASK.replace("Key, load", "Key, mark")},
        {"text": TASK.replace("load, mark", "mark, load")},
        {"text": TASK.replace("load", "loads")},
    ],
)
def test_unsupported_or_mismatched_request_no_shortcut(options):
    with pytest.raises(ValueError):
        binding(**options)


@pytest.mark.parametrize("text", ["0", "+1.002", "-1.0e+5", ".100", "−10", "42 negative", "north, low"])
def test_plain_label_and_numeric_signs(text):
    assert literal(text)


@pytest.mark.parametrize(
    "text", ["", " \u00a0", "\n", "  =value", "@item", "-1E+A", "\uff1d", "\t23", " \ufeff\u00a0+more"]
)
def test_unsafe_or_ambiguous_text(text):
    assert not literal(text)


def test_numeric_xlsx_cannot_be_mistaken_for_a_printed_code():
    wb = Workbook()
    s = wb.active
    s.append(["Key", "Value"])
    s.append([2, "100"])
    s["A2"].number_format = "000"
    f = io.BytesIO()
    wb.save(f)
    opts = dict(sheet=s.title, id_field="Key", ids=["2"])
    with pytest.raises(ValueError, match="text cells"):
        select_rows(f.getvalue(), "test.xlsx", literal=True, **opts)


@pytest.mark.parametrize(
    "text",
    [
        TASK.replace("log.csv", "data.txt"),
        TASK.replace("request.tsv", "file.pdf"),
        TASK.replace("Select Key IDs", "Evaluate Key references"),
        TASK + " Read notes.csv.",
        TASK + " Create summary.pdf.",
        TASK + " Post a ticket.",
        TASK.replace("Write", "Optionally write"),
        TASK + " Do not create log.csv.",
        TASK + " Open output/test.dat.",
    ],
)
def test_unrelated_tasks_keep_full_catalog(text):
    assert not focus(Contracts.parse(text, "/app"))


@pytest.mark.asyncio
async def test_reject_source_change_during_commit():
    p = binding()
    obj, mem = project({PATH: RAW}, TASK)
    old = mem.exec

    async def race(command, timeout_sec=120):
        mem.files[PATH] = RAW.replace(b"South", b"North")
        return await old(command, timeout_sec)

    mem.exec = race
    with pytest.raises(TaskError, match="command failed"):
        await obj.tx.replace(
            {DEST: EXPECTED}, {DEST: None}, lambda _: True, dependencies={PATH: p.version}
        )
    assert DEST not in mem.files
    assert mem.files[PATH] != RAW
    assert obj.tx.journal[-1]["status"] == "restored"


@pytest.mark.asyncio
@pytest.mark.parametrize("menu", ["guided", "full"])
async def test_copy_and_protect_over_wire(menu):
    actions = [
        [call("table_rows", dict(path="log.csv", save_to="request.tsv", **QUERY), "save")],
        [
            call(
                "write_file",
                dict(path="request.tsv", content=EXPECTED.replace(b"007", b"7").decode()),
                "bad",
            )
        ],
        "Finish",
        "Finish",
    ]
    async with Model(actions) as model, server(model, "E", injected={"AXIOM_INTERFACE": menu}) as url:
        ev = Evaluator({PATH: RAW}, TASK, model, real_storage=True)
        await ev.run(url)
    offered = {x["function"]["name"] for x in model.seen[0]["tools"]}
    assert ("show_tools" in offered) == (menu == "guided")
    assert ("bash" in offered) == (menu == "full")
    assert ev.memory.files[DEST] == EXPECTED and ev.memory.files[PATH] == RAW
    assert len(ev.memory.promoted) == 1
    assert ev.logs[-1]["register_exports"] == 1 and ev.logs[-1]["register_lookups"] == 1
    assert ev.logs[-1]["register_focus"] == (menu == "guided")
    assert ev.logs[-1]["check_failures"] == 0 and not ev.logs[-1]["form_offered"]
    assert list(csv.reader(io.StringIO(ev.memory.files[DEST].decode()), delimiter="\t"))[-1][0] == "007"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["gap", "repeat", "prior", "read", "expand"])
async def test_no_promotion_on_hold_or_read_only(mode):
    raw = RAW.replace(b"007,", b"004,") if mode == "gap" else RAW
    if mode == "repeat":
        raw += b"007,A,S1,current,1,kN\n"
    files = {PATH: raw}
    if mode == "prior":
        files[DEST] = b"existing"
    args = dict(path="log.csv", **QUERY)
    if mode not in {"read", "expand"}:
        args["save_to"] = "request.tsv"
    script = [[call("table_rows", args, "selection")], "done", "done"]
    if mode == "expand":
        script.insert(0, [call("show_tools", {}, "open")])
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(files, TASK, model)
        await ev.run(url)
    if mode == "expand":
        assert "bash" in {x["function"]["name"] for x in model.seen[1]["tools"]}
    assert not ev.memory.promoted
    assert ev.logs[-1]["register_exports"] == 0
    assert all(ev.memory.files[p] == raw for p, raw in files.items())
