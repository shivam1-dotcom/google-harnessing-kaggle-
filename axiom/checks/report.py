"""Inspect the saved PDF independently of the layout and writing code.

The native raster is necessary. A correct hidden text layer, correct PDF
operators or a successful read in a viewer alone cannot establish a print.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from decimal import Decimal
from math import isclose

from .visible import _visible

# Hash of just the original blank page's graphics prefix, before any content.
DESIGN = "385a62a245c501fd2fcf1b9cf1f9671cc151bc3566a5f06b97485966fec56174"
DARK = (0.08, 0.18, 0.26)
NOTE = (0.28, 0.36, 0.43)
GREEN = (0, 0.39, 0.37)
BODY = (0.15, 0.24, 0.30)
RULE = (0.82, 0.86, 0.88)


def need(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Text:
    s: str
    x: float
    y: float
    color: tuple
    font: str
    size: int

    def match(self, s, left, right, y, style, size, color):
        need(
            self.s == s
            and left <= self.x <= right
            and self.y == y
            and self.font == style
            and self.size == size
            and self.color == color,
            "unexpected PDF text, placement or contrast",
        )


def page_content(raw):
    from pypdf import PdfReader

    need(0 < len(raw) <= 250000, "unexpected PDF size")
    reader = PdfReader(io.BytesIO(raw), strict=True)
    need(
        not reader.is_encrypted
        and len(reader.pages) == 1
        and set(reader.root_object) == {"/Type", "/Pages"}
        and set(reader.trailer) <= {"/Root", "/Info", "/Size"}
        and reader.metadata == {"/Producer": "pypdf"}
        and set(reader.root_object["/Pages"]) == {"/Type", "/Kids", "/Count"},
        "unexpected page tree, interactive content or metadata",
    )
    page = reader.pages[0]
    need(
        set(page) == {"/Contents", "/MediaBox", "/Resources", "/Rotate", "/Trans", "/Type", "/Parent"}
        and not page["/Trans"]
        and page.rotation == 0
        and list(page.mediabox) == [0, 0, 595, 842],
        "unexpected page, active annotations or crop",
    )
    resources = page["/Resources"]
    need(
        set(resources) == {"/Font", "/ProcSet"}
        and set(resources["/Font"]) == {"/F1", "/F2", "/F3"}
        and list(resources["/ProcSet"]) == ["/PDF", "/Text", "/ImageB", "/ImageC", "/ImageI"],
        "unexpected PDF resources",
    )
    for index, name in enumerate(("/Helvetica", "/Helvetica-Bold", "/Courier"), 1):
        key = "/F" + str(index)
        need(
            resources["/Font"][key]
            == {
                "/BaseFont": name,
                "/Encoding": "/WinAnsiEncoding",
                "/Name": key,
                "/Subtype": "/Type1",
                "/Type": "/Font",
            },
            "unexpected font or glyph mapping",
        )
    stream = page.get_contents()
    need(hashlib.sha256(stream.get_data()[:261]).hexdigest() == DESIGN, "unexpected stationery")
    operators = stream.operations
    need(35 < len(operators) < 500 and operators[34] == ([], b"f*"), "unexpected print operator count")
    texts = []
    boxes = []
    i = 35
    while i < len(operators):
        args, op = operators[i]
        need(op == b"rg" and len(args) == 3, "unexpected opacity, transform or clipping path")
        color = tuple(map(float, args))
        i += 1
        if [cmd for _, cmd in operators[i : i + 2]] == [b"re", b"f"]:
            rect = operators[i][0]
            need(len(rect) == 4 and not operators[i + 1][0], "unsupported chart paint")
            boxes.append((color, tuple(map(float, rect))))
            i += 2
        else:
            need(
                [cmd for _, cmd in operators[i : i + 5]] == [b"BT", b"Tf", b"Tm", b"Tj", b"ET"],
                "unsupported PDF text operator or drawing order",
            )
            start, face, position, string, stop = [params for params, _ in operators[i : i + 5]]
            need(
                not start
                and not stop
                and len(face) == 2
                and len(position) == 6
                and position[:4] == [1, 0, 0, 1]
                and len(string) == 1,
                "unsupported text transform",
            )
            texts.append(
                Text(
                    string[0].original_bytes.decode("cp1252"),
                    float(position[4]),
                    float(position[5]),
                    color,
                    str(face[0]),
                    float(face[1]),
                )
            )
            i += 5
    return page.extract_text(), texts, boxes


def text_layout(texts, sheet):
    items = iter(texts)
    next(items).match("ENGINEERING NOTE", 73, 73, 793, "/F2", 10, GREEN)
    y = 731
    for index, line in enumerate(sheet["lines"]):
        section = line.startswith("## ")
        if section:
            s = line.removeprefix("## ")
            next(items).match(s, 46, 46, y - 13, "/F2", 13, GREEN)
            y -= 35
            continue
        size, face, color, step = (12, "/F1", BODY, 18) if index else (25, "/F2", DARK, 30)
        count = 0
        while line:
            block = next(items)
            count += 1
            need(
                block.s and (line == block.s or line.startswith(block.s + " ")) and y >= 77,
                "missing, extra, rearranged or cropped PDF lines",
            )
            block.match(block.s, 46, 46, y, face, size, color)
            y -= step
            line = line[len(block.s) :].lstrip()
        need(index or count <= 2, "oversized PDF heading")
        y -= 7 if index else 6
    rows = sheet["amounts"]
    chart_top = y - 24
    if rows:
        next(items).match(sheet["title"], 46, 46, chart_top, "/F2", 14, DARK)
        next(items).match("Value (" + sheet["unit"] + ")", 392, 548, chart_top, "/F2", 10, NOTE)
        for index, (label, value) in enumerate(rows):
            row = chart_top - 35 - index * 34
            next(items).match(label, 46, 46, row, "/F1", 11, BODY)
            next(items).match(value, 449, 548, row, "/F2", 12, DARK)
        need(row >= 121, "chart extends into footer")
        next(items).match("The vertical line marks zero.", 46, 46, row - 44, "/F1", 9, NOTE)
    next(items).match("1 / 1", 522, 542, 33, "/F2", 9, NOTE)
    need(next(items, None) is None, "additional text on printed sheet")
    return chart_top


def check_rectangles(boxes, top, amounts):
    if not amounts:
        need(not boxes, "unexpected PDF drawing")
        return []
    values = [Decimal(v) for _, v in amounts]
    minimum = min(Decimal(0), *values)
    maximum = max(Decimal(0), *values)

    def x(value):
        return 208 + float(230 * (value - minimum) / (maximum - minimum)) if maximum != minimum else 208

    zero = x(0)
    expected = [(RULE, (46, top + 24, 503, 0.8))]
    readings = []
    for i, v in enumerate(values):
        baseline = top - 35 - 34 * i
        expected.append(((0.93, 0.95, 0.96), (208, baseline - 2, 230, 12)))
        tip = x(v)
        if v:
            need(abs(zero - tip) >= 2.25 - 1e-9, "unresolvable comparison at this scale")
            expected.append(
                (
                    (0, 0.45, 0.43) if v > 0 else (0.72, 0.26, 0.12),
                    (min(zero, tip), baseline - 2, abs(zero - tip), 12),
                )
            )
        readings.append((baseline + 4, zero, tip))
    expected.extend(
        [
            (NOTE, (zero - 0.45, baseline - 9, 0.9, 34 * len(values) - 8)),
            (RULE, (46, baseline - 24, 503, 0.65)),
        ]
    )
    need(len(boxes) == len(expected), "unexpected paint, chart bar count or overprint")
    for (color, rect), (ink, goal) in zip(boxes, expected, strict=True):
        need(
            color == ink
            and all(isclose(a, b, abs_tol=0.00051) for a, b in zip(rect, goal, strict=True)),
            "incorrect bar sign, zero, scale, location or color",
        )
    return readings


def pixels(img, readings):
    # Cross the centre and both halves of every row. Ignore antialiasing at
    # the boundaries only. Require marks at zero and in each nonzero bar.
    def near(p, q):
        return all(abs(a - b) <= 6 for a, b in zip(p, q, strict=True))

    need(img.size == (1190, 1684), "unexpected page raster")
    for centre, zero, tip in readings:
        lo, hi = sorted((zero, tip))
        ink = (0, 115, 110) if tip > zero else (184, 66, 31)
        for offset in (-7, 0, 7):
            y = int(2 * (842 - centre)) + offset
            painted = 0
            for index in range(417, 875):
                x = (index + 0.5) / 2
                if abs(x - zero) < 0.9 or abs(x - tip) < 0.55:
                    continue
                active = lo < x < hi
                painted += int(active)
                need(
                    near(img.getpixel((index, y)), ink if active else (237, 242, 245)),
                    "printed length, background or sign differs from the chart",
                )
            need(zero == tip or painted > 0, "no visible mark for a nonzero bar")
            need(
                any(
                    near(img.getpixel((m, y)), (71, 92, 110))
                    for m in range(round(2 * zero) - 2, round(2 * zero) + 2)
                ),
                "no visible common zero",
            )


def normal(text):
    return " ".join(text.split())


def inspect(raw: bytes, sheet: dict) -> dict:
    import pypdfium2 as pdfium

    try:
        extracted, texts, boxes = page_content(raw)
        top = text_layout(texts, sheet)
        readings = check_rectangles(boxes, top, sheet["amounts"])
        wanted = " ".join(t.s for t in texts)
        need(normal(extracted) == wanted, "text layer differs from printed data")
        need(all(p in wanted for p in sheet["required"]), "required PDF phrase absent")
        with pdfium.PdfDocument(raw) as pdf:
            need(len(pdf) == 1, "unexpected PDF page count")
            view = pdf[0]
            try:
                need(view.get_size() == (595, 842), "unexpected printed dimensions")
                tp = view.get_textpage()
                try:
                    printed = tp.get_text_range()
                    need(
                        normal(printed) == wanted and len(printed) == tp.count_chars(),
                        "text order or visible glyphs differ",
                    )
                    x0, y0, x1, y1 = _visible(view, tp, printed, None, range(len(printed)))
                    need(
                        43 <= x0 < x1 <= 552 and 27 <= y0 < y1 <= 807,
                        "printed text exceeds the page margins",
                    )
                finally:
                    tp.close()
                if readings:
                    bitmap = view.render(scale=2, draw_annots=True)
                    try:
                        pixels(bitmap.to_pil().convert("RGB"), readings)
                    finally:
                        bitmap.close()
            finally:
                view.close()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("malformed or incomplete printed report") from exc
    return {
        "pages": 1,
        "lines": len(sheet["lines"]),
        "unit": sheet["unit"],
        "bars": [list(pair) for pair in sheet["amounts"]],
        "visible": True,
    }
