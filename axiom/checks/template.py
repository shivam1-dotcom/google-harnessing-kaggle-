"""Check the original form and a saved workbook through ordinary OOXML and Excel readers.

No active content, embedded files or external dependencies. All worksheet
formulas must be accounted for on one named output sheet. A matching cache
alone never establishes the calculation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from time import perf_counter
from xml.etree import ElementTree
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring

from ..evidence import exact_unit, number, same_expression
from . import State, compare, result
from .files import inspect_file
from .formulas import address, tokens
from .sheet_view import DECIMAL, NS, SheetVisibility
from .sources import guard_zip, workbook

PART = re.compile(
    r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(?:core|app)\.xml|"
    r"xl/(?:_rels/workbook\.xml\.rels|(?:workbook|styles|sharedStrings|theme/theme[0-9]+|worksheets/sheet[0-9]+)\.xml))"
)
RECT = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,3}")
FORMAT = re.compile(r"(?:General|(?:#,##)?0(?:\.[0#]{1,12})?)")
ABSOLUTE_CELL = re.compile(r"[$]?[A-Za-z]{1,3}[$]?[1-9][0-9]{0,3}")
REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
MAIN = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def coordinate(ref):
    require(isinstance(ref, str) and RECT.fullmatch(ref), "use an uppercase A1 cell")
    i, j = address(ref)
    require(i <= 5000 and j <= 256, "form address too large")
    return i, j


def arithmetic(text):
    """Accept the same arithmetic tree, including the exact decimal constants."""
    tokens(text)
    body = text[1:].strip()
    require(
        re.fullmatch(r"[A-Za-z0-9+$*/.() \t-]+", body) and "**" not in body,
        "simple form arithmetic only",
    )

    # Restrict dollar signs to legal Excel absolute references, never erase
    # token boundaries or allow a different operator to masquerade as a cell.
    def clean(match):
        label = match[0]
        if "$" in label:
            require(ABSOLUTE_CELL.fullmatch(label), "ambiguous absolute reference")
        return label.replace("$", "").upper()

    return re.sub(r"[$A-Za-z0-9]+", clean, body)


def unpack(raw):
    require(isinstance(raw, bytes) and len(raw) <= 2_000_000, "bounded XLSX form required")
    guard_zip(raw)
    with ZipFile(BytesIO(raw)) as source:
        info = source.infolist()
        require(len(info) <= 32 and sum(f.file_size for f in info) <= 6_000_000, "workbook expansion")
        require(
            all(PART.fullmatch(f.filename) and f.compress_type in {0, 8} for f in info),
            "use a plain workbook without extra objects",
        )
        parts = {f.filename: source.read(f) for f in info}
    require(
        {"[Content_Types].xml", "xl/workbook.xml", "_rels/.rels", "xl/_rels/workbook.xml.rels"}
        <= set(parts),
        "incomplete workbook",
    )
    for name, xml in parts.items():
        # Byte offsets for edits are meaningful only with an ordinary UTF-8 XML part.
        require(b"\0" not in xml and xml.decode("utf8").strip(), "require UTF-8 workbook XML")
        declaration = re.search(rb"<\?xml\s+.*?\?>", xml[:512], re.S)
        if declaration and b"encoding" in declaration[0]:
            require(
                re.search(rb"""encoding\s*=\s*['"]utf-8['"]""", declaration[0], re.I),
                "expected UTF-8 XML",
            )
        root = fromstring(xml, forbid_dtd=True)
        if name.endswith(".rels"):
            seen = set()
            for rel in root:
                ident = rel.get("Id")
                target = rel.get("Target", "")
                role = rel.get("Type", "").rsplit("/", 1)[-1]
                require(
                    rel.tag == REL_NS + "Relationship"
                    and ident
                    and ident not in seen
                    and rel.get("TargetMode", "Internal") == "Internal"
                    and not target.startswith("//")
                    and role
                    in {
                        "officeDocument",
                        "core-properties",
                        "extended-properties",
                        "worksheet",
                        "theme",
                        "styles",
                        "sharedStrings",
                    },
                    "ambiguous or external workbook relationship",
                )
                resolved = (
                    target[1:]
                    if target.startswith("/")
                    else ("xl/" if name.startswith("xl/") else "") + target
                )
                require(
                    resolved in parts
                    and (role != "worksheet" or resolved.startswith("xl/worksheets/")),
                    "workbook link outside supported parts",
                )
                seen.add(ident)
        elif name == "[Content_Types].xml":
            require(
                [e.get("ContentType") for e in root if e.get("PartName") == "/xl/workbook.xml"]
                == [MAIN]
                and not any(
                    re.search("macro|vba|activex|external", e.get("ContentType", ""), re.I)
                    for e in root
                ),
                "plain XML workbook required",
            )
        elif name == "xl/workbook.xml":
            require(
                root.tag == NS + "workbook"
                and not root.findall(NS + "definedNames/" + NS + "definedName"),
                "unsupported defined name",
            )
            require(
                all(
                    v.get("visibility", "visible") == "visible" for v in root.iter(NS + "workbookView")
                ),
                "hidden workbook window",
            )
            require(
                all(
                    x.get("calcMode", "auto") == "auto"
                    and x.get("fullPrecision", "1") in ("1", "true")
                    and x.get("iterate", "0") in ("0", "false")
                    for x in root.iter(NS + "calcPr")
                ),
                "manual, iterative or display-rounded workbook",
            )
            require(
                not any(
                    node.tag == NS + "externalReferences"
                    or (
                        node.tag == NS + "workbookProtection"
                        and (node.attrib or len(node) or node.text)
                    )
                    for node in root
                ),
                "protected or externally linked workbook",
            )
    return parts


