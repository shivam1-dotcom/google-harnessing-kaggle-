"""Only an unchanged prefix of complete, successful single reads can qualify."""

import pytest

from axiom.calculation_draft import InitialReads
from axiom.checks.preview import summary
from axiom.io import sha

LEFT = "/app/left.txt"
RIGHT = "/app/right.txt"
VALUE = b"force: 7 kN\n"
FULL = summary(VALUE, LEFT)
SOURCES = {LEFT, RIGHT}


def test_only_complete_repeated_history():
    seq = InitialReads()
    seq.observe(1, SOURCES, LEFT, FULL)
    seq.observe(2, SOURCES, RIGHT, summary(b"travel: 400 mm\n", RIGHT))
    assert not seq.repeated(2, 2, SOURCES)
    seq.observe(3, SOURCES, LEFT, FULL)
    assert seq.repeated(3, 3, SOURCES)
    assert not seq.repeated(3, 4, SOURCES)
    assert not seq.repeated(4, 3, SOURCES)
    assert not seq.repeated(3, 3, {LEFT})
    assert not seq.repeated(3, 3, {LEFT, RIGHT, "/app/other.txt"})
    assert seq.versions == {LEFT: sha(VALUE), RIGHT: sha(b"travel: 400 mm\n")}
    assert VALUE.decode().strip() not in repr(seq)


@pytest.mark.parametrize(
    "fault",
    [
        "different source",
        "outside",
        "unread",
        "text reply",
        "change",
        "fresh same value",
        "no digest",
        "empty",
        "invalid",
        "count",
        "no body",
        "search",
        "limited",
        "cropped",
        "page",
        "continuation",
        "partial",
        "back to original",
    ],
)
def test_an_interruption_cannot_be_recovered_by_another_read(fault):
    seq = InitialReads()
    seq.observe(1, SOURCES, LEFT, FULL)
    seq.observe(2, SOURCES, RIGHT, FULL)
    view = dict(FULL)
    if fault == "different source":
        path = RIGHT
    elif fault == "outside":
        path = "/app/other.txt"
    else:
        path = LEFT
    if fault in {"change", "back to original", "different source"}:
        view = summary(b"force: 5 kN\n", path)
    elif fault == "fresh same value":
        view = summary(VALUE + b"\n", path)
    elif fault == "no digest":
        del view["sha256"]
    elif fault in {"empty", "invalid"}:
        view["sha256"] = "" if fault == "empty" else "0" * 63
    elif fault == "no body":
        view.pop("text")
    elif fault in {"page", "limited", "search", "cropped", "continuation", "partial"}:
        view.update(
            {
                "page": {"start": 2},
                "limited": {"omitted_rows": 1},
                "search": {"find": "force"},
                "cropped": {"omitted_chars": 1},
                "continuation": {"next": 1},
                "partial": {"partial_rows": True},
            }[fault]
        )
    if fault not in {"text reply", "unread"}:
        seq.observe(3, SOURCES if fault != "count" else set(), path, view)
    seq.observe(4, SOURCES, LEFT, FULL)
    assert not seq.repeated(4, 4, SOURCES)
    assert seq.versions == {LEFT: sha(VALUE), RIGHT: sha(VALUE)}


@pytest.mark.parametrize("copies", range(1, 7))
def test_all_declared_sources_are_needed(copies):
    seq = InitialReads()
    sources = [f"/app/file{i}.txt" for i in range(copies)]
    for turn, path in enumerate(sources, 1):
        seq.observe(turn, set(sources), path, FULL)
        assert not seq.repeated(turn, turn, set(sources))
    seq.observe(copies + 1, set(sources), sources[0], FULL)
    assert seq.repeated(copies + 1, copies + 1, set(sources))
