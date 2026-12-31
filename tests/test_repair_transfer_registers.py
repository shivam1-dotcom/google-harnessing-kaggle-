"""A route into one JSON register must not conceal another issued record."""

import json

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.reading import Reader
from axiom.checks.registers import read_tables
from axiom.checks.sources import read_primary
from axiom.checks.template import label
from tests.memory import project

PATH = "/app/pump.json"
RATE = "/app/rate.txt"
RECORD = "/app/record.csv"
TASK = "Read pump.json. Use the approved flow rate. Write rate.txt and record.csv."
ID = {"ID": "P-002"}
OLD = {**ID, "feed": 2.25, "unit": "L/s", "revision": "G2", "status": "approved"}
NEW = {**ID, "feed": 3500, "unit": "mL/s", "revision": "A11", "status": "current", "supersedes": "G2"}


def flow(data, path, draft, *, match=True):
    ref = dict(path=PATH, field="feed", json_path=path)
    if match:
        ref["match"] = ID
    plan = dict(
        inputs=[dict(key="flow", unit="L/s", value=draft, sources=[ref])],
        calculations=[dict(key="converted", expression="flow", unit="m3/h")],
        outputs=[
            dict(path=RATE, text="Feed {{flow}} L/s"),
            dict(path=RECORD, rows=[["Rate [m3/h]"], ["{{converted}}"]]),
        ],
    )
    return {PATH: json.dumps(data).encode(), "/app/claim.md": b"feed: 2.25 L/s\n"}, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("layout", ["index", "sibling", "object"])
async def test_linked_history_is_not_invisible_to_a_narrow_locator(layout, reverse):
    if layout == "index":
        data = {"history": [NEW, OLD] if reverse else [OLD, NEW]}
        route = ["history", "1" if reverse else "0"]
    elif layout == "sibling":
        data = {"schedule": [OLD], "release": [dict(NEW, ID="P-02"), NEW]}
        route = ["schedule"]
    else:
        # The key "0" does not index the parent object's own reading.
        data = {**NEW, "0": OLD}
        route = ["0"]
    files, plan = flow(data, route, 3.5 if reverse else 2.25)
    p, mem = project(files, TASK, "E")
    check = await audit_claim(p.io, plan["inputs"], "flow", dict(path="claim.md", field="feed"), "L/s")
    assert check.check.state == State.FAIL and check.check.expected == "3.5"
    results = await p.run(**plan)
    assert not results["unresolved"] and not p.graph.pending()
    assert mem.files[RATE] == b"Feed 3.5 L/s\n"
    assert mem.files[RECORD] == b"Rate [m3/h]\n12.6\n"
    assert set(p.changed) == (set() if reverse else {RATE, RECORD})
    assert sorted(r.source.revision for r in p.evidence["flow"]) == ["A11", "G2"]
    assert mem.files[PATH] == files[PATH]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "variant", ["unfiltered", "disconnected", "malformed", "other", "draft", "latest"]
)
async def test_addressed_history_cannot_grant_unsupported_authority(variant):
    peer = dict(NEW)
    if variant == "disconnected":
        del peer["supersedes"]
    if variant == "malformed":
        del peer["unit"]
    if variant == "other":
        peer["ID"] = "P-02"
    if variant == "draft":
        peer["status"] = "draft"
    target = 1 if variant == "latest" else 0
    draft = 2.25 if variant in {"other", "draft"} else 3.5
    files, plan = flow([OLD, peer], [target], draft, match=variant != "unfiltered")
    p, mem = project(files, TASK, "E")
    results = await p.run(**plan)
    assert not results["repairs"] and mem.step == 1
    assert bool(results["unresolved"]) == (variant in {"unfiltered", "disconnected", "malformed"})
    assert mem.files[RATE] == f"Feed {draft} L/s\n".encode()


@pytest.mark.parametrize("caption", ["Flux (kW) [W]", "Flux (kW) (W)", "Flux [kW] (W)"])
def test_two_printed_scales_must_agree_in_either_order(caption):
    raw = json.dumps({caption: 26}).encode()
    with pytest.raises(ValueError, match="disagree"):
        read_primary(raw, dict(path="record.json", field=caption))


@pytest.mark.parametrize("caption", ["Flux (kW) [W]", "Flux [kW] (W)"])
def test_worksheet_cannot_choose_one_of_two_different_scales(caption):
    from openpyxl import Workbook

    book = Workbook()
    try:
        with pytest.raises(ValueError):
            label(book.active.cell(1, 1, caption))
    finally:
        book.close()


