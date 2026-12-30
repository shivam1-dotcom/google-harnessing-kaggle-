"""An unchanged label alone cannot establish a verified threshold decision."""

import asyncio
import secrets
from fractions import Fraction
from io import BytesIO
from zipfile import ZipFile

import openpyxl
import pytest
import pytest_asyncio

import taskbridge
from axiom.evidence import Calculation, Quantity, Source
from axiom.project import complete
from axiom.requirements import Contracts
from axiom.threshold import Threshold
from harness import Regression, Worker
from tests.memory import Memory

REQ = (
    "Read balance.csv. For identifier L9, classify the Flow as Review at least 3600 L/h "
    "and Keep otherwise. Save only the label to decision.txt."
)
SRC = "/app/balance.csv"
OUT = "/app/decision.txt"
DATA = b"ID,Flow (L/s),Slot\nL9,1,2\nL90,20,1\n"
CLAIM = "Done and checked."


def rule(task=REQ):
    return Threshold.attach(Contracts.parse(task, "/app"))


@pytest.mark.parametrize(
    "rel,hits",
    [
        ("above", (2,)),
        ("below", (0,)),
        ("more than", (2,)),
        ("less than", (0,)),
        ("at least", (1, 2)),
        ("at most", (0, 1)),
        ("greater than or equal to", (1, 2)),
        ("less than or equal to", (0, 1)),
    ],
)
def test_exact_boundary_and_operator(rel, hits):
    r = rule(REQ.replace("at least", rel))
    for i, n in enumerate(
        ("0.9999999999999999999999999999999999", "1", "1.0000000000000000000000000000000001")
    ):
        raw = DATA.replace(b"L9,1,", f"L9,{n},".encode())
        f = r.inspect(raw)
        assert f.value == (b"Review" if i in hits else b"Keep")
        assert not f.accepts(f.value.lower()) and f.accepts(f.value + b"\r\n")


@pytest.mark.parametrize(
    "task",
    [
        "Do not read balance.csv. " + REQ,
        REQ.replace("Read", "Only with approval, read"),
        REQ.replace("Read", "If permitted read"),
        REQ.replace("balance.csv", "balance.csv and audit.csv"),
        REQ.replace("at least", "near"),
        REQ.replace("at least", "strictly not below"),
        REQ.replace("3600 L/h", "3600"),
        REQ.replace("L9", "L9 or L10"),
        REQ.replace("Review", "Keep"),
        REQ.replace("Review", "KEEP"),
        REQ.replace("Flow", "maximum Flow"),
        REQ.replace("decision.txt", "result.csv"),
        REQ + " Use the mean of all readings.",
        REQ + " If no reading is available write Keep.",
        REQ + " Do not open balance.csv unless approved.",
    ],
)
def test_only_user_supplied_complete_rules(task):
    assert rule(task) is None


@pytest.mark.parametrize(
    "raw",
    [
        DATA.replace(b"L9,", b"l9,"),
        DATA.replace(b"L9,", b"9,"),
        DATA + b"L9,1,2\n",
        DATA + b"L9,2,2\n",
        DATA + b",1,3\n",
        DATA + b"ZZ\n",
        DATA.replace(b"ID,", b"Other,"),
        DATA.replace(b"Slot", b"Identifier"),
        DATA.replace(b"Slot", b"Flow (kg/s)"),
        DATA.replace(b"Flow (L/s)", b"Flow"),
        DATA.replace(b"L/s", b"m/s"),
        DATA.replace(b"L/s", b"bogus"),
        DATA.replace(b"L9,1,", b"L9,1 m3/s,"),
        *[
            DATA.replace(b"L9,1,", b"L9," + v + b",")
            for v in [b"1e9999", b"NaN", b"inf", b"=1+2", b"", b"+", b"1.1..5", b"1 or 2"]
        ],
    ],
)
def test_unknown_data_never_selects_the_otherwise_label(raw):
    with pytest.raises(ValueError):
        rule().inspect(raw)


def test_selection_by_header_and_units():
    r = rule()
    assert r.inspect(b"Flow,ID,Extra\n1 L/s,L9,0\n").value == b"Review"
    assert r.inspect(b"Flow,ID,Extra\n1e-3 m3/s,L9,0\n").value == b"Review"
    assert r.inspect(b"Flow,ID,Extra\n3599.99 L/h,L9,0\n").value == b"Keep"


def test_text_log_keeps_units_with_the_named_reading():
    question = (
        "Inspect meters.txt. For tag R-04, classify the return as Warm above -5 C and Cold "
        "otherwise. Write that word alone to state.txt."
    )
    data = b"Sensor supply return\nR-04 -3 C -5 C\nR-044 1 C 2 C\n"
    r = rule(question)
    assert r.inspect(data).value == b"Cold"
    for v in (b"-5 K", b"-5", b"45 C 47 C", b"? C"):
        with pytest.raises(ValueError):
            r.inspect(data.replace(b"-5 C", v))


def test_hidden_sheet_or_calculated_cell():
    r = rule(REQ.replace("balance.csv", "balance.xlsx on worksheet Logs"))
    for dim in ("plain", "formula", "hidden row", "hidden column", "hidden sheet"):
        book = openpyxl.Workbook()
        w = book.create_sheet("Logs")
        w.append(["ID", "Flow (L/s)"])
        w.append(["L9", 1])
        if dim == "formula":
            w["B2"] = "=1"
        if dim == "hidden row":
            w.row_dimensions[2].hidden = True
        if dim == "hidden column":
            w.column_dimensions["B"].hidden = True
        if dim == "hidden sheet":
            w.sheet_state = "hidden"
        raw = BytesIO()
        book.save(raw)
        book.close()
        if dim == "plain":
            assert r.inspect(raw.getvalue()).value == b"Review"
        else:
            with pytest.raises(ValueError):
                r.inspect(raw.getvalue())


