"""One task bridge for the combined engineering changes. Authored temporary files only."""

from dataclasses import replace
from decimal import Decimal

import pytest

from axiom import envelopes, workbook_template
from axiom.checks.envelope_geometry import inspect
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_apps import extract
from tests.test_dc_limit import WIRE, circuit, document
from tests.test_linked_action import FixtureStation, args, offered
from tests.test_linked_geometry import AREA, IFC, PLAN, RISE, known
from tests.test_linked_package import (
    AFFECTED,
    ALL,
    BOOK,
    CURRENT,
    MEMO,
    PAPER,
    REFERENCE,
    proposal,
)
from tests.test_printed_report import read as read_pdf
from tests.test_workbook_template import read as read_book

REF = dict(path="floor.csv", quantity="run", argument="length_mm", unit="mm")
BASE = "/app/base.csv"


def assignment(mode):
    files, task, body = proposal(gate=mode == "conflict", conflict=mode == "conflict")
    if mode != "framed":
        for path in (CURRENT, BASE):
            files[path] = files[path].replace(b",SITE-2\n", b",\n")
    spec = next(o for o in body["outputs"] if o["path"] == "floor.csv")
    spec["rows"] = [["area_m2", "length_m"], ["{{floor_space}}", "{{run}}"]]
    task += (
        " Include the scalar length in m in the second column of floor.csv."
        " In the desk application change the length on record P104 to that verified saved length in whole millimetres."
        " Check the record before and after the edit. Do not make the edit on a conflict."
    )
    if mode == "circuit":
        task += " Separately write branch.csv and check it by the stated two-wire DC method and project limit."
    return files, task, body


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ok", "framed", "circuit", "conflict"])
@pytest.mark.parametrize("arm", ["C", "D", "E"])
async def test_preflight_mixed_assignment(mode, arm):
    files, task, body = assignment(mode)
    p, m = project(files, task, arm)
    p.plan(**body)
    assert set(p.specs) == ALL
    assert set(p.graph.outputs("run")) == AFFECTED and p.io.contracts.apps
    if mode == "circuit":
        assert "/app/" + WIRE in p.io.contracts.outputs
    if mode == "conflict":
        with pytest.raises(ValueError, match="conflicting|unresolved"):
            await p.first_save()
    else:
        # The workbook is also primary evidence. A frame-only read is
        # incomplete until first_save's template binding has been performed.
        with pytest.raises(ValueError, match="incomplete geometry evidence"):
            await p.frame_guard()
        await workbook_template.bind(p)
        assert {BASE, CURRENT} <= (await p.frame_guard()).keys()
    assert m.files == files and not m.promoted


def check_files(files, length):
    area = 2 * length
    allowance = area * 1.125
    assert files[AREA] == f"area_m2,length_m\n{area},{length}\n".encode()
    assert files[MEMO] == f"M-31\nMeasured {area} m2\nIncluding allowance {allowance:g} m2\n".encode()
    assert files[RISE] == b"1700 mm\n" and files[REFERENCE] == b"7 m\n"
    assert read_book(files[BOOK], extra=("Basis",)) == (length, 2, area, allowance)
    assert read_book(files[BOOK], False, ("Basis",))[-2:] == ("=$C$5*C6", "=C8*(1+0.125)")
    text = read_pdf(files[PAPER])
    assert f"Measured {area} With allowance {allowance:g}" in text
    for path in (PLAN, IFC):
        box = replace(known(path)[0], dx=length, dy=2)
        envelopes.confirm(path, (box,), inspect(path, files[path]))


class Handoff(FixtureStation):
    def __init__(self, mode):
        super().__init__("lost" if mode == "lost" else "ok")
        self.when = {"changed": 2, "closing": 4}.get(mode)
        self.edited = None

    def answer(self, message):
        reply = super().answer(message)
        if self.when == self.reads and self.edited is None:
            file = self.evaluator.backing_file(CURRENT)
            before = file.read_bytes()
            self.edited = before.replace(b"g,5,m,", b"g,5.25,m,")
            assert self.edited != before
            file.write_bytes(self.edited)
        return reply


