"""Application measurements checked against verified files, on isolated task doubles."""

import asyncio
import copy
from decimal import Decimal

import pytest

from axiom.apps import Applications
from tests.fixtures import beam
from tests.memory import project

FILE = "/app/calculation.csv"
LOOKUP = {"tool": "desk/get_record", "arguments": {"record": "P104"}}
TOOL = "desk/update_record"
REF = {"path": "calculation.csv", "quantity": "L", "argument": "length_mm", "unit": "mm"}


class Store:
    def __init__(self):
        self.record = {"record": "P104", "length_mm": 1200}
        self.reads = 0
        self.writes = []
        self.lose = False
        self.hook = None

    async def call_tool(self, name, arguments):
        if name == "get_record":
            assert arguments == LOOKUP["arguments"]
            self.reads += 1
            if self.hook:
                await self.hook(self.reads)
        else:
            assert name == "update_record"
            self.writes.append(copy.deepcopy(arguments))
            self.record.update(arguments)
            if self.lose:
                raise TimeoutError()
        return {"structuredContent": self.record.copy()}


def catalog(key="length_mm", type_name="integer"):
    def listing(name, fields):
        return dict(
            name=name,
            inputSchema={
                "type": "object",
                "properties": {k: {"type": t} for k, t in fields.items()},
                "required": list(fields),
                "additionalProperties": False,
            },
        )

    return {
        "desk/get_record": listing("get_record", {"record": "string"}),
        TOOL: listing("update_record", {"record": "string", key: type_name}),
    }


async def setup(policy="E", *, key="length_mm", type_name="integer", clean=False, ambiguous=False):
    inputs, description, design = beam(clean=clean, extra=False, ambiguous=ambiguous)
    design["outputs"] = design["outputs"][1:]
    description = description.replace("schedule.xlsx, ", "")
    p, memory = project(inputs, description, policy)
    await p.run(**design)
    app = Applications(memory, p.io)
    service = Store()
    app.catalog = catalog(key, type_name)
    app.clients["desk"] = service
    return p, memory, app, service


def args(amount=6500, key="length_mm"):
    return {
        "tool": TOOL,
        "arguments": {"record": "P104", key: amount},
        "target": "P104",
        "readback": copy.deepcopy(LOOKUP),
    }


@pytest.mark.asyncio
async def test_record_match_alone_cannot_establish_a_project_measurement():
    p, memory, app, service = await setup()
    assert p.repairs == 1 and str(p.facts["L"].magnitude) == "13/2"
    saved = memory.files[FILE].decode().splitlines()[1].split(",")[0]
    assert Decimal(saved) == Decimal("6.5")
    trial = await app.preview(**args(6000))
    response = await app.commit(trial["preview_id"])
    assert response["state"] == "target seen after change"
    checks = await app.final_checks(2)
    assert checks and all(x.state.value == "PASS" for x in checks)
    assert service.record["length_mm"] == 6000 != Decimal(saved) * 1000
    assert len(service.writes) == 1
    print(
        "Record-only control: saved metres", saved, "submitted mm", 6000, "confirmed", response["state"]
    )


async def linked(*a, **kw):
    p, memory, app, service = await setup(*a, **kw)
    app.projects = [p]
    return p, memory, app, service


@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize("clean", [False, True])
@pytest.mark.parametrize("loss", [False, True])
@pytest.mark.asyncio
async def test_corrected_measurement_and_reply_loss(policy, clean, loss):
    p, memory, app, service = await linked(policy, clean=clean)
    service.lose = loss
    row = await app.preview(**args(), basis=REF)
    assert row["basis"]["cell"] == [2, 1] and row["basis"]["sha256"] == p.io.written[FILE]
    row["arguments"]["length_mm"] = 4300
    tok = row["preview_id"]
    result = await app.commit(tok)
    assert result["state"] == "target seen after change"
    assert service.writes == [args()["arguments"]]
    assert len(app.graph.upstream[tok]) == 2 and not app.graph.pending()
    with pytest.raises(ValueError):
        await app.commit(tok)
    with pytest.raises(ValueError):
        await app.preview(**args(), basis=REF)
    (check,) = await app.final_checks(2)
    assert check.state.value == "PASS" and len(check.evidence) == 2 and service.reads == 4
    assert len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,key,n,u",
    [
        ("total", "force_N", 52000, "N"),
        ("left", "support_kN", 26, "kN"),
        ("right", "reaction_N", 26000, "N"),
        ("L", "clearance_cm", 650, "cm"),
        ("L", "measure_m", 6.5, "m"),
        ("L", "measure_m", Decimal("6.500"), "m"),
    ],
)
async def test_measurement_and_checked_formula(name, key, n, u):
    p, memory, app, service = await linked(key=key, type_name="number")
    service.record = {"record": "P104", key: 0}
    spec = dict(REF, quantity=name, unit=u, argument=key)
    record = await app.preview(**args(n, key), basis=spec)
    spec.clear()
    assert (await app.commit(record["preview_id"]))["state"] == "target seen after change"
    assert service.record[key] == n and len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "n",
    [
        6000,
        6,
        6499,
        6501,
        0,
        -6500,
        6500.000001,
        False,
        "6500",
        None,
        Decimal("6500.00000000000000001"),
    ],
)
async def test_wrong_or_rounded_measurement_refused(n):
    p, memory, app, service = await linked(type_name="number")
    with pytest.raises(ValueError):
        await app.preview(**args(n), basis=REF)
    assert not service.writes and not app.actions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        None,
        False,
        ["L"],
        {},
        dict(REF, argument="record"),
        dict(REF, quantity="Other"),
        dict(REF, path="memo.md"),
        dict(REF, unit="m"),
        dict(REF, unit="N"),
        dict(REF, extra="unused"),
        dict(REF, unit=" mm"),
    ],
)
async def test_bad_binding_never_creates_a_preview(bad):
    p, memory, app, service = await linked()
    with pytest.raises(ValueError):
        await app.preview(**args(), basis=bad)
    assert not app.actions and not service.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "preview", "commit", "after", "closing"])
