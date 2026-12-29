"""Don't infer a destination merely from a noun, path component or example."""

from itertools import product

import pytest

from axiom.measurement import requested
from axiom.requirements import Contracts
from axiom.transfer import Transfer

QUERIES = {"probe_name": "plant:probe_name"}
TARGET = "/app/results.txt"
ORIGIN = "/app/parts.csv"


def parse(prompt):
    return Contracts.parse(prompt, "/app")


@pytest.mark.parametrize(
    "s",
    [
        "Record ID in parts.csv refers to this item.",
        "Store stock in parts.csv has been set to zero.",
        "Look up the missing record in parts.csv.",
        "Read the map of the store in parts.csv.",
        "See the tenant copy at parts.csv.",
        "The production record in parts.csv is incomplete.",
        "Store is in parts.csv.",
        "Consult the inventory record in parts.csv.",
        "Set a record in the application. See parts.csv.",
        "Refer to the data store in parts.csv.",
        "Use data/copy.csv, private/store.md and record/parts.csv.",
        "The archive record in parts.csv is supplied.",
        "The output record in parts.csv refers to a sheet.",
        "The package copy at parts.csv contains two items.",
        "If a responsible person approves, store a notice in parts.csv.",
        "Store new readings in parts.csv only if approved.",
        "Record the label in parts.csv when released.",
        "The supplied copy of results.txt comes from parts.csv.",
        "Store only in the app. Use parts.csv for reference.",
        "For example, store items in parts.csv.",
        "Check the values before deciding whether to copy anything into parts.csv.",
    ],
)
def test_no_new_hard_outputs_for_nouns_and_conditions(s):
    c = parse(s)
    assert not {k for k, v in c.outputs.items() if v.strength == "hard"}
    assert not Transfer.bind(c, QUERIES)


@pytest.mark.parametrize("verb", ["store", "record", "copy"])
@pytest.mark.parametrize(
    "spec",
    [
        "Please {v} the returned identifier verbatim in results.txt.",
        "You must {v} the exact returned value in results.txt.",
        "{v} the returned text unchanged to results.txt.",
    ],
)
def test_application_allows_direct_copy_only_for_an_explicit_object(verb, spec):
    c = parse("Query probe_name. " + spec.format(v=verb))
    assert set(c.outputs) == {TARGET} and not c.apps
    assert Transfer.bind(c, QUERIES)
    for op in ("round it", "prefix the value", "double the number", "translate the name"):
        change = parse("Query probe_name. " + op + ". " + spec.format(v=verb))
        assert not Transfer.bind(change, QUERIES)


@pytest.mark.parametrize("verb", ["store", "copy", "record"])
@pytest.mark.parametrize(
    "task",
    [
        "Read parts.csv. Then {v} a summary in results.txt.",
        "Use parts.csv to {v} the selected line into results.txt.",
        "{v} the current value from parts.csv to results.txt.",
        "Read parts.csv and {v} the result as results.txt.",
    ],
)
def test_source_keeps_its_role_with_two_clauses(verb, task):
    c = parse(task.format(v=verb))
    assert set(c.outputs) == {TARGET} and c.sources == {ORIGIN}
    assert c.permit(TARGET) == TARGET
    with pytest.raises(ValueError):
        c.permit(ORIGIN)


@pytest.mark.parametrize(
    "task",
    [
        "Copy parts.csv to results.txt and review the record in metadata.txt.",
        "Copy the file parts.csv as results.txt, then read changes.md.",
        "Use the shop record in parts.csv to write results.txt.",
    ],
)
def test_source_access_can_continue_after_target(task):
    c = parse(task)
    assert set(c.outputs) == {TARGET} and ORIGIN in c.sources and not c.apps


@pytest.mark.parametrize(
    "mark,verb", product(["- ", "• ", "1. ", "* "], ["write", "modify", "copy", "store", "record"])
)
def test_negative_list_blocks_every_target_then_ends(mark, verb):
    c = parse(
        f"Never {verb} data into these files:\n{mark}parts.csv\n{mark}work.md\nWrite results.txt."
    )
    assert c.denied == {ORIGIN, "/app/work.md"}
    assert set(c.outputs) == {TARGET}
    with pytest.raises(ValueError):
        c.permit("parts.csv")


@pytest.mark.parametrize(
    "second", ["Write results.txt.", "Store the facts in results.txt.", "You must save results.txt."]
)
def test_optional_file_list_has_a_boundary(second):
    c = parse("Optional outputs:\n- facts.txt\n- daily.csv\n" + second)
    assert c.outputs[TARGET].strength == "hard"
    assert {k for k, v in c.outputs.items() if v.strength == "soft"} == {
        "/app/facts.txt",
        "/app/daily.csv",
    }


def test_prompt_words_are_shared_by_contract_and_measurement_reader():
    c = parse("Read probe_name. Convert the result from cm to m. Store the value in results.txt.")
    assert set(c.outputs) == {TARGET} and requested(c, QUERIES)
    assert not Transfer.bind(c, QUERIES)
    guarded = parse(
        "Only if results.txt is missing, call probe_name and store the value in results.txt."
    )
    assert set(guarded.outputs) == {TARGET} and not requested(guarded, QUERIES)
    (gate,) = guarded.conditions["probe_name"]
    assert not gate.exists and gate.path == TARGET


def test_application_operation_can_still_be_required():
    c = parse("Record in the application and send the report. Use parts.csv.")
    assert c.apps and c.sources == {ORIGIN}


def test_no_negative_permission_superseded_by_copy():
    c = parse("Use parts.csv. Do not copy the result to report.md. Copy parts.csv to results.txt.")
    assert c.denied == {"/app/report.md"}
    assert set(c.outputs) == {TARGET} and c.sources == {ORIGIN}
