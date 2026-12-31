"""Read simple WordprocessingML evidence in package order, independent of the preview.

This is a text and title-block reader. It neither renders Word nor treats
omitted, redlined or dynamically displayed material as confirmed evidence.
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import zipfile
from xml.etree.ElementTree import ParseError

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
UNSUPPORTED = frozenset(
    W + local
    for local in (
        "ins",
        "del",
        "moveFrom",
        "moveTo",
        "delText",
        "altChunk",
        "sdt",
        "txbxContent",
        "commentReference",
        "commentRangeStart",
        "commentRangeEnd",
        "annotationRef",
        "drawing",
        "pict",
        "object",
        "instrText",
        "fldChar",
        "fldSimple",
        "sym",
        "footnoteReference",
        "endnoteReference",
        "vMerge",
        "gridSpan",
        "softHyphen",
        "noBreakHyphen",
        "rPrChange",
        "pPrChange",
        "sectPrChange",
        "tblPrChange",
    )
)
CONCEAL = {W + k for k in ("strike", "dstrike", "vanish", "webHidden", "specVanish")}
REFERENCES = {W + k for k in ("pStyle", "rStyle", "tblStyle")}
PART_LIMIT = 2_000_000


def _on(el):
    return el is not None and el.get(W + "val", "1").lower() not in {"0", "false", "off"}


def _xml(package, member):
    from defusedxml.ElementTree import fromstring

    if package.getinfo(member).file_size > PART_LIMIT:
        raise ValueError("Word part exceeds evidence budget")
    return fromstring(package.read(member), forbid_dtd=True)


def _index(xml):
    mapped = {}
    for rel in xml:
        key = rel.get("Id")
        if not key or key in mapped:
            raise ValueError("duplicate or missing package relationship")
        mapped[key] = rel
    return mapped


def _member(rel, kind, base="word"):
    target = rel.get("Target", "")
    if (
        rel.get("Type") != R + "/" + kind
        or rel.get("TargetMode", "Internal") != "Internal"
        or not target
    ):
        raise ValueError("expected a document part in this package")
    path = posixpath.normpath(posixpath.join(base, target)).lstrip("/")
    if not path.startswith("word/") or not path.endswith(".xml") or "\\" in path:
        raise ValueError("unrecognized document relationship")
    return path


def _only_link(links, kind):
    candidates = [r for r in links.values() if r.get("Type") == R + "/" + kind]
    if len(candidates) > 1:
        raise ValueError("ambiguous document part")
    return candidates[0] if candidates else None


def _stories(package, body, links):
    """Follow active section references once. Unlinked package copies have no authority."""
    settings = _only_link(links, "settings")
    even = False
    if settings is not None:
        even = _on(_xml(package, _member(settings, "settings")).find(W + "evenAndOddHeaders"))
    seen = set()
    for section in body.iter(W + "sectPr"):
        first = _on(section.find(W + "titlePg"))
        for rel in section:
            if rel.tag not in {W + "headerReference", W + "footerReference"}:
                continue
            kind = "header" if rel.tag == W + "headerReference" else "footer"
            mode = rel.get(W + "type")
            if mode not in {"default", "first", "even"}:
                raise ValueError("unknown header type")
            if (mode == "first" and not first) or (mode == "even" and not even):
                continue
            key = rel.get("{" + R + "}id")
            path = _member(links[key], kind)
            if path in seen:
                continue
            seen.add(path)
            if len(seen) > 24:
                raise ValueError("too many sections with different title blocks")
            part = _xml(package, path)
            if part.tag != W + ("hdr" if kind == "header" else "ftr"):
                raise ValueError("unexpected title block")
            yield path, part
    yield "word/document.xml", body


def _concealed(el):
    if el.tag in CONCEAL:
        return _on(el)
    # A light foreground might be readable on a dark background. Without
    # a renderer it needs review, even if the text layer contains the claim.
    if el.tag == W + "color":
        value = el.get(W + "val", "")
        if len(value) == 6 and value.lower() != "auto":
            try:
                return min(bytes.fromhex(value)) >= 245
            except ValueError:
                return True
    return False


def printed_phrases(raw, required):
    """Independently confirm body phrases in supported Word paragraphs and tables.

    Headers, footers and unrelated illustration blocks cannot establish or
    cancel support for a body section. This is not a Word rendering engine.
    """
    from .sources import guard_zip

    guard_zip(raw)
    wanted = {s: s.casefold() for s in required if isinstance(s, str) and s.strip()}
    if len(wanted) > 64 or any(len(s) > 512 for s in wanted):
        return frozenset()
    verified = set()
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        body, links = _main(package)
        styles, defaults = _styles(package, links)
        for block in body:
            try:
                if block.tag == W + "p":
                    text = _paragraph(block)
                elif block.tag == W + "tbl":
                    text = "\n".join(t for _, t in _table(block, register=True))
                else:
                    continue
                folded = text.casefold()
                matches = [p for p, q in wanted.items() if p not in verified and q in folded]
                if matches:
                    _visible(block, styles, defaults.copy())
                    verified.update(matches)
            except ValueError:
                # An unsupported block is not evidence of a visible match.
                continue
    return frozenset(verified)


def _styles(package, links):
    """Reject concealed text inherited through the applied style chain."""
    link = _only_link(links, "styles")
    if link is None:
        return {}, set()
    root = _xml(package, _member(link, "styles"))
    defaults = root.find(W + "docDefaults")
    if defaults is not None and any(_concealed(e) for e in defaults.iter()):
        raise ValueError("hidden text default")
    styles = {}
    active = set()
    for style in root.findall(W + "style"):
        key = style.get(W + "styleId")
        if not key or key in styles:
            raise ValueError("ambiguous Word style")
        if style.get(W + "default") in {"1", "true", "on"}:
            active.add(key)
        parent = style.find(W + "basedOn")
        styles[key] = (
            parent.get(W + "val") if parent is not None else None,
            any(_concealed(e) for e in style.iter()),
        )
    return styles, active


def _visible(node, styles, active):
    for el in node.iter():
        if el.tag in UNSUPPORTED or _concealed(el) or el.tag.endswith("}AlternateContent"):
            raise ValueError("review unresolved Word content in its native application")
        if el.tag in REFERENCES:
            active.add(el.get(W + "val"))
    for key in active:
        seen = set()
        while key:
            if key in seen or key not in styles or len(seen) > 32:
                raise ValueError("unresolved Word style")
            seen.add(key)
            key, hidden = styles[key]
            if hidden:
                raise ValueError("concealed Word evidence")


def _paragraph(p):
    words = []
    for elem in p.iter():
        if elem.tag == W + "t":
            words.append(elem.text or "")
        elif elem.tag in {W + "br", W + "cr"}:
            words.append("\n")
        elif elem.tag == W + "tab":
            words.append("\t")
    return "".join(words)


def _table(table, *, register=False):
    if sum(1 for _ in table.iter(W + "tbl")) != 1:
        raise ValueError("nested Word table")
    seen = 0
    for i, row in enumerate(table.findall(W + "tr"), 1):
        cells = []
        for c in row.findall(W + "tc"):
            items = [_paragraph(p).strip() for p in c.findall(W + "p")]
            if len(items) != 1 or len(items[0].splitlines()) > 1:
                raise ValueError("multiline Word table cell")
            cells.append(items[0])
        seen += 1
        if not any(cells):
            continue
        if register:
            yield i, "\t".join(cells)
            continue
        if len(cells) not in {2, 3} or not cells[0] or any(":" in x or "=" in x for x in cells):
            raise ValueError("requires a simple key, value and optional unit")
        yield i, cells[0] + ": " + " ".join(cells[1:]).rstrip()
    if seen != sum(1 for _ in table.iter(W + "tr")):
        raise ValueError("unrecognized Word table structure")


def _main(package):
    links = _index(_xml(package, "_rels/.rels"))
    entry = _only_link(links, "officeDocument")
    if entry is None or _member(entry, "officeDocument", "") != "word/document.xml":
        raise ValueError("unrecognized main Word part")
    root = _xml(package, "word/document.xml")
    if root.tag != W + "document":
        raise ValueError("unexpected document root")
    (body,) = root.findall(W + "body")
    links = _index(_xml(package, "word/_rels/document.xml.rels"))
    return body, links


def _lines(package, *, register=False):
    body, links = _main(package)
    styles, active = _styles(package, links)
    for name, story in _stories(package, body, links):
        _visible(story, styles, active)
        for i, block in enumerate(story, 1):
            address = f"{name} block {i}"
            if block.tag == W + "p":
                for j, line in enumerate(_paragraph(block).splitlines(), 1):
                    if line.strip():
                        yield f"{address} line {j}", line
            elif block.tag == W + "tbl":
                for j, text in _table(block, register=register):
                    yield f"{address} row {j}", text
            elif any(e.tag == W + "t" for e in block.iter()):
                raise ValueError("unexpected Word text container")


def check_register(raw, rows):
    """Reconcile the independent package order and hidden styles with the browsing view."""
    from .sources import guard_zip

    guard_zip(raw)
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        actual = [
            text
            for address, text in _lines(package, register=True)
            if address.startswith("word/document.xml block ")
        ]
    if actual != [r for r in rows if r.strip()]:
        raise ValueError("Word table or reading order requires manual inspection")


def evidence_lines(raw, cache=None):
    """Return (location, literal line) pairs. Cache only the bounded text projection."""
    from .sources import guard_zip

    key = ("word-evidence", hashlib.sha256(raw).hexdigest())
    if cache is not None and key in cache:
        return cache[key]
    try:
        guard_zip(raw)
        with zipfile.ZipFile(io.BytesIO(raw)) as package:
            lines = tuple(_lines(package))
    except (ParseError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError("incomplete Word source") from exc
    if len(lines) > 30000 or sum(len(t) for _, t in lines) > PART_LIMIT:
        raise ValueError("Word evidence exceeds inspection budget")
    if cache is not None and len(cache) < 8 and len(lines) <= 4000:
        cache[key] = lines
    return lines