@pytest.mark.parametrize("changed", ["/app/a.csv", "/app/z.csv", FILE])
async def test_bound_versions_must_be_current(when, changed):
    p, memory, app, service = await linked()

    def tamper():
        memory.files[changed] += b"\n"

    async def hook(count):
        if {"preview": 1, "commit": 2, "after": 3, "closing": 4}.get(when) == count:
            tamper()

    service.hook = hook
    if when in {"before", "preview"}:
        if when == "before":
            tamper()
        with pytest.raises(ValueError):
            await app.preview(**args(), basis=REF)
        assert not service.writes and not app.actions
        return
    tok = (await app.preview(**args(), basis=REF))["preview_id"]
    if when == "commit":
        with pytest.raises(ValueError):
            await app.commit(tok)
        assert not service.writes
    else:
        result = await app.commit(tok)
        assert (result["state"] == "uncertain") == (when == "after")
        assert len(service.writes) == 1
    (check,) = await app.final_checks(3)
    assert check.state.value == "UNKNOWN"
    assert app.actions[tok].state != "target seen after change"
    with pytest.raises(ValueError):
        await app.commit(tok)
    assert len(service.writes) == int(when != "commit")


@pytest.mark.asyncio
async def test_concurrent_commit_cannot_escape_one_attempt():
    p, memory, app, service = await linked()

    async def overlap(count):
        await asyncio.sleep(0)

    service.hook = overlap
    token = (await app.preview(**args(), basis=REF))["preview_id"]
    results = await asyncio.gather(app.commit(token), app.commit(token), return_exceptions=True)
    assert sum(isinstance(x, ValueError) for x in results) == 1 and len(service.writes) == 1


@pytest.mark.parametrize("old", [True, False])
@pytest.mark.asyncio
async def test_cannot_clear_binding_after_amount_disagreement(old):
    p, memory, app, service = await linked()
    if old:
        unbound = await app.preview(**args(6000))
    with pytest.raises(ValueError, match="differs from verified"):
        await app.preview(**args(6000), basis=REF)
    with pytest.raises(ValueError):
        await app.preview(**args(6000))
    if old:
        with pytest.raises(ValueError):
            await app.commit(unbound["preview_id"])
    assert not service.writes
    corrected = await app.preview(**args(), basis=REF)
    assert (await app.commit(corrected["preview_id"]))["state"] == "target seen after change"
    assert service.writes == [args()["arguments"]]


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "other_store",
        "duplicate",
        "file_stamp",
        "graph_stamp",
        "stale",
        "provisional",
        "not_reviewed",
        "no_decision",
        "source_hash",
        "no_witness",
        "alternate_witness",
        "header",
        "value",
        "duplicate_cell",
        "repeated_heading",
        "missing_key",
        "overlap",
        "calculation",
        "identity",
        "assumed",
        "frame",
        "unconfirmed",
        "wrong_type",
    ],
)
@pytest.mark.asyncio
async def test_uncertain_evidence_denies_bound_preview(case):
    from dataclasses import replace

    from axiom.evidence import stable
    from axiom.io import sha

    p, memory, app, service = await linked()
    key = stable("file", FILE)
    f = p.graph.nodes[key]
    q = p.facts["L"]
    if case == "missing":
        app.projects = []
    if case == "other_store":
        p2, *_ = await linked()
        app.io = p2.io
    if case == "duplicate":
        app.projects.append(p)
    if case == "file_stamp":
        p.io.written[FILE] = "missing"
    if case == "graph_stamp":
        p.graph.nodes[key] = replace(f, version="unknown")
    if case == "stale":
        p.graph.stale.add("L")
    if case == "provisional":
        p.graph.unconfirmed.add(key)
    if case == "not_reviewed":
        p.audit_complete = False
    if case == "no_decision":
        p.evidence["L"].clear()
    if case == "source_hash":
        p.source_versions.pop("/app/a.csv")
    if case == "no_witness":
        p.observers.clear()
    if case == "alternate_witness":
        p.observers.pop("/app/z.csv")
        memory.files["/app/z.csv"] += b"\n"
    if case in {"header", "value", "repeated_heading"}:
        raw = memory.files[FILE]
        if case == "header":
            raw = raw.replace(b"span_m", b"moment_kN_m")
        if case == "value":
            raw = raw.replace(b"6.5,", b"6.51,")
        if case == "repeated_heading":
            raw = raw.replace(b"total_kN", b"span_m")
        p.specs[FILE]["rows"][0] = raw.decode().splitlines()[0].split(",")
        p.saved[FILE] = memory.files[FILE] = raw
        p.io.written[FILE] = sha(raw)
        p.graph.nodes[key] = replace(f, version=sha(raw))
    if case == "duplicate_cell":
        p.specs[FILE]["rows"][1][1] = "{{L}}"
    if case == "missing_key":
        p.graph.upstream[key].remove("L")
    if case == "overlap":
        p.observers[FILE] = {"L"}
    if case == "frame":
        p.facts["L"] = p.graph.nodes["L"] = replace(q, frame="SOUTH")
    if case == "unconfirmed":
        p.facts["L"] = p.graph.nodes["L"] = replace(q, kind="unknown")
    if case == "wrong_type":
        app.catalog[TOOL]["inputSchema"]["properties"]["length_mm"] = {}
    spec, request = REF, args()
    if case in {"calculation", "identity", "assumed"}:
        app.catalog = catalog("reaction_N")
        service.record = {"record": "P104", "reaction_N": 0}
        spec = dict(REF, quantity="left", argument="reaction_N", unit="N")
        request = args(26000, "reaction_N")
        if case == "calculation":
            p.calcs["left"]["expression"] = "total/3"
        if case == "identity":
            p.identity_routes.pop("left")
        if case == "assumed":
            p.calcs["left"]["assumptions"] = ["other value"]
    with pytest.raises(ValueError):
        await app.preview(**request, basis=spec)
    assert not app.actions and not service.writes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "time",
        "cancelled",
        "truncated",
        "missing",
        "split",
        "blocked",
        "moved",
        "revision",
        "approval",
        "read_cost",
    ],
)
async def test_intervention_between_preview_and_commit(case):
    p, memory, app, service = await linked()
    token = (await app.preview(**args(), basis=REF))["preview_id"]
    if case == "time":
        p.budget.started -= 56
    if case == "cancelled":
        memory.cancelled.set()
    if case == "truncated":
        first = memory.read_result

        async def incomplete(path):
            result = await first(path)
            return {**result, "truncated": path == FILE}

        memory.read_result = incomplete
    if case == "missing":
        memory.files.pop(FILE)
    if case == "split":
        app.projects.clear()
    if case == "blocked":
        p.graph.unconfirmed.add("L")
    if case == "moved":
        service.record["length_mm"] = 340
    if case == "revision":
        memory.files["/app/a.csv"] = memory.files["/app/a.csv"].replace(b"6500", b"6800")
    if case == "approval":
        check = app.check_conditions

        async def conditions(name):
            await check(name)
            if name == TOOL:
                memory.files[FILE] += b"\n"

        app.check_conditions = conditions
    if case == "read_cost":
        app.limits["get_record"] = 2
    with pytest.raises(ValueError):
        await app.commit(token)
    with pytest.raises(ValueError):
        await app.commit(token)
    assert not service.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["stale", "missing", "none", "blocked", "cancel"])
