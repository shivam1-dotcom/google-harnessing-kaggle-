"""Compile a single, explicitly requested PDF into the ordinary linked project.

Only typed quantities may drive the comparison. The drawing process has no
file privileges in the task. Promotion still requires a version check, read
back and agreement with the current project. No receipt is shared by tasks.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import PurePosixPath
from time import perf_counter

from . import render
from .checks import Check, State, result
from .evidence import Quantity, decimal_view, exact_convert, exact_unit
from .parsers import isolated
from .requirements import Contracts

HELP = (
    " For a named standalone PDF use plain text, title on line one, then paragraphs. "
    "Optional ## headings. Optional rows = [[comparison caption, shared unit],"
    "[label, {{variable}}], ...] for 1-8 labelled signed bars with exact values. "
    "Use short labels and one sheet. No PDF in ZIP."
)
IDENTITY = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_]*)\}\}")
EXTRA = "\N{DEGREE SIGN}\N{PLUS-MINUS SIGN}\N{SUPERSCRIPT TWO}\N{SUPERSCRIPT THREE}\N{MICRO SIGN}\N{MIDDLE DOT}\N{MULTIPLICATION SIGN}\N{DIVISION SIGN}"


def applies(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() == ".pdf"


def destinations(instruction: str, workdir: str) -> set[str]:
    if ".pdf" not in instruction.lower():
        return set()
    task = Contracts.parse(instruction, workdir)
    if task.no_file_writes:
        return set()
    return {
        p
        for p in task.outputs
        if applies(p) and p not in task.denied | task.sources | task.ambiguous | task.excluded
    }


def plain(s, size: int) -> str:
    if (
        not isinstance(s, str)
        or not s.strip()
        or len(s) > size
        or any(not (" " <= c <= "~" or c in EXTRA) for c in s)
    ):
        raise ValueError("expected short printable Latin PDF text")
    return " ".join(s.split())


def caption(s, size=40) -> str:
    text = plain(s, size)
    if any(c in text for c in "{}") or text != s:
        raise ValueError("use a short literal chart label")
    return text


@dataclass(frozen=True)
class Sheet:
    lines: tuple[str, ...]
    title: str
    unit: str
    amounts: tuple[tuple[str, str], ...]
    required: tuple[str, ...]


def decimal_label(q: Quantity, unit: str) -> str:
    exact = exact_convert(q.magnitude, q.unit, unit)
    view = decimal_view(exact)
    if Fraction(view) != exact:
        raise ValueError("chart value needs an exact decimal in the chosen unit")
    label = format(view, "f")
    if "." in label:
        label = label.rstrip("0").rstrip(".")
    if len(label) > 15:
        raise ValueError("chart value too wide. Choose a compatible unit")
    return label


MARK = re.compile(r"\[([^\[\]\r\n]{1,96})\]|\(([^()\r\n]{1,96})\)")
TAG = re.compile(r"\bunits? *[:=] *([^,;:\r\n]+)", re.I)
PRINTED = re.compile(r"(?:[a-zA-Z%]+[\w^²³·*/%]*(?:/\([a-zA-Z02*·²]+\))?)")


def check_unit(mark: str, expected: str, strict=False):
    mark = mark.strip()
    if not mark and not strict:
        return
    try:
        value = exact_unit(mark)
    except ValueError:
        if strict:
            raise ValueError("unsupported declared report unit") from None
        return
    if not mark or value[:2] != exact_unit(expected)[:2]:
        raise ValueError(
            "printed unit differs from the magnitude or scale. Convert the quantity explicitly"
        )


def legend(label: str, expected: str):
    # Distinguish an engineering unit from ordinary descriptive parentheses.
    for found in MARK.finditer(label):
        check_unit(found[1] or found[2], expected)
    for match in TAG.finditer(label):
        check_unit(match[1].strip("[]()"), expected, True)


def inline(text: str, facts: dict[str, Quantity]):
    """Check local, explicit units. Do not infer the meaning of ordinary prose."""
    for line in text.splitlines():
        for token in render.TOKEN.finditer(line):
            if token[2] in ("unit", "revision"):
                continue
            q = facts[token[1]]
            prefix = line[: token.start()]
            suffix = line[token.end() :]
            if re.search(r"[\d.+-]$", prefix) or re.match(r"\d|\.\d", suffix):
                raise ValueError("derive a separate quantity for a different sign or numeric field")
            nearby = prefix.rstrip(" :=\t")
            if nearby.endswith(("]", ")")):
                previous = list(MARK.finditer(nearby))
                if previous and previous[-1].end() == len(nearby):
                    mark = previous[-1]
                    check_unit(mark[1] or mark[2], q.unit)
            right = suffix.lstrip(" ")
            linked = render.TOKEN.match(right)
            bracket = MARK.match(right)
            literal = PRINTED.match(right)
            if linked and linked[2] == "unit":
                check_unit(facts[linked[1]].unit, q.unit, True)
            elif bracket:
                check_unit(bracket[1] or bracket[2], q.unit)
            elif literal:
                label = literal[0]
                # "in the drawing" is locative. A stand-alone "in" or
                # an attached unit still explicitly means inches.
                if (
                    label == "in"
                    and suffix != right
                    and re.match(r"in +(?:the|a|an|this|that)\b", right)
                ):
                    continue
                check_unit(label, q.unit)


def claims(spec: dict, facts: dict[str, Quantity], conditions: tuple[str, ...]) -> Sheet:
    if set(spec) - {"path", "text", "rows", "required"} or not isinstance(spec.get("text"), str):
        raise ValueError(
            "a standalone PDF needs text and accepts only optional rows and required phrases"
        )
    if len(spec["text"]) > 4096:
        raise ValueError("unbounded report template")
    inline(spec["text"], facts)
    raw = render.material(spec, facts).replace("\r\n", "\n")
    if len(raw) > 1800 or not raw.strip() or "\r" in raw:
        raise ValueError("expected a short PDF title followed by one paragraph or section per line")
    lines = tuple(plain(line, 720) for line in raw.split("\n") if line.strip(" "))
    if (
        not lines
        or lines[0].startswith("#")
        or len(lines[0]) > 128
        or any(
            s.startswith("#")
            and (
                not s.startswith("## ")
                or len(s) > 80
                or i + 1 == len(lines)
                or lines[i + 1].startswith("#")
            )
            for i, s in enumerate(lines)
        )
    ):
        raise ValueError("use a short title, then prose or ## headings followed by prose")
    if any(lines[1:].count("Assumption. " + c) != 1 for c in conditions):
        raise ValueError("include each applicable calculation assumption once in the PDF body")
    labels = set()
    amounts = []
    title = unit = ""
    if "rows" in spec:
        rows = spec["rows"]
        if (
            not isinstance(rows, list)
            or not 2 <= len(rows) <= 9
            or any(
                not isinstance(pair, list)
                or len(pair) != 2
                or not all(isinstance(c, str) for c in pair)
                for pair in rows
            )
        ):
            raise ValueError("use a caption and scale followed by 1-8 pairs of label and variable")
        title, unit = caption(rows[0][0], 60), caption(rows[0][1], 24)
        legend(title, unit)
        for name, item in rows[1:]:
            name = caption(name)
            legend(name, unit)
            var = IDENTITY.fullmatch(item)
            if not var or name.casefold() in labels:
                raise ValueError("use distinct labels and whole, unrounded quantities for bars")
            labels.add(name.casefold())
            amounts.append((name, decimal_label(facts[var[1]], unit)))
    elif len(lines) < 2:
        raise ValueError("a PDF needs a body or a chart")
    required = spec.get("required", [])
    if not isinstance(required, list) or len(required) > 24:
        raise ValueError("expected a bounded list of PDF phrases")
    sheet = Sheet(lines, title, unit, tuple(amounts), tuple(plain(x, 140) for x in required))
    if len(json.dumps(asdict(sheet))) > 12000:
        raise ValueError("excessive PDF plan")
    return sheet


@dataclass(frozen=True)
class Receipt:
    digest: str
    sheet: Sheet
    bindings: tuple[tuple[str, Fraction, str], ...]


def evidence(spec, facts, sheet, raw):
    links = tuple((k, facts[k].magnitude, facts[k].unit) for k in render.dependencies(spec))
    return Receipt(hashlib.sha256(raw).hexdigest(), sheet, links)


@dataclass
class Reports:
    # Preserve the committed proof even through several rejected revisions.
    committed: dict[str, Receipt] = field(default_factory=dict)
    proposed: dict[str, Receipt] = field(default_factory=dict)

    async def compose(
        self, spec: dict, facts: dict[str, Quantity], conditions: tuple[str, ...], seconds: float
    ) -> bytes:
        path = spec["path"]
        sheet = claims(spec, facts, conditions)
        if seconds <= 0:
            raise ValueError("insufficient time for printed evidence")
        try:
            data = await isolated("report", path, b"", {"sheet": asdict(sheet)}, min(25, seconds))
            if "reason" in data:
                raise ValueError(data["reason"])
            raw = base64.b64decode(data["file"], validate=True)
            proof = evidence(spec, facts, sheet, raw)
            if (
                not 0 < len(raw) <= 250000
                or not raw.startswith(b"%PDF-")
                or data["reviewed_sha256"] != proof.digest
            ):
                raise ValueError("missing inspected PDF bytes")
            expected = {
                "pages": 1,
                "lines": len(sheet.lines),
                "bars": [list(pair) for pair in sheet.amounts],
                "unit": sheet.unit,
                "visible": True,
            }
            if data["inspection"] != expected:
                raise ValueError("printed content differs from linked claims")
        except (TimeoutError, OSError, TypeError, KeyError, ValueError, ArithmeticError) as exc:
            raise ValueError("PDF inspection failed. " + str(exc)[:160]) from exc
        self.proposed[path] = proof
        return raw

    def remember(self, files: dict[str, bytes]) -> None:
        for path, proof in self.proposed.items():
            if path in files and hashlib.sha256(files[path]).hexdigest() == proof.digest:
                self.committed[path] = proof
        self.proposed.clear()

    def verify(
        self, spec: dict, facts: dict[str, Quantity], conditions: tuple[str, ...], raw: bytes | None
    ) -> list[Check]:
        start = perf_counter()
        path = spec["path"]
        state = State.FAIL
        message = "missing or altered PDF or project data"
        trace = ()
        try:
            sheet = claims(spec, facts, conditions)
            if raw:
                record = evidence(spec, facts, sheet, raw)
                if path not in self.committed and path not in self.proposed:
                    state = State.UNKNOWN
                    message = "missing printed verification"
                elif record in (self.committed.get(path), self.proposed.get(path)):
                    state = State.PASS
                    trace = (record.digest,) + tuple(
                        f"{key} = {value} {sheet.unit}" for key, value in sheet.amounts
                    )
                    message = f"one inspected page, {len(sheet.lines)} text blocks and {len(sheet.amounts)} scaled bars"
        except (ValueError, KeyError, TypeError, ArithmeticError):
            message = "unresolved PDF claims"
        return [
            result(
                "printed/" + path,
                state,
                message,
                "visible linked statements and exact comparison at the current version",
                evidence=trace,
                outputs=(path,),
                start=start,
                reason="Verifies the published presentation, not engineering suitability.",
            )
        ]
