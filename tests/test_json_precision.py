"""No source, model call or independent app check may silently round an ID."""

import json
from decimal import Decimal

import pytest

import taskbridge
from axiom.apps import Applications, compatible, matches_record
from axiom.checks import State
from axiom.checks.files import inspect_file
from axiom.checks.preview import summary
from axiom.checks.registers import read_tables
from axiom.checks.sources import read_primary
from axiom.jsondata import decode
from axiom.locations import build, locate, request
from axiom.requirements import Contracts
from axiom.upstream import parse_arguments

PATH = "/app/issues.json"
TASK = "Inspect issues.json. For asset ID D-04, list each value in order. Write readings.txt."
LOC = dict(path=PATH, field="value", match={"tag": "D-04"})


def rows(token):
    return ('[{"tag":"D-04","unit":"N","value":' + token + "}]").encode()


@pytest.mark.parametrize("v", ["9007199254740993.0", "1.00000000000000001", "1e-500", "2.5e400"])
def test_long_digits_are_inspectable_but_never_rounded_in_transit(v):
    raw = rows(v)
    assert summary(raw, PATH)["text"].encode() == raw
    control = summary(raw, PATH, find=v)
    assert v in control["matches"][0]["text"]
    contract = Contracts.parse(TASK, "/app")
    record = build(contract, request(contract), {PATH: raw})
    packet = json.loads(record.packet)["sources"][0]
    assert packet["hits"] == [[1, ["D-04", "N", {"json_number": v}]]]
    assert record.columns.matches[0][2] != v
    assert read_tables(raw, PATH)[0].rows[0]["value"] == Decimal(v)
    if abs(Decimal(v).adjusted()) <= 90:
        assert read_primary(raw, LOC).value == Decimal(v)
    else:
        with pytest.raises(ValueError):
            read_primary(raw, LOC)
    call = {"arguments": raw.decode()[1:-1]}
    assert isinstance(parse_arguments(call), str) and call["arguments"] == "{}"
    quoted = {"arguments": rows(json.dumps(v)).decode()[1:-1]}
    assert parse_arguments(quoted)["value"] == v


@pytest.mark.parametrize("v", ["0.20", "10000000000000000001", "-1.25E-8", "1E82", "0.0"])
def test_ordinary_numbers_stay_numeric_everywhere(v):
    raw = rows(v)
    call = {"arguments": raw.decode()[1:-1]}
    for record in (summary(raw, PATH)["json"][0], parse_arguments(call), json.loads(call["arguments"])):
        assert type(record["value"]) in (int, float)
        assert Decimal(str(record["value"])) == Decimal(v)
    assert read_primary(raw, LOC).value == Decimal(v)
    assert all(c.state == State.PASS for c in inspect_file(PATH, raw, expected_text=raw.decode()))


@pytest.mark.parametrize("bad", ['"a":1,"a":2', '"x":NaN', '"x":-Infinity', '"x":Infinity'])
def test_invalid_evidence_cannot_support_a_claim_even_when_the_chosen_field_is_clean(bad):
    raw = rows("15," + bad)
    assert any(c.state != State.PASS for c in inspect_file(PATH, raw))
    for read in (
        lambda: summary(raw, PATH),
        lambda: locate(raw, PATH, "D-04", {}),
        lambda: read_primary(raw, LOC),
        lambda: read_tables(raw, PATH),
    ):
        with pytest.raises(ValueError):
            read()


def test_deep_and_excessive_documents_have_bounded_errors():
    for raw in ("[" * 2050 + "0" + "]" * 2050, "1e9999999999999999999999999"):
        with pytest.raises(ValueError):
            decode(raw)
    wide = [{"sample": i} for i in range(3000)]
    assert decode(json.dumps(wide).encode()) == wide
    assert decode(json.dumps("{" * 4000)) == "{" * 4000


@pytest.mark.parametrize("v", [False, 0, 0.0, "0"])
def test_reconciliation_tests_the_complete_nested_type(v):
    observed = {"id": "C", "data": {"a": [{"v": v}]}}
    assert matches_record(observed, {"id": "C", "data": {"a": [{"v": 0}]}}) == (type(v) is int)
    assert not matches_record(observed, {"id": "D", "data": {"a": [{"v": v}]}})
    assert not matches_record(observed, {"id": "C", "data": {"a": [{"v": v, "u": "m"}]}})


def test_advertised_choices_check_json_types_recursively():
    schema = {"enum": [{"v": [0]}]}
    compatible({"v": [0.0]}, schema)
    with pytest.raises(ValueError):
        compatible({"v": [False]}, schema)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reported,confirmed", [("false", False), ("0", True), ("1e-400", False), ('"0"', False)]
)
async def test_app_round_trip_never_replays_unconfirmed_change(reported, confirmed):
    class Desk:
        edits = 0

        async def call_tool(self, name, arguments):
            if name == "set_record":
                self.edits += 1
            stage = reported if self.edits else "2"
            body = '{"id":"S","details":{"stops":[' + stage + "]}}"
            return {"content": [{"type": "text", "text": body}]}

    desk = Desk()
    app = Applications(None)
    app.clients["s"] = desk
    app.catalog = {"s/get_record": {"name": "get_record"}, "s/set_record": {"name": "set_record"}}
    query = dict(tool="s/get_record", arguments={"id": "S"})
    desired = dict(id="S", details={"stops": [0]})
    info = await app.preview("s/set_record", desired, query, "S")
    receipt = await app.commit(info["preview_id"])
    assert receipt["state"] == ("target seen after change" if confirmed else "uncertain")
    with pytest.raises(ValueError):
        await app.commit(info["preview_id"])
    assert desk.edits == 1


@pytest.mark.parametrize("raw", ['"k":0,"k":0', '"bad":NaN'])
@pytest.mark.parametrize("sse", [True, False])
def test_unsafe_rpc_result_never_supplies_a_record(raw, sse):
    data = '{"jsonrpc":"2.0","id":13,"result":{' + raw + "}}"
    if sse:
        data = "event: message\r\ndata: " + data + "\r\n\r\n"
    assert not taskbridge.MCPClient.messages(data)


@pytest.mark.parametrize("sse", [True, False])
def test_precise_rpc_numbers_pass_only_with_every_digit_intact(sse):
    data = '{"jsonrpc":"2.0","id":13,"result":{"v":1.00000000000000001}}'
    if sse:
        data = "event: message\r\ndata: " + data + "\r\n\r\n"
    (row,) = taskbridge.MCPClient.messages(data)
    assert row["result"]["v"] == Decimal("1.00000000000000001")
    assert type(row["result"]["v"]) is Decimal