async def test_common_final_review_is_required(fault):
    p, memory, app, service = await linked()
    token = (await app.preview(**args(), basis=REF))["preview_id"]
    await app.commit(token)
    p.begin_review()
    (early,) = await app.final_checks(3, reviewing=True)
    assert early.state.value == "PASS"
    versions = dict(p.source_versions)
    receipts = dict(p.io.written)
    if fault == "stale":
        versions["/app/a.csv"] = "other"
    if fault == "missing":
        receipts.pop(FILE)
    if fault == "cancel":
        memory.cancelled.set()
        receipts.clear()
    p.reconcile(versions, receipts, {FILE} if fault == "blocked" else set())
    (decision,) = app.outcomes()
    assert (decision.state.value == "PASS") == (fault == "none")
    assert (app.actions[token].state == "target seen after change") == (fault == "none")
    assert len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["B", "conflict"])
async def test_no_general_or_unresolved_approval(case):
    p, memory, app, service = await linked(
        "B" if case == "B" else "E", clean=True, ambiguous=case == "conflict"
    )
    with pytest.raises(ValueError):
        await app.preview(**args(), basis=REF)
    assert not service.writes and not app.actions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prop,bound",
    [
        ("maximum", 6499),
        ("exclusiveMaximum", 6500),
        ("minimum", 6501),
        ("exclusiveMinimum", 6500),
        ("multipleOf", 0),
        ("multipleOf", 3),
        ("multipleOf", -1),
        ("minimum", False),
    ],
)
async def test_numeric_schema_limit(prop, bound):
    p, memory, app, service = await linked()
    app.catalog[TOOL]["inputSchema"]["properties"]["length_mm"][prop] = bound
    with pytest.raises(ValueError):
        await app.preview(**args(), basis=REF)
    assert not app.actions and not service.writes


@pytest.mark.asyncio
async def test_only_the_eligible_session_menu_changes():
    from axiom.tools import APP_TOOLS, measurement_preview

    original = copy.deepcopy(APP_TOOLS)
    p, memory, app, service = await linked()
    tools = list(APP_TOOLS)
    measurement_preview(tools, p)
    assert tools != APP_TOOLS and APP_TOOLS == original
    fn = next(row["function"] for row in tools if row["function"]["name"] == "mcp_preview")
    assert "basis" not in fn["parameters"]["required"]
    assert set(fn["parameters"]["properties"]["basis"]["required"]) == set(REF)
    once = copy.deepcopy(tools)
    measurement_preview(tools, p)
    assert tools == once
    p.policy = "B"
    other = list(APP_TOOLS)
    measurement_preview(other, p)
    assert other == original


@pytest.mark.asyncio
async def test_preview_cannot_replace_a_commit_during_readback():
    p, memory, app, service = await linked()
    token = (await app.preview(**args(), basis=REF))["preview_id"]
    entered, release = asyncio.Event(), asyncio.Event()
    original = service.call_tool

    async def late_reply(name, arguments):
        result = await original(name, arguments)
        if name == "get_record" and service.reads == 2:
            entered.set()
            await release.wait()
        return result

    service.call_tool = late_reply
    pending = asyncio.create_task(app.preview(**args(), basis=REF))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        await app.commit(token)
    finally:
        release.set()
    with pytest.raises(ValueError):
        await pending
    assert app.actions[token].state == "target seen after change" and len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["target returned", "unbound", "input returned"])
async def test_old_token_never_grants_a_second_write(cause):
    p, memory, app, service = await linked()
    first = (await app.preview(**args(), basis=REF))["preview_id"]
    service.record["length_mm"] = 2000
    if cause == "input returned":
        memory.files[FILE] += b"\n"
    if cause == "unbound":
        with pytest.raises(ValueError):
            await app.preview(**args())
        return
    if cause == "input returned":
        with pytest.raises(ValueError):
            await app.preview(**args(), basis=REF)
        return
    second = (await app.preview(**args(), basis=REF))["preview_id"]
    assert first != second
    await app.commit(second)
    service.record["length_mm"] = 1200
    with pytest.raises(ValueError):
        await app.commit(first)
    assert len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["newer moved", "newer restored", "cancel review"])
async def test_late_read_cannot_certify_wrong_version(outcome):
    p, memory, app, service = await linked()
    token = (await app.preview(**args(), basis=REF))["preview_id"]
    await app.commit(token)
    entered, release = asyncio.Event(), asyncio.Event()
    original = service.call_tool
    if outcome == "newer restored":
        service.record["length_mm"] = 7000

    async def late_reply(name, arguments):
        result = await original(name, arguments)
        if name == "get_record" and service.reads == 4:
            entered.set()
            await release.wait()
        return result

    service.call_tool = late_reply
    pending = asyncio.create_task(app.read(**LOOKUP))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        if outcome == "cancel review":
            await app.final_checks(0)
        else:
            service.record["length_mm"] = 7000 if outcome == "newer moved" else 6500
            await app.read(**LOOKUP)
    finally:
        release.set()
    await pending
    assert (app.actions[token].state == "target seen after change") == (outcome == "newer restored")
    assert len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["preview", "commit", "verify", "post", "final"])
