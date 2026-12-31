"""Cross-format controls for a single transaction, including changed evidence."""

from __future__ import annotations

import copy

import pytest

from axiom import envelopes, report, workbook_template
from axiom.tools import TOOLS, catalog
from tests.memory import project
from tests.test_linked_geometry import AREA, IFC, PLAN, RISE, scenario
from tests.test_workbook_template import BOOK, ORIGINAL, SHEET, template

MEMO = "/app/summary.md"
PAPER = "/app/plan-review.pdf"
REFERENCE = "/app/reference.txt"
CURRENT = "/app/current.csv"
OFFSETS = "/app/offsets.csv"
AFFECTED = {PLAN, IFC, AREA, BOOK, MEMO, PAPER}
INDEPENDENT = {REFERENCE, RISE}
ALL = AFFECTED | INDEPENDENT


def basis(book, page):
    tab = book.create_sheet("Basis")
    tab.append(["value", "unit"])
    tab.append([7, "m"])


def proposal(clean=False, *, gate=False, conflict=False, second=False):
    files, task, plan = scenario(clean)
    files[ORIGINAL] = template(basis)
    if conflict:
        files[CURRENT] += b"g,5400,mm,approved,I3,,SITE-2\n"
    task = (
        "Read blank.xlsx. "
        + task
        + (
            " Write areas.xlsx as a copy of the supplied form with live formulas on sheet Area."
            " Use C5 for length and C6 for breadth, both in m. Show area in C8 and area plus 12.5% in C9."
            " Write summary.md and plan-review.pdf with measured area and area including allowance in m2."
            " Include a bar comparison in the PDF. Write reference.txt with the length from the Basis tab."
        )
    )
    if gate:
        task += " If the governing revision is ambiguous, do not write files."
    for item in plan["inputs"]:
        if item["key"] == "breadth":
            item.update(unit="m", value=1.5 if second else 2)
    plan["inputs"].append(
        dict(
            key="reserve",
            unit="m",
            value=7,
            sources=[dict(path=ORIGINAL, sheet="Basis", field="value")],
        )
    )
    plan["calculations"].append(dict(key="adjusted", unit="m2", expression="floor_space*(1+0.125)"))
    text = "M-31\nMeasured {{floor_space}} m2\nIncluding allowance {{adjusted}} m2"
    plan["outputs"].extend(
        [
            dict(
                path=BOOK,
                sheet=SHEET,
                template=ORIGINAL,
                bindings={
                    "C5": "{{run}}",
                    "C6": "{{breadth}}",
                    "C8": "{{floor_space:formula}}",
                    "C9": "{{adjusted:formula}}",
                },
            ),
            dict(path=MEMO, text=text),
            dict(
                path=PAPER,
                text=text,
                rows=[
                    ["Area by basis", "m2"],
                    ["Measured", "{{floor_space}}"],
                    ["With allowance", "{{adjusted}}"],
                ],
            ),
            dict(path=REFERENCE, text="{{reserve}} m"),
        ]
    )
    return files, task, plan


def build(arm="E", **options):
    files, task, spec = proposal(**options)
    p, m = project(files, task, arm)
    p.plan(**spec)
    return p, m, files


def tool(task):
    [linked] = [t["function"] for t in catalog(task) if t["function"]["name"] == "linked_outputs"]
    return linked


def test_static_menu():
    baseline = copy.deepcopy(TOOLS)
    original = tool("Read data.csv. Write note.txt.")
    _, task, _ = proposal()
    linked = tool(task)
    assert envelopes.HELP in linked["description"]
    assert report.HELP in linked["description"]
    assert "supplied XLSX form" in linked["description"]
    assert "template" in linked["parameters"]["properties"]["outputs"]["items"]["properties"]
    assert "bindings" in linked["parameters"]["properties"]["outputs"]["items"]["properties"]
    assert original == tool("Read data.csv. Write note.txt.")
    assert TOOLS == baseline
    assert tool(task) == linked


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("arm", "BCDE")
def test_static_fanout(arm, reverse):
    files, task, spec = proposal()
    if reverse:
        spec["outputs"].reverse()
        files = dict(reversed(list(files.items())))
    p, m = project(files, task, arm)
    p.plan(**spec)
    assert set(p.specs) == ALL
    assert set(p.drawing_inputs) == {IFC, PLAN}
    for dimension in ("run", "breadth"):
        assert set(p.graph.outputs(dimension)) == AFFECTED
    assert set(p.graph.outputs("reserve")) == {REFERENCE}
    assert set(p.graph.outputs("rise")) == {IFC, RISE}
    assert not (AFFECTED & INDEPENDENT) and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BE")
