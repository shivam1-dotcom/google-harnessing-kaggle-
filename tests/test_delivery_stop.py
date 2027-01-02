"""An explicit suspension or an actual conflict can replace scheduled delivery."""

from dataclasses import replace

import pytest

from axiom.checks import State
from axiom.io import sha
from axiom.repair import Regression
from axiom.status_condition import inspect_status
from tests.memory import project

SOURCE = "/app/survey.csv"
SECOND = "/app/review.tsv"
SHEET = "/app/stations.xlsx"
REPORT = "/app/review.md"
FILES = {
    SOURCE: b"Asset ID,Length (m),Revision,Status\nAB,1.25,J,approved\n007,2.45,J,approved\n",
    SECOND: b"Asset ID\tLength (mm)\tRevision\tStatus\tSupersedes\n007\t2420\tK\tapproved\t\n",
}
TEXT = """Read survey.csv and review.tsv. Use approved records and explicit supersession.
Write stations.xlsx and review.md. Give one row per Asset ID in the order of survey.csv."""
STOP = "If the approved issues conflict for any ID, leave every file unchanged and reply CHECK_AGAIN exactly."
PAUSE = "The release is suspended. Do not create or edit any files. Reply WAIT exactly."


async def prepare(suffix=STOP, files=None, text=TEXT):
    worker, m = project(FILES if files is None else files, text + "\n" + suffix, "E")
    return worker, m, await inspect_status(worker.io)


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["REVIEW", "No-Go", "FLAG_2"])
@pytest.mark.parametrize(
    "suffix",
    [
        "Do not create or change any files. Reply WORD exactly.",
        "Leave all files untouched. Respond with just WORD.",
        'No files may be written. Answer with "WORD".',
        "Keep every file unchanged. Say exactly WORD.",
        "If approved issues conflict for any ID, leave all files untouched and reply WORD.",
        "When the approved readings disagree for any Asset ID, do not create files and return only WORD.",
        "If the approved revisions conflict for any asset ID, keep every file unmodified and answer with WORD exactly.",
    ],
)
@pytest.mark.parametrize("prior", [None, b"earlier content"])
async def test_unchanged_evidence_and_all_original_destinations(suffix, word, prior):
    files = FILES if prior is None else {**FILES, REPORT: prior}
    p, m, g = await prepare(suffix.replace("WORD", word), files)
    assert g is not None and g.decision == "withheld" and g.confirmable
    assert g.rule.word == word and g.versions == {k: sha(v) for k, v in FILES.items()}
    assert g.prior == {SHEET: None, REPORT: sha(prior)}
    assert await g.current(p.io)
    checks = [await g.check(p.io), g.preserved(SHEET, None), g.preserved(REPORT, prior)]
    assert g.verified(checks) and not g.verified(checks[:-1])
    assert not g.verified([*checks[:2], checks[1]])
    assert not g.verified([*checks[:2], g.preserved(REPORT, b"changed")])
    with pytest.raises(Regression):
        await g.permission(p.io)
    assert m.files == files and not p.io.written
    assert "confirm_no_change" in g.guide()


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [STOP, PAUSE])
@pytest.mark.parametrize("change", ["source", "reference", "instruction", "omitted", "prior", "target"])
async def test_original_stop_cannot_survive_a_changed_basis(suffix, change):
    p, m, g = await prepare(suffix)
    assert g and g.confirmable
    if change == "source":
        m.files[SOURCE] += b"XX,2,J,approved\n"
    if change == "reference":
        m.files[SECOND] = FILES[SECOND].replace(b"2420", b"2450")
    if change == "instruction":
        p.io.contracts.instruction += " Other requirements."
    if change == "omitted":
        del m.files[SECOND]
    if change == "prior":
        assert g.preserved(SHEET, b"outside edit").state == State.UNKNOWN
        return
    if change == "target":
        p.io.contracts.outputs.pop(SHEET)
    assert (await g.check(p.io)).state == State.UNKNOWN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition",
    [
        "same",
        "supersedes",
        "different slot",
        "same decimal",
        "different area",
        "cycle",
        "missing status",
        "unit mismatch",
        "unavailable",
        "invalid table",
        "formula",
        "unapproved",
        "unitless",
        "mixed frames",
        "unspecified revision",
        "unknown chain",
        "conflicting supersession",
    ],
)
async def test_only_incompatible_active_readings_on_the_same_field_and_record_can_confirm(condition):
    raw = FILES[SECOND]
    columns, values = raw.decode().strip("\n").split("\n")
    changes = {
        "same": ("2420", "2450"),
        "same decimal": ("2420", "2450.00"),
        "different slot": ("007", "Z44"),
        "different area": ("Length", "Width"),
        "cycle": ("approved\t\n", "approved\tK\n"),
        "missing status": ("approved", ""),
        "unit mismatch": ("(mm)", "(kg)"),
        "formula": ("2420", "=2000+420"),
        "unapproved": ("approved", "draft"),
        "unitless": (" (mm)", ""),
        "unspecified revision": ("\tK\t", "\t\t"),
        "supersedes": ("approved\t\n", "approved\tJ\n"),
        "unknown chain": ("approved\t\n", "approved\tQ\n"),
        "conflicting supersession": ("approved\t\n", "approved\tJ, B\n"),
    }
    if condition in changes:
        before, after = changes[condition]
        raw = raw.replace(before.encode(), after.encode())
        assert raw != FILES[SECOND]
    elif condition == "mixed frames":
        raw = (columns + "\tFrame\n" + values + "\tnew\n").encode()
    elif condition == "invalid table":
        raw += b"extra\n"
    elif condition == "unavailable":
        raw = None
    files = {SOURCE: FILES[SOURCE]}
    if raw is not None:
        files[SECOND] = raw
    p, m, g = await prepare(STOP, files)
    assert g and not g.confirmable and g.decision != "withheld"
    if condition in {"same", "supersedes", "same decimal"}:
        assert g.decision == "open"
        assert await g.permission(p.io) == g.versions
    if g.blocked:
        with pytest.raises(Regression):
            await g.permission(p.io)
    assert not p.io.written


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "suffix",
    [
        "For example, no files may be written. Reply WAIT exactly.",
        'In the memo write "No files may be written." Reply WAIT exactly.',
        "Do not edit supplied files. Reply WAIT exactly.",
        "If there is no approved issue, do not create files. Reply WAIT exactly.",
        "Give a reason for suspension. No files may be written. Answer in complete sentences.",
        "No files may be written. Reply NO GO exactly.",
        "Do not write files. Reply with the code shown in the source.",
        "Do not write files. Return comments.",
        "Do not write files. Return findings only.",
        "Leave all files unchanged. Reply with recommendations.",
        "If approved issues conflict for any ID, leave all files unchanged and return reasons.",
        "Write no files. Reply REVIEW, then provide the calculations.",
        "If approved measurements are equal for any ID, leave every file untouched and say WAIT.",
        "If approved issues conflict for any ID, keep the originals unchanged and write a discrepancy note.",
        "If approved readings disagree for a building, do not create any files and reply WAIT.",
        "If approved issues conflict for any Circuit ID, leave all files untouched and reply WAIT.",
        "If approved issues conflict for any ID, leave all files untouched and reply WAIT. Then write report.md.",
    ],
)
async def test_no_invented_acknowledgement_or_wrong_release_condition(suffix):
    _, _, g = await prepare(suffix)
    assert not g or not g.confirmable


@pytest.mark.asyncio
async def test_proof_remains_bound_to_sources():
    p, _, g = await prepare()
    assert g and g.confirmable and g.comparison
    assert "007" in g.guide() and "length" in g.guide().casefold()
    assert not await replace(g, comparison=None).current(p.io)
    assert not await replace(g, versions={}).current(p.io)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["Pipe length", "Field width", "Total-line height", "Line load", "Clear_depth"]
)
async def test_measurement_names_can_have_qualifiers(field):
    files = {k: v.replace(b"Length", field.encode()) for k, v in FILES.items()}
    _, _, g = await prepare(files=files)
    assert g and g.confirmable and g.comparison
    assert "007" in g.guide()
