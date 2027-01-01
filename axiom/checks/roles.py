"""Bind calculation roles from printed fields, units and entity selectors."""

from __future__ import annotations

import re

from ..evidence import exact_unit
from ..scalar_syntax import UNIT
from .ramps import normal

_ATTRIBUTE = {"field", "parameter", "attribute", "measure", "property", "dimension"}


def printed_roles(catalog, aliases, count, role_of, definitions, *, compound=False):
    """Require all versions of each reading to refer to the same role and asset."""
    symbol = UNIT if compound else "[a-zA-Z]+"
    heading = re.compile(rf"(.+?)\s*(?:\[({symbol})\]|\(({symbol})\))")
    if len(aliases) != count or len(set(aliases.values())) != count:
        return None
    roles = {}
    entities = set()
    for alias, key in aliases.items():
        item = catalog[key]
        found = set()
        sources = item.get("sources", [item])
        if not isinstance(sources, (list, tuple)) or not sources:
            return None
        for source in sources:
            if not isinstance(source, dict) or not isinstance(source.get("match", {}), dict):
                return None
            label = source.get("field")
            if not isinstance(label, str):
                return None
            marker = []
            attrs = []
            for k, v in source.get("match", {}).items():
                if not isinstance(k, str) or not isinstance(v, str):
                    return None
                if k.casefold() in _ATTRIBUTE:
                    attrs.append(v)
                else:
                    marker.append((k.casefold(), v))
            if attrs:
                if len(attrs) != 1 or normal(label) not in {
                    "reading",
                    "value",
                    "amount",
                    "measurement",
                }:
                    return None
                label = attrs[0]
            if header := heading.fullmatch(label.strip()):
                try:
                    if exact_unit(header[2] or header[3])[1] != exact_unit(item["unit"])[1]:
                        return None
                except ValueError:
                    return None
                label = header[1]
            found.add(role_of(label))
            entities.add(tuple(sorted(marker)))
        if len(found) != 1 or None in found or len(entities) > 1:
            return None
        (role,) = found
        if role in roles or exact_unit(item["unit"])[2] != definitions[role][0]:
            return None
        roles[role] = (alias, key)
    return roles
