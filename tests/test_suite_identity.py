"""The identity check must flag lost cases even when the totals agree."""

import json
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from tools.suite_identity import PARAMETER, case_identity, main, pytest_make_parametrize_id, summary


def test_only_raw_workbook_ids_use_reversible_byte_escapes():
    header = b"PK\x03\x04"
    encode = pytest_make_parametrize_id
    assert encode(None, header, "file") is None
    assert encode(None, b"text", "raw") is None
    assert encode(None, "text", "raw") is None
    assert encode(None, header + b"\n", "raw") == r"PK\x03\x04\x0a"
    assert encode(None, header + b"\\n", "raw") == r"PK\x03\x04\x5cn"
    assert len({encode(None, header + bytes([byte]), "raw") for byte in range(256)}) == 256


def xml(path, pairs, *, observer=None):
    report = ET.Element("testsuites")
    suite = ET.SubElement(
        report, "testsuite", tests=str(len(pairs)), errors="0", failures="0", skipped="0"
    )
    for cls, title in pairs:
        ET.SubElement(suite, "testcase", classname=cls, name=title)
    if observer:
        observer(report, suite)
    ET.ElementTree(report).write(path, encoding="utf-8")
    return path


def test_reordering_and_coverage_are_distinct(tmp_path, capsys):
    cases = [
        ("tests.alpha", "check[pump,1]"),
        ("tests.beta", "check[m³/s]"),
        ("tests.alpha", "check[pump,01]"),
    ]
    left = xml(tmp_path / "past.xml", cases[:2])
    full = xml(tmp_path / "all.xml", cases)
    backwards = xml(tmp_path / "reverse.xml", reversed_list := cases[::-1])
    pin = summary(full)["identities"]
    assert summary(backwards, expect=pin) == summary(full)
    assert main([str(backwards), "--contains", str(left), "--expect", pin]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == dict(tests=3, previous=2, added=1, identities=pin)
    other = xml(tmp_path / "other.xml", reversed_list[:2])
    assert main([str(other), "--contains", str(left)]) == 1
    assert main([str(other), "--expect", summary(left)["identities"]]) == 1
    captured = capsys.readouterr()
    assert (
        not captured.out and "missing 1" in captured.err and "different test population" in captured.err
    )
    assert "pump" not in captured.err


@pytest.mark.parametrize(
    "failure",
    [
        lambda r, s: s.set("tests", "0"),
        lambda r, s: s.attrib.pop("tests"),
        lambda r, s: s.set("errors", "2"),
        lambda r, s: s.set("skipped", "1"),
        lambda r, s: s.set("failures", "1"),
        lambda r, s: s[0].set("name", " "),
        lambda r, s: s[0].attrib.pop("classname"),
        lambda r, s: ET.SubElement(s[0], "failure"),
        lambda r, s: ET.SubElement(s[0], "error"),
        lambda r, s: ET.SubElement(s[0], "skipped"),
        lambda r, s: ET.SubElement(r, "testsuite"),
        lambda r, s: ET.SubElement(s[0], "testcase", name="hidden"),
        lambda r, s: ET.SubElement(s, "testsuite"),
        lambda r, s: s[1].set("name", "a"),
        lambda r, s: r.set("tests", "0"),
    ],
)
def test_reject_inconsistent_success_claims(tmp_path, failure):
    target = xml(tmp_path / "bad.xml", [("one", "a"), ("one", "b")], observer=failure)
    with pytest.raises(ValueError):
        summary(target)


@pytest.mark.parametrize(
    "raw", [b"", b"<broken>", b"<testsuites/>", b"<!DOCTYPE foo><testsuites/>", b"too little", b"\xff"]
)
def test_cli_refuses_bad_input_without_a_result(tmp_path, capsys, raw):
    path = tmp_path / "raw.xml"
    path.write_bytes(raw)
    assert main([str(path)]) == 1
    out = capsys.readouterr()
    assert not out.out and out.err.startswith("Cannot confirm")


def fixture(year, content=b"data", *, reverse=False):
    title = f"{year}-01-04T11:22:33Z"
    properties = "".join(f"<dcterms:{k}>{title}</dcterms:{k}>" for k in ("created", "modified"))
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("docProps/core.xml", properties)
        for n in sorted(range(8), reverse=reverse):
            z.writestr(f"data/{n}", content)
    return PARAMETER + pytest_make_parametrize_id(None, buf.getvalue(), "raw") + "]"


def test_only_named_workbook_creation_metadata_is_normalized():
    cls = "tests.test_registers"
    older = fixture(2024)
    newer = fixture(2025)
    assert older != newer
    assert case_identity(cls, older) == case_identity(cls, newer)
    assert case_identity(cls, older) != case_identity(cls, fixture(2024, b"original contents changed"))
    assert case_identity(cls, older) != case_identity(cls, fixture(2024, reverse=True))
    assert case_identity("other", older) != case_identity("other", newer)
    with pytest.raises(ValueError):
        case_identity(cls, newer[:-1])
