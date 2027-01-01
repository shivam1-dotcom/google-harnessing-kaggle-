"""Plain text counts must be explicit, exact and traceable."""

import json

import pytest

from axiom.checks.sources import labelled, read_series
from axiom.forms import catalogued, index
from tests.memory import project
from tests.test_quantity_contract import accept, offer

SRC = "/app/material.txt"
DST = "/app/piece.txt"
JOB = "Read material.txt. Compute portion = mass / tray_count. Write the result in g to piece.txt as a number and unit."
DATA = {SRC: b"mass: 3 kg\ntray_count: 15\n"}


@pytest.mark.parametrize(
    "label",
    ["count", "Tray Count", "segment-count", "blade_count", "Module A bolt count", "M8_pin_Count"],
)
@pytest.mark.parametrize("value", ["0", "1", "13", "736254"])
@pytest.mark.parametrize("suffix", [".txt", ".md"])
def test_primary_count(label, value, suffix):
    text = f"revision: C03\nstatus: approved\n{label} = {value}\n"
    location = dict(path="/app/order" + suffix, field=label)
    (r,) = read_series(text.encode(), location)
    assert r.count_from_label and r.unit == "1" and r.value == int(value)
    assert "line 3" in r.source.locator and "integer count from label" in r.source.locator
    assert r.source.status == "approved" and r.source.revision == "C03"
    with pytest.raises(ValueError):
        labelled(text, label)


@pytest.mark.parametrize(
    "label",
    [
        "cost",
        "mass",
        "force",
        "quantity",
        "tip",
        "countdown",
        "discount",
        "account",
        "count rate",
        "rate per count",
        "length_per_count",
        "Wh-per-pulse-count",
        "time for one count",
        "no count",
        "ratio count",
        "cost by count",
        "count count",
        "error divided by count",
        "average cycle count",
        "ID count",
        "pass count per hour",
        "lot no",
        "count ID",
        "number",
        "scale",
        "offset",
        "fraction",
        "pct",
        "length (mm)",
        "count [m]",
    ],
)
def test_missing_physical_units_and_identifiers(label):
    with pytest.raises(ValueError):
        read_series(f"{label}: 9\n".encode(), dict(path=SRC, field=label))


@pytest.mark.parametrize(
    "value",
    [
        "",
        "0.0",
        "1.5",
        "0004",
        "004",
        "1e3",
        "-4",
        "+4",
        "2,000",
        "3/2",
        "1_000",
        "4?",
        "2 or 3",
        "10\ntray_count: 11",
    ],
)
def test_malformed_count(value):
    with pytest.raises(ValueError):
        read_series(f"tray_count: {value}\n".encode(), dict(path=SRC, field="tray_count"))


@pytest.mark.parametrize("suffix", [".log", ".html", ".rst", ".py", ".tex"])
def test_no_implicit_change_in_other_readers(suffix):
    with pytest.raises(ValueError):
        read_series(b"piece count: 5\n", dict(path="/app/a" + suffix, field="piece count"))


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("explicit", [False, True])
async def test_count_approval_tracks_basis(policy, explicit):
    data = {SRC: DATA[SRC].replace(b"15\n", b"15 1\n")} if explicit else DATA
    proposal, m = await offer(JOB, data, policy)
    assert proposal and proposal.expected == b"200 g\n"
    review = json.loads(proposal.preview())
    count = review["sources"]["tray_count"]
    assert count["unit"] == "1" and ("unit_basis" in count) != explicit
    assert "unit_basis" not in review["sources"]["mass"]
    await accept(proposal)
    assert proposal.receipt() and m.files[DST] == b"200 g\n" and m.files[SRC] == data[SRC]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        (b"15", b"0"),
        (b"15", b"12.5"),
        (b"15", b"009"),
        (b"15", b"1e2"),
        (b"3 kg", b"3"),
        (b"15", b"15\ntray_count: 15 1"),
        (b"15", b"15 kg"),
    ],
)
async def test_bad_divisor_or_missing_unit_never_promoted(change):
    proposal, m = await offer(JOB, {SRC: DATA[SRC].replace(*change)})
    assert proposal is None and not m.promoted


def test_governing_version_alone_establishes_count_basis():
    text = JOB.replace("material.txt", "first.txt and second.txt")
    inputs = {
        "/app/first.txt": b"tray_count: 3\nrevision: K1\nstatus: approved\n",
        "/app/second.txt": b"tray_count: 15 1\nrevision: K2\nstatus: current\nsupersedes: K1\n",
    }
    p, _ = project(inputs, text)
    catalog, _ = catalogued(p.io.contracts, index(inputs), printed_units=True)
    (record,) = catalog.values()
    assert record["value"] == "15" and record["files"] == ["/app/second.txt"]
    assert "unit_basis" not in record
