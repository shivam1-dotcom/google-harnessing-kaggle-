"""Small fixed-layout PDF writer. Use only static fonts and literal data."""

from __future__ import annotations

import hashlib
import io
import json
from fractions import Fraction
from pathlib import Path

PAPER = "bc159033e16ed42e80d8a7d9bfbfb8ec242108b8d8340253202586796082d037"
WIDTHS = "c996b019ca6fdc4477cdf1d7e34c729c5408d408bcd845a44e51993a0607acd9"
INK = "0.08 0.18 0.26"
BODY = "0.15 0.24 0.30"
MUTED = "0.28 0.36 0.43"
TEAL = "0 0.39 0.37"
RED = "0.72 0.26 0.12"
BAR = "0 0.45 0.43"
RULE = "0.82 0.86 0.88"
TRACK = "0.93 0.95 0.96"


def resource(name, digest):
    data = Path(__file__).with_name(name).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("unverified PDF design resource")
    return data


def literal(s: str) -> str:
    if not s or not s.isprintable():
        raise ValueError("invalid PDF characters")
    # Octal escapes keep all glyphs in the font encoding, including
    # parentheses, backslashes and non-ASCII unit marks, inside one literal.
    return "".join(
        chr(i) if 32 <= i < 127 and i not in (40, 41, 92) else f"\\{i:03o}" for i in s.encode("cp1252")
    )


class Layout:
    def __init__(self):
        self.metrics = json.loads(resource("report-fonts.json", WIDTHS))
        self.commands = []
        self.characters = 0
        self.blocks = 0

    def width(self, s, font, size):
        try:
            return sum(self.metrics[font][c] for c in s) * size / 1000
        except KeyError as exc:
            raise ValueError("unsupported character for this PDF") from exc

    def rect(self, x, y, w, h, color):
        if not (44 <= x < x + w <= 551 and 68 <= y < y + h <= 770):
            raise ValueError("chart does not fit on one page")
        self.commands.append(f"{color} rg {x:.3f} {y:.3f} {w:.3f} {h:.3f} re f")

    def text(self, x, y, s, font, size, color, max_width, right=False):
        w = self.width(s, font, size)
        left = x - w if right else x
        self.characters += len(s)
        self.blocks += 1
        if self.characters > 980 or self.blocks > 58:
            raise ValueError("shorten the note to keep all marks verifiable")
        if w > max_width or not 44 <= left < left + w <= 551 or y < 28:
            raise ValueError("insufficient space for PDF label")
        self.commands.append(
            f"{color} rg BT /{font} {size} Tf 1 0 0 1 {left:.3f} {y:.3f} Tm ({literal(s)}) Tj ET"
        )

    def wrap(self, s, font, size, limit):
        line = ""
        lines = []
        for word in s.split():
            attempt = line + " " + word if line else word
            if self.width(attempt, font, size) > limit and line:
                lines.append(line)
                line = word
            else:
                line = attempt
        lines.append(line)
        return lines

    def chart(self, sheet, y):
        self.rect(46, y + 24, 503, 0.8, RULE)
        self.text(46, y, sheet["title"], "F2", 14, INK, 330)
        self.text(549, y, "Value (" + sheet["unit"] + ")", "F2", 10, MUTED, 157, right=True)
        rows = sheet["amounts"]
        values = [Fraction(value) for _, value in rows]
        lo = min([0, *values])
        hi = max([0, *values])
        rate = Fraction(230, hi - lo) if hi != lo else 0
        axis = 208 - float(lo * rate)
        y -= 35
        for (label, value), amount in zip(rows, values, strict=True):
            length = float(amount * rate)
            if amount and abs(length) < 2.25:
                raise ValueError("one or more bars too small to show at the shared scale")
            self.text(46, y, label, "F1", 11, BODY, 146)
            self.text(549, y, value, "F2", 12, INK, 100, right=True)
            self.rect(208, y - 2, 230, 12, TRACK)
            if length:
                self.rect(axis + min(0, length), y - 2, abs(length), 12, RED if length < 0 else BAR)
            y -= 34
        self.rect(axis - 0.45, y + 25, 0.9, 34 * len(rows) - 8, MUTED)
        self.rect(46, y + 10, 503, 0.65, RULE)
        self.text(46, y - 10, "The vertical line marks zero.", "F1", 9, MUTED, 503)
        if y < 87:
            raise ValueError("shorten the report to fit the chart on one page")

    def compose(self, sheet):
        self.text(73, 793, "ENGINEERING NOTE", "F2", 10, TEAL, 425)
        title, *body = sheet["lines"]
        y = 731
        parts = self.wrap(title, "F2", 25, 503)
        if len(parts) > 2:
            raise ValueError("title needs more than two lines")
        for line in parts:
            self.text(46, y, line, "F2", 25, INK, 503)
            y -= 30
        y -= 6
        for paragraph in body:
            if paragraph.startswith("## "):
                y -= 13
                self.text(46, y, paragraph[3:], "F2", 13, TEAL, 503)
                y -= 22
            else:
                for line in self.wrap(paragraph, "F1", 12, 503):
                    self.text(46, y, line, "F1", 12, BODY, 503)
                    y -= 18
                y -= 7
            if y < 52:
                raise ValueError("shorten the report to fit one page")
        if sheet["amounts"]:
            self.chart(sheet, y - 24)
        self.text(549, 33, "1 / 1", "F2", 9, MUTED, 60, right=True)
        return ("\n" + "\n".join(self.commands) + "\n").encode("ascii")


def draw(sheet: dict) -> bytes:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject

    paper = PdfReader(io.BytesIO(resource("report-paper.pdf", PAPER)), strict=True)
    writer = PdfWriter()
    page = writer.add_page(paper.pages[0])
    body = DecodedStreamObject()
    body.set_data(page.get_contents().get_data() + Layout().compose(sheet))
    page.replace_contents(body)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