def test_preserve_exact_json_and_sheet_numbers_across_a_binary_float_boundary():
    number = b"0.99999999999999999999999"
    assert float(number) == 1.0
    j = rule(REQ.replace("balance.csv", "balance.json"))
    raw = b'[{"ID":"L9","Flow (L/s)":' + number + b"}]"
    assert j.inspect(raw).value == b"Keep"

    # Use the actual stored XML value. The library would round this while serializing.
    book = openpyxl.Workbook()
    w = book.active
    w.title = "Readings"
    w.append(["ID", "Flow (L/s)"])
    w.append(["L9", 1])
    buf = BytesIO()
    book.save(buf)
    book.close()
    r = rule(REQ.replace("balance.csv", "balance.xlsx on sheet Readings"))
    assert r.inspect(buf.getvalue()).value == b"Review"

    def change(replacement):
        written = BytesIO()
        with ZipFile(buf) as src, ZipFile(written, "w") as dst:
            for member in src.namelist():
                body = src.read(member)
                if member == "xl/worksheets/sheet1.xml":
                    assert body.count(b"<v>1</v>") == 1
                    body = body.replace(b"<v>1</v>", replacement)
                dst.writestr(member, body)
        return written.getvalue()

    assert r.inspect(change(b"<v>" + number + b"</v>")).value == b"Keep"
    with pytest.raises(ValueError):
        r.inspect(change(b"<v>0</v><v>1</v>"))


def test_formatted_percent_cell_needs_an_explicit_scale():
    book = openpyxl.Workbook()
    w = book.active
    w.title = "Rates"
    w.append(["ID", "Flow (L/s)"])
    w.append(["L9", 0.05])
    w["B2"].number_format = "0.00%"
    buf = BytesIO()
    book.save(buf)
    book.close()
    with pytest.raises(ValueError):
        rule(REQ.replace("balance.csv", "balance.xlsx on sheet Rates")).inspect(buf.getvalue())


@pytest_asyncio.fixture
async def worker(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_NAME", "local-offline")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    m = Memory({SRC: DATA})
    m.workdir = "/app"
    m.instruction = REQ
    m.mcp_servers = []
    m.time_left = lambda: 120
    m.final_message = ""
    w = Worker(m)
    try:
        assert isinstance(w.record_rule, Threshold)
        yield w
    finally:
        await w.gateway.close()


@pytest.mark.asyncio
class TestThresholdDelivery:
    async def test_alternate_route_and_first_wrong_proposal(self, worker):
        w = worker
        with pytest.raises(ValueError):
            await w.retain({OUT: b"Keep"})
        with pytest.raises(ValueError):
            await w.dispatch("bash", dict(command="echo Keep > decision.txt"))
        with pytest.raises(ValueError):
            await w.save({OUT: b"Keep"})
        assert not w.session.promoted and not w.record_graph
        await w.save({OUT: b"Review\n"})
        await w.audit()
        assert complete(w.checks)
        assert w.state()["conditional_record"] and CLAIM in w.closing(CLAIM)
        g = w.record_graph
        assert len([x for x in g.nodes.values() if isinstance(x, Calculation)]) == 1
        amounts = {x.unit: x.magnitude for x in g.nodes.values() if isinstance(x, Quantity)}
        assert amounts == {"L/s": Fraction(1), "L/h": Fraction(3600)}
        src = next(x for x in g.nodes.values() if isinstance(x, Source))
        assert g.outputs(src.id) == (OUT,)
        assert src.lineage == w.record_version
        assert len(w.session.promoted) == 1

    async def test_changed_source_same_label(self, worker):
        w = worker
        await w.save({OUT: b"Review"})
        await w.audit()
        w.session.files[SRC] = DATA.replace(b"L9,1", b"L9,2")
        await w.audit()
        assert not complete(w.checks) and CLAIM not in w.closing(CLAIM)
        assert w.record_graph.pending()
        w.session.files[SRC] = DATA
        await w.audit()
        assert complete(w.checks) and not w.record_graph.pending()
        w.session.files[OUT] = b"Keep"
        await w.audit()
        assert not complete(w.checks) and CLAIM not in w.closing(CLAIM)

    async def test_interrupted(self, worker, monkeypatch):
        w = worker
        await w.save({OUT: b"Review"})
        await w.audit()
        original = w.session.read_result

        async def stop(path):
            if path == SRC:
                raise asyncio.CancelledError()
            return await original(path)

        monkeypatch.setattr(w.session, "read_result", stop)
        with pytest.raises(asyncio.CancelledError):
            await w.audit()
        assert w.record_graph.pending() and CLAIM not in w.closing(CLAIM)

    async def test_change_during_staging(self, worker, monkeypatch):
        w = worker
        original = w.session.exec

        async def change(*args, **kwargs):
            w.session.files[SRC] = DATA.replace(b"L9,1", b"L9,0.5")
            return await original(*args, **kwargs)

        monkeypatch.setattr(w.session, "exec", change)
        with pytest.raises((Regression, taskbridge.TaskError)):
            await w.save({OUT: b"Review"})
        assert not w.record_graph and not w.session.promoted
        assert OUT not in w.session.files

    async def test_expired_scope(self, worker):
        w = worker
        w.contracts.denied.add(SRC)
        with pytest.raises(ValueError):
            await w.save({OUT: b"Review"})
        await w.audit()
        assert ("read", SRC) not in w.session.requests
        assert not w.session.promoted and CLAIM not in w.closing(CLAIM)
