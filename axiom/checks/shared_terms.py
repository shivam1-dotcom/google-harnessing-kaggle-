"""Combine a keyed row with scalars from a separate, complete record."""

from __future__ import annotations

import re

from ..scalar_syntax import NAME, UNIT
from .arithmetic import literal

_PAIR = re.compile(rf"({NAME})[ \t]*[:=][ \t]*(\S{{1,96}})[ \t]+({UNIT})", re.ASCII)


def shared_keys(names, catalog, readings, blocks, selector):
    """Return all or none of the standalone terms in a named equation.

    A missing keyed reading cannot be replaced with a similarly named
    parameter. A separate, named input can supply a different operand
    only when its entire contents are accounted for.
    """
    if len(blocks) < 2 or any(len(row["match"]) > 1 for row in catalog.values()):
        return set()
    fields = {name.casefold() for name in names}
    separate = {key for key, item in catalog.items() if not item["match"] and item["field"] in fields}
    if not separate:
        return set()
    paired = {
        key
        for key, item in catalog.items()
        if item["match"] == {selector[0]: selector[1]} and item["field"] in fields
    }
    if not paired:
        return set()
    by_file = {}
    for key in sorted(separate):
        item = catalog[key]
        # Check all rows, not just the chosen entity. A label printed for
        # another entity is evidence against an unqualified default.
        if sum(row["field"] == item["field"] for row in catalog.values()) != 1:
            return set()
        (source,) = readings[key]["sources"]
        path, label = source["path"], source["field"]
        if (
            source.keys() != {"path", "field"}
            or label not in names
            or not path.casefold().endswith((".txt", ".md"))
            or item["issues"]
            or readings[key]["frame"]
            or item["files"] != [path]
            or label.casefold() == selector[0]
        ):
            return set()
        by_file.setdefault(path, {})[label] = item
    if any(loc["path"] in by_file for key in paired for loc in readings[key]["sources"]):
        return set()
    for path, items in by_file.items():
        unseen = set(items)
        for line in blocks[path].decode("utf-8-sig").splitlines():
            if not line.strip():
                continue
            m = _PAIR.fullmatch(line.strip())
            if not m or m[1] not in unseen:
                return set()
            observed = items[m[1]]
            if literal(m[2]) != literal(observed["value"]) or m[3] != observed["unit"]:
                return set()
            unseen.remove(m[1])
        if unseen:
            return set()
    return separate
