"""Asset identities constrain numeric authority even with a weak or missing locator."""

import io
import json
from decimal import Decimal

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.files import select_rows
from axiom.checks.reading import Reader
from axiom.checks.sources import read_primary, resolve
from axiom.forms import prepare
from tests.memory import project

ASSET = "B-003.n"
OLD = "Asset ID: B-003.n\nheight: 180 cm\nrevision: A\nstatus: approved\n"
CURRENT = "revision: C\nsupersedes: A\nheight: 2050 mm\nstatus: approved\nasset_id: B-003.n\n"
A = {"path": "old.txt", "field": "height"}
B = {"path": "new.txt", "field": "height"}
TASK = "Read old.txt and new.txt. Write answer.txt and note.txt."
PATH = "/app/answer.txt"
NOTE = "/app/note.txt"


def locations(rows):
    return [{"path": name, "field": "height"} for name in rows]


def plan(rows):
    return dict(
        inputs=[
            dict(key="h", value=1.8, unit="m", sources=locations(rows)),
            dict(key="w", value=25, unit="cm", sources=[dict(path="old.txt", field="width")]),
        ],
        calculations=[dict(key="area", expression="w*h", unit="m2")],
        outputs=[
            dict(path="answer.txt", text="area: {{area}} m2"),
            dict(path="note.txt", text="width: {{w}} cm"),
        ],
    )


@pytest.mark.parametrize("name", ["Asset ID", "asset_id", "ASSET-ID", "Asset  Id", "asset id"])
def test_labelled_identity_headers_do_not_change_the_identifier(name):
    x = read_primary(OLD.encode(), A)
    q = read_primary(CURRENT.replace("asset_id", name).encode(), {**B, "match": {"asset id": ASSET}})
    assert dict(q.entity) == dict(x.entity) == {"asset_id": ASSET}
    assert ASSET in q.source.locator and resolve([x, q], "m").value == Decimal("2.05")


@pytest.mark.parametrize("v", ["B-003.N", "b-003.n", "B-03.n", "B-003.n/X", "B-003"])
@pytest.mark.parametrize("fmt", ["json", "csv", "text"])
def test_printed_subject_independent_of_supplied_selector(v, fmt):
    def reading(first):
        if fmt == "text":
            return read_primary(
                (OLD if first else CURRENT.replace(ASSET, v)).encode(), A if first else B
            )
        issue = dict(
            kind="beam",
            asset_id=ASSET if first else v,
            height="180",
            unit="cm",
            status="approved",
            revision="A" if first else "C",
            supersedes="" if first else "A",
        )
        raw = (
            json.dumps(issue)
            if fmt == "json"
            else ",".join(issue) + "\n" + ",".join(issue.values()) + "\n"
        )
        path = ("earlier." if first else "issued.") + fmt
        return read_primary(raw.encode(), dict(path=path, field="height", match={"kind": "beam"}))

    x, y = reading(True), reading(False)
    for rows in ([x, y], [y, x]):
        assert resolve(rows, "m").state == State.UNKNOWN


@pytest.mark.parametrize("v", ["", "?", "=A1", "TBD", "unknown", "N/A", "-"])
def test_incomplete_identifier_is_not_a_wildcard(v):
    with pytest.raises(ValueError):
        read_primary(CURRENT.replace(ASSET, v).encode(), B)


@pytest.mark.parametrize(
    "bad",
    [
        {"asset id": "x"},
        {"revision": "C"},
        {"status": "approved"},
        {"height": "2050 mm"},
        {"asset ID": True},
        {"asset_id": 1},
        {"member": ASSET},
    ],
)
def test_user_filter_cannot_assert_asset_or_issue(bad):
    with pytest.raises(ValueError):
        read_primary(CURRENT.encode(), {**B, "match": bad})


@pytest.mark.parametrize(
    "raw",
    [
        (OLD + "asset_ID: other\n").encode(),
        (OLD + "asset-ID: " + ASSET + "\n").encode(),
        (OLD + "asset id: x\n").encode(),
    ],
)
def test_competing_identifiers_in_a_title_block(raw):
    with pytest.raises(ValueError):
        read_primary(raw, A)


@pytest.mark.parametrize("id_value", ["=A1", False, 1.5, None])
def test_uncertain_cell_must_not_become_an_identity(id_value):
    import openpyxl

    out = io.BytesIO()
    book = openpyxl.Workbook()
    sh = book.active
    sh.append(["asset ID", "height", "unit"])
    sh.append([id_value, 3, "cm"])
    book.save(out)
    book.close()
    with pytest.raises(ValueError):
        read_primary(out.getvalue(), dict(path="data.xlsx", sheet="Sheet", field="height"))


