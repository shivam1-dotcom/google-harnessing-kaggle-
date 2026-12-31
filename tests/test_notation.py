"""Distinguish bare engineering notation from real data and delivery names."""

import pytest

from axiom.requirements import Contracts, extract_paths
from tests.simulator import Evaluator, Model, call, server


@pytest.mark.parametrize("label", ["kN.m", "N.mm", "lbf.in", "ft.lbf", "kW.h", "W.h"])
def test_named_file_and_unit_in_the_same_sentence(label):
    c = Contracts.parse(f"Read log.csv in {label}. Write load.csv with units [{label}].", "/app")
    assert c.sources == {"/app/log.csv"} and set(c.outputs) == {"/app/load.csv"}
    assert not c.ambiguous
    c = Contracts.parse(f"Write '{label}' and source/{label}.", "/app")
    assert set(c.outputs) == {"/app/" + label, "/app/source/" + label}


@pytest.mark.parametrize("label", ["N.m", "A.h", "item.X", "Q1.D", "x.c", "x.h", "q.m", "A2.CSV"])
def test_explicit_or_prohibited_paths_keep_their_roles(label):
    c = Contracts.parse(f"Do not touch {label}. Save reply.txt.", "/app")
    assert set(c.outputs) == {"/app/reply.txt"}
    assert "/app/" + label in c.excluded
    with pytest.raises(ValueError):
        c.permit(label)
    declared = Contracts.parse(f"Write {label}.", "/app")
    assert set(declared.outputs) == {"/app/" + label}


@pytest.mark.parametrize("code", ["Q1.A", "P-1.HV", "B12.RevA"])
def test_identifier_context_is_local(code):
    sentence = f"Write memo.txt for asset {code}."
    assert [v for _, v in extract_paths(sentence)] == ["memo.txt"]
    c = Contracts.parse(sentence + f" Separately write {code}.", "/app")
    assert set(c.outputs) == {"/app/memo.txt", "/app/" + code}
    files = Contracts.parse(f"Write issue.zip containing member {code}.", "/app")
    assert files.members == {"/app/issue.zip": {code}}


def test_geo_and_explanation_abbreviations_are_not_files_or_new_sentences():
    text = (
        "Read the two documents, i.e. paper.md and plan.dxf. "
        "Prepare the U.K. edition. Submit the U.S. version as response.md. "
        "Include evidence, e.g. sample.pdf and plan.md, but save log.txt."
    )
    c = Contracts.parse(text, "/app")
    assert set(c.outputs) == {"/app/response.md", "/app/log.txt"}
    assert c.sources == {"/app/paper.md", "/app/plan.dxf"} and not c.ambiguous


def test_short_paths_and_explicit_suffixes_are_kept():
    c = Contracts.parse("Produce the following files, i.e. 'e.g', 'i.e', folder/U.S and 'N.m'.", "/app")
    assert set(c.outputs) == {"/app/e.g", "/app/i.e", "/app/folder/U.S", "/app/N.m"}
    assert "/app/A54.IFC" in Contracts.parse("Use table.csv for member A54.IFC.", "/app").sources


def test_unit_and_reference_do_not_change_a_file_gate():
    text = "Write memo.txt for asset Q1.C with values in kN.m. Only if it is missing, call get_entry."
    c = Contracts.parse(text, "/app")
    (gate,) = c.conditions["get_entry"]
    assert gate.path == "/app/memo.txt" and not gate.exists


@pytest.mark.asyncio
async def test_fresh_disk_audit_demands_only_the_named_output():
    text = (
        "Save the U.S. edition in memo.txt for member Q-7.A with values in N.m. "
        "Reply with the word done."
    )
    script = [
        [call("write_file", dict(path="memo.txt", content="Member Q-7.A. Units N.m.\n"), "w")],
        "done",
    ]
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator({}, text, model, real_storage=True)
        assert await ev.run(url) == "done"
    assert len(model.seen) == 2 and ev.memory.files["/app/memo.txt"].startswith(b"Member Q-7.A")
    assert {p for p in ev.memory.files if p.startswith("/app/")} == {"/app/memo.txt"}
    assert ev.logs[-1]["check_failures"] == 0
