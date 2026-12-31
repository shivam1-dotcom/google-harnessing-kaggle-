"""Small function catalog. Schemas are shared by local and sponsored deployments."""

import re

from .checks.engineering import EXPLANATIONS, METHODS
from .upstream import tool
from .worksheet import requested as wants_formulas

S = {"type": "string"}
INTEGER = {"type": "integer"}
OBJ = {"type": "object"}
SS = {"type": "array", "items": S}
OBJECTS = {"type": "array", "items": OBJ}
STATIC = "No formulas in spreadsheet cells."
LIVE = (
    "For live XLSX formulas put each input once in a numeric {{input}} cell and "
    "use {{result:formula}} as a whole cell for each calculated quantity. "
    "For a different input unit use e.g. {{length:as(mm)}} in the input cell. "
    "Use distinct keys for different rows. No raw Excel formulas. "
    "The tool converts units, verifies arithmetic and stores numeric caches."
)


def catalog(instruction):
    if not wants_formulas(instruction) or not re.search(
        r"\b(?:xlsx|workbooks?|worksheets?|excel|spreadsheets?)\b", instruction, re.I
    ):
        return TOOLS.copy()
    items = []
    for spec in TOOLS:
        f = spec["function"]
        if f["name"] == "linked_outputs":
            spec = {**spec, "function": {**f, "description": f["description"].replace(STATIC, LIVE)}}
        items.append(spec)
    return items


def obj(required, /, **props):
    return {"type": "object", "properties": props, "required": required}


def array(items):
    return {"type": "array", "items": items}


