"""Rebuild original gallery figures from redacted development aggregates only.

The drawing code consumes no remote data or external artwork. Colors and
symbols both encode status. No placeholder score or compute values are used.
"""

from __future__ import annotations

import json
import math
import os
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import report
from .audit import digest, private_path

W, H, S = 1920, 1080, 2
NAVY = "#0B2634"
DARK = "#061D2B"
GRID = "#183949"
WHITE = "#FFFFFF"
PAPER = "#F6F5F0"
INK = "#102E3D"
MUTE = "#465F68"
RULE = "#C4D0CD"
BLUE = "#215687"
TEAL = "#006B62"
MINT = "#7EE5CC"
PALE = "#D8EEE8"
HAZE = "#E7EDEB"
GOLD = "#FFAB61"
RUST = "#9C4419"
FACES = {
    "body": ("segoeui.ttf", "DejaVuSans.ttf"),
    "strong": ("seguisb.ttf", "DejaVuSans-Bold.ttf"),
    "heavy": ("segoeuib.ttf", "DejaVuSans-Bold.ttf"),
    "serif": ("georgia.ttf", "DejaVuSerif.ttf"),
    "mono": ("consola.ttf", "DejaVuSansMono.ttf"),
}


@lru_cache(maxsize=160)
def face(style, size):
    windows, other = FACES[style]
    names = [
        Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts" / windows,
        Path("/usr/share/fonts/truetype/dejavu") / other,
    ]
    for filename in names:
        if filename.is_file():
            return ImageFont.truetype(str(filename), size * S)
    raise ValueError("gallery needs installed Segoe UI and Georgia or DejaVu system fonts")


def scale(p):
    return tuple(round(n * S) for n in p)


class Figure:
    def __init__(self, color=PAPER):
        self.image = Image.new("RGB", (W * S, H * S), color)
        self.d = ImageDraw.Draw(self.image)
        self.written = []

    def line(self, points, color=RULE, width=2):
        self.d.line([scale(p) for p in points], fill=color, width=round(width * S), joint="curve")

    def box(self, b, color, stroke=None, width=1):
        self.d.rectangle(scale(b), fill=color, outline=stroke, width=round(width * S))

    def dot(self, x, y, r, color, stroke=None, width=2):
        self.d.ellipse(
            scale((x - r, y - r, x + r, y + r)), fill=color, outline=stroke, width=round(width * S)
        )

    def poly(self, points, color):
        self.d.polygon([scale(p) for p in points], fill=color)

    def text(self, x, y, s, size=34, color=INK, style="body", *, maxw=0, anchor="lm", min_size=18):
        s = str(s)
        if "\n" in s or "\r" in s:
            raise ValueError("one line at a time")
        while True:
            font = face(style, size)
            bounds = self.d.textbbox(scale((x, y)), s, font=font, anchor=anchor)
            if not maxw or bounds[2] - bounds[0] <= maxw * S:
                break
            size -= 1
            if size < min_size:
                raise ValueError("label too long, choose shorter public aliases")
        if min(bounds[0], bounds[1]) < 0 or bounds[2] > W * S or bounds[3] > H * S:
            raise ValueError("gallery element outside canvas")
        self.d.text(scale((x, y)), s, fill=color, font=font, anchor=anchor)
        self.written.append((s, tuple(n / S for n in bounds)))

    def lines(self, x, y, lines, step=44, **kwargs):
        for i, s in enumerate(lines):
            self.text(x, y + i * step, s, **kwargs)

    def arrow(self, pts, color=INK, width=3, tip=13):
        self.line(pts, color, width)
        (p, q), (x, y) = pts[-2:]
        a = math.atan2(y - q, x - p)
        self.poly(
            [(x, y), *((x - tip * math.cos(a + t), y - tip * math.sin(a + t)) for t in (-0.54, 0.54))],
            color,
        )

    def cross(self, x, y, color=RULE, size=8):
        self.line([(x - size, y), (x + size, y)], color, 1)
        self.line([(x, y - size), (x, y + size)], color, 1)

    def header(self, n, topic, title, sub):
        self.box((80, 60, 98, 78), TEAL)
        self.text(116, 69, "AXIOMFORGE X    /    " + topic, 25, TEAL, "mono", maxw=1220)
        self.text(1840, 69, n + "   /   03", 25, MUTE, "mono", anchor="rm")
        self.line([(80, 103), (1840, 103)])
        self.text(80, 168, title, 66, INK, "strong", maxw=1760)
        self.text(80, 247, sub, 31, MUTE, maxw=1760)

    def footer(self, left, right):
        self.line([(80, 987), (1840, 987)])
        self.text(80, 1028, left, 24, MUTE, maxw=1350)
        self.text(1840, 1028, right, 23, TEAL, "mono", maxw=380, anchor="rm")

    def finish(self):
        return self.image.resize((W, H), Image.Resampling.LANCZOS)