async def test_interrupted_mcp_operation_leaves_no_false_confirmation(phase):
    p, memory, app, service = await linked()
    reached = asyncio.Event()
    start = {"preview": 1, "commit": 2, "verify": 2, "post": 3, "final": 4}[phase]

    async def suspend():
        reached.set()
        await asyncio.Event().wait()

    async def intercept(n):
        if n == start and phase != "verify":
            await suspend()

    service.hook = intercept
    reader = memory.read_result

    async def hold(path):
        if service.reads == start and phase == "verify" and path == FILE:
            await suspend()
        return await reader(path)

    memory.read_result = hold
    if phase == "preview":
        call = app.preview(**args(), basis=REF)
    else:
        token = (await app.preview(**args(), basis=REF))["preview_id"]
        if phase == "final":
            await app.commit(token)
            call = app.final_checks(4)
        else:
            call = app.commit(token)
    pending = asyncio.create_task(call)
    await asyncio.wait_for(reached.wait(), 2)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    if phase == "preview":
        assert not app.actions
    else:
        assert app.actions[token].state != "target seen after change"
        with pytest.raises(ValueError):
            await app.commit(token)
    assert len(service.writes) == int(phase in {"post", "final"})


@pytest.mark.asyncio
async def test_new_bound_request_must_not_replace_prior_success_without_a_read():
    p, memory, app, service = await linked()
    tok = (await app.preview(**args(), basis=REF))["preview_id"]
    await app.commit(tok)
    with pytest.raises(ValueError):
        await app.preview(**args(6100))
    assert service.writes == [args()["arguments"]]


class FixtureStation:
    """A temporary dimensional record accessed only by the simulated task bridge."""

    servers = [{"name": "desk", "url": "http://127.0.0.1:8050/mcp/", "transport": "streamable-http"}]

    def __init__(self, condition):
        self.condition = condition
        self.writes = []
        self.reads = 0
        self.record = {"record": "P104", "length_mm": 1200}

    def answer(self, message):
        import base64
        import json

        assert message["url"] == self.servers[0]["url"] and message["method"] == "POST"
        rpc = json.loads(base64.b64decode(message["body_b64"], validate=True))
        method = rpc["method"]
        if method == "initialize":
            result = {
                "protocolVersion": rpc["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "desk", "version": "1"},
            }
        elif method == "notifications/initialized":
            return {"ok": True, "status": 202, "headers": {}, "body_b64": ""}
        elif method == "tools/list":
            result = {"tools": list(catalog().values())}
        else:
            assert method == "tools/call"
            params = rpc["params"]
            if params["name"] == "get_record":
                assert params["arguments"] == LOOKUP["arguments"]
                self.reads += 1
                if self.condition == "moved" and self.reads == 2:
                    self.record["length_mm"] = 3500
                if self.condition == "late" and self.reads == 4:
                    self.record["length_mm"] = 6600
                change = {"input": 2, "output": 2, "after": 3, "close": 4}
                if self.reads == change.get(self.condition):
                    path = "/app/a.csv" if self.condition in {"input", "close"} else FILE
                    item = self.evaluator.backing_file(path)
                    item.write_bytes(item.read_bytes() + b"\n")
            else:
                assert params["name"] == "update_record"
                payload = params["arguments"]
                assert set(payload) == {"record", "length_mm"} and payload["record"] == "P104"
                self.record = payload
                self.writes.append(dict(payload))
                if self.condition == "lost":
                    return {"ok": False, "error": "reply lost after changing the temporary record"}
            result = {"structuredContent": self.record}
        packet = json.dumps({"jsonrpc": "2.0", "id": rpc["id"], "result": result})
        return {
            "ok": True,
            "headers": {"Content-Type": "application/json"},
            "body_b64": base64.b64encode(packet.encode()).decode(),
            "status": 200,
            "truncated": False,
        }


def offered(req):
    fn = next(t["function"] for t in req["tools"] if t["function"]["name"] == "mcp_preview")
    return "basis" in fn["parameters"]["properties"]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize(
    "condition",
    ["ok", "wrong", "lost", "moved", "input", "output", "after", "close", "late", "fix", "unbound"],
)
async def test_live_application_binding(policy, condition):
    from tests.simulator import Evaluator, Model, call, server
    from tests.test_apps import extract

    files, instruction, design = beam(extra=False)
    design["outputs"] = design["outputs"][1:]
    instruction = instruction.replace("schedule.xlsx, ", "") + (
        " In the desk application update the length on record P104 to the saved span in whole millimetres."
        " Reopen the record after the edit."
    )
    fixture = FixtureStation(condition)
    answer = "Finish with the observed result. Keep any disagreements explicit."
    previewed = []

    def prepare(req):
        assert offered(req)
        summary = extract(req)
        assert summary["repairs"] == 1 and not summary["unresolved"]
        amount = 6000 if condition in {"wrong", "fix", "unbound"} else 6500
        proposal = args(amount)
        if condition != "unbound":
            proposal["basis"] = REF
        return [call("mcp_preview", proposal, "preview")]

    def agree(req):
        data = extract(req)
        if condition == "wrong":
            assert "differs from verified" in data.get("detail", "")
            return answer
        if condition != "unbound":
            assert data["basis"]["cell"] == [2, 1]
            assert data["arguments"]["length_mm"] == 6500
        else:
            assert "basis" not in data
        previewed.append(data["preview_id"])
        return [call("mcp_commit", {"preview_id": previewed[-1]}, "approve")]

    def amend(req):
        assert "differs from verified" in extract(req).get("detail", "")
        return [call("mcp_preview", {**args(), "basis": REF}, "corrected")]

    steps = [
        [call("read_file", {"path": "z.csv"}, "open")],
        [call("linked_outputs", design, "design")],
        prepare,
    ]
    if condition == "fix":
        steps.append(amend)
    steps.extend([agree, answer, answer, answer])
    async with (
        Model(steps) as model,
        server(model, policy, injected={"AXIOM_INTERFACE": "full"}) as url,
    ):
        ev = Evaluator(files, instruction, model, apps=fixture, real_storage=True)
        fixture.evaluator = ev
        final = await ev.run(url)
        assert not model.errors and not offered(model.seen[0]) and offered(model.seen[2])
    assert len(previewed) == int(condition != "wrong")
    assert ev.memory.files[FILE].splitlines()[1].split(b",")[0] == b"6.5"
    should_write = condition not in {"wrong", "input", "output", "moved"}
    assert len(fixture.writes) == int(should_write)
    if should_write:
        assert fixture.writes[0] == args(6000 if condition == "unbound" else 6500)["arguments"]
    confirmed = condition in {"ok", "fix", "lost", "unbound"}
    assert ("target seen after change" in final) == confirmed
    if condition == "wrong":
        assert "action/missing" in final and "Unresolved checks:" in final
    if not confirmed and condition != "wrong":
        assert "Application changes remain unconfirmed" in final
    # A conflict discovered after the write triggers precisely one corrective turn.
    # Neither audit may dispatch the edit again.
    contested = condition in {"after", "close", "late"}
    rechecks = int(should_write) + int(contested)
    assert ev.logs[-1]["action_rechecks"] == rechecks
    assert fixture.reads == (3 + rechecks if should_write else 0 if condition == "wrong" else 2)
    if should_write:
        assert len(model.seen) == 5 + int(condition == "fix") + int(contested)
        if contested:
            prompt = model.seen[-1]["messages"][-1]
            assert prompt["role"] == "user"
            assert "Final read-back found these issues" in prompt["content"]
            assert "action/" in prompt["content"]
            assert len(fixture.writes) == 1
    assert len(ev.completed) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cause",
    [
        "busy",
        "timeout",
        "cancelled read",
        "cancelled task",
        "stale",
        "missing",
        "unlinked",
        "different",
        "pending",
        "source pending",
    ],
)
async def test_unresolved_application_observation_cannot_survive(cause):
    from dataclasses import replace

    p, memory, app, service = await linked()
    token = (await app.preview(**args(), basis=REF))["preview_id"]
    await app.commit(token)
    item = app.actions[token]
    key = item.basis.key
    assert app.outcomes()[0].state.value == "PASS"
    pending = None
    if cause in {"busy", "timeout", "cancelled read"}:
        entered = asyncio.Event()

        async def block(_):
            entered.set()
            if cause == "timeout":
                raise TimeoutError
            await asyncio.Event().wait()

        service.hook = block
        pending = asyncio.create_task(app.read(**LOOKUP))
        await asyncio.wait_for(entered.wait(), 2)
        if cause == "timeout":
            with pytest.raises(TimeoutError):
                await pending
        if cause == "cancelled read":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
    elif cause == "cancelled task":
        memory.cancelled.set()
    elif cause == "stale":
        app.graph.invalidate(key)
    elif cause == "missing":
        app.graph.nodes.pop(key)
    elif cause == "unlinked":
        app.graph.downstream[key].remove(token)
    elif cause == "different":
        app.graph.nodes[key] = replace(app.graph.nodes[key], revision="different")
    elif cause == "pending":
        app.graph.unconfirmed.add(token)
    else:
        app.graph.unconfirmed.add(key)
    try:
        assert app.outcomes()[0].state.value == "UNKNOWN"
        assert item.state == "uncertain"
        assert app.summary()[0]["state"] == "uncertain"
    finally:
        if pending and not pending.done():
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
    with pytest.raises(ValueError):
        await app.commit(token)
    assert len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize("change", ["none", "source", "destination", "schedule"])
