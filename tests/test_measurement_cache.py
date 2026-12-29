"""Only the decoded, versioned worksheet can be reused within an audit."""

from io import BytesIO

import openpyxl
import pytest

from axiom.checks import sources
from axiom.checks.recalculation import saved_reading
from axiom.checks.sources import NoMatch, read_primary
from tests.test_saved_formulas import question, sample


def packed(data=17, concealed=False, n=2):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for i in range(n):
        ws = wb.create_sheet(f"S{i}")
        ws.append(["ID", "Depth", "Unit"])
        ws.append(["A02", data + i, "mm"])
        if concealed and i == 0:
            ws.sheet_format.zeroHeight = True
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def loc(index=0, by_name=False, path="depths.xlsx"):
    scope = {"match": {"ID": "A02"}} if by_name else {"cell": "B2", "unit_cell": "C2"}
    return dict(path=path, sheet=f"S{index}", field="Depth", **scope)


@pytest.fixture
def parses(monkeypatch):
    original = sources.measurement_sheet
    requests = []

    def record(raw, sheet):
        requests.append(sheet)
        return original(raw, sheet)

    monkeypatch.setattr(sources, "measurement_sheet", record)
    return requests


def test_mixed_references_share_only_values_in_same_sheet_version(parses):
    original, changed, hidden = packed(), packed(19), packed(concealed=True)
    cache = {}
    for _ in range(3):
        for by_name in [True, False]:
            assert read_primary(original, loc(0, by_name), cache=cache).value == 17
            assert read_primary(original, loc(1, by_name), cache=cache).value == 18
            assert read_primary(changed, loc(0, by_name), cache=cache).value == 19
            with pytest.raises(ValueError, match="conceal"):
                read_primary(hidden, loc(0, by_name), cache=cache)
            assert read_primary(hidden, loc(1, by_name), cache=cache).value == 18
        assert len(parses) == 5
    read_primary(original, loc(path="other.xlsx"), cache=cache)
    read_primary(original, loc(), cache={})
    assert len(parses) == 7


def test_failed_question_never_poisoned_the_underlying_sheet(parses):
    raw = packed()
    cache = {}
    with pytest.raises(NoMatch):
        read_primary(raw, {**loc(0, True), "match": {"ID": "A2"}}, cache=cache)
    with pytest.raises(ValueError):
        read_primary(raw, {**loc(), "field": "Pressure"}, cache=cache)
    assert read_primary(raw, loc(), cache=cache).value == 17
    assert read_primary(raw, loc(0, True), cache=cache).value == 17
    assert parses == ["S0"]


def test_saturation_remains_correct_at_sheet_and_package_bounds(monkeypatch, parses):
    blob = packed(n=34)
    cache = {}
    for i in range(34):
        assert read_primary(blob, loc(i, True), cache=cache).value == 17 + i
    for i in (0, 31, 32, 33):
        assert read_primary(blob, loc(i), cache=cache).value == 17 + i
    assert len(parses) == 36 and len(cache) == 1
    assert len(next(iter(cache.values())).sheets) == 32
    small = packed()
    for i in range(11):
        assert read_primary(small, loc(path=f"copy-{i}.xlsx"), cache=cache).value == 17
    assert len(cache) == 8
    # Two 6-cell sheets may individually fit but cannot both remain in memory.
    monkeypatch.setattr(sources, "MAX_CELLS", 10)
    cache = {}
    parses.clear()
    for i in (0, 1, 0, 1):
        assert read_primary(small, loc(i), cache=cache).value == 17 + i
    assert parses == ["S0", "S1", "S1"] and next(iter(cache.values())).cells == 6


@pytest.mark.parametrize("direct", [True, False])
def test_valid_saved_formula_never_becomes_a_primary_source(direct):
    raw = sample()
    cache = {}
    out = question(direct=direct)["output"]
    assert saved_reading(raw, out, cache=cache).computed
    for by_cell in (True, False):
        loc = question(direct=by_cell)["output"]
        with pytest.raises(ValueError, match="not an independent primary"):
            read_primary(raw, loc, cache=cache)
    # A new digest with a stale display cannot inherit the prior evaluation.
    with pytest.raises(ValueError):
        saved_reading(sample(displays={(1, "G2"): 0}), out, cache=cache)
