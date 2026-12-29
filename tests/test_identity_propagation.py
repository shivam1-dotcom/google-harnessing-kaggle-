"""Identity-only evidence must be audited without becoming a numeric operand."""

import json

import pytest

from axiom.checks import State
from axiom.evidence import Graph, Quantity, same_expression
from axiom.repair import Regression
from axiom.tools import catalog
from harness import arguments
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

TASK = "Read north.txt, south.txt and size.txt. Write length.txt, report.txt and notes.txt."
LENGTH = "/app/length.txt"
REPORT = "/app/report.txt"
NOTE = "/app/notes.txt"
FILES = {
    "/app/north.txt": b"level: 4 m\nrevision: A\nstatus: approved\n",
    "/app/south.txt": b"level: 4000 mm\nrevision: B\nstatus: approved\n",
    "/app/size.txt": b"count: 2 1\n",
}


def program(alternative="pair+pair"):
    return dict(
        inputs=[
            dict(key=k, unit="m", value=3, sources=[dict(path=k + ".txt", field="level")])
            for k in ("north", "south")
        ]
        + [dict(key="n", value=2, unit="1", sources=[dict(path="size.txt", field="count")])],
        calculations=[
            dict(key="half", unit="m", expression="answer/2"),
            dict(key="answer", unit="m", expression="north*2", check=alternative),
            dict(key="pair", unit="m", expression="south*9/9"),
        ],
        outputs=[
            dict(path="length.txt", text="{{answer}} m"),
            dict(path="report.txt", text="Half {{half}} m"),
            dict(path="notes.txt", text="Count {{n}}"),
        ],
    )


@pytest.mark.parametrize("right", ["(north)*2", "north * 2.0", "north * (2e0)"])
def test_duplicate_expression(right):
    assert same_expression("north*2", right)
    assert not same_expression("north*2.00000000000000000000000000001", right)


@pytest.mark.asyncio
@pytest.mark.parametrize("alt", ["(north)*2", "answer", "half*2", "(half*3)/1.5"])
async def test_correlation_is_not_an_independent_check(alt):
    p, mem = project(FILES, TASK)
    p.plan(**program(alt))
    c = p.identities()[0]
    assert c.state == State.UNKNOWN and c.outputs == (LENGTH, REPORT)
    with pytest.raises(Regression):
        await p.first_save()
    assert not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["C", "D", "E"])
async def test_indirect_witness_reaches_every_affected_delivery(arm):
    p, mem = project(FILES, TASK, arm)
    await p.run(**program())
    assert p.graph.outputs("south") == ()
    assert p.graph.review_outputs("south") == p.graph.review_outputs("north") == (LENGTH, REPORT)
    assert p.graph.review_outputs("n") == (NOTE,)
    assert ("answer", "checked-by", "identity/answer") in p.graph.trace()["edges"]
    assert ("identity/answer", "derived-from", "pair") in p.graph.links
    assert p.identities()[0].evidence == ("pair",)
    assert p.repairs == 1 and p.changed == [LENGTH, REPORT]
    assert not p.graph.stale
    assert set(p.recomputed) == {"pair", "answer", "half"}
    assert mem.files[LENGTH].strip() == b"8 m" and mem.files[REPORT].strip() == b"Half 4 m"
    assert [k for _, k, _ in mem.promoted].count(NOTE) == 1
    assert not p.report()["unresolved"]


@pytest.mark.asyncio
async def test_reconsider_a_new_issue_on_check_only_path():
    extra = ("/app/next.txt", b"level: 5 m\nrevision: D\nsupersedes: B\nstatus: approved\n")
    files = {**FILES, extra[0]: extra[1]}
    p, mem = project(files, TASK, "E")
    await p.run(**program("north+pair+north-pair"))
    before = dict(mem.files)
    change = dict(key="south", value=5, unit="m", sources=[dict(path="next.txt", field="level")])
    newer = await p.reconsider([change])
    assert newer.facts["south"].value == 5 and newer.facts["pair"].value == 5
    assert newer.recomputed == ["pair"] and not newer.regenerated and not newer.changed
    assert not newer.graph.stale and not newer.report()["unresolved"]
    assert before == mem.files and newer.repairs == p.repairs


