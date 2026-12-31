"""Preserve the exact identifier across arithmetic and primary evidence."""

import pytest

from axiom.forms import index
from axiom.quantity_request import prepare_quantity
from tests.memory import project

SRC = "/app/primary.csv"
DST = "/app/travel.txt"


def script(field, id_="W03", unit="mm"):
    return (
        f"Read primary.csv. For {field} {id_}, compute length = rod + tip. "
        f"Save the number and unit in {unit} to travel.txt."
    )


def readings(column, ext="csv"):
    data = (
        f"{column},rod [cm],tip [mm],revision,status,supersedes\n"
        "W3,21,1,V1,approved,\n"
        "W03,34,2,S1,approved,\n"
        "W03,29,3,S3,current,S1\n"
        "W03,82,9,S4,draft,S3\n"
        "w03,14,5,R1,approved,\n"
    )
    return data.replace(",", "\t" if ext == "tsv" else ",").encode()


@pytest.mark.asyncio
@pytest.mark.parametrize("ext", ["csv", "tsv"])
@pytest.mark.parametrize(
    "word,printed",
    [
        ("station", "STATION"),
        ("circuit", "Circuit"),
        ("equipment", "equipment"),
        ("element", "Element"),
        ("code", "code"),
        ("mark", "Mark"),
        ("asset_id", "Asset ID"),
        ("part_id", "part_id"),
        ("equipment_id", "equipment ID"),
        ("reference", "Reference"),
    ],
)
async def test_bind_one_requested_key_without_normalizing_its_value(word, printed, ext):
    path = SRC.replace(".csv", "." + ext)
    src = readings(printed, ext)
    p, mem = project({path: src}, script(word).replace(".csv", "." + ext))
    offer = await prepare_quantity(p.io, p.budget, "E")
    assert offer and offer.expected == b"293 mm\n"
    for row in offer.fields.values():
        assert row["match"] == {word: "W03"}
    for locations in offer.project.readings.values():
        assert len(locations) == 1
        assert locations[0]["match"] == {printed: "W03"}
    assert offer.spec.path == DST and not mem.promoted and mem.files[path] == src


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    ["status", "frame", "unit", "name", "value", "revision", "supersedes", "rod", "voltage", "source"],
)
async def test_ordinary_labels_are_not_implicitly_promoted_to_entity_columns(name):
    p, mem = project({SRC: readings(name)}, script(name))
    assert not await prepare_quantity(p.io, p.budget, "E")
    assert not mem.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "variant",
    [
        "conflicting id",
        "different key",
        "missing revision",
        "blank id",
        "duplicate header",
        "ambiguous scale",
        "column also a value",
        "misleading unit",
        "partial identifier",
    ],
)
async def test_ambiguous_identifier_is_never_a_sufficient_match(variant):
    src = readings("station")
    if variant == "conflicting id":
        rows = src.decode().splitlines()
        src = "\n".join(("id," if i == 0 else f"{i},") + r for i, r in enumerate(rows)).encode()
    elif variant == "different key":
        src = readings("circuit")
    elif variant == "missing revision":
        src = src.replace(b"S3,current,S1", b"S3,current,")
    elif variant == "blank id":
        src = src.replace(b"W03,", b",")
    elif variant == "duplicate header":
        src = src.replace(b"station,rod", b"station,STATION")
    elif variant == "ambiguous scale":
        src = src.replace(b"tip [mm]", b"tip [mm or m]")
    elif variant == "column also a value":
        src = src.replace(b"station,", b"station [cm],")
    elif variant == "misleading unit":
        src = src.replace(b"tip [mm]", b"tip [Pa]")
    else:
        src = src.replace(b"W03", b"W030")
    p, mem = project({SRC: src}, script("station"))
    assert not await prepare_quantity(p.io, p.budget, "C")
    assert not mem.promoted


@pytest.mark.parametrize("label", ["station", "circuit", "equipment"])
def test_no_global_reinterpretation_of_measurement_columns(label):
    source = f"asset,{label} [m]\nM1,1.05\n".encode()
    groups = index({SRC: source})
    assert list(groups) == [(label, (("asset", "M1"),))]
