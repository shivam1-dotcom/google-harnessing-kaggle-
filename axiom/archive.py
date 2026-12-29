"""Bounded ZIP packages. Read members in memory, never extract or execute them."""

from __future__ import annotations

import io
import re
import stat
import unicodedata
import zipfile
from pathlib import PurePosixPath

from .checks.sources import MAX_BYTES, guard_zip

ALLOWED_METHODS = {zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED}
MAX_UNPACKED = 32_000_000
MAX_FILES = 512
DEVICE = re.compile(r"^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)", re.I)


def member_path(name) -> str:
    if (
        not isinstance(name, str)
        or not name
        or len(name.encode()) > 512
        or ":" in name
        or "\\" in name
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise ValueError("invalid archive member")
    parts = name.split("/")
    if len(parts) > 32 or any(
        part in {"", ".", ".."}
        or part[-1] in {".", " "}
        or DEVICE.match(part)
        or part.casefold() in {".git", ".env", ".ssh"}
        for part in parts
    ):
        raise ValueError("unsafe archive member path")
    return name


def names_unique(names):
    folded = [unicodedata.normalize("NFC", member_path(n)).casefold() for n in names]
    files = set(folded)
    if len(folded) != len(files):
        raise ValueError("duplicate or case-ambiguous archive path")
    for name in folded:
        if any(str(parent) in files for parent in PurePosixPath(name).parents):
            raise ValueError("file and directory have the same member path")


def unpack(raw: bytes) -> dict[str, bytes]:
    guard_zip(raw)
    result = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = z.infolist()
        if not entries or len(entries) > MAX_FILES:
            raise ValueError("invalid member count")
        names_unique(entry.filename for entry in entries if not entry.is_dir())
        for entry in entries:
            name = entry.filename
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if entry.orig_filename != name or entry.compress_type not in ALLOWED_METHODS:
                raise ValueError("unsafe ZIP encoding")
            if entry.is_dir():
                member_path(name[:-1])
                if mode not in {0, stat.S_IFDIR} or entry.file_size:
                    raise ValueError("invalid ZIP directory")
                continue
            if mode not in {0, stat.S_IFREG} or not entry.file_size:
                raise ValueError("links, devices and empty members are not deliverables")
            if entry.file_size > MAX_BYTES:
                raise ValueError("archive member exceeds inspection budget")
            # ZipFile validates CRC and detects overlapping members during the read.
            result[name] = z.read(entry)
            if len(result[name]) != entry.file_size:
                raise ValueError("incomplete ZIP member")
    if not result:
        raise ValueError("no deliverable in ZIP")
    return result


def pack(files: dict[str, bytes]) -> bytes:
    if not files or len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_UNPACKED:
        raise ValueError("invalid or oversized package")
    names_unique(files)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
        for name, body in sorted(files.items()):
            if not body or len(body) > MAX_BYTES:
                raise ValueError("missing or oversized file")
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, body, compress_type=zipfile.ZIP_DEFLATED, compresslevel=5)
    payload = data.getvalue()
    if len(payload) > MAX_BYTES or unpack(payload) != files:
        raise ValueError("package exceeds read budget or verification failed")
    return payload