def inputs(now=CURRENT):
    return {"/app/old.txt": (OLD + "width: 25 cm\n").encode(), "/app/new.txt": now.encode()}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement,accepted",
    [
        (CURRENT, True),
        (CURRENT.replace("2050", "1800"), True),
        (CURRENT.replace(ASSET, "B-03.n"), False),
        (CURRENT.replace("asset_id: " + ASSET, ""), False),
        (CURRENT.replace("approved", "hold"), False),
        (CURRENT.replace("supersedes: A", ""), False),
        (CURRENT + "Asset-ID: other\n", False),
    ],
)
async def test_authority_controls_repair_and_independent_claim(replacement, accepted):
    files = inputs(replacement)
    p, m = project(files, TASK, "E")
    result = await p.run(**plan(["old.txt", "new.txt"]))
    changed = "2050" in replacement and accepted
    assert bool(result["unresolved"]) != accepted
    assert result["repairs"] == int(changed)
    assert m.files[PATH].strip() == (b"area: 0.5125 m2" if changed else b"area: 0.45 m2")
    assert m.files[NOTE].strip() == b"width: 25 cm" and sum(k == NOTE for _, k, _ in m.promoted) == 1
    assert all(m.files[k] == v for k, v in files.items())
    claim = await audit_claim(
        p.io,
        plan(["old.txt", "new.txt"])["inputs"],
        "h*w",
        {"path": "answer.txt", "field": "area"},
        "m2",
    )
    assert claim.check.state == (State.PASS if accepted else State.UNKNOWN)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "omitted,expected",
    [
        (CURRENT, "2.05"),
        (CURRENT.replace(ASSET, "P-22"), "1.8"),
        (CURRENT.replace("supersedes: A", ""), None),
        (CURRENT + "Asset ID: alternative\n", None),
        ("Notes only. No measurement.\n", "1.8"),
    ],
)
async def test_additional_named_record_must_bind_to_the_same_printed_asset(omitted, expected):
    p, _ = project(inputs(omitted), TASK, "E")
    rows, partial = await Reader(p.io).gather([A], (PATH,))
    choice = resolve(rows, "m", incomplete=partial)
    assert choice.value == (Decimal(expected) if expected else None)


@pytest.mark.asyncio
async def test_retain_printed_identity_when_column_names_vary():
    old = b"Asset ID,height,unit,status,revision\nB-003.n,180,cm,approved,A\n"
    p, _ = project(
        {
            "/app/a.csv": old,
            "/app/b.json": json.dumps(
                [
                    {
                        "asset_id": ASSET,
                        "height": "2050",
                        "unit": "mm",
                        "status": "approved",
                        "revision": "C",
                        "supersedes": "A",
                    }
                ]
            ).encode(),
        },
        "Read a.csv and b.json. Save result.txt.",
        "E",
    )
    rows, partial = await Reader(p.io).gather(
        [dict(path="a.csv", match={"Asset ID": ASSET}, field="height")], (PATH,)
    )
    assert not partial and resolve(rows, "m").value == Decimal("2.05")
    selected = select_rows(old, "/app/a.csv", id_field="Asset ID", ids=[ASSET], columns=["height"])
    assert selected["rows"][0][:3] == [1, ASSET, "180"]


@pytest.mark.asyncio
async def test_compact_table_checks_entity_before_writing():
    task = "Read dims.txt.\nWrite schedule.csv as one row for D37:\nID,Height (m)\n"
    for entity in ["D37", "D38"]:
        p, m = project({"/app/dims.txt": OLD.replace(ASSET, entity).encode()}, task, "E")
        f = await prepare(p.io, p.budget)
        if entity == "D37":
            assert f and len(f.symbols) == 1
            request = {"height": next(iter(f.symbols))}
            p.plan(**f.compile(request))
            await p.first_save(dependencies=f.versions)
            await p.audit()
            assert b"D37,1.8" in m.files["/app/schedule.csv"]
        else:
            assert f is None and not m.promoted


@pytest.mark.asyncio
async def test_changed_id_before_promotion_rejects_even_the_same_value():
    import taskbridge
    from axiom.repair import Regression

    task = "Read dims.txt.\nWrite schedule.csv as one row for D37:\nID,Height (m)\n"
    p, m = project({"/app/dims.txt": OLD.replace(ASSET, "D37").encode()}, task, "E")
    form = await prepare(p.io, p.budget)
    p.plan(**form.compile({"height": next(iter(form.symbols))}))
    m.files["/app/dims.txt"] = m.files["/app/dims.txt"].replace(b"D37", b"D38")
    with pytest.raises((Regression, taskbridge.TaskError)):
        await p.first_save(dependencies=form.versions)
    assert not m.promoted and "/app/schedule.csv" not in m.files


@pytest.mark.asyncio
async def test_weak_cross_asset_successor_never_overrides_an_approved_value():
    first = b"kind,asset id,height,unit,status,revision\nbeam,B-003.n,180,cm,approved,A\n"
    other = b"kind,asset_id,height,unit,status,revision,supersedes\nbeam,B-03.n,200,cm,approved,B,A\n"
    locator = {"path": "a.csv", "field": "height", "match": {"kind": "beam"}}
    p, m = project(
        {"/app/a.csv": first, "/app/b.csv": other}, "Read a.csv and b.csv. Write answer.txt.", "E"
    )
    rows, partial = await Reader(p.io).gather([locator], (PATH,))
    assert len(rows) == 2 and resolve(rows, "m", incomplete=partial).state == State.UNKNOWN
    assert not m.promoted
