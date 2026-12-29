"""Every source consulted by a retained claim is part of the promotion snapshot."""

import json
import shlex
from pathlib import Path

import pytest

from axiom.delivery import PendingFiles
from axiom.io import sha
from axiom.project import Project
from axiom.repair import Regression, merge_versions
from taskbridge import TaskError
from tests import test_delivery
from tests.test_transaction import execute, transaction

worker = test_delivery.worker

P = "/app/input.csv"
N = "/app/note.md"


def request(formula="x"):
    return dict(
        inputs=[dict(key="x", unit="kN", sources=[dict(path=P, field="value", match={"id": "A"})])],
        formula=formula,
        output=dict(path=N, field="Result"),
        unit_label="kN",
    )


def test_merging_versions_cannot_silently_overwrite_an_earlier_check():
    a = {P: sha(b"first")}
    snapshot = merge_versions(a, None, dict(a), {N: sha(b"n")})
    assert len(snapshot) == 2 and a == {P: sha(b"first")}
    with pytest.raises(Regression):
        merge_versions(snapshot, {P: sha(b"second")})


@pytest.mark.asyncio
async def test_pending_preserves_earlier_input_hash_and_never_hashes_proposed_output(worker):
    actual = worker.session
    candidate = b"Result: 5 kN\n"
    pending = PendingFiles(worker.io, {N: candidate})
    assert await pending.read(N) == candidate and not pending.versions
    observed = await pending.read(P)
    actual.files[P] += b"B,700,N\n"
    with pytest.raises(Regression, match="input changed"):
        await pending.read(P)
    assert pending.versions == {P: sha(observed)}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["different", "missing", "another_issue", "same", "unrelated"])
async def test_immutable_claim_just_before_replacement(worker, change):
    mem = worker.session
    new = b"Result: 5 kN\nCurrent issue\n"
    old = b"Result: 5 kN\nInitial issue\n"
    peer = "/app/peer.csv"
    mem.files[peer] = b"id,value,unit\nB,7,kN\n"
    worker.contracts.sources.add(peer)
    await worker.save({N: old})
    checked = await worker.dispatch("verify_claim", request())
    assert checked["checks"][0]["state"] == "PASS"
    mem.promoted.clear()
    previous = mem.exec
    evidence = []

    async def race(command, timeout_sec=120):
        pack = json.loads(shlex.split(command)[-1])
        if not pack["restore"]:
            evidence.append(pack["dependencies"])
            if change == "different":
                mem.files[P] = b"id,value,unit\nA,6000,N\n"
            elif change == "missing":
                del mem.files[P]
            elif change == "another_issue":
                mem.files[peer] = b"id,value,unit\nA,9,kN\n"
            elif change == "same":
                mem.files[P] = bytes(bytearray(mem.files[P]))
            else:
                mem.files["/app/unrelated.txt"] = b"permitted external edit"
        return await previous(command, timeout_sec)

    mem.exec = race
    if change in {"same", "unrelated"}:
        await worker.save({N: new})
        assert mem.files[N] == new
    else:
        with pytest.raises((TaskError, Regression)):
            await worker.save({N: new})
        assert mem.files[N] == old and not mem.promoted
        assert worker.io.written[N] == sha(old)
    assert len(evidence) == 1 and evidence[0].keys() >= {P, peer}
    assert N not in evidence[0]


@pytest.mark.asyncio
async def test_two_retained_checks_cannot_merge_different_primary_snapshots(worker):
    mem = worker.session
    old = b"Result: 5 kN\nInitial issue\n"
    await worker.save({N: old})
    for expr in ["x", "x*2/2"]:
        first = await worker.dispatch("verify_claim", request(expr))
        assert first["checks"][0]["state"] == "PASS"
    previous = mem.read_result
    count = 0

    async def drift(path):
        nonlocal count
        if path == P:
            count += 1
            if count == 2:
                # The same number in a new version must not hide a collision.
                mem.files[P] += b"B,3200,N\n"
        return await previous(path)

    mem.read_result = drift
    with pytest.raises(Regression):
        await worker.save({N: b"Result: 5 kN\nFinal issue\n"})
    assert count == 2 and mem.files[N] == old


@pytest.mark.asyncio
async def test_initial_guard_cannot_overwrite_a_layouts_source_version(worker):
    job = Project(worker.io, worker.budget)
    job.plan(
        inputs=[dict(key="x", value=5, unit="kN", sources=request()["inputs"][0]["sources"])],
        calculations=[],
        outputs=[dict(path=N, text="Result: {{x}} kN")],
    )

    async def external(_):
        return {P: sha(worker.session.files[P])}

    with pytest.raises(Regression, match="inconsistent source"):
        await job.first_save(external, dependencies={P: sha(b"earlier preview")})
    assert not worker.session.promoted and N not in worker.session.files


@pytest.mark.asyncio
async def test_unchanged_batch_member_checked_before_the_first_edit(worker):
    mem = worker.session
    note = b"Approved\n"
    table = "/app/tab.csv"
    old = b"id,value\nA,1\n"
    await worker.save({N: note, table: old})
    mem.promoted.clear()
    previous = mem.exec

    async def race(command, timeout_sec=120):
        if not json.loads(shlex.split(command)[-1])["restore"]:
            mem.files[N] = b"A different writer\n"
        return await previous(command, timeout_sec)

    mem.exec = race
    with pytest.raises((TaskError, Regression)):
        await worker.save({N: note, table: b"id,value\nA,2\n"})
    assert mem.files[N] == b"A different writer\n" and mem.files[table] == old
    assert not mem.promoted


@pytest.mark.parametrize("fault", ["drift", "remove", "clean"])
def test_actual_helper_checks_secondary_evidence_before_writing(tmp_path, fault):
    payload = transaction(tmp_path)
    peer = tmp_path / "secondary source.csv"
    peer.write_bytes(b"id,value\nB,1\n")
    payload["dependencies"][str(peer)] = sha(peer.read_bytes())
    if fault == "drift":
        peer.write_bytes(b"id,value\nA,3\n")
    if fault == "remove":
        peer.unlink()
    run = execute(tmp_path, payload, "complete")
    assert (run.returncode == 0) == (fault == "clean")
    for item in payload["files"]:
        p = Path(item["path"])
        assert (sha(p.read_bytes()) if p.exists() else None) == item[
            "after" if fault == "clean" else "before"
        ]
