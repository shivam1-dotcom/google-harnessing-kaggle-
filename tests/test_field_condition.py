"""Withdrawal requires current, complete, explicitly readable register evidence."""

import asyncio
import io
import secrets

import pytest
import pytest_asyncio

import taskbridge
from axiom.checks import State
from axiom.field_condition import RecordRule
from axiom.project import complete
from axiom.requirements import Contracts
from harness import Regression, Worker
from tests.memory import Memory

SRC = "/app/filters.csv"
OUT = "/app/literal.txt"
ASK = (
    "Inspect filters.csv. Find the Lot Code for Tag 07-A. "
    "Copy the value to literal.txt only if an exact match exists. "
    "If no match is found, leave the output absent."
)
DATA = "Tag,Lot Code,Alias\n07-A1,near,07-A\n07-A,01-Ł,x\n7-a,other,07-A\n".encode()
VALUE = "01-Ł".encode()
CLAIM = "The value has been confirmed."


def rule(text=ASK):
    return RecordRule.attach(Contracts.parse(text, "/app"))


@pytest.mark.parametrize(
    "text",
    [
        ASK.replace("Inspect", "Do not inspect"),
        ASK.replace("Inspect", "If approved, inspect"),
        ASK.replace("Inspect", "Inspect only if authorised,"),
        ASK.replace("Inspect", "After reading permission, inspect"),
        ASK.replace("filters.csv", "filters.csv and allowed.csv"),
        ASK.replace("filters.csv", "filters.csv unless it is private"),
        ASK.replace("for Tag", "for latest Tag"),
        ASK.replace("an exact match", "an exact member match"),
        ASK.replace("the value", "the value rounded to 2 decimals"),
        ASK.replace("Lot Code", "average Grade"),
        ASK.replace("Tag 07-A", "Tag 07-A or 7-a"),
        ASK.replace("Tag 07-A", "Tag 07-A in column 8"),
        ASK.replace("literal.txt", "literal.csv"),
        ASK.replace("filters.csv", "filters.xlsx"),
        ASK + " Only use active records.",
        ASK + " Do not read filters.csv.",
        ASK + " Also create report.txt.",
    ],
)
def test_uncertain_grammar_cannot_grant_access(text):
    assert rule(text) is None


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"Tag,Lot Code\n",
        b"Tag,Lot Code\n,maybe\n",
        b"Tag,Lot Code\nx,A\n07-A\n",
        b"Tag,Lot Code,LOT CODE\n07-A,one,two\n",
        b"Tag,Lot Code\n07-A,zero\n07-A,one\n",
        b"Tag,Lot Code\n07-A,=A1\n",
        b"Tag,Lot Code\n07-A,\n",
        b"TAG, tag ,Lot Code\n07-A,07-A,one\n",
        b"Tag,Other\n07-A,a\n",
        b'Tag,Lot Code\n"07-A,broken\n',
    ],
)
def test_incomplete_is_never_a_negative_answer(body):
    with pytest.raises(ValueError):
        rule().inspect(body)


def test_exact_identity_is_not_normalized_or_read_from_an_alias():
    c = rule()
    assert c.inspect(DATA).value == VALUE
    assert c.inspect(DATA.replace(b"07-A,", b"07-a,")).value is None
    f = c.inspect(DATA)
    for ending in (b"", b"\n", b"\r\n"):
        assert f.accepts(VALUE + ending)
    for added in (b" more", b" ", b"\n\n", b"\0", b"\r"):
        assert not f.accepts(VALUE + added)
    assert not f.accepts(b"01-L")


def test_incomplete_column_roles():
    with pytest.raises(ValueError):
        rule(ASK.replace("for Tag", "for ID")).inspect(b"ID,Identifier,Lot Code\n07-A,zzz,A\n")


def test_ordinary_multiword_literal():
    assert rule().inspect(DATA.replace(VALUE, b"Grade 07 (blue)")).value == b"Grade 07 (blue)"
    assert (
        rule(ASK.replace(".csv", ".json")).inspect(b'[{"Tag":"07-A","Lot Code":781}]').value == b"781"
    )


def test_json_numeric_identifiers_and_nested_data_are_not_missing_matches():
    c = rule(ASK.replace(".csv", ".json"))
    for data in (
        b'[{"Tag":7,"Lot Code":"x"}]',
        b'[{"Tag":null,"Lot Code":"x"}]',
        b'[{"Tag":"07-A","Tag":"z","Lot Code":"x"}]',
        b'[{"Tag":"07-A","Lot Code":[1]}]',
    ):
        with pytest.raises(ValueError):
            c.inspect(data)


@pytest.mark.parametrize(
    "fault", ["none", "hidden row", "hidden column", "hidden sheet", "formula", "numeric"]
)
def test_named_sheet(fault):
    import openpyxl

    b = openpyxl.Workbook()
    ws = b.create_sheet("Unit Report")
    ws.append(["Tag", "Lot Code"])
    ws.append(["07-A", "a"])
    if fault == "hidden row":
        ws.row_dimensions[2].hidden = True
    if fault == "hidden column":
        ws.column_dimensions["A"].hidden = True
    if fault == "hidden sheet":
        ws.sheet_state = "hidden"
    if fault == "formula":
        ws["A2"] = '="07-A"'
    if fault == "numeric":
        ws["A2"] = 7
    buf = io.BytesIO()
    b.save(buf)
    c = rule(ASK.replace("filters.csv", 'filters.xlsx on worksheet "Unit Report"'))
    if fault == "none":
        assert c.inspect(buf.getvalue()).value == b"a"
    else:
        with pytest.raises(ValueError):
            c.inspect(buf.getvalue())


