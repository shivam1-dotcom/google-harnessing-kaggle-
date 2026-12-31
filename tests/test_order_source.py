"""Keep the schedule's ordering reference separate from permission and publication."""

import pytest

from axiom.forms import positive_inputs, prepare
from axiom.project import complete
from axiom.requirements import Contracts
from axiom.schedules import Schedule
from tests.memory import project

SOURCE = "/app/register.csv"
TARGET = "/app/rates.csv"
CLAUSE = "Write rates.csv with one row per Asset ID in the order of register.csv."
TASK = (
    "Use the clear dimensions of a rectangular duct at steady state with a fully open section, "
    "uniform speed and constant density. Compute volumetric and mass flow rates.\n"
    "Read register.csv. " + CLAUSE + "\nAsset ID,Flow (L/s),Mass (kg/s)"
)
DATA = (
    b"Asset ID,Width (cm),Height (cm),Speed (m/s),Density (kg/m3),Revision,Status\n"
    b"04,10,20,5,1.2,V3,approved\n041,20,20,3,1.1,V3,approved\n"
)


def parse(text):
    return Contracts.parse(text, "/app")


@pytest.mark.parametrize(
    "order",
    [
        "in the row order of",
        "preserving the record order in",
        "matching the order of",
        "following the row order in",
        "in the same row order as",
        "in the same order as the input file",
        "in the order of",
        "keeping the entry order of",
        "in the order in",
    ],
)
def test_protected_source_is_never_an_extra_output(order):
    c = parse(TASK.replace("in the order of", order))
    assert c.sources == {SOURCE} and set(c.outputs) == {TARGET} and positive_inputs(c)
    with pytest.raises(ValueError):
        c.permit(SOURCE, explicit_update=True)
    assert c.permit(TARGET) == TARGET


@pytest.mark.parametrize(
    "sentence",
    [
        "Write the rows in order in rates.csv.",
        "Write a purchase order in rates.csv.",
        "Create a work order in rates.csv.",
        "Put the entries in the specified order in rates.csv.",
        "Write the assets in alphabetical order in rates.csv.",
        "Write the order of the records to rates.csv.",
        "Deliver the file containing the order in rates.csv.",
        "Write the records in reverse order in rates.csv.",
        "Write the words 'in the order of' to rates.csv.",
    ],
)
def test_order_language_can_describe_an_output(sentence):
    c = parse(sentence)
    assert not c.sources and c.permit(TARGET) == TARGET and set(c.outputs) == {TARGET}


def test_originally_combined_sentence_and_two_destinations():
    c = parse(
        "Read register.csv and write rates.csv in the same order as register.csv, then write notes.md."
    )
    assert c.sources == {SOURCE} and set(c.outputs) == {TARGET, "/app/notes.md"}
    assert positive_inputs(c)
    c = parse("Read register.csv. Write rates.csv and totals.csv in the order of register.csv.")
    assert c.sources == {SOURCE} and set(c.outputs) == {TARGET, "/app/totals.csv"}


def test_keep_a_separate_explicit_target_and_existing_archive_member():
    c = parse(CLAUSE + " Update register.csv.")
    assert set(c.outputs) == {SOURCE, TARGET} and SOURCE in c.sources
    with pytest.raises(ValueError):
        c.permit(SOURCE)
    c = parse("Write pack.zip containing rates.csv and notes.md.")
    assert c.members == {"/app/pack.zip": {"rates.csv", "notes.md"}}


@pytest.mark.parametrize(
    "replacement",
    [
        "Use one row per Asset ID in the order of register.csv. Write rates.csv.",
        CLAUSE,
        "Read other.csv and write rates.csv with one row per Asset ID in the same order as register.csv.",
        "Refer to the order of operations. " + CLAUSE,
        "Never inspect register.csv. " + CLAUSE,
        "Do not open register.csv. " + CLAUSE,
        "Use register.csv only after explicit approval. " + CLAUSE,
        "If permitted, read register.csv. " + CLAUSE,
        "Read register.csv. " + CLAUSE + " Do not read register.csv.",
    ],
)
@pytest.mark.asyncio
async def test_reference_alone_cannot_authorize_prefetch(replacement):
    text = TASK.replace("Read register.csv. " + CLAUSE, replacement)
    p, m = project({SOURCE: DATA, "/app/other.csv": DATA}, text, "E")
    assert not positive_inputs(p.io.contracts)
    assert await prepare(p.io, p.budget) is None
    assert ("read", SOURCE) not in m.requests and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        " or in the order of other.csv",
        " in ascending order",
        " except for 04",
        " and in the same order as register.csv",
        " or in reverse order",
    ],
)
async def test_unresolved_order_or_membership_does_not_choose_for_the_worker(extra):
    text = TASK.replace(CLAUSE, CLAUSE[:-1] + extra + ".")
    p, m = project({SOURCE: DATA, "/app/other.csv": DATA}, text, "E")
    assert await prepare(p.io, p.budget) is None and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        TASK,
        TASK.replace(" with one row", ". Use one row"),
        TASK.replace(" in the order of", " in the same row order as"),
        TASK.replace("register.csv", '"subdirectory/files to read.csv"'),
    ],
)
async def test_two_flow_rates_are_paired_in_the_original_order_and_sources_survive(text):
    path = SOURCE if "register.csv" in text else "/app/subdirectory/files to read.csv"
    p, m = project({path: DATA}, text, "E")
    view = await prepare(p.io, p.budget)
    assert isinstance(view, Schedule)
    p.plan(**view.compile({"flow": "width*height*speed", "mass": "density*flow"}))
    assert len(p.relations) == 4
    await p.first_save()
    await p.audit()
    assert complete(p.checks) and m.files[path] == DATA and len(m.promoted) == 1
    assert m.files[TARGET].splitlines()[1:] == [b"04,100,0.12", b"041,120,0.132"]
