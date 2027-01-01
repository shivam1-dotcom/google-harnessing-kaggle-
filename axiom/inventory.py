"""Directory views are leads for source selection. They cannot validate a fact."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from .directory_scan import MAX_ENTRIES, PAGE, PAGE_BYTES, PARSERS, visible
from .jsondata import decode

PROGRAM = Path(__file__).with_name("directory_scan.py").read_text(encoding="utf-8")
_DIGEST = re.compile(r"[a-f0-9]{64}")


def internal(root, paths):
    prefix = root.replace("\\", "/").rstrip("/") + "/"
    return sorted(
        {name[len(prefix) :] for path in paths if (name := path.replace("\\", "/")).startswith(prefix)}
    )


def require(condition):
    if not condition:
        raise ValueError("invalid or incomplete directory page")


def allowed(key, denied):
    return (
        bool(key)
        and len(key.encode()) <= 640
        and all(part and visible(part) for part in key.split("/"))
        and not any(key == p or key.startswith(p + "/") for p in denied)
    )


@dataclass(frozen=True)
class Listing:
    query: dict
    prior: str | None

    @classmethod
    def prepare(cls, c, *, folder="", find="", start=1, sha256=None):
        if (
            type(start) is not int
            or not 1 <= start <= MAX_ENTRIES
            or start != 1
            and not sha256
            or sha256 is not None
            and not (isinstance(sha256, str) and _DIGEST.fullmatch(sha256))
            or not isinstance(find, str)
            or len(find) > 96
            or find
            and (not find.strip() or not find.isprintable())
            or not isinstance(folder, str)
        ):
            raise ValueError("use a project folder and literal search, or the previous next and sha256")
        if folder:
            folder = folder.removeprefix("./").removesuffix("/")
            if not folder:
                raise ValueError("use a relative folder or omit it to list the root")
        denied = internal(c.workdir, c.excluded)
        if folder and not allowed(folder, denied):
            raise ValueError("folder must be a visible relative project directory")
        sources = [p for p in internal(c.workdir, c.sources) if allowed(p, denied)]
        return cls(
            dict(
                root=c.workdir,
                excluded=denied,
                named=sources,
                find=find.casefold(),
                folder=folder,
                start=start,
            ),
            sha256,
        )

    def command(self):
        body = json.dumps(self.query, separators=(",", ":"))
        if len(body) > 48000:
            raise ValueError("inventory scope too large")
        return "python3 -I -c " + shlex.quote(PROGRAM) + " " + shlex.quote(body)

    def read(self, text):
        require(isinstance(text, str) and len(text) <= 12000)
        page = decode(text)
        require(
            isinstance(page, dict)
            and set(page)
            == {
                "files",
                "available",
                "matching_files",
                "named_files",
                "start",
                "next",
                "sha256",
                "partial_tree",
                "limit_reached",
            }
        )
        fingerprint = page["sha256"]
        require(isinstance(fingerprint, str) and _DIGEST.fullmatch(fingerprint))
        if self.prior and fingerprint != self.prior:
            raise ValueError("inventory scope or metadata changed, restart at the first page")
        q = self.query
        rows = page["files"]
        parsers = page["available"]
        require(
            isinstance(rows, list)
            and len(rows) <= PAGE
            and len(json.dumps(rows)) <= PAGE_BYTES + 2
            and isinstance(parsers, list)
            and parsers == [p for p in PARSERS if p in parsers]
            and all(type(page[k]) is int for k in ("start", "matching_files", "named_files"))
            and page["start"] == q["start"]
            and 0 <= page["named_files"] <= len(q["named"])
            and page["named_files"] <= page["matching_files"] <= MAX_ENTRIES
        )
        total = page["matching_files"]
        offset = q["start"] - 1
        end = offset + len(rows)
        more = end < total
        expected = end + 1 if more else None
        require(
            end <= total
            and (rows or not total)
            and type(page["next"]) is type(expected)
            and page["next"] == expected
            and type(page["partial_tree"]) is bool
            and page["limit_reached"] is (more or page["partial_tree"])
        )
        previous = None
        for index, row in enumerate(rows, offset):
            require(
                isinstance(row, list)
                and len(row) == 2
                and isinstance(row[0], str)
                and row[0].startswith("./")
                and type(row[1]) is int
                and 0 <= row[1] < 2**63
            )
            path = row[0][2:]
            order = (path not in q["named"], path)
            require(
                allowed(path, q["excluded"])
                and (not q["folder"] or path.startswith(q["folder"] + "/"))
                and q["find"].casefold() in path.casefold()
                and (index < page["named_files"]) == (not order[0])
                and (previous is None or order > previous)
            )
            previous = order
        return page