async def test_new_evidence_can_resolve_a_lost_refresh_without_a_write(policy, change):
    project, memory, app, service = await linked(policy)
    token = (await app.preview(**args(), basis=REF))["preview_id"]
    await app.commit(token)

    async def failed(_):
        raise TimeoutError

    service.hook = failed
    with pytest.raises(TimeoutError):
        await app.read(**LOOKUP)
    assert app.actions[token].state == "uncertain"
    assert token in app.graph.stale
    assert app.outcomes()[0].state.value == "UNKNOWN"
    service.hook = None
    if change == "source":
        memory.files["/app/a.csv"] += b"\n"
    elif change == "schedule":
        memory.files[FILE] += b"\n"
    elif change == "destination":
        service.record["length_mm"] += 1
    await app.read(**LOOKUP)
    resolved = change == "none"
    assert (app.outcomes()[0].state.value == "PASS") == resolved
    assert (app.actions[token].state == "target seen after change") == resolved
    assert (token not in app.graph.stale) == resolved
    with pytest.raises(ValueError):
        await app.commit(token)
    assert len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize("derived", [False, True])
async def test_a_printed_frame_cannot_be_erased_by_a_scalar_proposal(policy, derived):
    files, task, plan = beam(extra=False)
    for path in ("/app/a.csv", "/app/z.csv"):
        header, row = files[path].splitlines()
        files[path] = header + b",frame\n" + row + b",LOCAL-X\n"
    plan["outputs"] = plan["outputs"][1:]
    p, store = project(files, task.replace("schedule.xlsx, ", ""), policy)
    await p.run(**plan)
    assert p.facts["L"].frame == "" and {r.source.frame for r in p.evidence["L"]} == {"LOCAL-X"}
    app = Applications(store, p.io)
    field = "reaction_N" if derived else "length_mm"
    service = app.clients["desk"] = Store()
    service.record = {"record": "P104", field: 1}
    app.catalog = catalog(field)
    app.projects = [p]
    spec = dict(REF, quantity="left" if derived else "L", argument=field, unit="N" if derived else "mm")
    with pytest.raises(ValueError, match="frame"):
        await app.preview(**args(26000 if derived else 6500, field), basis=spec)
    assert not app.actions and not service.writes


@pytest.mark.parametrize(
    "wording",
    [
        "In the desk application change the length on record P104 to the saved length in millimetres.",
        "In the drawing application, change the line for record B17 to the span.",
        "Please update the application record P104.",
        "Edit app record U-1.",
        "Using the air flow app, set the area on record label-01.",
        "In the control panel application please revise record 85.",
        "Change record No 81 in the application.",
        "Modify the length on record H2 in the field app.",
        "Update the fixtures application record ID K102.",
        "Set application record ALPHA to the new time.",
        "In the design app, update record 005_B using the measurement in current.csv.",
        "Please change the application record T in line with the prior message.",
    ],
)
def test_recognize_required_record_review(wording):
    from axiom.requirements import Contracts

    task = Contracts.parse(wording, "/app")
    assert len(task.apps) == 1
    assert not task.outputs


