"""Check the set of passing test identities from a local pytest JUnit report."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile


def pytest_make_parametrize_id(config, val, argname):
    # Default bytes display cannot distinguish a literal backslash followed
    # by n from a newline. Keep printable ASCII except the escape marker.
    # Escaping every byte would exceed the Windows PYTEST_CURRENT_TEST limit.
    if argname == "raw" and isinstance(val, bytes) and val.startswith(b"PK\x03\x04"):
        return "".join(chr(b) if 32 <= b < 127 and b != 92 else f"\\x{b:02x}" for b in val)
    return None


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def single(path):
    need(
        path.resolve() == path and path.is_file() and not path.is_symlink(),
        "missing or redirected test receipt",
    )
    need(0 < path.stat().st_size <= 64 * 1024**2, "unexpected report size")
    return path


PARAMETER = "test_invalid_or_oversized_register_cannot_clear[extra.xlsx-"


def case_identity(module, name):
    """Retain the two variable XLSX arguments by contents, excluding creation times.

    Pytest uses the entire binary input as the parameter ID. ZIP timestamps and
    the two Office core timestamps change on every collection. All member names,
    their order and the remaining bytes must still match the reference suite.
    """
    from io import BytesIO
    from zipfile import ZipFile

    if module != "tests.test_registers" or not isinstance(name, str) or not name.startswith(PARAMETER):
        return module, name
    need(name.endswith("]") and len(name) <= 60000, "incomplete worksheet parameter")
    token = name[len(PARAMETER) : -1].encode("ascii")

    def decode(match):
        pair = match[0][1:]
        if pair.startswith(b"x"):
            return bytes.fromhex(pair[1:].decode("ascii"))
        return {b"n": b"\n", b"r": b"\r", b"t": b"\t"}[pair]

    payload = re.sub(rb"\\(?:x[a-f0-9]{2}|[nrt])", decode, token)
    parts = []
    with ZipFile(BytesIO(payload)) as book:
        need(
            len(book.infolist()) in (9, 17)
            and sum(x.file_size for x in book.infolist()) <= 500000
            and len(set(book.namelist())) == len(book.infolist())
            and not book.comment,
            "unrecognized Excel argument",
        )
        for member in book.infolist():
            content = book.read(member)
            if member.filename == "docProps/core.xml":
                content, n = re.subn(
                    rb"(<dcterms:(created|modified)\b[^>]*>)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ(</dcterms:\2>)",
                    rb"\1\3",
                    content,
                )
                need(n == 2, "unexpected creation metadata")
            parts.append((member.filename, sha256(content).hexdigest()))
    key = sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()
    return module, PARAMETER + key + "]"


def full_cases(path):
    """Use local pytest reports only. Hidden suites and ignored outcomes are not successes."""
    raw = single(Path(os.path.abspath(path))).read_bytes()
    need(b"\0" not in raw and b"<!DOCTYPE" not in raw.upper(), "expected simple UTF-8 JUnit")
    root = ElementTree.fromstring(raw.decode("utf-8-sig"))
    need(root.tag == "testsuites" and [el.tag for el in root] == ["testsuite"], "expected one suite")
    suite = root[0]
    need(
        all(
            k not in root.attrib or root.get(k) == suite.get(k)
            for k in ("errors", "failures", "skipped", "tests")
        ),
        "inconsistent top-level test counts",
    )
    rows = suite.findall("testcase")
    need(
        list(suite.iter("testcase")) == rows
        and all(node.tag in {"properties", "testcase", "system-out", "system-err"} for node in suite)
        and not any(el.tag in {"failure", "skipped", "error"} for el in suite.iter()),
        "unexpected nested cases or unsuccessful tests",
    )
    ids = {case_identity(c.get("classname"), c.get("name")) for c in rows}
    need(
        suite.get("tests") == str(len(ids))
        and len(ids) == len(rows) > 0
        and all(a and a.strip() and b and b.strip() for a, b in ids)
        and all(suite.get(k) == "0" for k in ("errors", "failures", "skipped")),
        "incomplete, duplicate or failing test record",
    )
    return ids


def identity_digest(cases):
    """Hash complete names with deterministic ordering and unambiguous framing."""
    return sha256(
        json.dumps(sorted(cases), separators=(",", ":"), ensure_ascii=True).encode("ascii")
    ).hexdigest()


def summary(report, *, previous=None, expect=None):
    cases = full_cases(report)
    pin = identity_digest(cases)
    result = {"tests": len(cases), "identities": pin}
    if expect is not None:
        need(re.fullmatch("[0-9a-f]{64}", expect), "expected a lowercase SHA-256 value")
        need(expect == pin, "different test population")
    if previous is not None:
        old = full_cases(previous)
        missing = len(old - cases)
        need(not missing, f"missing {missing} previously passing test identities")
        result.update(previous=len(old), added=len(cases - old))
    return result


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="pytest XML from your own local run")
    parser.add_argument("--contains", type=Path, help="prior local report whose cases must all remain")
    parser.add_argument("--expect", help="require this exact digest of test identities")
    options = parser.parse_args(args)
    try:
        data = summary(options.report, previous=options.contains, expect=options.expect)
    except (
        ValueError,
        OSError,
        ElementTree.ParseError,
        BadZipFile,
        RuntimeError,
        OverflowError,
    ) as err:
        print(f"Cannot confirm the suite ({err})", file=sys.stderr)
        return 1
    print(json.dumps(data, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