def grid(xml, selected, mapping):
    """Collect physical cells, retaining the complete nonnumeric worksheet as a checksum."""
    root = fromstring(xml, forbid_dtd=True)
    require(
        root.tag == NS + "worksheet" and len(root.findall(NS + "sheetData")) == 1,
        "missing worksheet grid",
    )
    forbidden = {
        "conditionalFormatting",
        "sheetProtection",
        "dataValidations",
        "extLst",
        "oleObjects",
        "drawing",
        "hyperlinks",
    }
    require(
        not any(k.tag.rsplit("}", 1)[-1] in forbidden for k in root.iter()),
        "unsupported dynamic form features",
    )
    seen, matched, formulas, original = set(), set(), {}, {}
    width = height = 0
    data = root.find(NS + "sheetData")
    for row in data:
        require(
            row.tag == NS + "row" and row.get("r", "").isdigit() and height < int(row.get("r")) <= 5000,
            "ambiguous row",
        )
        height = int(row.get("r"))
        previous = 0
        for cell in row:
            ref = cell.get("r")
            i, j = coordinate(ref)
            require(
                cell.tag == NS + "c" and ref not in seen and i == height and j > previous,
                "ambiguous physical cell",
            )
            seen.add(ref)
            width = max(width, j)
            previous = j
            f = cell.find(NS + "f")
            if f is not None:
                require(
                    selected and ref in mapping and not f.attrib and not len(f) and f.text,
                    "unbound or array formula",
                )
                formulas[ref] = "=" + f.text
            if not selected or ref not in mapping:
                continue
            require(
                set(cell.attrib) <= {"r", "s", "t"} and cell.get("t", "n") == "n",
                "a target must be a number",
            )
            children = list(cell)
            if f is not None:
                require(children[0] is f, "unexpected formula order")
                children = children[1:]
            require(
                not children
                or (
                    len(children) == 1
                    and children[0].tag == NS + "v"
                    and not children[0].attrib
                    and not len(children[0])
                ),
                "ambiguous value",
            )
            matched.add(ref)
            v = children[0] if children else ElementTree.SubElement(cell, NS + "v")
            lexeme = (v.text or "").strip()
            if lexeme:
                require(len(lexeme) <= 120 and DECIMAL.fullmatch(lexeme), "non-numeric entry")
                original[ref] = number(lexeme)
            v.text = None
    require(
        width * height <= 50000
        and len(seen) == sum(1 for _ in root.iter(NS + "c"))
        and len(formulas) == sum(1 for _ in root.iter(NS + "f")),
        "oversized or ambiguous grid",
    )
    if selected:
        require(matched == set(mapping), "missing template cell")
        for merged in root.iter(NS + "mergeCell"):
            ends = merged.get("ref", "").split(":")
            require(len(ends) == 2, "invalid merged range")
            (a, b), (c, d) = map(coordinate, ends)
            require(
                a <= c and b <= d and not any(a <= i <= c and b <= j <= d for i, j in mapping.values()),
                "do not write a merged cell",
            )
    views = list(root.iter(NS + "sheetView"))
    require(
        not formulas or all(v.get("showFormulas", "0") in ("0", "false") for v in views),
        "formula view conceals computed amounts",
    )
    show_zeros = all(v.get("showZeros", "1") in ("1", "true") for v in views)
    return original, formulas, sha256(ElementTree.tostring(root)).hexdigest(), show_zeros


def label(cell, *, right=False):
    """Recognize only local unit evidence, never infer a quantity or change scale."""
    if not cell or cell.data_type != "s" or not isinstance(cell.value, str):
        return ""
    text = cell.value.strip()
    declared = re.fullmatch(r"units?\s*[:=]\s*(.*)", text, re.I | re.S)
    bracket = re.search(r"(?:\[([^\[\]]{1,96})\]|\(([^()]{1,96})\))$", text)
    if declared:
        text = declared[1].strip()
        bracket = re.fullmatch(r"(?:\[([^\[\]]{1,96})\]|\(([^()]{1,96})\))", text)
    if bracket:
        text = (bracket[1] or bracket[2]).strip()
    elif not right and not declared:
        return ""
    try:
        if not text:
            raise ValueError("empty unit")
        exact_unit(text)
    except ValueError:
        if declared:
            raise ValueError("unsupported declared worksheet unit") from None
        return ""
    return text