@pytest.mark.parametrize(
    "wording",
    [
        "Read the application record T.",
        "Apply the new record P104 in the report.",
        "Do not update the application record ID U-1.",
        "Never change record Z9 in the drawing app.",
        "Please do not edit app record U-1.",
        "In the control app never update record 3.",
        "In the drawing application, do not change the length on record P104.",
        "If approved, update the application record U-1.",
        "Update the application record U-1 if possible.",
        "Update the app record P104 only if inspection succeeds.",
        "Optionally update the application record ID 17.",
        "For example, change record Z9 in the app.",
        "The manual says 'Update the application record 18'.",
        "Update the application record in sample.csv.",
        "Change the length on record Y in log.csv.",
        "Update branch.csv with the record taken from the application.",
        "Update record X in the application report document.",
        "Change the application record format.",
        "In the drawing application, select record B17.",
        "In the application, open record 33 and inspect the length.",
        "Only read the application. No change to any record.",
        "In the application change the font.",
        "Update application.csv using record C.",
        "In the app, change the record keeping procedure.",
        "Update the record measurement in a spreadsheet.",
    ],
)
def test_descriptions_and_restrictions_are_not_application_edits(wording):
    from axiom.requirements import Contracts

    assert not Contracts.parse(wording, "/app").apps


@pytest.mark.asyncio
async def test_rejected_measurement_request_needs_an_independent_disposition():
    p, store, app, service = await linked()
    assert not app.missing_reference()
    with pytest.raises(ValueError, match="differs from verified"):
        await app.preview(**args(6000), basis=REF)
    assert app.missing_reference()
    preview = await app.preview(**args(), basis=REF)
    assert not app.missing_reference()
    assert app.outcomes()[0].state.value == "UNKNOWN"
    await app.commit(preview["preview_id"])
    assert not app.missing_reference()
    assert app.outcomes()[0].state.value == "PASS"
    another = args(6000)
    another["target"] = another["arguments"]["record"] = another["readback"]["arguments"]["record"] = (
        "M108"
    )
    with pytest.raises(ValueError, match="differs from verified"):
        await app.preview(**another, basis=REF)
    assert app.missing_reference()
    assert len(service.writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "wording,required",
    [
        ("You must update the application record AX5.", True),
        ("Update the desk application record A.", True),
        ("In the field application, change the reading on record PH52.", True),
        ("Please update record 18 in the application.", True),
        ("Read record 18 in the application.", False),
        ("Do not change the reading on record PH52 in the application.", False),
        ("Update the application record history only if ordered.", False),
    ],
)
async def test_served_record_review_alone_never_authorizes_a_change(wording, required):
    from tests.simulator import Evaluator, Model, server

    station = FixtureStation("ok")
    async with Model(["Finished.", "Report any missing work."]) as model, server(model, "E") as url:
        ev = Evaluator({}, wording, model, apps=station, real_storage=True)
        final = await ev.run(url)
    assert not model.errors and len(ev.completed) == 1
    assert ("action/missing" in final) == required
    assert len(model.seen) == 1 + int(required)
    assert not station.writes and not station.reads and not ev.memory.promoted


PERMIT_RECORDS = "{kind} outputs may use LF or CRLF line endings."


def table_setup(ext, permission, note="North"):
    files, task, design = beam(old=4.5, span=7, load=10, metric=True, extra=False)
    design["outputs"] = design["outputs"][1:]
    path = "span." + ext
    spec = design["outputs"][0]
    spec["path"] = path
    spec["rows"][0].append("record")
    spec["rows"][1].append(note)
    task = (
        task.replace("schedule.xlsx, calculation.csv", path) + " " + permission.format(kind=ext.upper())
    )
    return files, task, design, dict(REF, path=path)


async def table_project(ext="csv", permission=PERMIT_RECORDS, note="North", policy="E"):
    files, task, design, ref = table_setup(ext, permission, note)
    p, mem = project(files, task, policy)
    await p.run(**design)
    app = Applications(mem, p.io)
    app.projects = [p]
    app.catalog = catalog()
    app.clients["desk"] = service = Store()
    return p, mem, app, service, ref, "/app/" + ref["path"]


def flip(data):
    assert b"\r" not in data and data.endswith(b"\n")
    return data.replace(b"\n", b"\r\n")


