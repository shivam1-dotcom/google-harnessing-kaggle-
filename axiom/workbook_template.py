"""Fill a supplied Excel form on the existing linked-project transaction.

Only mapped, pre-existing numeric slots and formula caches can change.
Everything else stays in the supplied XML. No office macro or formula is run
outside the controller's bounded arithmetic evaluators.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from xml.parsers import expat
from zipfile import ZipFile

from . import worksheet
from .checks.reading import Reader
from .checks.template import Layout, coordinate, inspect, require
from .evidence import Source, exact_unit, number, stable, within
from .io import sha
from .requirements import Contracts


@dataclass(frozen=True)
class Form:
    raw: bytes
    version: str
    layout: Layout
    identity: str


def original_roles(text, workdir):
    if len(re.findall(r"\.xlsx\b", text, re.I)) < 2 or not re.search(
        r"\b(?:template|form|layout|styled|formatting|preserve|fill|complete|populate|copy)\b",
        text,
        re.I,
    ):
        return set(), set()
    original = Contracts.parse(text, workdir)
    if original.ambiguous or original.no_file_writes:
        return set(), set()
    sources = {
        p
        for p in original.sources
        if p.lower().endswith(".xlsx")
        and p not in original.excluded
        and p not in original.scoped
        and p not in original.outputs
    }
    targets = {
        p
        for p, req in original.outputs.items()
        if p.lower().endswith(".xlsx")
        and req.strength == "hard"
        and p not in original.conditions
        and p not in original.denied
    }
    return sources, targets


def requested(text):
    try:
        sources, targets = original_roles(text, "/app")
    except (TypeError, ValueError):
        return False
    return bool(sources and targets)


def declare(io, spec, token):
    """Compile a sparse grid for the same unit and formula compiler as a new sheet."""
    require("_form" not in spec, "internal template binding")
    if "template" not in spec and "bindings" not in spec:
        return
    require(
        set(spec) == {"path", "sheet", "template", "bindings"},
        "use one template, sheet and bindings instead of rows",
    )
    c = io.contracts
    target = spec["path"]
    source = io.path(spec["template"])
    sources, targets = original_roles(c.instruction, c.workdir)
    require(
        not Reader(io)._worksheet_access(source), "a form copy requires access to the entire workbook"
    )
    require(
        source in sources
        and source not in io.written
        and target in targets
        and not c.no_file_writes
        and not c.ambiguous
        and source in c.sources
        and source not in c.outputs
        and source not in c.excluded
        and source not in c.scoped
        and target in c.outputs
        and c.outputs[target].strength == "hard"
        and target not in c.conditions
        and target.casefold() != source.casefold()
        and all(PurePosixPath(path).suffix.lower() == ".xlsx" for path in (source, target)),
        "require a named original XLSX form and a different requested workbook",
    )
    require(isinstance(spec["sheet"], str) and 1 <= len(spec["sheet"]) <= 31, "identify the sheet")
    mapping = spec["bindings"]
    require(isinstance(mapping, dict) and 1 <= len(mapping) <= 128, "map 1 to 128 named cells")
    positions = {}
    for ref, value in mapping.items():
        match = token.fullmatch(value) if isinstance(value, str) else None
        require(
            match and (match[2] in {None, "formula"} or match[2].startswith("as(")),
            "use a single exact numeric field or checked formula per cell",
        )
        positions[coordinate(ref)] = value
    height = max(i for i, j in positions)
    width = max(j for i, j in positions)
    require(height * width <= 50000, "form area too large")
    rows = [[""] * width for _ in range(height)]
    for (i, j), value in positions.items():
        rows[i - 1][j - 1] = value
    spec.update(template=source, rows=rows)


async def bind(project):
    """Pin the actual layout and source version before staging the first output."""
    forms = [s for s in project.specs.values() if "template" in s]
    require(len(forms) <= 4, "at most four forms per linked transaction")
    for spec in forms:
        path = spec["template"]
        raw = await project.io.read(path)
        try:
            layout = await asyncio.to_thread(inspect, raw, spec)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("cannot validate workbook form") from exc
        version = sha(raw)
        require(
            version and project.template_versions.setdefault(path, version) == version,
            "template changed during preparation",
        )
        where = spec["sheet"] + "!" + ",".join(sorted(spec["bindings"]))
        identity = stable("form", path, version, where)
        spec["_form"] = Form(raw, version, layout, identity)
        project.graph.put(
            Source(
                identity,
                path,
                version,
                "template",
                where,
                "OOXML original",
                "layout only, no numerical authority",
                "sha256/" + version,
            )
        )
        project.graph.link(identity, "written-to", stable("file", spec["path"]))
        project.observers.setdefault(path, set()).add(identity)


def claims(spec, facts, grid):
    rules = worksheet.obligations(spec, facts) if "_links" in spec else {}
    values = worksheet.values(grid, rules)
    layout = spec["_form"].layout
    for ref, binding in spec["bindings"].items():
        key, _, fmt = binding[2:-2].partition(":")
        displayed = fmt[3:-1] if fmt.startswith("as(") else facts[key].unit
        for printed in layout.labels[ref]:
            require(
                exact_unit(displayed)[:2] == exact_unit(printed)[:2],
                "printed worksheet unit conflicts with the binding at " + ref,
            )
        if ref in rules:
            continue
        i, j = coordinate(ref)
        actual = number(grid[i - 1][j - 1])
        target = facts[key].in_units(fmt[3:-1]) if fmt else facts[key].value
        require(
            target is not None and within(actual, target, worksheet.tolerance(target)),
            "numeric slot loses precision",
        )
        values[ref] = str(actual)
    require(
        layout.show_zeros or all(number(v) for v in values.values()), "view suppresses a bound zero"
    )
    return values


def edits(xml, values):
    """Use Expat byte offsets, never match replacement strings in supplied text."""
    require(b"<!DOCTYPE" not in xml and b"<!ENTITY" not in xml, "unexpected entity")
    parser = expat.ParserCreate()
    seen = {}
    active = ""
    start = None

    def open_tag(name, attrs):
        nonlocal active, start
        if name == "c" and attrs.get("r") in values:
            require(not active and attrs["r"] not in seen, "duplicate slot")
            active = attrs["r"]
            start = parser.CurrentByteIndex

    def close_tag(name):
        nonlocal active
        if name != "c" or not active:
            return
        end = parser.CurrentByteIndex
        content = xml[start:end]
        require(
            content.startswith(b"<c ")
            and b"<!--" not in content
            and b"<!" not in content
            and b"<?" not in content,
            "unsupported cell representation",
        )
        val = ("<v>" + str(number(values[active])) + "</v>").encode("ascii")
        # A self-closing blank already includes the closing delimiter at this offset.
        if content.endswith(b"/>") and content.count(b"<") == 1:
            replacement = content[:-2] + b">" + val + b"</c>"
        else:
            require(xml[end : end + 4] == b"</c>", "unsupported cell close")
            candidate = re.search(rb"<v(?:\s*/>|>\s*[+0-9.eE-]*\s*</v>)\s*\Z", content)
            if candidate:
                left, right = candidate.span()
                right = left + len(content[left:right].rstrip())
                replacement = content[:left] + val + content[right:]
            else:
                require(b"<v" not in content, "unrecognized value slot")
                replacement = content + val
        seen[active] = (start, end, replacement)
        active = ""

    parser.StartElementHandler = open_tag
    parser.EndElementHandler = close_tag
    parser.Parse(xml, True)
    require(set(seen) == set(values), "missing workbook addresses")
    pieces = []
    cursor = 0
    for start, end, payload in sorted(seen.values()):
        require(start >= cursor, "overlapping slots")
        pieces.extend((xml[cursor:start], payload))
        cursor = end
    pieces.append(xml[cursor:])
    return b"".join(pieces)


def render(spec, facts, grid):
    form = spec.get("_form")
    require(isinstance(form, Form) and sha(form.raw) == form.version, "unbound template")
    values = claims(spec, facts, grid)
    changed = {k: v for k, v in values.items() if form.layout.scalars.get(k) != number(v)}
    if not changed:
        return form.raw
    stream = BytesIO()
    with ZipFile(BytesIO(form.raw)) as before, ZipFile(stream, "w") as after:
        after.comment = before.comment
        for entry in before.infolist():
            data = before.read(entry)
            if entry.filename == form.layout.part:
                data = edits(data, changed)
            after.writestr(entry, data)
    return stream.getvalue()
