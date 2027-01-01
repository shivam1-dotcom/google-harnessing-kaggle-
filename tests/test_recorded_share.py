"""A printed recipient count must survive into the balance and saved answer."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.recorded_share import RecordedShare
from axiom.quantity_request import prepare_quantity
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_contract import accept, offer

SRC = "/app/plan.md"
DEST = "/app/portion.txt"
BASE = "Read plan.md. Reserve trimming from steel mass. Divide the remainder equally among the recorded number of bins. Write the mass per bin in kg to portion.txt as a number and unit."
RAW = b"steel mass: 2 t\ntrimming: 14 kg\nbin count: 3\n"
FILES = {SRC: RAW}


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize(
    "action",
    [
        "Subtract the trimming from the steel mass. Split the remaining mass into the stated number of equal bins.",
        "Deduct trimming from steel mass. Allocate the remaining steel mass across the listed number of bins equally.",
        "The stated trimming is reserved within the steel mass. All the remaining mass goes into the recorded number of equal bins.",
        "Set aside trimming from steel mass. Distribute the balance evenly among the given number of bins.",
        "The listed trimming is withheld from steel mass. The remainder is divided into the stated number of equal bins.",
    ],
)
@pytest.mark.parametrize(
    "record", ["the mass per bin", "each bin's mass", "the mass of each bin", "one bin mass"]
)
async def test_equal_distribution_requires_the_printed_count(action, record, policy):
    s = f"Read plan.md. {action} Write {record} in kg to portion.txt as a number and unit."
    q, m = await offer(s, FILES, policy)
    assert q and q.expected == b"662 kg\n"
    calculation = q.spec.reduction
    assert isinstance(calculation, RecordedShare) and "recipients" in q.spec.formula
    proposal = json.loads(q.preview())
    assert proposal["sources"]["recipients"]["value"] == "3"
    assert "count" in proposal["sources"]["recipients"]["unit_basis"]
    assert proposal["basis"]["printed_fields"]["recipients"] == "bin count"
    assert q.spec.reduction.confirms(q.fields, "kg", Fraction(662))
    assert not q.spec.reduction.confirms(q.fields, "kg", Fraction(662) + Fraction(1, 1000000))
    await accept(q)
    assert m.files[SRC] == RAW and m.files[DEST] == q.expected and q.receipt()
    assert q.verify(b"666 kg\n").state is State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,data,out",
    [
        (
            "Divide source equally among the stated number of tanks. Report the volume of each tank in litres to portion.txt as a bare number.",
            b"source: 9 m3\ntank_count: 3\n",
            b"3000\n",
        ),
        (
            "Split cable into the listed number of equal reels. Write one reel length in in to portion.txt as a number only.",
            b"cable: 40 ft\nreel count: 8 1\n",
            b"60\n",
        ),
        (
            "Distribute storage evenly across the recorded number of loads. Write the energy per load in Wh to portion.txt as a number and unit.",
            b"storage: 1.2 kWh\nload count: 8\n",
            b"150 Wh\n",
        ),
        (
            "Share duration among the given number of shifts evenly. Save each shift's time in min to portion.txt as a number only.",
            b"duration: 4 h\nshift count: 8\n",
            b"30\n",
        ),
        (
            "The paths are set aside within the enclosure. The remaining land is split into the given number of equal lots. Write a single lot's area in square metres to portion.txt as a number without a unit.",
            b"enclosure: 2.5 ha\npaths: 4000 m2\nlot count: 7\n",
            b"3000\n",
        ),
    ],
)
async def test_explicit_additive_roles(text, data, out):
    q, m = await offer("Read plan.md. " + text, {SRC: data})
    assert q and q.expected == out
    await accept(q)
    assert m.files[DEST] == out and q.receipt()


@pytest.mark.asyncio
async def test_conserve_before_display_rounding():
    raw = RAW.replace(b"14 kg", b"10 kg")
    q, m = await offer(BASE.replace("unit.", "unit rounded to 2 decimal places."), {SRC: raw})
    assert q and q.expected == b"663.33 kg\n"
    rule = q.spec.reduction
    assert rule.confirms(q.fields, "kg", Fraction(1990, 3))
    assert not rule.confirms(q.fields, "kg", Fraction("663.33"))
    assert (
        replace(q, spec=replace(q.spec, formula="(stock - reserved)/3")).verify(q.expected).state
        is State.FAIL
    )
    assert (
        replace(q, spec=replace(q.spec, reduction=replace(rule, recipient="pack")))
        .verify(q.expected)
        .state
        is State.FAIL
    )
    await accept(q)
    assert m.files[DEST] == q.expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        (b"3\n", b"0\n"),
        (b"3\n", b"1 1\n"),
        (b"3\n", b"4.5 1\n"),
        (b"3\n", b"400 %\n"),
        (b"3\n", b"-2 1\n"),
        (b"3\n", b"3 m\n"),
        (b"3\n", b"3\nreserve: 2 kg\n"),
        (b"3\n", b"3\nbin_count: 3\n"),
        (b"bin count", b"pack count"),
        (b"bin count", b"count"),
        (b"14 kg", b"-1 kg"),
        (b"14 kg", b"2001 kg"),
        (b"14 kg", b"2000 kg"),
        (b"14 kg", b"14 m"),
        (b"steel mass", b"steel"),
        (b"trimming", b"machine loss"),
    ],
)
async def test_invalid_or_unaccounted_source(edit):
    q, m = await offer(BASE, {SRC: RAW.replace(*edit)})
    assert q is None and not m.promoted


@pytest.mark.parametrize(
    "change",
    [
        ("equally", "unequally"),
        ("equally", ""),
        ("mass per bin", "mass per tank"),
        ("mass per bin", "energy per bin"),
        ("kg", "kg/m"),
        ("kg", "J"),
        ("Reserve trimming", "Already exclude trimming"),
        ("Reserve", "Do not reserve"),
        ("trimming from steel mass", "steel mass from trimming"),
        ("from steel mass", "from net steel mass"),
        ("the recorded number", "an estimated number"),
        ("remainder", "trimming"),
        ("remainder", "available goods"),
        ("bins", "units"),
        ("Divide", "If approved divide"),
        ("Write", "Never write"),
        ("plan.md.", "plan.md. Add a spare portion."),
    ],
)
@pytest.mark.asyncio
async def test_contradictions_or_approximations_go_to_full_worker(change):
    q, m = await offer(BASE.replace(*change), FILES)
    assert q is None and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("proceed", [True, False])
async def test_recipient_revision_requires_new_review(proceed):
    def approve(_):
        if not proceed:
            runner.backing_file(SRC).write_bytes(RAW.replace(b"3\n", b"6\n"))
        return [call("save_result", {}, "approve")]

    async with Model([approve, "Stop.", "Stop."]) as m, server(m, "E") as url:
        runner = Evaluator(dict(FILES), BASE, m, real_storage=True)
        await runner.run(url)
    assert m.seen[0]["tools"][0]["function"]["name"] == "save_result"
    if proceed:
        assert runner.memory.files[DEST] == b"662 kg\n" and runner.logs[-1]["quantity_verified"]
    else:
        assert DEST not in runner.memory.files and not runner.memory.promoted


REPORT = "Report the volume of each tank in litres to portion.txt as a bare number."
VOLUME = "Read plan.md. Divide source equally among the stated number of tanks. "
WATER = {SRC: b"source: 9 m3\ntank_count: 3\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        ("Report", "The report"),
        ("Report", "For example, report"),
        ("Report", "Never report"),
        ("Report", "Do not report"),
        ("Report", "Would you report"),
        ("to portion", "in portion"),
        ("to portion.txt", "to plan.md"),
        ("portion.txt", "portion.tsv"),
        ("litres", "metres"),
        ("volume", "mass"),
        ("litres", "gallons"),
        ("litres", "litres or L"),
        (" to portion", " or m3 to portion"),
        (" as a bare number", ""),
        (" as a bare number", " as a bare number if approved"),
        ("litres", "litres after checking"),
        (" as a bare number", " as a number and unit"),
        ("Report", "The following report says to report"),
        (" as a bare number", " as a bare number or memo.md"),
        ("Report", "Unless requested, report"),
    ],
)
async def test_report_without_command_unit_or_scope_never_prompts(edit):
    p, m = project(WATER, VOLUME + REPORT.replace(*edit))
    assert DEST not in p.io.contracts.outputs
    q = await prepare_quantity(p.io, p.budget, "E")
    assert q is None and not m.requests


@pytest.mark.parametrize("ban", ["Do not", "Never", "Don't", "You must not", "You shall not"])
def test_retraction_takes_precedence_over_permission(ban):
    p, m = project(WATER, VOLUME + REPORT + " " + ban + " " + REPORT.lower())
    assert DEST in p.io.contracts.denied
    with pytest.raises(ValueError):
        p.io.contracts.permit(DEST)
    assert not m.requests


@pytest.mark.asyncio
async def test_same_stem_different_explicit_destination():
    q, m = await offer(VOLUME + REPORT.replace("portion.txt", "plan.txt"), WATER)
    assert q and q.spec.path == "/app/plan.txt"
    await accept(q)
    assert m.files[SRC] == WATER[SRC] and m.files["/app/plan.txt"] == b"3000\n"


def test_file_was_already_input():
    p, _ = project(WATER, "Read portion.txt. " + REPORT)
    assert DEST not in p.io.contracts.outputs