def steps(mode, plan):
    answer = "Report only the observed outcomes and preserve uncertainty."

    def prepare(req):
        assert offered(req)
        table = extract(req)
        assert table["row_numbers"] == [1, 2] and table["sample"][0] == ["area_m2", "length_m"]
        value = int(Decimal(table["sample"][1][1]) * 1000)
        attempt = args(value + (100 if mode == "wrong" else 0))
        attempt["basis"] = REF
        return [call("mcp_preview", attempt, "propose")]

    def approve(req):
        preview = extract(req)
        if mode in {"framed", "wrong"}:
            why = "frame" if mode == "framed" else "differs from verified"
            assert why in preview.get("detail", "") and not preview.get("preview_id")
            return answer
        assert preview["basis"]["cell"] == [2, 2]
        return [call("mcp_commit", {"preview_id": preview["preview_id"]}, "approve")]

    script = []
    if mode == "circuit":
        raw, opts = document({"R5": circuit()})
        bad, _ = document({"R5": circuit("4.000001")})
        script.extend(
            [
                [call("write_file", dict(path=WIRE, content=raw.decode()), "table")],
                [call("check_table", dict(path=WIRE, **opts), "bounds")],
                [call("write_file", dict(path=WIRE, content=bad.decode()), "try-change")],
            ]
        )
    script.append([call("linked_outputs", plan, "files")])
    if mode != "conflict":
        script.extend([[call("read_file", {"path": "floor.csv"}, "saved")], prepare, approve])
    return script + [answer] * 4


@pytest.mark.parametrize(
    "arm,mode",
    [
        ("C", "ok"),
        ("D", "ok"),
        ("E", "ok"),
        ("E", "lost"),
        ("E", "wrong"),
        ("E", "framed"),
        ("E", "changed"),
        ("E", "closing"),
        ("E", "conflict"),
        ("E", "circuit"),
    ],
)
@pytest.mark.asyncio
async def test_served_package_and_application(arm, mode):
    inputs, instruction, proposal = assignment(mode)
    station = Handoff(mode)
    async with (
        Model(steps(mode, proposal)) as model,
        server(model, arm, injected={"AXIOM_INTERFACE": "full"}) as url,
    ):
        ev = Evaluator(inputs, instruction, model, apps=station, real_storage=True)
        station.evaluator = ev
        result = await ev.run(url)
    assert not model.errors and len(ev.completed) == 1 and result
    assert not offered(model.seen[0])
    files = ev.memory.files
    should_write = mode in {"ok", "lost", "closing", "circuit"}
    assert station.writes == ([{"record": "P104", "length_mm": 5000}] if should_write else [])
    assert ("target seen after change" in result) == (should_write and mode != "closing")
    if mode in {"changed", "closing"}:
        assert station.edited and "Application changes remain unconfirmed" in result
        inputs = {**inputs, CURRENT: station.edited}
    assert all(files[k] == v for k, v in inputs.items())
    if mode == "conflict":
        assert not ev.memory.promoted and not set(files) & ALL
        return
    if mode == "circuit":
        power = document({"R5": circuit()})[0]
        assert files["/app/" + WIRE] == power
        assert [raw for _, k, raw in ev.memory.promoted if k == "/app/" + WIRE] == [power]
    offset = int(mode == "circuit")
    groups = [{k: raw for i, k, raw in ev.memory.promoted if i == n + offset} for n in (1, 2)]
    assert set(groups[0]) == ALL and set(groups[1]) == AFFECTED
    assert ev.memory.step == offset + 2
    check_files(groups[0], 4)
    check_files(files, 5)
    assert all(ev.memory.requests.count(("read", path)) >= 2 for path in ALL)
    assert [r["repaired"] for r in ev.logs if r.get("event") == "source_audit"] == [1]
