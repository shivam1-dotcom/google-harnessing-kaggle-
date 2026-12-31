import io
import stat
import zipfile

import pytest

import taskbridge
from axiom.archive import pack, unpack
from axiom.checks import State
from axiom.checks.files import inspect_file, summary
from axiom.checks.sources import spreadsheet
from axiom.project import complete
from axiom.repair import Regression
from tests.fixtures import beam
from tests.memory import project
from tests.mutations import workbook
from tests.simulator import Evaluator, Model, call, server


def packaged():
    sources, _, plan = beam()
    instruction = (
        "Read a.csv, z.csv, load.txt and area.txt. Package the results in /app/output/design.zip."
    )
    plan["archive"] = "output/design.zip"
    plan["outputs"][-1] = dict(path="unchanged/area.xlsx", rows=[["Area"], ["{{twice}}"]])
    plan["outputs"][1]["path"] = "tables/results.csv"
    return sources, instruction, plan


@pytest.mark.asyncio
async def test_repair_maintains_unrelated_member_bytes_and_exact_paths():
    sources, text, plan = packaged()
    obj, mem = project(sources, text, "E")
    result = await obj.run(**plan)
    name = "/app/output/design.zip"
    assert result["changed"] == [name] and result["repairs"] == 1 and not result["unresolved"]
    first, last = [unpack(raw) for _, k, raw in mem.promoted if k == name]
    assert first["unchanged/area.xlsx"] == last["unchanged/area.xlsx"]
    assert b"24 kN" in first["memo.md"] and b"26 kN" in last["memo.md"]
    assert spreadsheet(last["schedule.xlsx"])[1][1][2:] == [52, 26, 26]
    assert b"6.5,8,52,26,26" in last["tables/results.csv"]
    assert {k for k in mem.files if k.startswith("/app/") and k not in sources} == {name}
    assert len(obj.graph.outputs("L")) == 1 and not obj.graph.stale
    last["memo.md"] = first["memo.md"]
    assert not complete(obj.validate({name: pack(last)}))


@pytest.mark.asyncio
async def test_zip_rollback_after_failed_replacement():
    sources, text, plan = packaged()
    obj, mem = project(sources, text, "E")
    mem.corrupt = (2, 0)
    with pytest.raises((taskbridge.TaskError, Regression)):
        await obj.run(**plan)
    assert obj.tx.rollbacks == 1 and not obj.repairs
    assert b"48 kN" in unpack(mem.files["/app/output/design.zip"])["memo.md"]


@pytest.mark.asyncio
async def test_package_through_production_wire():
    sources, text, plan = packaged()
    script = [
        [call("linked_outputs", plan, "bundle")],
        [
            call(
                "verify_file",
                {
                    "path": plan["archive"],
                    "members": {
                        "memo.md": {"required": ["26 kN"]},
                        "tables/results.csv": {"headers": ["total_kN"]},
                    },
                },
                "reopen",
            )
        ],
        "Files submitted for review.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(sources, text, model, real_storage=True, write_cap=4096)
        assert "Unresolved" not in await ev.run(url)
        result = unpack(ev.memory.files["/app/output/design.zip"])
        assert len(result) == 4 and b"52 kN" in result["memo.md"]
        assert len(model.seen) == 3


@pytest.mark.parametrize(
    "bad", ["a/../b", "/abs", "C:/other", r"..\bad", "a//b", ".git/log", "nul.txt", "a\x00b", "a/b."]
)
def test_member_path_refusal(bad):
    with pytest.raises(ValueError):
        pack({bad: b"member"})


@pytest.mark.parametrize(
    "bad",
    [
        {"nested": b"z", "nested/f.txt": b"w"},
        {"Item.docx": b"A", "item.docx": b"B"},
        {"a": b""},
        {"bad. ": b"a"},
        {"a/./b": b"c"},
    ],
)
def test_collisions_and_missing_content(bad):
    with pytest.raises(ValueError):
        pack(bad)


def test_crc_truncation_links_and_duplicates():
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as bundle:
        bundle.writestr("doc.txt", b"correct contents")
    data = raw.getvalue()
    assert complete(inspect_file("x.zip", data))
    for broken in [data[:-22], data.replace(b"correct", b"CORRUPT")]:
        assert not complete(inspect_file("x.zip", broken))
    link = zipfile.ZipInfo("directory")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as bundle:
        bundle.writestr(link, b"../unsafe")
    assert inspect_file("x.zip", raw.getvalue())[0].state == State.FAIL


def test_saved_zip_checks_required_names_and_critical_formulas():
    contents = {"out/sheet.xlsx": workbook(), "out/file.py": b"total=5+12\n"}
    options = dict(
        required=["out/file.py"],
        members={
            "out/sheet.xlsx": {"sheet": "Values", "formulas": {"B4": {"range": "B2:B3", "value": 17}}}
        },
        exact_members=True,
    )

    def verify(items):
        return complete(inspect_file("result.zip", pack(items), **options))

    assert verify(contents)
    assert not verify({"out/sheet.xlsx": workbook()})
    assert not verify({**contents, "extra.md": b"irrelevant"})
    assert not verify({**contents, "out/sheet.xlsx": workbook("stale cache")})
    assert pack(contents) == pack(dict(reversed(list(contents.items()))))
    assert summary(pack(contents), "out.zip")["files"] == 2
    assert not complete(inspect_file("out.txt", b"Memo", headers=["ID"]))


def test_script_readback_is_syntax_only_and_never_executes():
    valid = b"raise RuntimeError('never execute task code')\n"
    checks = inspect_file("out.py", valid, required=["RuntimeError"])
    assert complete(checks)
    assert any("syntax" in c.key for c in checks)
    assert not complete(inspect_file("out.py", b"f(:\n"))
    assert not complete(inspect_file("out.py", b"# only comments\n"))