def nearby(row, previous, column):
    """A separate right-hand unit, a left caption, or a heading directly above."""
    j = column - 1
    candidates = (
        label(row[j + 1], right=True) if j + 1 < len(row) else "",
        label(row[j - 1]) if j > 0 else "",
        label(previous[j]) if j < len(previous) else "",
    )
    return tuple(s for s in candidates if s)


@dataclass(frozen=True)
class Layout:
    part: str
    masked: str
    unchanged: tuple[tuple[str, str], ...]
    formulas: dict[str, str]
    scalars: dict
    labels: dict[str, tuple[str, ...]]
    show_zeros: bool


def inspect(raw, spec, *, cached=False):
    parts = unpack(raw)
    sheet = spec["sheet"]
    cells = {a: coordinate(a) for a in spec["bindings"]}
    # Check dimensions and cell order before handing any sheet to the Excel reader.
    pages = {name for name in parts if name.startswith("xl/worksheets/")}
    require(1 <= len(pages) <= 8, "worksheet count")
    with workbook(raw, data_only=cached) as book:
        require(
            sheet in book.sheetnames
            and len(pages) == len(book.worksheets) == len({s.title.casefold() for s in book.worksheets})
            and pages == {s._worksheet_path for s in book.worksheets},
            "unknown sheet or aliased relationship",
        )
        target = book[sheet]
        require(target.sheet_state == "visible", "hidden target worksheet")
        for name in sorted(pages):
            current = grid(parts[name], name == target._worksheet_path, cells)
            if name == target._worksheet_path:
                numbers, formulas, masked, show_zeros = current
        page = target._worksheet_path
        visibility = SheetVisibility.read(raw, page)
        visibility.require({r for r, _ in cells.values()}, {c for _, c in cells.values()})
        require(set(formulas) == set(spec.get("_links", {})), "bind every live formula exactly once")
        for ref, formula in formulas.items():
            require(
                same_expression(arithmetic(formula), arithmetic(spec["_links"][ref].formula)),
                "existing formula does not match the typed calculation at " + ref,
            )
        target.reset_dimensions()
        seen = set()
        offsets = {index: ref for ref, index in cells.items()}
        previous = ()
        labels = {}
        for i, row in enumerate(target.iter_rows(), 1):
            for j, cell in enumerate(row, 1):
                ref = offsets.get((i, j))
                if ref is None:
                    continue
                require(
                    FORMAT.fullmatch(cell.number_format or "General"), "use an ordinary numeric display"
                )
                seen.add(ref)
                labels[ref] = nearby(row, previous, j)
                if ref in formulas and not cached:
                    require(
                        cell.data_type == "f" and cell.value == formulas[ref],
                        "reader disagrees on formula",
                    )
                elif ref in numbers:
                    require(
                        type(cell.value) in (int, float) and number(cell.value) == numbers[ref],
                        "reader cannot reproduce the stored digits",
                    )
                else:
                    require(cell.value is None, "unconfirmed placeholder")
            previous = row
        require(seen == set(cells), "reader did not find all bound cells")
    hashes = tuple((k, sha256(v).hexdigest()) for k, v in sorted(parts.items()) if k != page)
    return Layout(page, masked, hashes, formulas, numbers, labels, show_zeros)


def same_bytes(form, raw, expected):
    """Supplement the independently parsed structure with exact worksheet bytes."""
    from ..workbook_template import edits

    name = form.layout.part
    with ZipFile(BytesIO(form.raw)) as before, ZipFile(BytesIO(raw)) as after:
        if before.namelist() != after.namelist() or before.comment != after.comment:
            return False
        change = {k: v for k, v in expected.items() if form.layout.scalars.get(k) != number(v)}
        xml = before.read(name)
        return after.read(name) == (edits(xml, change) if change else xml)


def verify(spec, raw, expected, rules):
    path = spec["path"]
    meta = dict(outputs=(path,), evidence=(spec["template"],), start=perf_counter())
    key = "template/" + path
    original = spec["_form"].layout
    if not raw:
        return [result(key, State.FAIL, "missing", "completed form", **meta)]
    try:
        observed = inspect(raw, spec, cached=True)
        structure = (original.part, original.masked, original.unchanged, original.formulas) == (
            observed.part,
            observed.masked,
            observed.unchanged,
            observed.formulas,
        )
        structure = (
            structure
            and (original.labels, original.show_zeros) == (observed.labels, observed.show_zeros)
            and same_bytes(spec["_form"], raw, expected)
        )
        rules = {at: {**rule, "expression": original.formulas[at]} for at, rule in rules.items()}
        checks = inspect_file(path, raw, sheet=spec["sheet"], formulas=rules or None)
        checks.append(
            compare(
                key + "/layout",
                structure,
                "unchanged" if structure else "modified",
                "preserve every unbound cell, style and formula",
                **meta,
            )
        )
        differences = [a for a, x in expected.items() if observed.scalars.get(a) != number(x)]
        checks.append(
            compare(
                key + "/values", not differences, differences, "exact bound values and caches", **meta
            )
        )
        return checks
    except Exception as exc:
        return [result(key, State.UNKNOWN, type(exc).__name__, "readable verified form", **meta)]
