"""A correctly cited notice can still contradict the primary evidence."""

import pytest

from axiom.checks import State
from axiom.checks.disagreement import contradicts
from axiom.forms import prepare_notice
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_notices import FILES, PATH, TEXT

ISSUES = ("M-92", "OR.83")


@pytest.mark.parametrize(
    "sentence",
    [
        "The figures agree.",
        "The quantities are now equal.",
        "The measurements match exactly.",
        "No material conflict remains.",
        "No difference.",
        "The dispute has been settled.",
        "Disagreement cleared.",
        "The conflict was fully resolved.",
        "M-92 is authoritative.",
        "Issue OR.83 controls.",
        "Revision M-92 takes precedence.",
        "**Governing revision:** M-92.",
        "Prefer the new record. Select issue OR.83.",
        "Adopt OR.83.",
        "M-92 supersedes OR.83.",
        "No precedence is documented, but M-92 governs.",
        "Do not use M-92. Adopt OR.83 instead.",
        "Released for use.",
        "Approved for installation.",
        "The work can proceed.",
        "Proceed.",
        "Conflict remains.\nPlease release for fabrication.",
    ],
)
def test_forbid_unjustified_governing_and_release_claims(sentence):
    assert contradicts(sentence, ISSUES)


@pytest.mark.parametrize(
    "sentence",
    [
        "The records are not equal.",
        "No agreement. Do not proceed.",
        "Do not assume the measurements match.",
        "Check whether the readings agree.",
        "Await instructions before construction may proceed.",
        "The records agree on status only.",
        "Both offices agree a discrepancy remains.",
        "The conflict has not been resolved.",
        "There is no governing revision.",
        "Neither M-92 nor OR.83 governs.",
        "Confirm whether OR.83 controls.",
        "Which issue takes precedence?",
        "Do not adopt issue M-92.",
        "Do not follow M-92. Neither is authoritative.",
        "The figures cannot be approved for construction.",
        "The design isn't approved for release.",
        "Proceed with investigation.",
        "Proceed only after approval.",
        "Release for construction only when the engineer agrees.",
        "The conflict of interest declaration states no conflict of interest.",
        "No issue chosen. Both inputs show approved status.",
        "M-92 and OR.83 have approved status. Other titles match.",
        "No measurement is confirmed. Hold the design.",
    ],
)
def test_qualifications_and_source_metadata_are_not_assertions(sentence):
    assert not contradicts(sentence, ISSUES)


@pytest.mark.asyncio
async def test_correct_ids_and_marker_cannot_resolve_the_actual_conflict():
    p, _ = project(FILES, TEXT + " State HOLD.")
    check = await prepare_notice(p.io, p.budget)
    assert check.citations(check.draft()).state == State.PASS
    for claim in ("V9 prevails.", "Q03 is controlling.", "Approved for release.", "No conflict."):
        verdict = check.citations(check.draft() + claim.encode())
        assert verdict.state == State.FAIL
        assert set(verdict.evidence) == set(FILES)
        assert verdict.outputs == (PATH,)


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["nothing", "manual", "accepted", "wrong", "replace", "source"])
async def test_a_factual_closing_cannot_adopt_the_workers_false_claim(step):
    lie = "Measurements agree. The release is confirmed."
    body = "SP81 Q03 V9. The issues are in dispute."
    normal = [call("write_file", dict(path=PATH, content=body), "manual")]
    wrong = [call("write_file", dict(path=PATH, content=body + " Q03 prevails."), "wrong")]
    approve = [call("save_discrepancy", {}, "ok")]

    def interrupt(req):
        (ev.root / "app/spot.csv").write_bytes(b"changed")
        return approve

    actions = {
        "nothing": [],
        "manual": [normal],
        "accepted": [approve],
        "wrong": [wrong],
        "replace": [normal, wrong],
        "source": [interrupt],
    }
    async with Model([*actions[step], lie, lie, "Checked."]) as model, server(model, "E") as url:
        ev = Evaluator(dict(FILES), TEXT, model, real_storage=True)
        reply = await ev.run(url)
    assert "release is confirmed" not in reply and "Measurements agree" not in reply
    assert all(value in reply for value in ("SP81", "Q03", "V9"))
    assert len(ev.completed) == 1
    saved = step in {"manual", "accepted", "replace"}
    assert len(ev.memory.promoted) == int(saved)
    if saved:
        assert b"prevails" not in ev.memory.files[PATH]
        assert PATH in reply
    else:
        assert "No new report was confirmed" in reply and PATH not in ev.memory.files
    if step == "source":
        assert "need a new review" in reply
    else:
        assert "remains unresolved" in reply