@pytest_asyncio.fixture
async def worker(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_NAME", "no-inference")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    m = Memory({SRC: DATA})
    m.workdir = "/app"
    m.instruction = ASK
    m.mcp_servers = []
    m.time_left = lambda: 120
    m.final_message = ""
    w = Worker(m)
    try:
        assert w.record_rule and w.record_rule.path == OUT
        yield w
    finally:
        await w.gateway.close()


@pytest.mark.asyncio
class TestEnforcement:
    async def test_other_routes(self, worker):
        w = worker
        with pytest.raises(ValueError):
            await w.retain({OUT: VALUE})
        with pytest.raises(ValueError):
            await w.dispatch("bash", dict(command="echo a > literal.txt"))
        with pytest.raises(ValueError):
            await w.dispatch("save_field", {})
        assert not w.session.requests
        temp = w.io.scratch + "/notes.txt"
        await w.save({temp: b"unrelated"})
        assert w.session.files[temp] == b"unrelated"
        assert ("read", SRC) not in w.session.requests
        assert OUT not in w.session.files

    async def test_bad_then_good(self, worker):
        w = worker
        with pytest.raises(ValueError):
            await w.save({OUT: b"near"})
        assert not w.session.promoted and w.record_version is None
        await w.save({OUT: VALUE})
        await w.audit()
        assert complete(w.checks) and CLAIM in w.closing(CLAIM)
        assert w.state()["conditional_record"]
        assert {r for _, r, _ in w.record_graph.links} == {"written-to", "satisfies"}
        w.session.files[SRC] += b"07-A,conflict,x\n"
        with pytest.raises(ValueError):
            await w.save({OUT: VALUE})
        await w.audit()
        assert w.record_graph.pending() and CLAIM not in w.closing(CLAIM)
        w.session.files[SRC] = DATA
        await w.audit()
        assert not w.record_graph.pending() and complete(w.checks)
        w.session.files[OUT] = b"outside edit"
        await w.audit()
        assert w.record_graph.pending() and CLAIM not in w.closing(CLAIM)
        assert len(w.session.promoted) == 1

    async def test_concurrent_change(self, worker, monkeypatch):
        w = worker
        invoke = w.session.exec

        async def mutate(*args, **kw):
            w.session.files[SRC] = DATA + b"07-A,extra,y\n"
            return await invoke(*args, **kw)

        monkeypatch.setattr(w.session, "exec", mutate)
        with pytest.raises((taskbridge.TaskError, Regression)):
            await w.save({OUT: VALUE})
        assert not w.session.promoted and OUT not in w.session.files
        assert w.record_version is None and CLAIM not in w.closing(CLAIM)

    async def test_interruption(self, worker, monkeypatch):
        w = worker
        await w.save({OUT: VALUE})
        await w.audit()
        original = w.session.read_result

        async def abort(path):
            if path == SRC:
                raise asyncio.CancelledError()
            return await original(path)

        monkeypatch.setattr(w.session, "read_result", abort)
        with pytest.raises(asyncio.CancelledError):
            await w.audit()
        assert w.audit_pending and w.record_graph.pending()
        assert CLAIM not in w.closing(CLAIM)
        monkeypatch.setattr(w.session, "read_result", original)
        await w.audit()
        assert complete(w.checks) and not w.record_graph.pending()

    async def test_earlier_record_is_not_a_fresh_delivery(self, worker):
        w = worker
        w.session.files[OUT] = VALUE
        with pytest.raises(Regression):
            await w.save({OUT: VALUE})
        await w.audit()
        assert not complete(w.checks) and CLAIM not in w.closing(CLAIM)
        assert not w.session.promoted and w.session.files[OUT] == VALUE

    async def test_withdrawal_and_unknown(self, worker):
        w = worker
        w.session.files[SRC] = DATA.replace(b"07-A,", b"xx,")
        await w.audit()
        assert complete(w.checks) and "remain absent" in w.closing(CLAIM)
        assert CLAIM not in w.closing(CLAIM)
        del w.session.files[SRC]
        await w.audit()
        assert any(c.state == State.UNKNOWN for c in w.checks)
        assert not complete(w.checks) and not w.register_hold
        assert CLAIM not in w.closing(CLAIM)

    @pytest.mark.parametrize("reason", ["instruction", "denied", "source"])
    async def test_changed_scope(self, worker, reason):
        w = worker
        if reason == "instruction":
            w.session.instruction += " Stop."
        if reason == "denied":
            w.contracts.denied.add(SRC)
        if reason == "source":
            w.contracts.sources.clear()
        with pytest.raises(ValueError):
            await w.save({OUT: VALUE})
        await w.audit()
        assert ("read", SRC) not in w.session.requests
        assert not complete(w.checks) and not w.session.promoted
