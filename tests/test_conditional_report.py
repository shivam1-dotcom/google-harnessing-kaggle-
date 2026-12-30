"""An engineering qualification must travel with the figures it governs."""

import pytest
import taskbridge

from axiom.checks import State
from axiom.checks.relations import ASSUMPTION
from axiom.forms import fixed_memo
from axiom.project import complete
from axiom.repair import Regression
from tests.test_balance import BRIEF, FILES, GOOD, MISSING, setup

MEMO = "\nWrite design.txt as a plain text memo."
PATH = "/app/design.txt"
CONFIRMED = GOOD | {"assume_full_span": True}
LINE = "Assumption. " + ASSUMPTION


async def conditional(brief=MISSING, extension="txt"):
    f, p, m = await setup(brief + MEMO.replace(".txt", "." + extension))
    assert f.assumptions == [ASSUMPTION]
    p.plan(**f.compile(CONFIRMED))
    return f, p, m


@pytest.mark.asyncio
@pytest.mark.parametrize("ext", ["txt", "md"])
async def test_condition_is_in_each_reopened_memo_and_absent_from_machine_header(ext):
    f, p, m = await conditional(extension=ext)
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert complete(p.checks) and p.audit_complete
    path = PATH.replace(".txt", "." + ext)
    assert m.files[path].decode().splitlines().count(LINE) == 1
    proof = [c for c in p.checks if c.key == "assumption/" + path]
    assert len(proof) == 1 and proof[0].outputs == (path,)
    assert m.files["/app/report.csv"].splitlines() == [
        b"ID,Total force (kN),Left reaction (N),Right reaction (kN)",
        b"C19,3.78,1890,1.89",
    ]
    assert p.report()["calculation_assumptions"] == [ASSUMPTION]
    for fault in ("", LINE + "\n" + LINE, "Assumption. The load is partial."):
        m.files[path] = p.saved[path].replace(LINE.encode(), fault.encode())
        await p.audit()
        assert not complete(p.checks)
        assert any(c.key == proof[0].key and c.state == State.FAIL for c in p.checks)
    m.files[path] = p.saved[path]
    await p.audit()
    assert complete(p.checks)


@pytest.mark.asyncio
async def test_existing_coverage_is_neither_conditional_nor_overridable():
    f, p, m = await setup(BRIEF + MEMO)
    assert not f.assumptions
    with pytest.raises(ValueError, match="load coverage"):
        f.compile(CONFIRMED)
    p.plan(**f.compile(GOOD))
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert complete(p.checks)
    assert ASSUMPTION.encode() not in m.files[PATH]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "constraint",
    [
        "Write only the listed values in design.txt.",
        "The memo must be verbatim.",
        "Use exactly four lines in design.txt.",
        "No additional text.",
        "Add no extra lines.",
        "Do not include any notes.",
        "Write the results in design.txt, nothing else.",
    ],
)
async def test_fixed_format_is_not_silently_extended(constraint):
    f, _, m = await setup(MISSING + MEMO + "\n" + constraint)
    assert f.assumptions == [ASSUMPTION]
    with pytest.raises(ValueError, match="report format"):
        f.compile(CONFIRMED)
    assert m.files == FILES and not m.promoted


def test_file_specific_format_limits_do_not_block_other_reports():
    assert not fixed_memo(
        "Write only the listed values in report.csv.\n"
        "Create design.txt as a text report. Round to two places.",
        PATH,
    )
    assert fixed_memo("Use exactly these lines in design.txt.", PATH)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["", LINE + "\n" + LINE])
async def test_a_template_which_loses_or_duplicates_the_qualification_fails_before_commit(fault):
    f, p, m = await conditional()
    spec = p.specs[PATH]
    spec["text"] = spec["text"].replace(LINE, fault)
    spec.pop("required", None)
    with pytest.raises(Regression):
        await p.first_save(dependencies=f.versions)
    assert not m.promoted and not p.io.written
    assert PATH not in m.files and "/app/report.csv" not in m.files


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["changed", "interrupted", "corrupt"])
async def test_guard_against_source_interference_and_interrupted_promotions(fault):
    f, p, m = await conditional()
    if fault == "changed":
        m.files["/app/loads.txt"] = FILES["/app/loads.txt"].replace(b"450", b"901")
    elif fault == "interrupted":
        m.fail_index = (1, 1)
    else:
        m.corrupt = (1, 0)
    expected = m.files["/app/loads.txt"]
    failure = {"changed": ValueError, "interrupted": taskbridge.TaskError, "corrupt": Regression}
    with pytest.raises(failure[fault]):
        await p.first_save(dependencies=f.versions)
    assert not p.io.written and not p.saved
    assert m.files["/app/loads.txt"] == expected
    assert PATH not in m.files and "/app/report.csv" not in m.files
    if fault == "changed":
        assert not m.promoted
    else:
        assert m.promoted


@pytest.mark.asyncio
async def test_format_caveat_does_not_excuse_additional_loading():
    f, _, _ = await setup(MISSING + MEMO + " No additional text. An additional load acts.")
    assert not f.relations
    with pytest.raises(ValueError, match="load coverage"):
        f.compile(CONFIRMED)
