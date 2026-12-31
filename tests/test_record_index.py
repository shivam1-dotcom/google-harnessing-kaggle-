"""Cached positions must preserve the same evidence as an independent scan."""

import io
import json
import random
from collections import Counter

import pytest

from axiom.checks import registers, sources
from axiom.checks.sources import NoMatch, RecordIndex, read_primary, read_series


@pytest.mark.parametrize("seed", range(10))
def test_index_matches_literal_scan_with_duplicates_missing_columns_and_new_key_sets(seed):
    rng = random.Random(seed)
    names = ("0", "1", "010", "10", "κ-10", "K-01", "κ-100", " 10 ", "K")
    rows = [{"mark": rng.choice(names), "lot": rng.choice(["B", "C", "D"]), "d": i} for i in range(120)]
    rows.extend([{}, {"lot": "B"}, {"mark": "κ-10"}, None, ["k"]])
    rng.shuffle(rows)
    table = RecordIndex(rows)
    for i in range(50):
        mark, lot = rng.choice(names), rng.choice("BCD")
        match = {"mark": mark, "lot": lot} if i % 2 else {"lot": lot, "mark": mark}
        if i > 3 and i % 5 == 0:
            match = {"mark": mark}
        expected = [
            (j, row)
            for j, row in enumerate(rows)
            if isinstance(row, dict)
            and all(k in row and str(row[k]).strip() == str(v).strip() for k, v in match.items())
        ]
        assert table.select(match) == expected
        if i == 0:
            assert table.positions is None
    assert table.columns == ("lot", "mark") and table.positions is not None


def test_revision_history_uses_real_positions_and_strict_duplicates():
    cache = {}
    raw = b"tag,value,unit,revision,status,supersedes\n01,8,m,A,approved,\n2,900,mm,A,superseded,\n3,2,m,B,approved,\n2,1,m,B,approved,A\n"

    def query(data, tag):
        return read_series(data, {"path": "shapes.csv", "match": {"tag": tag}}, cache=cache)

    first = query(raw, "01")
    assert first[0].value == 8
    changes = query(raw, 2)
    assert [item.source.revision for item in changes] == ["A", "B"]
    assert [item.value for item in changes] == [900, 1]
    assert "record 2 " in changes[0].source.locator and "record 4 " in changes[1].source.locator
    with pytest.raises(NoMatch):
        query(raw, "1")
    assert query(raw, "01") == first
    with pytest.raises(ValueError):
        query(raw + b"2,8,m,A,approved,\n", 2)
    different = query(raw.replace(b"01,8", b"01,7"), "01")
    assert different[0].value == 7 and different[0].source.id != first[0].source.id
    assert query(raw, "01") == first


def test_header_sheet_cell_and_full_version_identify_the_parse():
    from openpyxl import Workbook

    wb = Workbook()
    sheets = [wb.active, wb.create_sheet()]
    for i, sheet in enumerate(sheets):
        sheet.title = f"Panel {i}"
        sheet.append(["id", "value", "unit"])
        sheet.append(["P1", 40 + i, "mm"])
        sheet.append(["id", "value", "unit"])
        sheet.append(["P2", 900 + i, "mm"])
    stream = io.BytesIO()
    wb.save(stream)
    wb.close()
    raw = stream.getvalue()
    cache = {}

    def observation(page, offset, name):
        return read_primary(
            raw,
            dict(path="table.xlsx", sheet=f"Panel {page}", header_row=offset, match={"id": name}),
            cache=cache,
        )

    assert observation(0, 1, "P1").value == 40
    assert observation(0, 1, "P2").value == 900
    assert observation(1, 1, "P2").value == 901
    with pytest.raises(NoMatch):
        observation(0, 3, "P1")
    assert "record 1 " in observation(0, 3, "P2").source.locator
    assert "record 3 " in observation(0, 1, "P2").source.locator
    single = read_primary(
        raw, dict(path="table.xlsx", sheet="Panel 1", cell="B2", unit_cell="C2"), cache=cache
    )
    assert single.value == 41 and "B2" in single.source.locator


def test_json_routes_are_distinct_and_never_exceed_reader_cache():
    raw = json.dumps(
        {"pages": [[{"id": k, "value": k + 100 * i, "unit": "W"} for k in range(3)] for i in range(12)]}
    ).encode()
    cache = {}
    for row in range(12):
        for k in [2, 0, 1]:
            pos = dict(path="loads.json", json_path=["pages", row], match={"id": k})
            assert read_primary(raw, pos, cache=cache) == read_primary(raw, pos)
            assert read_primary(raw, pos, cache=cache).value == k + 100 * row
        assert len(cache) <= 8
    for malformed in ["pages", ["pages", True], ["pages", {}]]:
        with pytest.raises(ValueError):
            read_primary(raw, dict(path="loads.json", json_path=malformed), cache=cache)


def test_no_index_can_skip_dictionary_unit_or_alias_checks(monkeypatch):
    rows = b"asset ID,rise (m),unit,revision,status\nA,1,m,R3,approved\nB,2,m,R3,approved\nC,3,mm,R3,approved\n"
    calls = Counter()
    convert = registers.table_records

    def counted(*a):
        calls["parsed"] += 1
        return convert(*a)

    monkeypatch.setattr(registers, "table_records", counted)
    cache = {}

    def lookup(header, key, data=rows):
        return registers.discover(
            data, "assets.csv", {"field": "rise", "match": {header: key}}, cache=cache
        )

    assert lookup("asset_id", "B")[0].value == 2
    assert lookup("asset_id", "A")[0].value == 1
    assert lookup("ASSET-ID", "B")[0].entity == (("asset_id", "B"),)
    with pytest.raises(ValueError, match="disagree"):
        lookup("asset_id", "C")
    assert calls["parsed"] == 1
    with pytest.raises(ValueError):
        lookup(
            "asset_id",
            "A",
            rows.replace(b"asset ID", b"asset ID,asset_id")
            .replace(b",1,m", b",A,1,m")
            .replace(b",2,m", b",B,2,m")
            .replace(b",3,mm", b",C,3,mm"),
        )


def test_repeated_large_requests_pay_for_one_parse_and_keep_locator_order(monkeypatch):
    raw = b"id,value,unit\n" + b"".join(f"M{i},{i},N\n".encode() for i in range(300))
    parsed = []
    table = sources.table_records

    def track(rows):
        parsed.append(len(rows))
        return table(rows)

    monkeypatch.setattr(sources, "table_records", track)
    cache = {}
    for k in [2, 299, 101, 22, 0, 3]:
        r = read_primary(raw, dict(path="force.csv", match={"id": f"M{k}"}), cache=cache)
        assert r.value == k and f"record {k + 1} " in r.source.locator
    assert parsed == [301]
    read_primary(raw, dict(path="force.csv", match={"id": "M2"}), cache={})
    assert parsed == [301, 301]
