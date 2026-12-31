"""A fresh reviewer gets a genuine path to correcting a previous draft."""

from copy import deepcopy

import pytest

from axiom.repair import Regression
from tests.fixtures import beam
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server


def correction(value=6500, source="a.csv"):
    return dict(
        key="L", value=value, unit="mm", sources=[dict(path=source, field="value", match={"id": "bay"})]
    )


@pytest.mark.asyncio
async def test_manual_review_can_rescue_the_general_arm_without_an_automatic_hint():
    files, text, plan = beam()
    submitted = [call("review_inputs", {"path": "memo.md", "changes": [correction()]}, "fix")]
    script = [
        [call("linked_outputs", plan, "draft")],
        "Ready.",
        [call("read_file", dict(path="a.csv"), "check")],
        [call("review_inputs", dict(path="memo.md", changes=[]), "structure")],
        submitted,
        "Reviewed.",
    ]
    async with Model(script) as model, server(model, "B") as url:
        trial = Evaluator(files, text, model, real_storage=True)
        answer = await trial.run(url)
        assert "Unresolved" not in answer and not model.script
        assert any(
            b"48 kN" in raw for i, p, raw in trial.memory.promoted if i == 1 and p.endswith("memo.md")
        )
        assert b"52 kN" in trial.memory.files["/app/memo.md"]
        assert trial.logs[-1]["repairs"] == 1
        assert all(
            "48 kN" not in str(item) and "52 kN" not in str(item) for item in model.seen[2]["messages"]
        )
        assert len([p for _, p, _ in trial.memory.promoted if p.endswith("unrelated.txt")]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
async def test_review_can_close_gaps_and_require_complete_proof(policy):
    files, text, plan = beam()
    plan["inputs"][0]["sources"] = []
    draft, mem = project(files, text, policy)
    out = await draft.run(**plan)
    assert out["unresolved"] and not draft.repairs
    original = deepcopy(draft.graph.compact())
    with pytest.raises(Regression, match="governing"):
        await draft.reconsider([correction(9900)])
    assert mem.step == 1 and original == draft.graph.compact()
    revised = await draft.reconsider([correction()])
    assert revised.repairs == 1 and not revised.report()["unresolved"]
    assert not revised.graph.stale
    assert len(revised.changed) == 3 and b"26 kN" in mem.files["/app/memo.md"]
    with pytest.raises(Regression, match="no new"):
        await revised.reconsider([correction()])
    assert mem.step == 2


@pytest.mark.asyncio
async def test_new_authority_without_value_change_needs_no_rewrite():
    files, text, plan = beam(clean=True)
    plan["inputs"][0]["sources"] = []
    draft, mem = project(files, text, "E")
    await draft.run(**plan)
    revised = await draft.reconsider([correction()])
    assert not revised.repairs and not revised.report()["unresolved"]
    assert mem.step == 1 and draft.saved == revised.saved
    assert revised.facts["L"].kind == "observed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "defect",
    [
        "changed_input",
        "changed_output",
        "other_id",
        "ambiguous",
        "policy",
        "duplicate",
        "source_block",
        "invented_value",
        "no_evidence",
    ],
)
async def test_reviewer_cannot_override_evidence_or_drop_checks(defect):
    files, text, plan = beam(ambiguous=defect == "ambiguous")
    draft, mem = project(files, text, "B" if defect not in ("changed_input",) else "E")
    await draft.run(**plan)
    changes = [correction()]

    async def guard(_):
        if defect == "policy":
            raise Regression("test policy")

    if defect == "changed_input":
        mem.files["/app/a.csv"] += b"\n"
    if defect == "changed_output":
        mem.files["/app/memo.md"] += b"New work"
    if defect == "other_id":
        changes[0]["sources"][0]["match"] = {"id": "unrelated"}
    if defect == "duplicate":
        changes *= 2
    if defect == "source_block":
        changes[0]["sources"][0]["path"] = "memo.md"
    if defect == "invented_value":
        changes[0]["value"] = 7100
    if defect == "no_evidence":
        changes[0]["sources"] = []
    opened = deepcopy(mem.files)
    graph = draft.graph.compact()
    with pytest.raises((Regression, ValueError)):
        await draft.reconsider(changes, guard)
    assert mem.files == opened and draft.graph.compact() == graph
