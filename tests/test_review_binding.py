"""The right line can have the wrong provenance even after a successful check."""

from dataclasses import replace

import pytest

from axiom.checks import State
from axiom.repair import Regression
from tests.test_quantity_contract import accept, offer

COMMAND = (
    "Read span.txt and rise.txt. Calculate area = width * height. "
    "Write the result in m2 to area.txt as a bare number."
)
SPAN, RISE, OUTPUT = "/app/span.txt", "/app/rise.txt", "/app/area.txt"
FILES = {SPAN: b"width: 3 m\n", RISE: b"height: 3 m\n"}
LINE = b"9\n"

DEFECTS = [
    "swap fields",
    "swap files",
    "change locator",
    "omit locator",
    "duplicate locator",
    "move observations",
    "omit observations",
    "wrong origin",
    "tear graph",
    "missing predecessor",
    "wrong successor",
    "unrelated edge",
    "wrong graph node",
    "replace version",
    "replace all versions",
    "replace source",
    "swap labels",
    "reported issue",
    "fabricated field",
    "relabel output",
    "rename result",
    "input units",
    "input frame",
    "change binding",
    "different graph expression",
    "new dimensions",
    "unapproved path",
    "extra output",
    "extra plan",
    "missing source",
    "new request",
    "target format",
    "source changed",
    "calculation arguments",
]


def damage(q, case):
    p = q.project
    g = p.graph
    a, b = sorted(p.readings)
    assert p.readings[a][0]["path"] == RISE
    node = g.nodes["calc/result"]
    source = p.evidence[a][0].source
    if case == "swap fields":
        p.readings[a], p.readings[b] = p.readings[b], p.readings[a]
    elif case == "swap files":
        q.fields["width"]["files"], q.fields["height"]["files"] = [RISE], [SPAN]
    elif case == "change locator":
        p.readings[a][0]["field"] = "width"
    elif case == "omit locator":
        p.readings[a].clear()
    elif case == "duplicate locator":
        p.readings[a].append(dict(p.readings[a][0]))
    elif case == "move observations":
        p.evidence[a], p.evidence[b] = p.evidence[b], p.evidence[a]
    elif case == "omit observations":
        p.evidence.pop(a)
    elif case == "wrong origin":
        p.evidence[a][0] = replace(p.evidence[a][0], source=replace(source, locator="page 4 line 8"))
    elif case == "tear graph":
        g.links.remove((a, "derived-from", source.id))
    elif case == "missing predecessor":
        g.upstream["calc/result"].remove(a)
    elif case == "wrong successor":
        g.downstream[source.id].add(b)
    elif case == "unrelated edge":
        g.link(b, "derived-from", source.id)
    elif case == "wrong graph node":
        g.nodes[a] = g.nodes[b]
    elif case == "replace version":
        q.versions[RISE] = "0" * 64
    elif case == "replace all versions":
        q.versions[RISE] = p.source_versions[RISE] = "0" * 64
    elif case == "replace source":
        g.nodes[source.id] = replace(source, revision="C")
    elif case == "swap labels":
        q.fields["height"]["field"] = "width"
    elif case == "reported issue":
        q.fields["width"]["issues"].append("for construction")
    elif case == "fabricated field":
        q.fields["unused"] = dict(q.fields["width"])
    elif case == "relabel output":
        return replace(q, spec=replace(q.spec, target="volume"))
    elif case == "rename result":
        return replace(q, spec=replace(q.spec, formula="height * width"))
    elif case == "input units":
        p.facts[a] = replace(p.facts[a], unit="ft")
    elif case == "input frame":
        p.facts[a] = replace(p.facts[a], frame="second")
        g.nodes[a] = p.facts[a]
    elif case == "change binding":
        p.calcs["result"]["expression"] = a + " * " + a
    elif case == "different graph expression":
        g.nodes[node.id] = replace(node, expression=b + " * " + b)
    elif case == "new dimensions":
        p.calcs["result"]["unit"] = "ft2"
    elif case == "unapproved path":
        return replace(q, spec=replace(q.spec, path="/app/new.txt"))
    elif case == "extra output":
        p.specs["/app/new.txt"] = dict(p.specs[OUTPUT])
    elif case == "extra plan":
        p.calcs["other"] = dict(p.calcs["result"])
    elif case == "missing source":
        q.versions.pop(SPAN)
    elif case == "new request":
        p.io.contracts.instruction = COMMAND.replace("height.", "height / 2.")
    elif case == "target format":
        p.specs[OUTPUT]["text"] = "Area is {{result}}."
    elif case == "source changed":
        p.source_versions[SPAN] = "0" * 64
    elif case == "calculation arguments":
        g.nodes[node.id] = replace(node, inputs=(b,))
    else:
        raise AssertionError(case)
    return q


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
async def test_complete_provenance_before_and_after_promotion(policy):
    q, m = await offer(COMMAND, dict(FILES), policy)
    assert q and q.expected == LINE and q.verify(LINE).state == State.PASS
    await accept(q)
    assert q.verify(LINE).state == State.PASS and q.receipt()
    assert m.files[OUTPUT] == LINE
    assert {k: m.files[k] for k in FILES} == FILES


@pytest.mark.asyncio
@pytest.mark.parametrize("event", DEFECTS)
@pytest.mark.parametrize("saved", [False, True])
async def test_reject_rebinding_even_if_the_product_does_not_change(event, saved):
    q, m = await offer(COMMAND, dict(FILES))
    assert q and q.expected == LINE and q.verify(LINE).state == State.PASS
    if saved:
        await accept(q)
        assert q.receipt()
    q = damage(q, event)
    requests = list(m.requests)
    assert q.verify(LINE).state != State.PASS
    assert not q.receipt()
    assert m.requests == requests
    assert m.files.get(OUTPUT) == (LINE if saved else None)
    assert {k: m.files[k] for k in FILES} == FILES


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        "swap fields",
        "replace all versions",
        "replace source",
        "missing predecessor",
        "input frame",
        "change binding",
    ],
)
async def test_reject_before_a_transaction(event):
    q, m = await offer(COMMAND, dict(FILES))
    q = damage(q, event)

    async def retain(_):
        return {}

    with pytest.raises(Regression):
        await q.guard({OUTPUT: LINE}, retain)
    with pytest.raises(ValueError):
        q.require({OUTPUT: LINE})
    assert not m.promoted and not any(kind == "write" for kind, _ in m.requests)
