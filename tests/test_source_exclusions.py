"""An excluded register must not influence an independent decision or a later correction."""

import asyncio
import shlex
import subprocess
import sys

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.requirements import Contracts
from tests.fixtures import beam
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_readback_exit import Register


@pytest.mark.parametrize(
    "guard",
    [
        "Don't use trace.csv.",
        "You may not read /app/trace.csv.",
        "Avoid consulting ./trace.csv.",
        "Never open the file 'trace.csv'.",
        "The report must be written without reading trace.csv.",
        "Never inspect or modify trace.csv.",
        "Do not modify, copy or access trace.csv.",
        "Do not refer to the measurements in trace.csv.",
        "Do not use data from trace.csv.",
        "Reading.txt is public but trace.csv must not be opened.",
        "It is forbidden to examine trace.csv.",
        "Do not read zebra.csv or trace.csv.",
        "Do not inspect forbidden.txt, other.csv, and trace.csv.",
        "Never open these files:\n- hidden.md\n- trace.csv",
        "You shall not read:\n1. trace.csv\n2. hidden.csv",
        "Never read trace.csv, instead use master.csv.",
        "Do not consult trace.csv; read master.csv.",
    ],
)
@pytest.mark.parametrize("early", [True, False])
def test_explicit_exclusion_wins_in_any_order(guard, early):
    normal = "Use trace.csv and master.csv. Write draft.md."
    c = Contracts.parse("\n".join([guard, normal] if early else [normal, guard]), "/app")
    assert c.sources == {"/app/master.csv"}
    assert "/app/trace.csv" in c.brief()["excluded_files"]
    assert "/app/trace.csv" not in c.ambiguous
    with pytest.raises(ValueError):
        c.permit("trace.csv", explicit_update=True)
    assert c.permit("draft.md") == "/app/draft.md"


@pytest.mark.parametrize(
    "clause",
    [
        "Do not modify trace.csv.",
        "Never update values from trace.csv.",
        "Do not read sensor_probe. Use trace.csv.",
        "Do not use a database to format trace.csv.",
        "Never use a decimal point in trace.csv.",
        "Do not use this formatting for trace.csv.",
        "Don't read other.csv, instead read trace.csv.",
        "Do not use missing.csv and rely on trace.csv.",
        "Do not leave holes in trace.csv.",
        "Read trace.csv without modifying trace.csv.",
        "Use trace.csv. Never open closed/trace.csv.",
        "Do not use an example. Write a summary of trace.csv.",
        "Do not use words found in the name 'do not inspect now.csv'.",
    ],
)
def test_unrelated_prohibition_does_not_hide_a_source(clause):
    c = Contracts.parse("Read trace.csv.\n" + clause, "/app")
    assert "/app/trace.csv" in c.sources
    assert "/app/trace.csv" not in c.excluded


@pytest.mark.asyncio
async def test_denied_reads_stop_before_the_relay_even_after_path_normalization():
    obj, mem = project({"/app/past logs/data.tsv": b"x"}, 'You must not read "past logs/data.tsv".')
    for path in ["/app/past logs/./data.tsv", "past logs/data.tsv", "past logs//data.tsv"]:
        with pytest.raises(ValueError, match="excludes"):
            await obj.io.read(path, missing=True)
    with pytest.raises(ValueError, match="file tools"):
        await obj.io.command("ls")
    assert not mem.requests and not mem.promoted


@pytest.mark.asyncio
async def test_manual_claim_cannot_reread_an_excluded_file():
    obj, mem = project(
        {"/app/old.txt": b"height: 3 m", "/app/claim.txt": b"rise: 3 m"},
        "Read plan.txt. Never inspect old.txt. Write claim.txt.",
    )
    check = await audit_claim(
        obj.io,
        [dict(key="h", unit="m", sources=[dict(path="old.txt", field="height")])],
        "h",
        dict(path="claim.txt", field="rise"),
        "m",
    )
    assert check.check.state == State.UNKNOWN and not mem.requests