def cover():
    f = Figure(DARK)
    for x in range(980, 1921, 48):
        f.line([(x, 0), (x, H)], GRID, 1)
    for y in range(0, 1080, 48):
        f.line([(980, y), (W, y)], GRID, 1)
    for x in range(980, 1921, 192):
        for y in range(0, 1081, 192):
            f.cross(x, y, "#33515D", 6)
    f.box((80, 82, 104, 106), MINT)
    f.text(130, 94, "ENGINEERING AGENTS     /     RESEARCH DRAFT", 26, MINT, "mono", maxw=830)
    f.line([(80, 142), (906, 142)], "#406072")
    f.text(76, 316, "AxiomForge", 137, WHITE, "heavy", maxw=729)
    f.text(823, 316, "X", 137, GOLD, "heavy", maxw=105)
    f.lines(
        82,
        523,
        ["What if every file agrees", "on the wrong number?"],
        step=84,
        size=63,
        color="#F8F2DF",
        style="serif",
        maxw=838,
    )
    f.lines(
        84,
        758,
        ["Trace the input. Reopen the work.", "Repair only what depends on it."],
        step=53,
        size=38,
        color="#BDCFD4",
        maxw=820,
    )
    f.line([(80, 950), (906, 950)], "#406072")
    f.text(81, 995, "SOURCE EVIDENCE   /   VALIDATION   /   REPAIR", 24, MINT, "mono", maxw=822)

    # An oblique, dimensioned truss. The colored diagonal isolates one load path.
    def point(i, level=0, rear=0):
        return (1060 + i * 122 + rear * 113, 773 - i * 58 - level * 267 + rear * 72)

    def rod(a, b, c, weight=6):
        f.line([a, b], DARK, weight + 5)
        f.line([a, b], c, weight)

    n = 5
    for rear, c in [(1, "#54788A"), (0, "#E2E8E1")]:
        for i in range(n + 1):
            rod(point(i, 0, rear), point(i, 1, rear), c, 4)
            if not rear:
                for level in (0, 1):
                    rod(point(i, level), point(i, level, 1), "#7F9FAC", 4)
            if i < n:
                for level in (0, 1):
                    rod(point(i, level, rear), point(i + 1, level, rear), c, 6)
                rod(point(i, i % 2, rear), point(i + 1, 1 - i % 2, rear), c, 5)
    for i in (1, 2, 3):
        rod(point(i, i % 2), point(i + 1, 1 - i % 2), GOLD if i == 2 else MINT, 9)
    for rear in (1, 0):
        for i in range(n + 1):
            for level in (0, 1):
                x, y = point(i, level, rear)
                chosen = not rear and (i, level) in {(2, 0), (3, 1)}
                f.dot(
                    x,
                    y,
                    8 if not rear else 5,
                    DARK,
                    GOLD if chosen else MINT if not rear else "#789AA8",
                    3,
                )
                if chosen:
                    f.dot(x, y, 23, None, GOLD, 2)
    start = point(3, 1)
    f.line([start, (start[0] - 60, start[1] - 79), (1104, start[1] - 79)], GOLD, 2)
    f.text(1105, start[1] - 109, "REVISED INPUT", 25, GOLD, "mono")
    x0, y0 = point(0, 0, 1)
    x1, y1 = point(n, 0, 1)
    for x, y in ((x0, y0), (x1, y1)):
        f.line([(x, y + 18), (x, y + 128)], "#82AABA", 2)
        f.line([(x - 9, y + 91), (x + 9, y + 109)], MINT, 3)
    f.line([(x0, y0 + 100), (x1, y1 + 100)], MINT, 2)
    f.text(1815, 965, "ILLUSTRATIVE GEOMETRY", 23, "#A1BECA", "mono", anchor="rm")
    return f


