"""Reuse PDF observations only after independently reopening authorized bytes."""

import asyncio

import pytest

from axiom import parsers
from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.reading import Reader
from axiom.delivery import FinalReads, PendingFiles
from axiom.pdf_evidence import PDFEvidence
from tests.memory import project
from tests.test_pdf_groups import PATH, create
from tests.test_printed_pdf import sheet


def test_serialized_receipts_are_bounded_and_cannot_be_mutated_across_observations():
    proofs = PDFEvidence()
    proofs.MAX_BYTES = 45
    proofs.MAX_ENTRY = 33
    proofs.MAX_ENTRIES = 2
    row = [2, {"field": "Text"}]
    local = {}
    first = proofs.view(local)
    first["a"] = row
    assert first["a"] is row
    row[1]["field"] = "no"
    view = proofs.view({})
    assert view["a"][1]["field"] == "Text"
    view["a"][1]["field"] = "yes"
    assert view["a"][1]["field"] == "Text"
    first["b"] = ["2"]
    assert "a" in view and "b" in view
    assert view["a"][0] == 2
    first["c"] = ["3"]
    assert "a" in view and "b" not in view and "c" in view
    first["d"] = ["d" * 28]
    first["e"] = ["e" * 29]
    assert proofs.used == sum(len(x) for x in proofs.entries.values()) <= 45
    assert len(proofs.entries) == 1 and "e" in view
    first["none"] = None
    first["huge"] = ["x" * 50]
    assert "none" not in view and "huge" not in view
    assert first["none"] is None and len(first["huge"][0]) == 50
    assert not PDFEvidence().entries


@pytest.mark.asyncio
async def test_real_page_uses_exact_page_field_version_and_task_with_fresh_reads(monkeypatch):
    p, m = project({PATH: create()}, "Read record.pdf. Write details.txt.")
    calls = []
    actual = parsers.isolated

    async def count(name, path, data, options, seconds):
        calls.append((options["page"], options["field"]))
        return await actual(name, path, data, options, seconds)

    monkeypatch.setattr(parsers, "isolated", count)
    loc = dict(path=PATH, page=1, field="D0", match={"id": "P-32"})
    for owner in (p.io, PendingFiles(p.io, {}), FinalReads(p.io)):
        assert (await Reader(owner).read(loc))[0].value == 24
        if isinstance(owner, FinalReads):
            await owner.finish()
            assert not owner.changed
    assert m.requests.count(("read", PATH)) == 4
    assert len(calls) == 1 and p.io.pdf_evidence.reused == 2
    with pytest.raises(ValueError, match="ID"):
        await Reader(p.io).read(loc | {"match": {"id": "P-33"}})
    assert len(calls) == 1
    assert (await Reader(p.io).read(loc | {"page": 2}))[0].value == 34
    assert (await Reader(p.io).read(loc | {"field": "D1"}))[0].value == 25
    m.files[PATH] = create(33)
    assert (await Reader(p.io).read(loc))[0].value == 33
    q, _ = project(dict(m.files), "Read record.pdf.")
    assert (await Reader(q.io).read(loc))[0].value == 33
    assert calls == [(1, "D0"), (2, "D0"), (1, "D1"), (1, "D0"), (1, "D0")]


@pytest.mark.asyncio
async def test_material_output_change_and_loss_of_access_cannot_inherit_a_pass():
    source = "/app/force.txt"
    output = "/app/load.pdf"
    p, m = project(
        {source: b"Line load: 14 kN/m\n", output: sheet()}, "Read force.txt. Write load.pdf."
    )
    plan = dict(
        inputs=[dict(key="w", unit="kN/m", sources=[dict(path=source, field="line load")])],
        formula="w",
        unit_label="kN/m",
        output=dict(path=output, page=1, field="line load"),
    )
    assert (await audit_claim(p.io, **plan)).check.state == State.PASS
    view = FinalReads(p.io)
    assert (await audit_claim(view, **plan)).check.state == State.PASS
    m.files[output] = sheet(value="13 kN/m")
    await view.finish()
    assert view.changed == {output}
    assert (await audit_claim(p.io, **plan)).check.state == State.FAIL
    p.io.contracts.excluded.add(output)
    m.requests.clear()
    with pytest.raises(ValueError):
        await audit_claim(p.io, **plan)
    assert not m.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["timeout", "cancel", "missing", "negative"])
async def test_failed_pdf_extraction_is_never_reused_across_audits(monkeypatch, reason):
    p, _ = project({PATH: create()}, "Read record.pdf. Write data.txt.")
    loc = dict(path=PATH, page=1, field="D0", match={"id": "P-32"})
    times = []

    async def stop(*args, **kwargs):
        times.append(1)
        if reason == "cancel":
            raise asyncio.CancelledError()
        if reason == "timeout":
            raise TimeoutError()
        if reason == "negative":
            return {"reading": None, "also": {}}
        return {}

    monkeypatch.setattr(parsers, "isolated", stop)
    for _ in range(2):
        with pytest.raises(asyncio.CancelledError if reason == "cancel" else ValueError):
            await Reader(p.io).read(loc)
        assert not p.io.pdf_evidence.entries
    assert len(times) == 2
