"""Parametric examples authored for offline tests only."""

from __future__ import annotations


def beam(*, metric=True, ambiguous=False, clean=False, old=6, span=6.5, load=8, extra=True):
    def source(revision, status, value, unit, supersedes=""):
        return (
            f"id,value,unit,revision,status,supersedes\n"
            f"bay,{value},{unit},{revision},{status},{supersedes}\n"
        ).encode()

    files = {
        "/app/z.csv": source("R1", "approved" if ambiguous else "superseded", old, "m"),
        "/app/a.csv": source(
            "R2",
            "approved",
            span * 1000 if metric else span,
            "mm" if metric else "m",
            "" if ambiguous else "R1",
        ),
        "/app/load.txt": f"status: approved\nrevision: A\nline load: {load} kN/m\n".encode(),
        "/app/area.txt": b"area: 5 m2\n",
    }
    inputs = [
        {
            "key": "L",
            "value": span if clean else old,
            "unit": "m",
            "sources": [
                {"path": p, "match": {"id": "bay"}, "field": "value"} for p in ("z.csv", "a.csv")
            ],
        },
        {
            "key": "w",
            "value": load,
            "unit": "kN/m",
            "sources": [{"path": "load.txt", "field": "line load"}],
        },
    ]
    calculations = [
        {"key": "total", "unit": "kN", "expression": "w*L", "check": "left+right"},
        {"key": "left", "unit": "kN", "expression": "total/2", "check": "(w*L**2/2)/L"},
        {"key": "right", "unit": "kN", "expression": "total-left", "check": "w*L/2"},
    ]
    outputs = [
        {
            "path": "schedule.xlsx",
            "sheet": "Loads",
            "headers": ["ID", "Span (m)", "Total (kN)", "Left (kN)", "Right (kN)"],
            "id_field": "ID",
            "ids": ["S1"],
            "rows": [
                ["ID", "Span (m)", "Total (kN)", "Left (kN)", "Right (kN)"],
                ["S1", "{{L}}", "{{total}}", "{{left}}", "{{right}}"],
            ],
        },
        {
            "path": "calculation.csv",
            "rows": [
                ["span_m", "line_kN_per_m", "total_kN", "left_kN", "right_kN"],
                ["{{L}}", "{{w}}", "{{total}}", "{{left}}", "{{right}}"],
            ],
        },
        {
            "path": "memo.md",
            "required": ["Reactions", "kN"],
            "text": "# Reactions\nSpan {{L:1}} {{L:unit}}. Total {{total}} kN. Left {{left}} kN. Right {{right}} kN.",
        },
    ]
    if extra:
        inputs.append(
            {
                "key": "area",
                "value": 5,
                "unit": "m2",
                "sources": [{"path": "area.txt", "field": "area"}],
            }
        )
        calculations.append({"key": "twice", "unit": "m2", "expression": "area*2"})
        outputs.append({"path": "unrelated.txt", "text": "Area {{twice}} m2."})
    instruction = (
        "Read z.csv, a.csv, load.txt and area.txt. Use the approved governing revision. Write "
        + ", ".join(o["path"] for o in outputs)
        + "."
    )
    return files, instruction, dict(inputs=inputs, calculations=calculations, outputs=outputs)