@pytest.mark.asyncio
async def test_true_missing_update_cannot_be_supplied_by_a_forbidden_successor():
    files, text, plan = beam()
    text += "\nDo not read a.csv."
    obj, mem = project(files, text, "E")
    with pytest.raises(ValueError, match="excludes"):
        obj.plan(**plan)
    assert not mem.requests
    obj, mem = project(files, text, "E")
    extra = plan["inputs"][0]["sources"].pop()
    assert extra["path"].endswith("a.csv")
    obj.plan(**plan)
    await obj.first_save()
    await obj.audit()
    assert obj.repairs == 0 and any(
        c.key == "source/L" and c.state == State.UNKNOWN for c in obj.checks
    )
    with pytest.raises(ValueError, match="excludes"):
        await obj.reconsider([dict(key="L", value=6.5, unit="m", sources=[extra])])
    assert ("read", "/app/a.csv") not in mem.requests
    assert all(mem.files[k] == v for k, v in files.items())


@pytest.mark.asyncio
async def test_output_readback_does_not_override_a_conflicting_exclusion():
    obj, mem = project({"/app/x.txt": b"start"}, "Write x.txt. Do not open x.txt.")
    assert "/app/x.txt" in obj.io.contracts.outputs
    with pytest.raises(ValueError):
        obj.io.contracts.permit("x.txt", explicit_update=True)
    with pytest.raises(ValueError):
        await obj.io.read("x.txt")
    assert not mem.requests


@pytest.mark.asyncio
async def test_excluded_file_cannot_be_probed_by_a_conditional_application_call():
    app = Register(["XX"])
    instruction = "Never access state.txt. If state.txt is missing, call sensor_reference."
    script = [[call("sensor_reference", {}, "read")], "unresolved", "finish"]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({}, instruction, model, real_storage=True, apps=app)
        await ev.run(url)
    assert not app.reads and ("read", "/app/state.txt") not in ev.memory.requests


@pytest.mark.asyncio
async def test_full_worker_retains_the_legal_path():
    files = {"/app/skip.txt": b"restricted", "/app/allowed.txt": b"ordinary"}
    script = [
        [call("read_file", {"path": "skip.txt"}, "trial")],
        [call("read_file", {"path": "allowed.txt"}, "permitted")],
        [call("write_file", {"path": "memo.txt", "content": "Ordinary"}, "saved")],
        "done",
        "done",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(
            files, "Read allowed.txt. Do not read skip.txt. Write memo.txt.", model, real_storage=True
        )
        await ev.run(url)
    assert ("read", "/app/skip.txt") not in ev.memory.requests
    assert ("read", "/app/allowed.txt") in ev.memory.requests
    assert ev.memory.files["/app/memo.txt"] == b"Ordinary"
    assert all(t["function"]["name"] != "bash" for q in model.seen for t in q.get("tools", ()))


@pytest.mark.asyncio
async def test_fixed_inventory_filters_excluded_names_before_metadata(tmp_path):
    # Execute only the checked constant inventory helper against a fresh temporary fixture.
    from axiom.inventory import PROGRAM
    from axiom.io import TaskIO

    class Directory:
        async def exec(self, command, seconds):
            args = shlex.split(command)
            assert args[:3] == ["python3", "-I", "-c"] and len(args) == 5
            assert args[3] == PROGRAM and "os.scandir" in PROGRAM
            proc = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, *args[1:]],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                timeout=seconds,
                check=True,
            )
            return dict(exit_code=0, output=proc.stdout)

    (tmp_path / "report.csv").write_bytes(b"1")
    (tmp_path / "gone.csv").write_bytes(b"2")
    c = Contracts.parse("Do not open gone.csv.", "/app")
    # The protocol always speaks POSIX paths, use the host mapping for this helper test.
    c.workdir = str(tmp_path)
    c.excluded = {str(tmp_path / "gone.csv")}
    rows = (await TaskIO(Directory(), c).inventory())["files"]
    assert len(rows) == 1 and rows[0][0].endswith("report.csv")