def test_coordinate_or_location_qualifiers_are_not_extra_units():
    field = "Rate (east) [kW]"
    raw = json.dumps({field: 14}).encode()
    row = read_primary(raw, dict(path="a.json", field=field))
    assert row.unit == "kW" and row.field == "rate (east)"


@pytest.mark.asyncio
@pytest.mark.parametrize("heading", ["feed (mL/s) [L/s]", "feed [L/s] (mL/s)"])
async def test_conflicting_second_scale_cannot_make_a_peer_invisible(heading):
    files, plan = flow([OLD], [], 3.5)
    new = {k: v for k, v in NEW.items() if k not in {"unit", "feed"}}
    files["/app/peer.json"] = json.dumps([{**new, heading: 3500}]).encode()
    p, mem = project(files, "Read peer.json. " + TASK, "E")
    results = await p.run(**plan)
    assert results["unresolved"] and mem.step == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["approved", "superseded", "draft"])
async def test_same_id_cannot_change_from_volume_to_flow_across_a_live_link(status):
    historical = dict(OLD, status=status, unit="m3")
    files, plan = flow([historical, NEW], [], 2.8)
    p, mem = project(files, TASK, "E")
    result = await p.run(**plan)
    if status == "draft":
        assert not result["unresolved"] and mem.files[RATE] == b"Feed 3.5 L/s\n"
    else:
        assert result["unresolved"][0]["state"] == "UNKNOWN" and mem.step == 1
        assert mem.files[RATE] == b"Feed 2.8 L/s\n"


@pytest.mark.asyncio
async def test_indexed_queries_share_one_decode_but_never_a_different_version(monkeypatch):
    rows = [dict(OLD, ID=f"T-{i:03d}", feed=i + 10) for i in range(27)]
    raw = json.dumps({"ledger": rows}).encode()
    p, mem = project({PATH: raw}, TASK, "E")
    reader = Reader(p.io)
    loads = json.loads
    decoded = []

    def track(value, *args, **kwargs):
        if value == raw:
            decoded.append(True)
        return loads(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", track)
    for i in (14, 3, 20, 4, 1, 25, 13, 6, 24, 23, 0, 2):
        loc = dict(path=PATH, json_path=["ledger", str(i)], field="feed", match={"ID": rows[i]["ID"]})
        group, incomplete = await reader.gather([loc], (RATE,))
        assert not incomplete and len(group) == 1 and group[0].value == i + 10
    assert len(reader.parsed) <= 8 and mem.requests.count(("read", PATH)) == 1
    rows[i]["feed"] = 77
    changed = json.dumps({"ledger": rows}).encode()
    assert read_primary(changed, loc, cache=reader.parsed).value == 77
    assert len(decoded) == 1


def test_matching_headings_share_records_and_late_aliases_do_not_mutate_them():
    def register(*rows):
        return read_tables(json.dumps(rows).encode(), PATH)[0]

    plain = register(OLD, NEW)
    assert plain.view(ID).rows is plain.rows
    alias = {**NEW, "id": ID["ID"]}
    with pytest.raises(ValueError, match="repeated"):
        register(OLD, alias).view(ID)
    del alias["ID"]
    mixed = register(OLD, alias)
    assert mixed.view(ID).select(ID) == [(0, OLD), (1, NEW)]
    assert mixed.rows[1] == alias


@pytest.mark.asyncio
async def test_the_printed_selector_can_be_a_project_specific_column():
    old, new = dict(OLD), dict(NEW)
    for row in (old, new):
        row["train"] = row.pop("ID")
    files, plan = flow([old, new], ["0"], 2.25)
    plan["inputs"][0]["sources"][0]["match"] = {"train": ID["ID"]}
    p, mem = project(files, TASK, "E")
    result = await p.run(**plan)
    assert not result["unresolved"] and mem.files[RATE] == b"Feed 3.5 L/s\n"


@pytest.mark.asyncio
async def test_unversioned_record_does_not_hide_a_conflicting_issued_sibling():
    old = {**ID, "feed": 2.25, "unit": "L/s"}
    files, plan = flow({"survey": old, "approval": NEW}, ["survey"], 3.5)
    p, mem = project(files, TASK, "E")
    result = await p.run(**plan)
    assert result["unresolved"] and mem.step == 1
    assert mem.files[RATE] == b"Feed 3.5 L/s\n"
