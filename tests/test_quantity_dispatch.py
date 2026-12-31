"""The presence of a row identifier cannot turn a calculation into a copy."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server


@pytest.mark.asyncio
@pytest.mark.parametrize("source_kind", ["asset", "tag", "part"])
@pytest.mark.parametrize("ext,separator", [("csv", ","), ("tsv", "\t")])
async def test_use_selected_row_in_an_equation(source_kind, ext, separator):
    src = f"set.{ext}"
    task = (
        f"Use {src}. For {source_kind} F02, compute energy = force * travel. "
        "Save energy in kJ to result.txt as a number and unit rounded to 2 decimal places."
    )
    table = (
        (
            f"{source_kind},force [kN],travel [mm],status,revision,supersedes\n"
            "F2,258,831,current,X,\n"
            "F02,40,620,approved,A,\n"
            "F02,33,450,current,B,A\n"
            "F02,98,870,draft,C,B\n"
        )
        .replace(",", separator)
        .encode()
    )
    data = {"/app/" + src: table}
    async with Model([[call("save_result", {}, "ok")]]) as m, server(m, "E") as url:
        runner = Evaluator(data, task, m, real_storage=True)
        await runner.run(url)
    initial = m.seen[0]
    assert [t["function"]["name"] for t in initial["tools"]] == ["save_result", "show_tools"]
    assert runner.memory.files["/app/result.txt"] == b"14.85 kJ\n"
    assert runner.memory.files["/app/" + src] == table
    assert runner.logs[-1]["quantity_verified"] and runner.logs[-1]["calls"] == 1
    assert runner.logs[-1]["quantity_response"] == "save_result"
    assert "258" not in json.dumps(initial) and "870" not in json.dumps(initial)


@pytest.mark.asyncio
@pytest.mark.parametrize("response", ["text", "inspect", "bad"])
async def test_alternative_actions_do_not_authorize_output(response):
    text = "Use pipe.txt and load.txt. Compute stress = force / area. Write only the number in MPa to note.txt."
    data = {"/app/load.txt": b"force: 18 kN\n", "/app/pipe.txt": b"area: 2000 mm2\n"}
    first = {
        "text": "It is done.",
        "inspect": [call("show_tools", {}, "inspect")],
        "bad": [call("save_result", {"line": "100"}, "overrule")],
    }[response]
    async with Model([first, "Unable to complete.", "Unresolved."]) as m, server(m, "E") as url:
        runner = Evaluator(data, text, m)
        await runner.run(url)
    preview = m.seen[0]["messages"][1]["content"]
    assert "18000 N" in preview and "0.002 m2" in preview and "9000000 Pa" in preview
    assert "/app/note.txt" not in runner.memory.files
    assert not runner.memory.promoted
    assert (
        runner.logs[-1]["quantity_response"]
        == {"text": "text", "inspect": "show_tools", "bad": "save_result"}[response]
    )
    assert not runner.logs[-1]["quantity_verified"]
    if response == "text":
        assert "save_result" in m.seen[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_fresh_approval_required_after_chat_only_claim():
    task = "Read input.md. Compute time = distance / speed. Save the number in s to period.txt."
    data = {"/app/input.md": b"distance: 27 km\nspeed: 54 km/h\n"}

    def decide(request):
        assert request["messages"][-1]["role"] == "user"
        assert "save_result" in request["messages"][-1]["content"]
        assert not runner.memory.promoted
        return [call("save_result", {}, "now")]

    async with Model(["The answer is 1800.", decide]) as m, server(m, "D") as url:
        runner = Evaluator(data, task, m)
        await runner.run(url)
    assert runner.memory.files["/app/period.txt"] == b"1800\n"
    assert runner.logs[-1]["quantity_response"] == "text"
    assert runner.logs[-1]["quantity_verified"] and runner.logs[-1]["calls"] == 2


@pytest.mark.asyncio
async def test_unresolved_input_does_not_replace_ordinary_review():
    src = "coils.csv"
    task = "Read coils.csv. For tag T4, calculate work = load * duration. Write only the number in kWh to log.txt."
    data = {
        "/app/"
        + src: b"tag,load [W],duration [h],status,revision\nT4,40,1,approved,A\nT4,45,1,approved,D\n"
    }
    async with Model(["Missing issue history."] * 4) as m, server(m, "E") as url:
        runner = Evaluator(data, task, m)
        await runner.run(url)
    assert "save_result" not in [t["function"]["name"] for t in m.seen[0]["tools"]]
    assert not runner.logs[-1]["quantity_offered"]
    assert not runner.memory.promoted