@pytest.mark.asyncio
async def test_conflicting_alternative_survives_the_repair_attempt():
    p, mem = project({**FILES, "/app/south.txt": b"level: 5 m\nrevision: B\nstatus: approved\n"}, TASK)
    p.plan(**program())
    await p.first_save()
    old = dict(p.saved)
    with pytest.raises(Regression):
        await p.audit()
    assert old == p.saved and all(mem.files[k] == v for k, v in old.items())
    assert not p.graph.stale and p.facts["north"].value == 3
    assert not p.audit_complete and not p.repairs
    assert sum(c.state == State.FAIL for c in p.checks if c.key.startswith("source/")) == 2


def test_cross_checks_remain_independent_numeric_branches():
    p, _ = project(FILES, TASK)
    plan = program("pair*2")
    plan["calculations"][2]["check"] = "answer/2"
    p.plan(**plan)
    assert all(c.state == State.PASS for c in p.identities())
    assert "answer" not in p.graph.descendants("pair")
    assert "identity/answer" in p.graph.descendants("pair")
    assert "identity/pair" in p.graph.descendants("answer")
    assert "pair" not in p.graph.descendants("answer")


def test_invalid_check_link_is_rejected():
    g = Graph()
    a = g.put(Quantity("x", None, "m", "m"))
    b = g.put(Quantity("y", None, "m", "m"))
    with pytest.raises(ValueError):
        g.link(a, "checked-by", b)


@pytest.mark.parametrize(
    "alternative,want",
    [
        ("south", State.PASS),
        ("south*2", State.FAIL),
        ("answer/2", State.UNKNOWN),
        ("half", State.UNKNOWN),
        ("mirror/3", State.UNKNOWN),
    ],
)
def test_an_independent_derivation_can_supply_a_downstream_check(alternative, want):
    data = program("half*2")
    data["calculations"][0]["check"] = alternative
    data["calculations"].append(dict(key="mirror", expression="answer*3/2", unit="m", check="half*3"))
    p, _ = project(FILES, TASK)
    p.plan(**data)
    answer = next(c for c in p.identities() if c.key == "identity/answer")
    assert answer.state == want
    if want == State.PASS:
        assert answer.evidence == ("south",)
        assert p.identity_routes["answer"] == ("half",)
        assert "alternative" in answer.reason
        assert p.graph.review_outputs("south") == (LENGTH, REPORT)


def test_passing_alternative_cannot_hide_an_inconsistent_actual_value():
    data = program("half*2")
    data["calculations"][0].update(check="south", expression="answer/3")
    p, _ = project(FILES, TASK)
    p.plan(**data)
    answer = next(c for c in p.identities() if c.key == "identity/answer")
    assert answer.state == State.FAIL and answer.observed == "6" and answer.expected == "4"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["repair", "self", "unavailable", "lost_acknowledgement"])
async def test_full_tool_and_disk_recheck(case):
    class Dropped(Evaluator):
        async def promote(self, command):
            result = await super().promote(command)
            if self.memory.step == 2:
                assert result["exit_code"] == 0
                return {**result, "exit_code": 1, "output": "lost acknowledgement"}
            return result

    files = dict(FILES)
    if case == "unavailable":
        files.pop("/app/south.txt")
    body = program("half*2" if case == "self" else "pair+pair")
    assert arguments(dict(name="linked_outputs", arguments=json.dumps(body)), catalog(TASK)) == body
    steps = [[call("linked_outputs", body, "start")], "Finished.", "Checked.", "Reviewed."]
    async with Model(steps) as m, server(m, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        cls = Dropped if case == "lost_acknowledgement" else Evaluator
        ev = cls(files, TASK, m, real_storage=True)
        await ev.run(url)
    actual = ev.memory.files
    assert all(actual[k] == v for k, v in files.items())
    assert len(ev.completed) == 1
    if case == "self":
        assert not ev.memory.promoted and LENGTH not in actual
    elif case == "repair":
        assert actual[LENGTH].strip() == b"8 m" and actual[REPORT].strip() == b"Half 4 m"
        assert ev.logs[-1]["repairs"] == 1 and not ev.logs[-1]["unknown_checks"]
    else:
        assert actual[LENGTH].strip() == b"6 m" and actual[REPORT].strip() == b"Half 3 m"
        assert not ev.logs[-1]["repairs"]
        if case == "lost_acknowledgement":
            assert ev.memory.step == 3
        else:
            assert ev.logs[-1]["unknown_checks"] or ev.logs[-1]["check_failures"]