def architecture():
    f = Figure()
    f.header(
        "01",
        "EXECUTION PATH",
        "One worker, three connected engines",
        "The worker saves an early version. A separate reader checks the evidence behind it.",
    )
    f.box((80, 311, 1840, 459), NAVY)
    for x, subtitle, main, w in [
        (113, "01    EVALUATOR", "Task instructions", 395),
        (589, "02    WEBSOCKET V1", "serve.py + taskbridge", 412),
        (1098, "03    CONTROLLER", "harness.py", 260),
        (1486, "04    MODEL GATEWAY", "One injected model", 338),
    ]:
        f.text(x, 355, subtitle, 23, MINT, "mono", maxw=w)
        f.text(x, 409, main, 36, WHITE, "strong", maxw=w)
    for x in (486, 997, 1380):
        f.arrow([(x, 383), (x + 70, 383)], GOLD, 3, 16)
    f.arrow([(1450, 402), (1380, 402)], GOLD, 3, 16)
    f.line([(1195, 459), (1195, 490), (337, 490), (337, 519)], INK, 2)
    f.arrow([(337, 490), (337, 521)], INK)
    for i, (title, tag, lines) in enumerate(
        [
            (
                "Trace",
                "EVIDENCE GRAPH",
                [
                    "Map revisions, units and frames.",
                    "Link inputs to calculations",
                    "and requested destinations.",
                ],
            ),
            (
                "Verify",
                "INDEPENDENT READ",
                [
                    "Read the source without the draft.",
                    "Reopen saved files. Check claims",
                    "and flag missing authority.",
                ],
            ),
            (
                "Repair",
                "BUDGET + TRANSACTION",
                [
                    "Check remaining time and tokens.",
                    "Recompute affected values.",
                    "Reject a weaker version.",
                ],
            ),
        ]
    ):
        x = 80 + 609 * i
        color = [TEAL, BLUE, RUST][i]
        f.line([(x, 532), (x + 540, 532)], color, 6)
        f.text(x, 581, f"0{i + 1}    " + tag, 23, color, "mono", maxw=538)
        f.text(x, 643, title, 52, INK, "strong")
        f.lines(x, 714, lines, step=39, size=30, color=MUTE, maxw=536)
        if i < 2:
            f.arrow([(x + 521, 643), (x + 593, 643)], INK, 3, 16)
    f.arrow([(1578, 819), (1578, 845)], RUST, 3)
    f.box((80, 852, 1840, 961), PALE)
    f.text(106, 887, "FILES", 24, TEAL, "mono")
    f.text(
        245,
        887,
        "Stage and check   →   promote   →   reread   →   keep or restore the prior version",
        29,
        INK,
        "strong",
        maxw=1565,
    )
    f.text(106, 930, "APPS", 24, TEAL, "mono")
    f.text(
        245,
        930,
        "Read via advertised MCP   →   preview   →   commit once   →   reconcile state",
        29,
        INK,
        "strong",
        maxw=1565,
    )
    f.footer(
        "The task bridge carries file, command and application requests. Both routes return evidence to the worker.",
        "SYSTEM DESIGN",
    )
    return f


