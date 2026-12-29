"""Read-before-write obligations on the guided evidence menu."""

import json

import pytest

from axiom.checks.relations import ASSUMPTION
from tests.simulator import Evaluator, Model, call, server
from tests.test_balance import BRIEF, MISSING, setup
from tests.test_compact_delivery import CHOICE, REPORT
from tests.test_notices import FILES, PATH


@pytest.mark.asyncio
async def test_conditional_mode_does_not_assert_unknown_geometry():
    known, _, _ = await setup(BRIEF)
    conditional, _, _ = await setup(MISSING)
    assert "conditional_calculation" not in known.preview()
    description = conditional.preview()["conditional_calculation"]
    assert description["unknown"] == "loaded length"
    assert description["condition"] == ASSUMPTION
    assert "show_tools" in description["otherwise"]
    assert "assume_full_span" in conditional.schema["function"]["parameters"]["required"]


@pytest.mark.asyncio
async def test_report_is_only_proposed_then_source_is_rechecked_on_commit():
    def intervene(request):
        names = {t["function"]["name"] for t in request["tools"]}
        assert names == {"save_discrepancy", "write_file", "show_tools"}
        preview = json.loads(request["messages"][1]["content"].split("from the supplied files\n")[-1])
        assert preview["requested_path"] == PATH
        assert all(s in preview["proposed_text"] for s in ["SP81", "Q03", "V9", "PENDING"])
        assert not any(s in preview["proposed_text"] for s in ["185", "0.27", "270"])
        assert PATH not in ev.memory.files
        name = "/app/spot.csv"
        ev.memory.files[name] = FILES[name].replace(b"0.27", b"0.185")
        return CHOICE

    async with (
        Model([intervene, "No agreement verified.", "Review again."]) as m,
        server(m, "E") as url,
    ):
        ev = Evaluator(FILES, REPORT, m)
        final = await ev.run(url)
    assert not ev.memory.promoted and PATH not in ev.memory.files
    assert "report/primary" in final and ev.logs[-1]["check_failures"] > 0
    assert "current source versions need a new review" in final
    assert "cited issues disagree" not in final


@pytest.mark.asyncio
async def test_report_alternate_full_catalog_same_constraints():
    action = [call("show_tools", {}, "full")]
    bad = [call("write_file", dict(path="decision.md", content="PENDING SP81 Q03 V9 1.1 m"), "number")]
    good = [
        call(
            "write_file",
            dict(path="decision.md", content="PENDING SP81 Q03 V9 approvals differ"),
            "plain",
        )
    ]
    async with Model([action, bad, good, "Saved."]) as m, server(m, "E") as url:
        ev = Evaluator(FILES, REPORT, m)
        await ev.run(url)
    assert {"read_file", "verify_file", "bash"} <= {t["function"]["name"] for t in m.seen[1]["tools"]}
    assert len(ev.memory.promoted) == 1 and b"1.1" not in ev.memory.files[PATH]


@pytest.mark.asyncio
@pytest.mark.parametrize(("verb", "route"), [("Follow", "bash"), ("Use", "show_tools")])
async def test_unsupported_report_format_needs_explicit_worker_text(verb, route):
    async with Model(["Review.", "Unresolved."]) as m, server(m, "E") as url:
        ev = Evaluator(FILES, REPORT + f" {verb} the exact format given in the brief.", m)
        await ev.run(url)
    assert "proposed_text" not in m.seen[0]["messages"][1]["content"]
    names = {t["function"]["name"] for t in m.seen[0]["tools"]}
    assert not ev.memory.promoted and "save_discrepancy" not in names
    assert {"read_file", "write_file", "verify_file", route} <= names