async def test_preflight_inputs(arm):
    p, m, files = build(arm)
    await workbook_template.bind(p)
    seen = await p.frame_guard()
    assert {CURRENT, OFFSETS} <= set(seen)
    assert p.template_versions.keys() == {ORIGINAL}
    assert p.io.contracts.sources == set(files)
    assert not m.promoted and not m.step


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BCDE")
@pytest.mark.parametrize("gate", [True, False])
async def test_preflight_hold(arm, gate):
    p, m, files = build(arm, gate=gate, conflict=True)
    with pytest.raises(
        ValueError, match=r"conflicting applicable readings|unresolved geometry evidence"
    ):
        await p.first_save()
    assert m.files == files and not m.promoted and not p.io.written
    assert not p.layouts.accepted and not p.reports.committed


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BE")
async def test_preflight_requires_governing_issue_for_every_output(arm):
    p, m, _ = build(arm, gate=True, second=True)
    assert p.io.contracts.require_issue
    await workbook_template.bind(p)
    sources = await p.verify_issue()
    assert sources.keys() >= p.io.contracts.sources
    assert p.facts["run"].magnitude == 5
    assert p.facts["breadth"].magnitude == 2
    assert p.facts["floor_space"].magnitude == 10
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("target", sorted(ALL))
async def test_preflight_keep_every_original(target):
    from axiom.repair import Regression

    p, m, files = build()
    m.files[target] = b"Existing customer file"
    with pytest.raises(Regression, match="initial output already exists"):
        await p.first_save()
    assert m.files == {**files, target: b"Existing customer file"}
    assert not m.promoted and not m.step


@pytest.mark.asyncio
async def test_preflight_versions_before_the_first_native_call(monkeypatch):
    p, m, files = build("B")

    async def inspect_boundary(path, spec, previous=None):
        assert set(p.template_versions) == {ORIGINAL}
        assert CURRENT in p.drawing_sources
        assert all(p.source_versions[k] == v for k, v in p.drawing_sources.items())
        assert "run" in p.observers[CURRENT]
        assert "breadth" in p.observers[OFFSETS]
        assert not p.audit_complete and not p.evidence
        raise RuntimeError("stop at composition boundary")

    monkeypatch.setattr(p, "compose", inspect_boundary)
    with pytest.raises(RuntimeError, match="composition boundary"):
        await p.first_save()
    assert m.files == files and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["error", "cancel"])
async def test_preflight_aborted_drawings_do_not_retain_candidate_evidence(monkeypatch, reason):
    import asyncio

    p, m, files = build()
    interrupted = asyncio.CancelledError if reason == "cancel" else ValueError
    old = copy.deepcopy((p.layouts.accepted, p.reports.proposed))

    async def stop(path, spec, previous=None):
        # An abort may follow native verification of an earlier member.
        # Deliberately use non-credentials as sentinels.
        p.layouts.accepted.setdefault(PLAN, []).append((b"a", ()))
        p.reports.proposed[PAPER] = object()
        raise interrupted("member rejected")

    monkeypatch.setattr(p, "compose", stop)
    with pytest.raises(interrupted, match="member rejected"):
        await p.first_save()
    assert m.files == files and not p.saved and not m.step
    assert (p.layouts.accepted, p.reports.proposed) == old
    assert not p.reports.committed


