"""Run with an isolated task-side Python. Inspect names and metadata only."""

import hashlib
import heapq
import importlib.util
import json
import os
import stat
import sys
from contextlib import contextmanager

MAX_ENTRIES = 50000
MAX_DIRS = 3000
MAX_DEPTH = 16
PAGE = 200
PAGE_BYTES = 8000
PARSERS = (
    "numpy",
    "sympy",
    "openpyxl",
    "docx",
    "pypdf",
    "pymupdf",
    "ifcopenshell",
    "ezdxf",
    "PIL",
    "pytesseract",
)
SKIP = frozenset(
    "node_modules __pycache__ proc sys dev etc root verifier grader evaluator logs".split()
)


def visible(name):
    return (
        not name.startswith(".")
        and name.casefold() not in SKIP
        and "\\" not in name
        and ":" not in name
        and name.isprintable()
        and bool(name.strip())
    )


def link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


@contextmanager
def listing(directory):
    # On the Linux task runner resolve each component relative to a pinned
    # parent. An exchanged directory entry must not redirect a later page.
    if os.name == "posix":
        flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
        fd = os.open(".", flags)
        try:
            for part in directory.split("/") if directory else ():
                previous, fd = fd, os.open(part, flags, dir_fd=fd)
                os.close(previous)
            with os.scandir(fd) as entries:
                yield entries
        finally:
            os.close(fd)
    else:
        path = "."
        for part in directory.split("/") if directory else ():
            path = os.path.join(path, part)
            if link(os.lstat(path)):
                raise ValueError("linked directory")
        with os.scandir(path) as entries:
            yield entries


def scan(query):
    root = os.path.normcase(os.path.normpath(query["root"]))
    if root != os.path.normcase(os.getcwd()) or root == os.path.dirname(root):
        raise ValueError("unexpected task working directory")
    denied = {os.path.normcase(p) for p in query["excluded"]}
    named = set(query["named"])
    parents = set()
    for source in named:
        while "/" in source:
            source = source.rsplit("/", 1)[0]
            parents.add(source)
    folder = query["folder"]
    parts = folder.split("/") if folder else []
    for i, component in enumerate(parts, 1):
        if not component or not visible(component) or os.path.normcase("/".join(parts[:i])) in denied:
            raise ValueError("unavailable directory")
    find = query["find"].casefold()
    pending = [(False, 0, folder)]
    files = []
    visited = counted = 0
    partial = False
    while pending:
        _, depth, current = heapq.heappop(pending)
        visited += 1
        if visited > MAX_DIRS:
            partial = True
            break
        try:
            with listing(current) as names:
                for entry in names:
                    counted += 1
                    if counted > MAX_ENTRIES:
                        break
                    name = entry.name
                    path = (current + "/" if current else "") + name
                    if not visible(name) or os.path.normcase(path) in denied:
                        continue
                    if len(path.encode()) > 640:
                        partial = True
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        partial = True
                        continue
                    if link(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= MAX_DEPTH:
                            partial = True
                        else:
                            heapq.heappush(pending, (path not in parents, depth + 1, path))
                    elif stat.S_ISREG(info.st_mode) and find in path.casefold():
                        files.append((path not in named, path, info.st_size, info.st_mtime_ns))
        except OSError:
            if current == folder:
                raise
            partial = True
        if counted > MAX_ENTRIES:
            partial = True
            break
    # Use metadata only to detect changes, never to select a governing issue.
    files.sort()
    basis = {k: v for k, v in query.items() if k != "start"}
    index = hashlib.sha256(json.dumps([basis, partial], sort_keys=True).encode())
    for record in files:
        index.update(b"\n")
        index.update(json.dumps(record).encode())
    digest = index.hexdigest()
    offset = query["start"] - 1
    shown = []
    used = 0
    for _, path, size, _ in files[offset : offset + PAGE]:
        item = ["./" + path, size]
        used += len(json.dumps(item)) + 2
        if used > PAGE_BYTES:
            break
        shown.append(item)
    end = offset + len(shown)
    return dict(
        files=shown,
        available=[p for p in PARSERS if importlib.util.find_spec(p) is not None],
        matching_files=len(files),
        named_files=sum(not row[0] for row in files),
        start=query["start"],
        next=end + 1 if end < len(files) else None,
        sha256=digest,
        partial_tree=partial,
        limit_reached=partial or end < len(files),
    )


if __name__ == "__main__":
    print(json.dumps(scan(json.loads(sys.argv[1])), separators=(",", ":")))