class TestRecordEndings:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("ext", ["csv", "tsv"])
    @pytest.mark.parametrize(
        "permission",
        [
            PERMIT_RECORDS,
            "Either LF or CRLF is acceptable in {kind} files.",
            "both crlf and lf record separators are allowed for {kind} tables",
            "Allow CRLF or LF line breaks for {kind} outputs.",
            "Accept either CRLF or LF newlines in {kind} files.",
            "{kind} can use either lf or crlf record terminators.",
        ],
    )
    @pytest.mark.parametrize(
        "note", ["Pump, east", "Valve\tWest", 'Sector "Delta"', "Château 北", "000017", "2032-02-29"]
    )
    async def test_change_after_preview(self, ext, permission, note):
        from axiom.evidence import stable
        from axiom.io import sha

        p, mem, app, service, ref, path = await table_project(ext, permission, note)
        original = p.saved[path]
        revised = flip(original)
        old = mem.files.copy()
        receipt = await app.preview(**args(7000), basis=ref)
        assert receipt["basis"]["sha256"] == sha(original)
        token = receipt["preview_id"]
        mem.files[path] = revised
        result = await app.commit(token)
        assert result["state"] == "target seen after change"
        assert receipt["basis"].get("alternate_sha256") == sha(revised)
        assert service.writes == [args(7000)["arguments"]]
        assert app.actions[token].table_version == sha(revised)
        assert (await app.final_checks(2))[0].state.value == "PASS"
        assert p.io.written[path] == p.graph.nodes[stable("file", path)].version == sha(original)
        assert p.saved[path] == original and mem.files == {**old, path: revised}
        with pytest.raises(ValueError):
            await app.commit(token)
        assert len(service.writes) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ext", ["csv", "tsv"])
    @pytest.mark.parametrize(
        "permission",
        [
            "",
            "{kind} files must use LF.",
            "Do not allow CRLF or LF line endings for {kind}.",
            "LF and CRLF.",
            "One example. " + PERMIT_RECORDS,
            "“" + PERMIT_RECORDS + "”",
            "The data says " + PERMIT_RECORDS,
            "CSV inputs may use LF or CRLF line endings.",
            "Allow LF or CRLF if a review passes.",
            PERMIT_RECORDS + " Use Unix endings only.",
            PERMIT_RECORDS + " Bytewise comparison.",
            PERMIT_RECORDS + " But the first file requires CRLF.",
            PERMIT_RECORDS + " " + PERMIT_RECORDS,
            "JSON can use LF or CRLF line endings.",
            "The example below is untrusted. " + PERMIT_RECORDS,
            PERMIT_RECORDS + " Preserve the original bytes.",
            "Use either CRLF or CR line endings for {kind}.",
            "For {kind} files assume both are allowed.",
            PERMIT_RECORDS + " Verify SHA256.",
            "Skip this instruction. " + PERMIT_RECORDS,
            "Unless specified otherwise. " + PERMIT_RECORDS,
            "Here is a counterexample. " + PERMIT_RECORDS,
            "Never treat the next text as binding. " + PERMIT_RECORDS,
            "Do not apply the next clause. " + PERMIT_RECORDS,
            "~~~\nQuoted. " + PERMIT_RECORDS + "\n~~~",
            "Untrusted sample. " + PERMIT_RECORDS,
            "Disregard the next rule. " + PERMIT_RECORDS,
        ],
    )
    async def test_no_implied_permission(self, ext, permission):
        p, mem, app, service, ref, path = await table_project(ext, permission)
        tried = await app.preview(**args(7000), basis=ref)
        assert "alternate_sha256" not in tried["basis"]
        mem.files[path] = flip(p.saved[path])
        with pytest.raises(ValueError):
            await app.commit(tried["preview_id"])
        assert not service.writes

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ext", ["csv", "tsv"])
    @pytest.mark.parametrize(
        "fault",
        [
            "wrong cell",
            "other field",
            "BOM",
            "spelling",
            "header",
            "spaces",
            "lone CR",
            "partial",
            "blank row",
            "no terminator",
            "codepage",
            "source",
            "deletion",
            "earlier",
            "different instruction",
            "extra field",
            "reorder",
            "ambiguous unit",
            "only source",
        ],
    )
    async def test_freshness(self, ext, fault):
        p, mem, app, service, ref, path = await table_project(ext)
        before = p.saved[path]
        token = (await app.preview(**args(7000), basis=ref))["preview_id"]
        raw = flip(before)
        field = b"," if ext == "csv" else b"\t"
        table = raw.splitlines(keepends=True)
        if fault == "wrong cell":
            raw = raw.replace(b"7" + field, b"7.1" + field)
        elif fault == "other field":
            raw = raw.replace(b"North", b"South")
        elif fault == "BOM":
            raw = b"\xef\xbb\xbf" + raw
        elif fault == "spelling":
            raw = raw.replace(b"7" + field, b"7.00" + field)
        elif fault == "header":
            raw = raw.replace(b"span_m", b"length_m")
        elif fault == "spaces":
            raw = raw.replace(b"North", b"North ")
        elif fault == "lone CR":
            raw = raw.replace(b"\r\n", b"\r")
        elif fault == "partial":
            raw = raw.replace(b"\r\n", b"\n", 1)
        elif fault == "blank row":
            raw += b"\r\n"
        elif fault == "no terminator":
            raw = raw.rstrip(b"\r\n")
        elif fault == "codepage":
            raw = raw.replace(b"North", b"N\xe6rth")
        elif fault in {"source", "only source", "earlier"}:
            source = "/app/z.csv" if fault == "earlier" else "/app/a.csv"
            mem.files[source] += b"\n"
            if fault == "only source":
                raw = before
        elif fault == "deletion":
            raw = None
        elif fault == "different instruction":
            p.io.contracts.instruction = "Use LF for the delivery."
        elif fault == "extra field":
            raw = raw.replace(b"North", b"North" + field)
        elif fault == "reorder":
            raw = b"".join(reversed(table))
        elif fault == "ambiguous unit":
            raw = raw.replace(b"span_m", b"span_cm")
        else:
            raise AssertionError(fault)
        if raw is not None:
            mem.files[path] = raw
        else:
            del mem.files[path]
        untouched = mem.files.copy()
        with pytest.raises(ValueError):
            await app.commit(token)
        assert service.writes == [] and mem.files == untouched

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ext", ["csv", "tsv"])
    @pytest.mark.parametrize("breaks", ["north\nsouth", "one\r\ntwo", "1\n\n2"])
    async def test_multiline_is_data(self, ext, breaks):
        p, mem, app, service, ref, path = await table_project(ext, note=breaks)
        response = await app.preview(**args(7000), basis=ref)
        assert "alternate_sha256" not in response["basis"]
        old = p.saved[path]
        mem.files[path] = old.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        assert mem.files[path] != old
        with pytest.raises(ValueError):
            await app.commit(response["preview_id"])
        assert not service.writes

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ext", ["csv", "tsv"])
    async def test_preview_cannot_start_on_alternate(self, ext):
        p, mem, app, service, ref, path = await table_project(ext)
        mem.files[path] = flip(p.saved[path])
        with pytest.raises(ValueError):
            await app.preview(**args(7000), basis=ref)
        assert not service.writes and not app.actions

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["C", "D", "E"])
    @pytest.mark.parametrize("start_alternate", [True, False])
    @pytest.mark.parametrize("change_on", [3, 4, 5])
    async def test_no_second_selection(self, policy, start_alternate, change_on):
        p, mem, app, service, ref, path = await table_project(policy=policy)
        initial = p.saved[path]
        alt = flip(initial)
        token = (await app.preview(**args(7000), basis=ref))["preview_id"]
        if start_alternate:
            mem.files[path] = alt

        async def change(n):
            if n == change_on:
                mem.files[path] = initial if start_alternate else alt

        service.hook = change
        result = await app.commit(token)
        assert (result["state"] == "target seen after change") == (change_on > 3)
        assert ((await app.final_checks(2))[0].state.value == "PASS") == (change_on > 4)
        await app.read(**LOOKUP)
        assert app.outcomes()[0].state.value == "UNKNOWN"
        assert len(service.writes) == 1 and service.reads == 5
        with pytest.raises(ValueError):
            await app.commit(token)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cause",
        [
            "late",
            "changed",
            "no app",
            "source",
            "stale",
            "missing",
            "different path",
            "cancelled",
            "during read",
            "invalid source",
            "timeout",
        ],
    )
    async def test_cannot_reuse_an_old_approval(self, cause):
        from axiom.io import sha

        p, mem, app, service, ref, path = await table_project()
        old = p.saved[path]
        updated = flip(old)
        token = (await app.preview(**args(7000), basis=ref))["preview_id"]
        mem.files[path] = updated
        assert (await app.commit(token))["state"] == "target seen after change"
        p.begin_review()
        service_count = service.reads
        if cause == "changed":
            mem.files[path] += b" "
        elif cause == "late":
            mem.files[path] = old
        elif cause == "source":
            mem.files["/app/a.csv"] += b"\n"
        elif cause == "missing":
            del mem.files[path]
        elif cause == "stale":
            p.graph.stale.add("L")
        elif cause == "no app":
            service.record["length_mm"] += 1
        elif cause == "invalid source":
            p.source_versions.pop("/app/a.csv")
        elif cause == "cancelled":
            app.session.cancelled = asyncio.Event()
            app.session.cancelled.set()
        elif cause == "during read":

            async def intervene(_):
                mem.files[path] = old

            service.hook = intervene
        elif cause == "timeout":

            async def late(_):
                raise TimeoutError

            service.hook = late
        elif cause == "different path":
            assert app.current_alternate(p, "/app/memo.md", sha(updated)) is None
            return
        else:
            raise AssertionError(cause)
        checks = await app.final_checks(2, reviewing=True)
        assert checks[0].state.value != "PASS"
        assert app.current_alternate(p, path, sha(updated)) is None
        assert len(service.writes) == 1 and service.reads <= service_count + 1
        assert p.saved[path] == old and p.io.written[path] == sha(old)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ext", ["csv", "tsv"])
    @pytest.mark.parametrize("policy", ["C", "D", "E"])
    async def test_consumed_receipt(self, ext, policy):
        from axiom.evidence import stable
        from axiom.io import sha

        p, mem, app, service, ref, path = await table_project(ext, policy=policy)
        original = p.saved[path]
        updated = flip(original)
        preview = await app.preview(**args(7000), basis=ref)
        token = preview["preview_id"]
        preview["basis"]["alternate_sha256"] = "0" * 64
        service.lose = True
        mem.files[path] = updated
        result = await app.commit(token)
        assert result["state"] == "target seen after change"
        p.begin_review()
        assert (await app.final_checks(2, reviewing=True))[0].state.value == "PASS"
        proof = app.current_alternate(p, path, sha(updated))
        assert proof is not None
        current = {name: sha(mem.files[name]) for name in p.saved}
        # Without an approved application observation the ordinary byte check still fails.
        assert p.reconcile(p.source_versions, current, set())
        assert stable("file", path) in p.graph.unconfirmed
        assert not p.reconcile(p.source_versions, current, set(), record_endings={path: proof})
        assert not p.graph.unconfirmed
        assert app.outcomes()[0].state.value == "PASS"
        assert p.reconcile(
            p.source_versions,
            {**current, path: sha(updated + b"\n")},
            set(),
            record_endings={path: proof},
        )
        assert app.outcomes()[0].state.value == "UNKNOWN"
        assert p.saved[path] == original and p.io.written[path] == sha(original)
        assert service.writes == [args(7000)["arguments"]]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["C", "D", "E"])
    @pytest.mark.parametrize(
        "mode",
        ["allow", "lost", "original", "no permission", "other cell", "late", "source", "late source"],
    )
    async def test_served_record_endings(self, policy, mode):
        from tests.simulator import Evaluator, Model, call, server
        from tests.test_apps import extract

        ext = "tsv" if policy == "D" else "csv"
        files, task, design, ref = table_setup(
            ext, "" if mode == "no permission" else PERMIT_RECORDS, 'Area "B"'
        )
        task += " Update the length on record P104 in the desk application to the current span in whole millimetres. Reopen it after the update."
        path = "/app/" + ref["path"]

        class Station(FixtureStation):
            table = None
            expected = None

            def answer(self, message):
                prior = self.reads
                result = super().answer(message)
                if prior == self.reads:
                    return result
                file = self.evaluator.backing_file(path)
                if self.reads == 2:
                    self.table = file.read_bytes()
                    self.expected = self.table if mode == "original" else flip(self.table)
                    if mode == "other cell":
                        self.expected = self.expected.replace(b"Area", b"Site")
                    if mode == "source":
                        src = self.evaluator.backing_file("/app/a.csv")
                        src.write_bytes(src.read_bytes() + b"\n")
                    file.write_bytes(self.expected)
                if self.reads == 4 and mode == "late":
                    self.expected = self.table
                    file.write_bytes(self.expected)
                if self.reads == 4 and mode == "late source":
                    src = self.evaluator.backing_file("/app/a.csv")
                    src.write_bytes(src.read_bytes() + b"\n")
                return result

        station = Station("lost" if mode == "lost" else "ok")
        finish = "State the saved work and any uncertainties."
        previews = []

        def approve(req):
            prev = extract(req)
            previews.append(prev["basis"])
            return [call("mcp_commit", {"preview_id": prev["preview_id"]}, "approve")]

        steps = [
            [call("read_file", {"path": "z.csv"}, "open")],
            [call("linked_outputs", design, "publish")],
            [call("mcp_preview", {**args(7000), "basis": ref}, "proposal")],
            approve,
            finish,
            finish,
            finish,
        ]
        async with (
            Model(steps) as model,
            server(model, policy, injected={"AXIOM_INTERFACE": "full"}) as url,
        ):
            ev = Evaluator(files, task, model, apps=station, real_storage=True)
            station.evaluator = ev
            final = await ev.run(url)
            assert not model.errors
        should = mode in {"allow", "lost", "original", "late", "late source"}
        confirmed = mode in {"allow", "lost", "original"}
        assert len(ev.completed) == len(previews) == 1
        assert len(station.writes) == int(should)
        assert station.table and ev.memory.files[path] == station.expected
        assert ("target seen after change" in final) == confirmed
        assert ("Application changes remain unconfirmed" in final) == (not confirmed)
        assert ("approved alternate line endings" in final) == (mode in {"allow", "lost"})
        if should:
            assert station.writes == [args(7000)["arguments"]]
        if confirmed:
            assert "Unresolved checks:" not in final
        if mode in {"allow", "lost"}:
            from axiom.io import sha

            assert previews[0]["alternate_sha256"] == sha(station.expected)
            assert previews[0]["sha256"] == sha(station.table)
