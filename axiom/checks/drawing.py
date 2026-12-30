"""Check the identity, scale and numeric envelope of a text DXF before native import."""

from __future__ import annotations

import io
import math
import re


class InvalidDrawing(ValueError):
    """A defect in the printed records that native import can mask."""


NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def records(text, *, exact=True):
    """Preserve numeric lexemes lost in the native binary64 geometry preview."""
    from ezdxf.lldxf.tagger import ascii_tags_loader

    kind = ""
    group = []
    stream = io.StringIO(text)
    for index, (code, value) in enumerate(ascii_tags_loader(stream)):
        if (exact and index > 600000) or len(group) > 100000:
            raise ValueError("drawing exceeds exact geometry budget")
        if code == 0:
            if kind:
                yield kind, group
            kind = value.strip().upper()
            group = []
        elif not kind:
            raise InvalidDrawing("data outside a drawing record")
        else:
            group.append((code, value.strip()))
    if kind != "EOF" or group or stream.read().strip():
        raise InvalidDrawing("missing end marker or data after EOF")
    yield kind, group


def header(data):
    """Read declarations, not the importer's inferred defaults."""
    fields = {}
    for i, (code, key) in enumerate(data):
        if code != 9 or key not in {"$INSUNITS", "$ACADVER"}:
            continue
        kind = 70 if key == "$INSUNITS" else 1
        if (
            key in fields
            or i + 1 == len(data)
            or data[i + 1][0] != kind
            or (i + 2 < len(data) and data[i + 2][0] != 9)
        ):
            raise InvalidDrawing("repeated or malformed version or unit declaration")
        fields[key] = data[i + 1][1]
    version = fields.get("$ACADVER", "")
    units = fields.get("$INSUNITS", "0")
    if not re.fullmatch(r"AC[0-9]{4}", version):
        raise InvalidDrawing("missing or malformed DXF version")
    if not re.fullmatch(r"\+?[0-9]{1,5}", units):
        raise InvalidDrawing("invalid insertion units")
    from ezdxf.enums import InsertUnits

    try:
        unit = InsertUnits(int(units))
    except ValueError as exc:
        raise InvalidDrawing("unknown insertion unit code") from exc
    return version, int(unit)


def declarations(text):
    """The same definition may be referenced many times but cannot be defined twice."""
    from ezdxf.lldxf.types import DOUBLE

    units = 0
    version = section = ""
    handles = set()
    seen = set()
    # The outer parser bounds the bytes and execution time. Only the
    # rational setback solver needs its separate total tag budget.
    for kind, data in records(text, exact=False):
        if kind == "SECTION":
            if section or not data or data[0][0] != 2 or not data[0][1]:
                raise InvalidDrawing("incomplete drawing section")
            section = data[0][1]
            if section in seen:
                raise InvalidDrawing("repeated drawing section")
            seen.add(section)
            if section == "HEADER":
                version, units = header(data)
        elif kind == "ENDSEC":
            if not section:
                raise InvalidDrawing("unexpected end of drawing section")
            section = ""
        elif kind == "EOF":
            if section or not version or "ENTITIES" not in seen:
                raise InvalidDrawing("incomplete header or model records")
        elif not section:
            raise InvalidDrawing("record outside a drawing section")
        if section not in {"HEADER", "ENTITIES", "BLOCKS", "TABLES", "OBJECTS"}:
            continue
        identity = None
        tag = 105 if kind == "DIMSTYLE" else 5
        for code, value in data:
            if code in DOUBLE:
                # A NaN can disappear from a native bounding-box reduction.
                # Names and free text containing that word are harmless.
                if len(value) > 128 or not NUMBER.fullmatch(value):
                    raise InvalidDrawing("invalid drawing measurement")
                magnitude = float(value)
                mantissa = value.lower().partition("e")[0]
                if not math.isfinite(magnitude) or (
                    magnitude == 0 and any(c in "123456789" for c in mantissa)
                ):
                    raise InvalidDrawing("drawing measurement outside finite numeric range")
            if code == tag and section != "HEADER":
                if identity is not None or not re.fullmatch(r"[0-9a-fA-F]{1,16}", value):
                    raise InvalidDrawing("invalid or repeated object handle")
                identity = int(value, 16)
                if not identity or identity in handles:
                    raise InvalidDrawing("object handles must be nonzero and unique")
                handles.add(identity)
        if (
            section in {"ENTITIES", "BLOCKS"}
            and kind != "SECTION"
            and version >= "AC1012"
            and identity is None
        ):
            raise InvalidDrawing("missing object handle")
    return version, units