def reopen(files, *, length, breadth):
    from dataclasses import replace

    from axiom.checks.envelope_geometry import inspect
    from tests.test_linked_geometry import known
    from tests.test_printed_report import read as read_pdf
    from tests.test_workbook_template import read as read_workbook

    area = length * breadth
    adjusted = area * 1.125
    assert files[AREA] == f"area_m2\n{area:g}\n".encode()
    assert files[MEMO] == f"M-31\nMeasured {area:g} m2\nIncluding allowance {adjusted:g} m2\n".encode()
    assert files[RISE] == b"1700 mm\n" and files[REFERENCE] == b"7 m\n"
    assert read_workbook(files[BOOK], extra=("Basis",)) == (length, breadth, area, adjusted)
    assert read_workbook(files[BOOK], False, ("Basis",))[-2:] == ("=$C$5*C6", "=C8*(1+0.125)")
    text = read_pdf(files[PAPER])
    assert f"Measured {area:g} m2" in text
    assert f"Including allowance {adjusted:g} m2" in text
    assert f"Measured {area:g} With allowance {adjusted:g}" in text
    for path in (PLAN, IFC):
        target = replace(known(path)[0], dx=length, dy=breadth)
        envelopes.confirm(path, (target,), inspect(path, files[path]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arm,clean,second",
    [
        ("B", False, False),
        ("C", False, False),
        ("D", False, True),
        ("E", False, False),
        ("E", True, False),
    ],
)
async def test_native_complete_publication(arm, clean, second):
    from axiom.project import complete

    p, m, files = build(arm, clean=clean, second=second)
    await p.first_save()
    first = p.saved.copy()
    assert set(first) == ALL and set(p.source_versions) >= set(p.drawing_sources)
    reopen(first, length=5 if clean else 4, breadth=1.5 if second else 2)
    await p.audit()
    assert p.audit_complete and complete(p.checks)
    corrected = arm != "B" and not clean
    expected = AFFECTED if corrected else set()
    assert set(p.changed) == expected and p.repairs == int(corrected)
    assert p.reports.committed.keys() == {PAPER} and not p.reports.proposed
    assert set(p.regenerated) == (ALL if corrected and arm == "C" else expected)
    assert {k for step, k, _ in m.promoted if step == 2} == expected
    assert len(m.promoted) == len(ALL) + len(expected)
    assert all(first[k] == p.saved[k] for k in ALL - expected)
    assert all(m.files[k] == v for k, v in {**files, **p.saved}.items())
    assert all(m.requests.count(("read", k)) >= 2 for k in ALL)
    reopen(p.saved, length=5 if corrected or clean else 4, breadth=2)
    for k in ALL:
        broken = {**p.saved, k: p.saved[k] + b"\x00"}
        if k in (IFC, PAPER, PLAN) or k in (MEMO, AREA, RISE, REFERENCE):
            assert not complete(p.validate(broken))
    if corrected:
        assert all(not complete(p.validate({**p.saved, k: first[k]})) for k in AFFECTED)
        assert complete(p.validate({**p.saved, **{k: first[k] for k in INDEPENDENT}}))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["paper", "drawing", "form", "unrelated", "source"])
