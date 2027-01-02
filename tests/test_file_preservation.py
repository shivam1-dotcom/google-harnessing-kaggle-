"""Scope a preservation request to the exact paths that the user named."""

import pytest

from axiom.requirements import Contracts


@pytest.mark.parametrize(
    "phrase",
    [
        "Keep {name} unchanged",
        "Leave {name} untouched",
        "Leave the file {name} unmodified",
        "Preserve {name}",
        "Please preserve the original {name}",
        "When the permit is not signed, preserve {name} and return WAIT",
        "If the tests failed, keep {name} unchanged and reply STOP exactly",
        "If the value is missing, leave {name} as is and report the gap",
        "{name} must remain unchanged",
        "{name} shall be left untouched",
        "{name} must not be overwritten",
        "Do not modify {name}",
        "Never overwrite the file {name}",
    ],
)
@pytest.mark.parametrize(
    "name,expected",
    [
        ("drawing.dxf", "drawing.dxf"),
        ("`visits/issue-B.xlsx`", "visits/issue-B.xlsx"),
        ('"field readings.csv"', "field readings.csv"),
        ("/workspace/sub/log.md", "sub/log.md"),
    ],
)
def test_preserved_name_is_not_a_writable_fallback(phrase, name, expected):
    text = "Read measurements.tsv. " + phrase.format(name=name) + "."
    c = Contracts.parse(text, "/workspace")
    absolute = "/workspace/" + expected
    assert absolute in c.denied
    for spell in (absolute, expected, "./" + expected):
        for update in (True, False):
            with pytest.raises(ValueError):
                c.permit(spell, explicit_update=update)
    assert "/workspace/measurements.tsv" in c.sources
    assert not c.no_file_writes
    assert absolute in c.brief()["protected"]


@pytest.mark.parametrize(
    "directive",
    [
        "Preserve x.csv and y.csv. Write z.csv.",
        "Keep x.csv, y.csv unchanged and write z.csv.",
        "Read origin.tsv, then leave x.csv and y.csv untouched. Write z.csv.",
        "Write z.csv, but keep x.csv and y.csv unmodified.",
        "Please preserve the files x.csv, and y.csv. Write z.csv.",
        "x.csv and y.csv must remain unchanged. Write z.csv.",
        "Write z.csv. Preserve x.csv. Leave y.csv unchanged.",
        "Write z.csv and preserve x.csv and y.csv.",
        "Write z.csv. Do not edit x.csv or y.csv.",
    ],
)
def test_a_list_does_not_apply_to_the_next_destination(directive):
    c = Contracts.parse(directive, "/app")
    assert c.denied == {"/app/x.csv", "/app/y.csv"}
    assert c.permit("z.csv") == "/app/z.csv"
    assert not c.no_file_writes


@pytest.mark.parametrize(
    "words",
    [
        "Keep the column order of x.csv unchanged.",
        "Preserve formatting in x.csv.",
        "Keep x.csv up to date.",
        "Preserve the sample ID in x.csv.",
        "Do not preserve x.csv.",
        "Never keep x.csv unchanged.",
        "For example, keep x.csv unchanged.",
        "The note should say 'leave x.csv unchanged'.",
        "An engineer might leave x.csv unchanged.",
        "Keep x.csv and the memo consistent.",
        'Record the sentence "Preserve x.csv".',
        "Archive the input as x.csv without changing its format.",
    ],
)
def test_preserving_an_attribute_or_quoting_an_example_does_not_forbid_the_file(words):
    c = Contracts.parse("Write x.csv. " + words, "/app")
    assert "/app/x.csv" not in c.denied
    assert c.permit("x.csv") == "/app/x.csv"


def test_scoped_prior_name_cannot_be_updated_through_a_later_alias():
    c = Contracts.parse("In results/, write a.csv and b.csv. Keep a.csv unchanged.", "/app")
    assert "/app/results/a.csv" in c.outputs and "/app/results/b.csv" in c.outputs
    assert c.permit("results/b.csv") == "/app/results/b.csv"
    with pytest.raises(ValueError):
        c.permit("results/a.csv", explicit_update=True)


@pytest.mark.parametrize("stem", ["peak", "voltage", "store", "new", "write", "modified"])
def test_verb_looking_path_words_do_not_cross_the_boundary(stem):
    c = Contracts.parse(f"Preserve archive/{stem}.tsv. Write {stem}.tsv.", "/app")
    assert c.denied == {f"/app/archive/{stem}.tsv"}
    assert c.permit(stem + ".tsv") == "/app/" + stem + ".tsv"
