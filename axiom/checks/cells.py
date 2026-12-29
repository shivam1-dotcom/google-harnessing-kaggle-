"""Keep printed register context when an exact pair of Excel cells is cited."""

from __future__ import annotations

import re
from bisect import bisect_right

from . import State
from .sheet_view import SheetVisibility, TablePosition
from .sources import (
    TITLE_FIELDS,
    RecordIndex,
    identifier,
    records_to_readings,
    resolve,
    subject,
)


def metric(name: str) -> str:
    return re.sub(r"\s*(?:\[[^\]]+\]|\([^()]+\))\s*$", "", name.strip().casefold()).strip()


def units(name: str) -> bool:
    return bool(re.search(r"(?:^|[\s_-])(?:units?|uom)(?:$|[\s_-])", name.strip().casefold()))


def headings(row):
    """A heading has column labels, including an explicit unit or issue context."""
    labels = {i: v.strip() for i, v in enumerate(row) if type(v) is str and v.strip()}
    if len(labels) < 2:
        return None
    names = {v.casefold() for v in labels.values()}
    if any(units(n) for n in names) or (names & TITLE_FIELDS and any(subject(n) for n in names)):
        return labels
    return None


class AddressedSheet:
    """Index a single bounded, versioned worksheet. Never advance an exact address to a newer row."""

    def __init__(self, rows, visibility: SheetVisibility):
        self.rows = rows
        self.visibility = visibility
        self.headers = {
            i: labels for i, row in enumerate(rows) if (labels := headings(row)) is not None
        }
        self.starts = list(self.headers)
        self.tables = {}

    def locate(self, location, path, digest, *, saved_cell=None):
        from openpyxl.utils.cell import coordinate_to_tuple

        def address(key):
            r, c = coordinate_to_tuple(location[key])
            if not (1 <= r <= len(self.rows) and 1 <= c <= len(self.rows[r - 1])):
                raise ValueError("outside the printed sheet")
            return r - 1, c - 1

        r, c = address("cell")
        u, j = address("unit_cell")
        self.visibility.require((r + 1, u + 1), (c + 1, j + 1))
        field = location.get("field", "value")
        selector = (
            f"{location['sheet']}!{location['cell'].upper()} unit {location['unit_cell'].upper()}"
        )
        context = dict(
            path=path, digest=digest, selector=selector, method="worksheet", saved_cell=saved_cell
        )
        if r in self.headers:
            raise ValueError("a register heading is not a measurement")
        pos = bisect_right(self.starts, r - 1)
        if pos:
            h = self.starts[pos - 1]
            header = self.headers[h]
            # A two-cell legend ('Unit', 'mm') above an isolated reading is not a
            # measurement register. Do not promote the unit symbol to a heading.
            names = {v.casefold() for v in header.values()}
            table = (
                any(subject(n) for n in names)
                or bool(names & TITLE_FIELDS)
                or units(header.get(j, ""))
                or metric(header.get(c, "")) == metric(field)
            )
            if table:
                if u != r or c not in header or j not in header or not units(header[j]):
                    raise ValueError("read the unit column of this record")
                if (
                    metric(field) != metric(header[c])
                    or field.strip().casefold() not in {metric(header[c]), header[c].casefold()}
                    or subject(header[c])
                    or header[c].casefold() in TITLE_FIELDS
                ):
                    raise ValueError("address conflicts with the printed measurement")
                if len({v.casefold() for v in header.values()}) != len(header):
                    raise ValueError("ambiguous worksheet headings")
                if sum(metric(v) == metric(field) for v in header.values()) != 1:
                    raise ValueError("duplicate worksheet measurement")
                if h not in self.tables:
                    end = self.starts[pos] if pos < len(self.starts) else len(self.rows)
                    self.tables[h] = RecordIndex(
                        [{key: row[i] for i, key in header.items()} for row in self.rows[h + 1 : end]],
                        layout=TablePosition(
                            self.visibility, h + 1, h + 2, tuple(i + 1 for i in header)
                        ),
                    )
                records = self.tables[h]
                k = r - h - 1
                item = records.rows[k]
                match = {key: identifier(v) for key, v in item.items() if subject(key)}
                if not match:
                    # An address can identify an anonymous row, but cannot distinguish
                    # multiple anonymous issues from one another.
                    if (
                        names & {"revision", "supersedes"}
                        and sum(any(record.values()) for record in records.rows) > 1
                    ):
                        raise ValueError("identify the entity for a multi-issue table")
                    records = RecordIndex(
                        [item],
                        layout=TablePosition(
                            self.visibility, h + 1, r + 1, tuple(i + 1 for i in header)
                        ),
                    )
                    k = 0
                group = records_to_readings(
                    records, field=header[c], match=match, unit_field=header[j], **context
                )
                if len(group) == 1:
                    return group
                hits = records.select(match)
                selected = next(reading for (i, _), reading in zip(hits, group, strict=True) if i == k)
                decision = resolve(group, selected.unit)
                if decision.state != State.PASS or selected.source.id not in decision.proven:
                    raise ValueError("the addressed issue is not established as governing")
                return [selected]
        # Free layout with no register above the cell. The only evidence for
        # this observation is the addressed pair. Never infer an asset or issue.
        return records_to_readings(
            [{field: self.rows[r][c], "unit": self.rows[u][j]}],
            field=field,
            match={},
            unit_field=None,
            **context,
        )