STATUS = [
    ("full_credit", "Full credit", TEAL),
    ("partial_credit", "Partial credit", BLUE),
    ("zero_scores", "Measured zero", RUST),
    ("unmeasured_attempts", "Tried, no score", "#967114"),
    ("unattempted", "Unattempted", "#84949B"),
]


def chosen(data):
    if data["runs"]:
        return list(data["runs"].values())[-1]
    return data["empty"]


def outcomes(data):
    v = chosen(data)
    n = v["total"]
    if (
        n != data["roster"]
        or sum(v[k] for k, _, _ in STATUS) != n
        or sum(v["primary_failure"].values()) != n
    ):
        raise ValueError("outcome counts do not reconcile")
    f = Figure()
    f.header(
        "03",
        "DEVELOPMENT COVERAGE",
        f"{v['attempted']} of {n} development tasks attempted",
        "Each column represents one task. Unattempted tasks have no measured outcome."
        if not v["attempted"]
        else "Outcomes use a single selected generation per task. Each column represents one task.",
    )
    space = 1760 / n
    i = 0
    for key, _label, color in STATUS:
        for _ in range(v[key]):
            x = 80 + space * i
            w = space - 8
            if key == "unattempted":
                f.box((x, 330, x + w, 479), HAZE, "#A8BBB8", 2)
                for delta in range(0, round(149 + w), 15):
                    a = min(w, delta)
                    b = max(0, delta - 149)
                    f.line([(x + a, 330 + delta - a), (x + b, 330 + delta - b)], "#9EB0AF", 1.4)
            else:
                f.box((x, 330, x + w, 479), color)
            i += 1
    for pos, (key, label, color) in enumerate(STATUS):
        x = 80 + 356 * pos
        f.box((x, 532, x + 17, 549), color)
        f.text(x + 35, 540, label, 29, MUTE, "strong", maxw=296)
        f.text(x, 623, v[key], 75, INK, "strong")
    f.line([(80, 701), (1840, 701)])
    if not v["attempted"]:
        f.text(80, 764, "Where evaluation stopped", 40, INK, "strong")
        f.lines(
            80,
            836,
            [
                "No Linux container run, authorized dataset or",
                "tool-capable model was available for evaluation.",
            ],
            46,
            size=31,
            color=MUTE,
            maxw=860,
        )
        f.line([(983, 752), (983, 932)], RULE)
        f.text(1044, 764, "How to read this result", 40, INK, "strong")
        f.lines(
            1044,
            836,
            ["A missing run has no score. Neither mean", "can be estimated from software checks."],
            46,
            size=31,
            color=MUTE,
            maxw=786,
        )
    else:
        f.text(80, 760, "Primary outcomes", 36, INK, "strong")
        nonzero = [(k, v) for k, v in v["primary_failure"].items() if v]
        for index, (k, vv) in enumerate(nonzero):
            x = 80 + 450 * (index // 3)
            y = 819 + 46 * (index % 3)
            f.text(x, y, str(vv), 28, TEAL, "mono")
            f.text(x + 53, y, k, 27, INK, maxw=365)
    f.footer(
        f"{v['measured']} measured   /   {v['usable_exports']} usable exports   /   {n} public tasks    •    Primary outcomes sum to {n}.",
        "GENERATION RECORDS" if v["attempted"] else "OFFLINE DRAFT",
    )
    return f


METRICS = {
    "estimated_worker_usd": "Estimated worker USD per task",
    "tokens": "Combined worker tokens per task",
    "requests": "Model calls per task",
}


def comparable(data):
    """Keep a single cohort per plot. Prefer coverage, then priced observations."""
    groups = defaultdict(list)
    for metric in METRICS:
        for p in data["points"][metric]:
            key = (metric, tuple(p["basis"]), p["population"])
            groups[key].append(p)
    if not groups:
        return None, []

    def rank(k):
        return len(groups[k]), groups[k][0]["n"], -list(METRICS).index(k[0]), str(k)

    group = max(groups, key=rank)
    return group[0], sorted(groups[group], key=lambda p: (p["cost"], p["score"], p["id"]))


def no_points(data):
    v = chosen(data)
    f = Figure()
    f.header(
        "02",
        "SCORE VERSUS COMPUTE",
        "No comparable observations yet",
        "A point requires a measured score and a common cost or usage basis on the same tasks.",
    )
    f.box((80, 328, 735, 917), NAVY)
    f.text(121, 401, "PLOTTABLE RUNS", 26, MINT, "mono")
    f.text(108, 559, "0", 211, WHITE, "strong")
    f.line([(122, 720), (688, 720)], "#63858A", 2)
    f.lines(
        121,
        789,
        ["No frontier estimate.", "No evidence of a plateau."],
        53,
        size=36,
        color=WHITE,
        maxw=564,
    )
    details = [
        (
            "Comparable scores",
            (
                "No development tasks were measured."
                if not v["measured"]
                else "No complete matched group with measured usage."
            ),
        ),
        ("Measured compute", "Compare worker cost, token counts or model calls."),
        ("Matched conditions", "Keep tasks, judge, dataset and accounting consistent."),
    ]
    for i, (main, small) in enumerate(details):
        y = 391 + 199 * i
        f.text(827, y, "0" + str(i + 1), 26, TEAL, "mono")
        f.text(909, y, main, 39, INK, "strong", maxw=915)
        f.text(909, y + 65, small, 31, MUTE, maxw=921)
        if i < 2:
            f.line([(827, y + 133), (1840, y + 133)])
    f.footer(
        "Only official generation records can supply chart points. Software tests are excluded.",
        "EVIDENCE PENDING",
    )
    return f


def chart(points, metric):
    """Plot an internally comparable group. Exact ties share a marker."""
    f = Figure()
    first = points[0]
    f.header(
        "02",
        "SCORE VERSUS COMPUTE",
        "Measured score and worker compute",
        f"Matched set of {first['n']} tasks    /    Population {first['population']}    /    Judge {first['judge']}",
    )
    left, right, top, bottom = 185, 1190, 357, 860
    limit = max(p["cost"] for p in points) * 1.1 or 1.0

    def xmap(x):
        return left + x * (right - left) / limit

    def ymap(y):
        return bottom - y * (bottom - top)

    f.text(left, 306, "MEAN NORMALIZED SCORE", 23, TEAL, "mono")
    for i in range(6):
        y = ymap(i / 5)
        f.line([(left, y), (right, y)], RULE, 1.5)
        f.text(left - 23, y, f"{i / 5:.1f}", 24, MUTE, "mono", anchor="rm")
    f.line([(left, top), (left, bottom), (right, bottom)], INK, 2)
    for i in range(6):
        value = limit * i / 5
        x = xmap(value)
        f.text(x, bottom + 38, f"{value:.3g}", 22, MUTE, "mono", anchor="mm")
    f.text((left + right) / 2, 948, METRICS[metric], 28, INK, "strong", anchor="mm")
    positions = defaultdict(list)
    for i, p in enumerate(points):
        at = (xmap(p["cost"]), ymap(p["score"]))
        positions[at].append(i + 1)
        ci = p.get("interval")
        if ci:
            a, b = ymap(ci["low"]), ymap(ci["high"])
            f.line([(at[0], a), (at[0], b)], MUTE, 2)
            for y in (a, b):
                f.line([(at[0] - 10, y), (at[0] + 10, y)], MUTE, 2)
    occupied = []
    for (x, y), indices in positions.items():
        p = points[indices[0] - 1]
        if p["dominated_by"]:
            f.box((x - 11, y - 11, x + 11, y + 11), PAPER, RUST, 4)
        else:
            f.dot(x, y, 12, TEAL, WHITE, 2)
        label = "/".join(map(str, indices))
        tx, ty = x + 21, y - 21 if y > top + 40 else y + 29
        for _ in range(15):
            if not any(abs(tx - px) < 50 and abs(ty - py) < 32 for px, py in occupied):
                break
            ty += 34 if y < 600 else -34
        if abs(ty - y) > 35:
            f.line([(x + 11, y), (tx - 4, ty)], MUTE, 1.5)
        occupied.append((tx, ty))
        f.text(tx, ty, label, 24, INK, "mono", maxw=135)
    f.line([(1270, 313), (1270, 952)], RULE)
    f.text(1317, 325, "WORKER   /   MEAN", 23, TEAL, "mono")
    if len(points) > 8:
        raise ValueError("select at most eight comparable runs per plot to keep labels legible")
    for i, p in enumerate(points):
        y = 389 + i * 67
        color = RUST if p["dominated_by"] else TEAL
        f.text(1317, y, f"{i + 1}", 25, color, "mono")
        f.text(1352, y, f"{p['arm']}   {p['model']}", 24, INK, "strong", maxw=490)
        f.text(
            1352,
            y + 28,
            f"{p['score']:.4f}   /   {p['cost']:.5g}   ·   "
            + ("dominated" if p["dominated_by"] else "frontier"),
            21,
            color,
            maxw=487,
        )
    f.footer(
        "Filled circle = non-dominated. Open square = dominated. Whiskers show 95% task bootstrap intervals where supported.",
        "NO PLATEAU INFERRED",
    )
    return f


def gallery(output: Path, data):
    if data.get("source") != "official evaluator records only" or data.get("roster") != 29:
        raise ValueError("expected official-only aggregate input")
    dest = private_path(output)
    dest.mkdir(exist_ok=False, parents=True)
    report.write(dest, data)
    metric, points = comparable(data)
    notes = [
        "# Figure notes",
        "",
        "All panels are original programmatic drawings. No task images, raw project details or external fonts are bundled.",
        "",
        "**Cover.** An illustrative truss highlights one changed connection. This drawing has no engineering scale.",
        "",
        "**Execution.** One declared model is reached through its assigned gateway. Every task operation crosses the v1 bridge. Only file transactions have rollback.",
        "",
        "**Compute.** "
        + (
            f"{METRICS[metric]} on {points[0]['n']} common tasks, population {points[0]['population']}. Points are ordered by compute. Intervals use 5,000 seeded task resamples for at least ten tasks. No fitted curve. See comparison.md for full coverage."
            if points
            else "No complete set of measured score and usage pairs is available. The panel is a disclosure, not an observed trade-off."
        ),
        "",
        "**Coverage.** "
        + (
            "Outcomes refer to the last explicitly selected run. "
            if data["runs"]
            else "No official run is recorded. "
        )
        + "Full, partial, zero, attempted without a measurement, and unattempted are mutually exclusive. Counts use the public 29-task roster.",
    ]
    if points:
        notes += ["", "## Point index", ""]
        notes.extend(
            f"{i}. {p['id']} · {p['model']} · {p['basis'][0]} · dominated by {', '.join(p['dominated_by']) or 'none'}"
            for i, p in enumerate(points, 1)
        )
    (dest / "figure-notes.md").write_text("\n".join(notes) + "\n", encoding="utf8", newline="\n")
    for name, make in [
        ("cover", cover),
        ("architecture", architecture),
        ("outcomes", lambda: outcomes(data)),
        ("score-compute", lambda: chart(points, metric) if points else no_points(data)),
    ]:
        fig = make()
        img = fig.finish()
        path = dest / (name + ".png")
        img.save(path, format="PNG", compress_level=8)
        with Image.open(path) as im:
            if im.size != (W, H) or im.mode != "RGB":
                raise ValueError("figure verification failed")
            im.verify()
        del img, fig
    meta = {
        "source": data["source"],
        "scope": "draft for human review",
        "points": len(points),
        "metric": metric,
        "sample": points[0]["n"] if points else None,
        "attempted": chosen(data)["attempted"],
        "dimensions": [W, H],
        "sha256": {p.name: digest(p.read_bytes()) for p in sorted(dest.iterdir())},
    }
    (dest / "figures.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf8", newline="\n")
    return meta
