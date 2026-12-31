"""A disagreement remains unresolved even if a task requests a document about it."""

import json

import pytest

from axiom.checks import State
from axiom.forms import prepare_notice
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

TEXT = """Read regional.csv and spot.csv.
Resolve the conflict for joint SP81. Both offices have equal authority.
When the issue remains unresolved write decision.md, include the joint ID and both revision IDs. Do not issue a calculation or measurement."""
ONE = b"id,value,unit,revision,status,supersedes\nSP81,185,mm,Q03,approved,\n"
TWO = b"id,value,unit,revision,status,supersedes\nSP81,0.27,m,V9,approved,\n"
FILES = {"/app/regional.csv": ONE, "/app/spot.csv": TWO}
PATH = "/app/decision.md"


@pytest.mark.asyncio
async def test_real_serve_reports_unresolved_issues_without_writing_a_value():
    script = [
        [call("write_file", dict(path="decision.md", content="SP81 Q03"), "partial")],
        [
            call(
                "write_file",
                dict(path="decision.md", content="SP81 Q03 V9\nStop: offices disagree."),
                "cited",
            )
        ],
        "Report saved.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(FILES, TEXT, model, real_storage=True)
        answer = await ev.run(url)
    observed = json.dumps(model.seen[0]["messages"])
    assert all(t in observed for t in ("SP81", "Q03", "V9", "UNKNOWN"))
    assert len(ev.memory.promoted) == 1
    assert ev.memory.files[PATH] == b"SP81 Q03 V9\nStop: offices disagree."
    assert "disagree" in answer.lower() or "unresolved" in answer.lower()


@pytest.mark.asyncio
async def test_uses_real_primary_versions_and_exact_issuer_ids():
    p, m = project(FILES, TEXT)
    review = await prepare_notice(p.io, p.budget)
    assert review
    for invalid in (
        b"",
        b"SP81 V9 Q031",
        b"Q03 V9",
        b"Q03 v9 SP81",
        b"SP81 Q03 V9 0.27 m",
        b"SP81 Q03 V9 185 mm",
        b"SP81 Q03 V9 = 270.0",
    ):
        assert review.citations(invalid).state != State.PASS
    assert review.citations(b"SP81 references Q03 and V9. Await instructions.").state == State.PASS
    assert any(r == "conflicts-with" for a, r, b in review.graph.links)
    assert len(review.versions) == 2
    m.files["/app/spot.csv"] = TWO.replace(b"0.27", b"0.185")
    assert (await review.current(p.io)).state == State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    [
        TWO.replace(b"0.27", b"0.185"),
        TWO.replace(b"approved,", b"approved,Q03"),
        TWO.replace(b"approved", b"draft"),
        TWO.replace(b"SP81", b"SP82"),
        TWO.replace(b"V9", b""),
        TWO.replace(b"V9", b"Q03"),
        TWO.replace(b"V9", b"<tag>"),
        TWO.replace(b"0.27", b"TBD"),
        TWO.replace(b"0.27,m", b"12,A"),
    ],
)
async def test_a_dispute_requires_real_distinct_applicable_evidence(replacement):
    p, m = project({**FILES, "/app/spot.csv": replacement}, TEXT)
    assert not await prepare_notice(p.io, p.budget)
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction",
    [
        TEXT + " Write also numeric.csv.",
        TEXT.replace("both revision IDs", "the final disposition"),
        TEXT.replace("Read ", "Do not read "),
        TEXT.replace("Read", "Only if an inspector agrees, read"),
    ],
)
async def test_ambiguous_or_unrelated_requests_keep_default_tools(instruction):
    p, m = project(FILES, instruction)
    assert not await prepare_notice(p.io, p.budget)
    assert not m.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authority",
    [
        "The regional office takes precedence.",
        "The field issue overrides the competing report.",
        "Always follow the visiting supervisor's report.",
        "Prefer the surveyed length.",
        "The second document is authoritative.",
        "The regional office governs.",
        "Use the newer handover when resolving a dispute.",
        "Use the larger value.",
    ],
)
async def test_instruction_authority_requires_interpretation(authority):
    p, m = project(FILES, TEXT + "\n" + authority)
    assert not await prepare_notice(p.io, p.budget)
    assert not m.requests


@pytest.mark.asyncio
async def test_other_part_requires_user_review():
    p, _ = project(FILES, TEXT.replace("SP81", "SP18"))
    assert not await prepare_notice(p.io, p.budget)