async def test_native_rollback_preserves_the_whole_package(failure):
    import taskbridge
    from axiom.project import complete
    from axiom.repair import Regression

    p, m, sources = build()
    await p.first_save()
    first = p.saved.copy()
    versions = p.io.written.copy()
    proofs = copy.deepcopy((p.layouts.accepted, p.reports.committed))
    changed = {"source": CURRENT, "unrelated": REFERENCE}.get(failure)
    if not changed:
        name = {"paper": PAPER, "drawing": IFC, "form": BOOK}[failure]
        m.corrupt = (2, sorted(AFFECTED).index(name))

    async def guard(proposed):
        assert set(proposed) == AFFECTED
        if changed:
            m.files[changed] = b"Independent edit"

    with pytest.raises((Regression, taskbridge.TaskError)):
        await p.audit(guard)
    assert p.tx.rollbacks == 1 and p.tx.journal[-1]["status"] == "restored"
    assert p.saved == first and p.io.written == versions
    assert (p.layouts.accepted, p.reports.committed) == proofs and not p.reports.proposed
    assert not p.repairs and not p.audit_complete and complete(p.validate(first))
    assert all(
        m.files[k] == (b"Independent edit" if k == changed else v)
        for k, v in {**sources, **first}.items()
    )
    reopen(first, length=4, breadth=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", [ORIGINAL, CURRENT, OFFSETS])
async def test_native_frame_or_template_changed_before_general_review(source):
    from axiom.repair import Regression

    p, m, _ = build("B")
    await p.first_save()
    m.files[source] = b"Changed after publication"
    retained = m.files.copy()
    with pytest.raises(Regression, match="(geometry inputs|workbook template) changed"):
        await p.audit()
    assert not p.audit_complete and not p.repairs and m.step == 1 and m.files == retained


@pytest.mark.asyncio
@pytest.mark.parametrize("gate,conflict", [(False, False), (True, False), (True, True)])
async def test_served_same_plan_through_actual_storage(gate, conflict):
    from tests.simulator import Evaluator, Model, call, server

    files, task, body = proposal(gate=gate, conflict=conflict)
    assistant = [[call("linked_outputs", body, "prepare")], *(["Ready for review."] * 3)]
    async with Model(assistant) as model, server(model, "E") as url:
        ev = Evaluator(files, task, model, limit=60, real_storage=True)
        message = await ev.run(url)
    assert len(ev.completed) == 1 and message
    assert all(ev.memory.files[k] == v for k, v in files.items())
    if conflict:
        assert not ev.memory.promoted and not (set(ev.memory.files) & ALL)
        assert "Ready for review." not in message
        return
    first = {k: v for step, k, v in ev.memory.promoted if step == 1}
    assert set(first) == ALL and set(ev.memory.files) >= set(files) | ALL
    reopen(first, length=5 if gate else 4, breadth=2)
    reopen(ev.memory.files, length=5, breadth=2)
    assert all(ev.memory.requests.count(("read", k)) >= 2 for k in ALL)
    assert {k for step, k, _ in ev.memory.promoted if step == 2} == (set() if gate else AFFECTED)
    (usage,) = [v for v in ev.logs if v.get("event") == "usage_summary"]
    assert usage["check_failures"] == usage["unknown_checks"] == usage["rollbacks"] == 0
    assert usage["repairs"] == int(not gate)


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "BE")
async def test_served_late_geometry_authority_change(arm):
    from tests.simulator import Evaluator, Model, call, server

    class Changed(Evaluator):
        moved = False

        async def answer(self, message):
            if (
                not self.moved
                and message["type"] == "read_file"
                and message["path"] == CURRENT
                and any(e.get("event") == "source_audit" for e in self.logs)
            ):
                self.backing_file(CURRENT).write_bytes(b"New revision arrived")
                self.moved = True
            return await super().answer(message)

    files, task, body = proposal()
    assistant = [[call("linked_outputs", body, "build")], *(["All done."] * 3)]
    async with Model(assistant) as model, server(model, arm) as url:
        ev = Changed(files, task, model, limit=60, real_storage=True)
        text = await ev.run(url)
    assert ev.moved and ev.memory.files[CURRENT] == b"New revision arrived"
    assert "could not confirm" in text and "All done." not in text
    assert ev.memory.step == (1 if arm == "B" else 2)
    reopen(ev.memory.files, length=4 if arm == "B" else 5, breadth=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["east", "north", "base", "breadth", "rise"])
async def test_preflight_missing_position_frame(key):
    files, task, plan = proposal()
    rows = files[OFFSETS].decode().splitlines()
    files[OFFSETS] = (
        "\n".join(line.removesuffix("SITE-2") if line.startswith(key + ",") else line for line in rows)
        + "\n"
    ).encode()
    p, m = project(files, task, "E")
    p.plan(**plan)
    await workbook_template.bind(p)
    if key in {"east", "north", "base"}:
        with pytest.raises(ValueError, match="frame"):
            await p.frame_guard()
    else:
        # A scalar thickness or width does not locate the equipment.
        assert CURRENT in await p.frame_guard()
    assert not m.step and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["anchored", "unreferenced", "literal"])
async def test_preflight_derived_position_and_unframed_offset(mode):
    files, task, plan = proposal()
    files[OFFSETS] += b"delta,20,cm,\n"
    raw = dict(path="offsets.csv", field="value", match={"id": "delta"})
    plan["inputs"].append(dict(key="delta", unit="cm", value=20, sources=[raw]))
    if mode != "literal":
        plan["calculations"].append(
            dict(key="position", unit="m", expression="east+delta" if mode == "anchored" else "delta*2")
        )
    for spec in plan["outputs"][:2]:
        spec["rows"][0][1] = "0" if mode == "literal" else "{{position}}"
    p, m = project(files, task, "E")
    p.plan(**plan)
    await workbook_template.bind(p)
    if mode == "unreferenced":
        with pytest.raises(ValueError, match="frame"):
            await p.frame_guard()
    else:
        assert CURRENT in await p.frame_guard()
    assert not m.step and not m.promoted
