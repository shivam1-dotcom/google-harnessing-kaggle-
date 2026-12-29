import json
import random
from dataclasses import replace
from decimal import Decimal

import pytest

from axiom.checks import State
from axiom.checks.sources import read_primary, resolve
from axiom.evidence import Graph, Quantity, convert, evaluate, number, stable
from axiom.model import compact
from axiom.requirements import Contracts, destination
from tests.fixtures import beam
from tests.memory import project


def quantity(k, x=1, u="m", frame=""):
    return Quantity(k, number(x), u, u, frame=frame)


def test_cycle_rejection_and_stale_propagation():
    graph = Graph()
    for k in ("a", "b", "c", "extra"):
        graph.put(quantity(k))
    graph.link("b", "derived-from", "a")
    graph.link("c", "derived-from", "b")
    graph.link("a", "references", "b")
    graph.link("b", "references", "a")
    with pytest.raises(ValueError):
        graph.link("a", "derived-from", "c")
    with pytest.raises(ValueError):
        graph.link("a", "derived-from", "a")
    with pytest.raises(ValueError):
        graph.link("a", "derived-from", "absent")
    graph.put(quantity("a", 2))
    assert graph.stale == {"b", "c"}
    with pytest.raises(ValueError):
        graph.confirm("c")
    graph.confirm("b")
    graph.confirm("c")
    assert not graph.stale and graph.nodes["extra"] == quantity("extra")


def test_seeded_unit_roundtrips():
    rng = random.Random(4571)
    for _ in range(250):
        n = Decimal(rng.randint(-100000, 100000)) / 1000
        a, b = rng.sample(["m", "mm", "cm", "ft", "in", "km"], 2)
        assert abs(convert(convert(n, a, b), b, a) - n) < Decimal("1e-20")
    assert convert(6500, "mm", "m") == Decimal("6.5")
    assert convert(1000, "N", "kN") == 1
    assert convert(1, "m²", "mm2") == 1000000
    assert convert(1, "N/mm", "kN/m") == 1
    for pair in [("kg", "kN"), ("m", "m2"), ("kW", "kWh"), ("mm", "furlong")]:
        with pytest.raises(ValueError):
            convert(1, *pair)


@pytest.mark.parametrize(
    "expr", ["a+b", "a/0", "__import__('os')", "a**500", "v.unknown", "a[0]", "1e300", "a+c", "a**b"]
)
def test_arithmetic_fails_closed(expr):
    with pytest.raises(ValueError):
        evaluate(expr, {"a": quantity("a"), "b": quantity("b", 3, "kN")}, "m")


def test_equivalence_and_frames():
    facts = {"a": quantity("a", 2, "m", "left"), "b": quantity("b", 200, "mm", "right")}
    with pytest.raises(ValueError):
        evaluate("a+b", facts, "m")
    facts["b"] = replace(facts["b"], frame="left")
    assert evaluate("a+b", facts, "mm") == 2200
    assert evaluate("a*b", facts, "m2") == Decimal(".4")
    assert stable("id", {"a": 2, "b": 1}) == stable("id", {"b": 1, "a": 2})


def test_source_copy_revision_and_authority():
    a = b"id,value,unit,revision,status,supersedes\nS,6,m,R1,approved,\n"
    b = b"id,value,unit,revision,status,supersedes\nS,6500,mm,R2,approved,R1\n"
    r1 = read_primary(a, {"path": "rev.csv", "match": {"id": "S"}})
    r2 = read_primary(b, {"path": "latest.csv", "match": {"id": "S"}})
    clone = read_primary(b, {"path": "copy.csv", "match": {"id": "S"}})
    one = resolve([r1, r2, clone], "m")
    assert one.value == Decimal("6.5") and one.independent_count == 1
    assert resolve([clone, r2, r1], "m") == one
    assert (
        resolve([r1, replace(r2, source=replace(r2.source, supersedes=""))], "m").state == State.UNKNOWN
    )
    assert resolve([r2], "m", incomplete=True).state == State.UNKNOWN
    assert (
        resolve([r1, replace(r2, source=replace(r2.source, supersedes="R2"))], "m").state
        == State.UNKNOWN
    )
    with pytest.raises(ValueError):
        read_primary(b, {"path": "latest.csv", "status": "approved"})
    with pytest.raises(ValueError):
        read_primary(b, {"path": "latest.csv", "match": {"value": "6500"}})


def test_locator_and_duplicate_keys():
    s = read_primary(
        b'{"data":[{"item":"F","load [kN]":7}]}',
        {"path": "a.json", "json_path": ["data"], "match": {"item": "F"}, "field": "load [kN]"},
    )
    assert s.value == 7 and s.unit == "kN"
    with pytest.raises(ValueError):
        read_primary(b'{"value":2,"value":3,"unit":"N"}', {"path": "x.json"})
    with pytest.raises(ValueError):
        read_primary(b"f: 5 N\nf: 6 N", {"path": "s.txt", "field": "f"})
    with pytest.raises(ValueError):
        read_primary(b"f: 5", {"path": "s.txt", "field": "f"})


@pytest.mark.asyncio
async def test_permutation_and_compaction_preserve_conflict():
    files, text, plan = beam(ambiguous=True)
    a, _ = project(files, text)
    await a.run(**plan)
    plan["inputs"][0]["sources"].reverse()
    files["/app/irrelevant.csv"] = b"subject,noise\nextra,1\n"
    b, _ = project(dict(reversed(list(files.items()))), text)
    await b.run(**plan)
    assert a.graph.trace() == b.graph.trace()
    history = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": text},
        {"role": "assistant", "content": "stale draft"},
        {"role": "user", "content": "older output"},
        {"role": "assistant", "content": "check revisions"},
    ]
    condensed = compact(history, a.graph.compact(), retain=1)
    assert text == condensed[1]["content"]
    state = json.dumps(condensed)
    for term in ["R1", "R2", "conflicting", "schedule.xlsx", "a.csv", "mm", "m"]:
        assert term in state
    assert "stale draft" not in state


def test_contracts_quoted_paths():
    c = Contracts.parse(
        'Read inputs.csv. Write "output directory/Summary A.docx" and table.xlsx. Must include units. Send the update.',
        "/app",
    )
    assert set(c.outputs) == {"/app/output directory/Summary A.docx", "/app/table.xlsx"}
    assert "/app/inputs.csv" in c.sources and c.apps and c.constraints
    with pytest.raises(ValueError):
        c.permit("inputs.csv")
    for evil in ("../x", "/proc/a", "/etc/passwd", "/app/.ssh/config", "x\0", "a\\b", "//host/file"):
        with pytest.raises(ValueError):
            destination(evil)
