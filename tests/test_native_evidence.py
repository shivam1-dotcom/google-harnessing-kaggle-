"""Successful CAD evidence is reusable only for exactly the same task, file and request."""

import asyncio

import pytest

from axiom.checks import Check, State, result
from axiom.parsers import CadReviews

PATH = "/app/model.ifc"
BODY = b"solid"


async def valid(path, raw, **options):
    return (
        {"shape": {"planes": [1, 2, 3]}},
        [
            Check(
                "cad/ok",
                State.PASS,
                "resolved",
                "consistent",
                outputs=(path,),
                evidence=("first", "second"),
                elapsed_s=999,
            )
        ],
    )


@pytest.mark.asyncio
async def test_snapshot_is_immutable_and_evidence_stays_typed():
    cache = CadReviews(valid)
    first, proofs = await cache.inspect(PATH, BODY)
    first["shape"]["planes"].clear()
    proofs.clear()
    for _ in range(2):
        info, checks = await cache.inspect(PATH, BODY)
        expected, _ = await valid(PATH, BODY)
        assert info == expected
        assert len(checks) == 1
        assert checks[0].evidence == ("first", "second")
        assert checks[0].outputs == (PATH,) and checks[0].state is State.PASS
        assert 0 <= checks[0].elapsed_s < 999
        info.clear()
        checks.clear()
    assert cache.reused == 2
    cold = CadReviews(valid)
    await cold.inspect(PATH, BODY)
    assert not cold.reused


@pytest.mark.asyncio
async def test_edited_bytes_new_location_different_class_or_request_order_cannot_match():
    cache = CadReviews(valid)
    for path, raw in [(PATH, BODY), (PATH + ".ifc", BODY), (PATH, b"other")]:
        await cache.inspect(path, raw)
    for value in (1, 1.0, True, "1", 0, -0.0, None):
        await cache.inspect(PATH, BODY, clearances=[{"minimum_m": value}])
    for classes in (["A", "B"], ["B", "A"]):
        await cache.inspect(PATH, BODY, classes=classes)
    assert not cache.reused
    await cache.inspect(PATH, BODY, clearances=[{"minimum_m": 1}])
    assert cache.reused == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["FAIL", "UNKNOWN", "NOT_APPLICABLE", "empty", "other", "missing"])
async def test_negative_or_partial_report_requires_a_fresh_parser(defect):
    calls = 0

    async def sometimes(path, raw, **kwargs):
        nonlocal calls
        calls += 1
        report, checks = await valid(path, raw)
        if calls == 1:
            if defect == "empty":
                checks = []
            elif defect == "missing":
                report = {}
            elif defect == "other":
                checks.append(result("invalid", State.PASS, outputs=("/app/other",)))
            else:
                checks.append(result("partial", State(defect), outputs=(path,), hard=False))
        return report, checks

    cache = CadReviews(sometimes)
    for _ in range(3):
        await cache.inspect(PATH, BODY)
    assert calls == 2 and cache.reused == 1


@pytest.mark.asyncio
async def test_retry_interruption_and_do_not_share_outstanding_parses():
    calls = 0
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def sometimes(path, raw, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError
        if calls == 2:
            waiting.set()
            await release.wait()
        return await valid(path, raw)

    cache = CadReviews(sometimes)
    with pytest.raises(TimeoutError):
        await cache.inspect(PATH, BODY)
    assert not cache.entries
    async with asyncio.timeout(5):
        first = asyncio.create_task(cache.inspect(PATH, BODY))
        await waiting.wait()
        await cache.inspect(PATH, BODY)
        release.set()
        await first
    assert calls == 3 and not cache.reused and len(cache.entries) == 1
    assert cache.used == sum(len(k) + len(v) for k, v in cache.entries.items())


@pytest.mark.asyncio
async def test_large_results_and_unbounded_options_never_break_an_existing_entry():
    async def parse(path, raw, **kwargs):
        info, checks = await valid(path, raw)
        if raw != BODY:
            info["long"] = "x" * 4000
        return info, checks

    cache = CadReviews(parse)
    cache.max_bytes = 2000
    await cache.inspect(PATH, BODY)
    for _ in range(2):
        await cache.inspect(PATH, b"long")
        await cache.inspect(PATH, BODY, schema="a" * 30_000)
        await cache.inspect(PATH, BODY, setbacks=[{"minimum_m": float("nan")}])
    assert len(cache.entries) == 1 and cache.used < cache.max_bytes and not cache.reused
    await cache.inspect(PATH, BODY)
    assert cache.reused == 1


@pytest.mark.asyncio
async def test_byte_and_entry_count_evictions_prefer_recently_used():
    cache = CadReviews(valid)
    cache.max_entries = 2
    for raw in (b"A", b"B", b"A", b"C", b"A", b"B"):
        await cache.inspect(PATH, raw)
    assert len(cache.entries) == 2 and cache.reused == 2
    cache.max_entries = 50
    cache.max_bytes = cache.used
    for i in range(50):
        await cache.inspect(PATH, str(i).encode())
        assert len(cache.entries) == 2 and cache.used == cache.max_bytes
