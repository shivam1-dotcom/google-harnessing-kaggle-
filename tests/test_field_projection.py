"""Select only an explicit field on every matching record, without choosing precedence."""

import json
from dataclasses import replace

import pytest

from axiom.checks import State
from axiom.evidence import Source
from axiom.fields import field_offer
from axiom.locations import build, request
from axiom.requirements import Contracts

FROM = "/app/depot.csv"
TO = "/app/amps.txt"
PAIR = (
    "Read depot.csv. For tag 03-D, write both Feeder labels to amps.txt, "
    "one per line in source order. No heading. Keep the source unchanged."
)
ROWS = (
    "Rack,Feeder,Tag,Flux (T)\r\nC7,036-A,03-D,0.4\r\nC8,A10,03-D1,0.2\r\nC9,α-17,03-D,0.3\r\n"
).encode()
SINGLE = "Read depot.csv. For tag 03-D1, write the printed Feeder code to amps.txt."
EXPECTED = "036-A\nα-17"


def offer(data=ROWS, task=PAIR, source=FROM, clean=str):
    c = Contracts.parse(task, "/app")
    q = request(c)
    if q is None:
        return None
    loc = build(c, q, {source: data})
    c.sources.update(loc.versions)
    c.ambiguous.difference_update(loc.versions)
    return field_offer(c, loc, clean)


@pytest.mark.parametrize("suffix", ["", "\n", "\r\n"])
def test_readback_reconciles_located_records_with_case_and_position(suffix):
    p = offer()
    assert p.path == TO and p.source == FROM
    assert p.render().decode().splitlines() == EXPECTED.splitlines()
    assert p.verify((EXPECTED + suffix).encode()).state == State.PASS
    assert p.verify((EXPECTED.replace("\n", "\r\n") + suffix).encode()).state == State.PASS
    assert p.verify(None).state == State.FAIL
    refs = p.graph.nodes[p.node].dependencies
    assert len(set(refs)) == 2
    for k in refs:
        assert isinstance(p.graph.nodes[k], Source)
        assert p.graph.outputs(k) == (TO,)
    p.record(p.render())
    assert p.graph.nodes[p.node].read_back == "PASS"
    assert p.current(p.version).state == State.PASS
    assert p.current("interleaving").state == State.FAIL and p.node in p.graph.stale
    assert p.current(None).state == State.UNKNOWN


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "036-A",
        "036-A\n036-A",
        "036-A\nα-17\n\n",
        "036-A\nα-17 ",
        "036-A α-17",
        '"036-A"\nα-17',
        "036-A\rα-17",
        "α-17\n036-A",
        "36-A\nα-17",
        "036-A\nΑ-17",
        "Feeder\n036-A\nα-17",
        "C7\nC9",
        "036-A\x00\nα-17",
        "036-A\u2028α-17",
    ],
)
def test_wrong_lines_do_not_validate(bad):
    p = offer()
    assert p.verify(bad.encode()).state == State.FAIL
    with pytest.raises(ValueError):
        p.record(bad.encode())


def test_a_damaged_renderer_cannot_verify_its_own_bytes():
    p = offer()
    bad = replace(p, table=(("036-A",), ("036-A",)))
    assert bad.verify(bad.render()).state == State.FAIL


@pytest.mark.parametrize(
    "sentence",
    [
        PAIR.replace("both", "first"),
        PAIR.replace("both", "the latest"),
        PAIR.replace("both", "approved"),
        PAIR.replace("Feeder", "Feeder and Rack"),
        PAIR.replace("Feeder", "Fee"),
        PAIR.replace("both Feeder labels", "each Feeder and the mean Flux"),
        PAIR.replace("source order", "reverse source order"),
        PAIR.replace(" in source order", ""),
        PAIR.replace("one per line ", ""),
        PAIR.replace("Read", "Do not read"),
        PAIR.replace("Read", "Optionally read"),
        PAIR.replace("write", "never write"),
        PAIR.replace("tag", "circuit"),
        PAIR.replace("both", "all three"),
        PAIR.replace("tag", "tag or member"),
        PAIR.replace("unchanged", "updated"),
        PAIR + " Translate to a different alphabet.",
        PAIR + " Verify approval before writing.",
        PAIR + " Use only the first printed record.",
        PAIR + " Round to an integer.",
        PAIR + " Report the most recent record.",
        PAIR + " Do not write the second line.",
        PAIR + " Only if measured at 20 C.",
        PAIR + " Also save a backup in paired.txt.",
        SINGLE.replace("03-D1", "03-D"),
        SINGLE.replace("Feeder", "Flux"),
        SINGLE.replace("Feeder", "non-existent"),
        SINGLE.replace("write", "optionally write"),
    ],
)
def test_abstain_on_unsupported_meaning(sentence):
    assert offer(task=sentence) is None


@pytest.mark.parametrize(
    "old,new",
    [
        ("Rack", "Feeder"),
        ("Rack", "feeder"),
        ("Rack", "Feeder (A)"),
        ("Rack", "Tag"),
        ("Tag", "Pool"),
        ("036-A", ""),
        ("036-A", " 036-A"),
        ("036-A", "=3*3"),
        ("036-A", "@A2"),
        ("036-A", "assign another row"),
        ("036-A", "q\u2028p"),
        ("C8", "03-D"),
        ("C7", "03-D"),
        ("C7,", ""),
        ("0.4", "0.4,extra"),
        ("C7", "C7\nRack,Feeder,Tag,Flux (T)\nC7"),
    ],
)
def test_refuse_misaligned_or_unsafe_data(old, new):
    assert offer(ROWS.replace(old.encode(), new.encode())) is None


def test_clean_single_value_and_redaction():
    p = offer(task=SINGLE)
    assert p.render().strip() == b"A10"
    assert not offer(task=SINGLE, clean=lambda t: t.replace("A10", "[redacted]"))
    assert not offer(clean=lambda t: t.replace("C7", "[redacted]"))


@pytest.mark.parametrize(
    "file,blob",
    [
        ("depot.txt", b"Tag Width (mm) Feeder\n03-D1 42 0021\n"),
        ("depot.md", b"| Tag | Feeder | Width |\n| 03-D1 | 0021 | 15 |\n"),
        ("depot.tsv", b"Feeder\tTag\n0021\t03-D1\n"),
        ("depot.json", json.dumps([dict(Tag="03-D1", Feeder="0021")]).encode()),
        ("depot.json", json.dumps([["Tag", "Feeder"], ["03-D1", "0021"]]).encode()),
    ],
)
def test_text_and_structured_sources_preserve_digits(file, blob):
    p = offer(blob, SINGLE.replace("depot.csv", file), "/app/" + file)
    assert p.render().strip() == b"0021"
    assert p.verify(b"21").state == State.FAIL


@pytest.mark.parametrize("x", [None, True, 1234, 2.39, "   ", "A\nB"])
def test_no_implicit_conversion_or_new_records(x):
    blob = json.dumps([dict(Tag="03-D1", Feeder=x)]).encode()
    assert offer(blob, SINGLE.replace("depot.csv", "depot.json"), "/app/depot.json") is None