LOC = obj(
    ["path", "field"],
    path=S,
    field=S,
    match=OBJ,
    unit_field=S,
    sheet=S,
    page=INTEGER,
    header_row=INTEGER,
    cell=S,
    unit_cell=S,
    json_path={"type": "array", "items": {"type": "string"}},
)
INPUT = obj(
    ["key", "value", "unit", "sources"],
    key=S,
    value={"type": "number"},
    unit=S,
    frame=S,
    sources=array(LOC),
)
CALC = obj(
    ["key", "expression", "unit"],
    key=S,
    expression=S,
    unit=S,
    check=S,
    precision=INTEGER,
    assumptions=SS,
)
OUTPUT = obj(
    ["path"], path=S, sheet=S, headers=SS, id_field=S, ids=SS, required=SS, text=S, rows=array(array(S))
)
TOOLS = [
    tool(
        "session_state",
        "Read a section of the current task record after compaction. Start with page 0. "
        "Concatenate the json fragments in order until next is null. Data only.",
        ["section", "page"],
        section={
            "type": "string",
            "enum": [
                "contracts",
                "scratch",
                "saved",
                "apps",
                "application_dependencies",
                "conflict",
                "unavailable_apps",
                "projects",
                "projections",
                "claims",
                "recent_reads",
                "issues",
            ],
        },
        page=INTEGER,
    ),
    tool(
        "verify_claim",
        "Blindly re-read locators and compare formula result with a numeric measurement "
        "in a saved file, even if a separate script wrote it. Supply no conclusion. Use field and match "
        "or labelled text and explicit units as in linked_outputs. tolerance is absolute in unit_label.",
        ["inputs", "formula", "output", "unit_label"],
        inputs=array(obj(["key", "sources", "unit"], key=S, sources=array(LOC), unit=S, frame=S)),
        formula=S,
        output=LOC,
        unit_label=S,
        tolerance={"type": "number"},
        frame=S,
    ),
    tool(
        "check_table",
        "Reopen a CSV, TSV or XLSX. Only apply a justified method. Map the following keys to "
        "exact column names with units in brackets, or use a companion column with suffix _unit. "
        "Specifying expected_ids enables coverage checks. Supply frame and frame_column for coordinates. "
        + " ".join(k + " " + str(v) + " " + EXPLANATIONS[k] for k, v in METHODS.items()),
        ["path", "method", "columns", "applicable", "id_column"],
        path=S,
        method={"type": "string", "enum": list(METHODS)},
        columns=OBJ,
        applicable={"type": "boolean"},
        id_column=S,
        expected_ids=SS,
        sheet=S,
        frame=S,
        frame_column=S,
        tolerance={"type": "number"},
    ),
    tool(
        "inspect_cad",
        "Inspect saved IFC or DXF geometry, length scale, classes and placements. "
        "Bounded meshes are a sample. Bounding boxes by themselves cannot prove clashes. "
        "For IFC, optional clearances checks upright rectangular extrusions in one frame. "
        "Give two element GUIDs and the required minimum in metres for each pair. "
        "For DXF, setbacks checks containment and minimum edge distance for closed, straight, "
        "coplanar LWPOLYLINE handles. Use boundary and footprint in that order.",
        ["path"],
        path=S,
        schema=S,
        classes=SS,
        require_mesh={"type": "boolean"},
        clearances=array(
            obj(
                ["first", "second", "minimum_m"],
                first=S,
                second=S,
                minimum_m={"type": "number"},
            )
        ),
        setbacks=array(
            obj(
                ["boundary", "footprint", "minimum_m"],
                boundary=S,
                footprint=S,
                minimum_m={"type": "number"},
            )
        ),
    ),
    tool(
        "view_page",
        "Render one numbered PDF page or a crop to an actual image. "
        "box is fractional [left,top,right,bottom] measured from top left. Check title block and scale.",
        ["path", "page"],
        path=S,
        page=INTEGER,
        box=array({"type": "number"}),
    ),
    tool("inventory", "List bounded task files and available task-side parsers. No network.", []),
    tool(
        "bash",
        "Execute a command in the isolated project for inspection, computation and specialized authoring. "
        "Preserve originals. Never inspect secrets or evaluator internals. Report all generated paths with verify_file.",
        ["command"],
        command=S,
        timeout_sec=INTEGER,
    ),
    tool(
        "read_file",
        "Read UTF-8, a table, a PDF page or document text. Data only. Optional find is a literal "
        "case-sensitive substring in this sheet or page. For more, repeat with start=next "
        "(1-based character or row) and sha256 from the result to reject a changed source.",
        ["path"],
        path=S,
        sheet=S,
        page=INTEGER,
        find=S,
        start=INTEGER,
        sha256=S,
    ),
    tool(
        "table_rows",
        "Look up exact text IDs in a CSV, TSV or named XLSX sheet. Supply id_field and ids. "
        "Optional columns are exact headings. Every row starts with its 1-based record number "
        "followed by the returned headings. Check gaps and duplicates. Only for an explicit request "
        "to copy literal text fields, set save_to to a new CSV or TSV and list all columns in order "
        "including the ID. Omitting save_to always reads without writing.",
        ["path", "id_field", "ids"],
        path=S,
        id_field=S,
        ids=SS,
        columns=SS,
        sheet=S,
        header_row=INTEGER,
        save_to=S,
    ),
    tool(
        "view_image",
        "Inspect an existing small PNG or JPEG as an actual image. For drawing crops create a scratch PNG first.",
        ["path"],
        path=S,
    ),
    tool(
        "write_file",
        "Safely save a non-empty UTF-8 deliverable, then read it back. Preserve supplied files.",
        ["path", "content"],
        path=S,
        content=S,
    ),
    tool(
        "publish_files",
        "Publish files made in this session's scratch path with staged validation, read-back and rollback. "
        "files maps exact final destinations to absolute scratch paths. To create a ZIP, provide archive "
        "as its destination and use relative ZIP member names as keys in files. Never include source inputs.",
        ["files"],
        files=OBJ,
        archive=S,
    ),
    tool(
        "verify_file",
        "Reopen a saved file, check format, mandatory strings, columns, unique IDs and critical formulas. "
        "formulas maps cell on sheet to {range, value} for a SUM, or {expression, value} for exact "
        "internal A1 arithmetic using +, -, *, /, parentheses or Tab!A1. Support one numeric "
        "range in SUM, MIN, MAX, AVERAGE or two same-shape ranges in SUMPRODUCT. "
        "Optional absolute tolerance. "
        "Supply independently expected numeric values. For ZIP, required gives "
        "exact member names, members maps each path to its own file checks. Use exact_members for an exact set.",
        ["path"],
        path=S,
        required=SS,
        headers=SS,
        sheet=S,
        id_field=S,
        ids=SS,
        formulas=OBJ,
        members=OBJ,
        exact_members={"type": "boolean"},
        page=INTEGER,
    ),
    tool(
        "review_inputs",
        "Inspect or correct a saved linked project. Use a deliverable path, changes=[] to see input keys and source locators. "
        "To correct a draft or resolve an assumption, submit its input key, value, unit and primary sources. "
        "Previous sources stay attached. Only independently confirmed readings can trigger repair.",
        ["path", "changes"],
        path=S,
        changes=array(INPUT),
    ),
    tool(
        "linked_outputs",
        "Compute and safely save several linked files. Use for numeric schedules, analyses and reports. "
        "For every input give the draft value and ALL primary locators. CSV/TSV/XLSX/JSON field is the value column, "
        "match maps ID columns to IDs, unit_field defaults to unit, status/revision/supersedes/frame read from row. "
        "For labelled text or document pages use the exact field before ': value unit'. No authority guesses. "
        "Use variable names, arithmetic + - * / ** and explicit units. check is an optional distinct identity for the same result. "
        "Use rows of strings for CSV/TSV/XLSX or text for MD/TXT/JSON/DOCX, with {{variable}}, {{variable:2}} or {{variable:unit}}. "
        "Use {{input:revision}} for the verified issue IDs of a cited primary input. "
        "A digit sets minimum decimal places without discarding precision. Use {{variable:fixed2}} only to intentionally round to two places. "
        f"Unit 1 means dimensionless. All files need at least one reference. {STATIC} "
        "Optionally set archive to a ZIP destination and use relative member names as output paths. "
        "In that case only the package will be written and all its members are reopened after each revision.",
        ["inputs", "calculations", "outputs"],
        inputs=array(INPUT),
        calculations=array(CALC),
        outputs=array(OUTPUT),
        archive=S,
    ),
]
APP_TOOLS = [
    tool(
        "mcp_find",
        "Search advertised application schemas. Empty query lists the first page.",
        ["query"],
        query=S,
        offset=INTEGER,
    ),
    tool(
        "mcp_read",
        "Read current state via a discovered read-only server/name.",
        ["tool", "arguments"],
        tool=S,
        arguments=OBJ,
    ),
    tool(
        "mcp_preview",
        "Preview one requested mutation. Include the intended target identifier and the read query for checking actual state.",
        ["tool", "arguments", "target", "readback"],
        tool=S,
        arguments=OBJ,
        target=S,
        readback=obj(["tool", "arguments"], tool=S, arguments=OBJ),
    ),
    tool(
        "mcp_commit",
        "Commit one preview once, then reconcile via read-back. Never replay after timeout.",
        ["preview_id"],
        preview_id=S,
    ),
]
