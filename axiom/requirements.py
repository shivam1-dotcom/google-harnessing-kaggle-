"""Conservative extraction of explicit destinations and applicable constraints."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .evidence import Requirement, stable

ACTION = re.compile(
    r"(?<!\.)\b(save|write|create|deliver|export|submit|produce|return|attach|provide|update|put|output|named?|modify|generate|pack|package|archive|zip)\b",
    re.I,
)
APPLICATION = re.compile(
    r"\b(send|post|reply|schedule a meeting|close the case|open a work|record in|publish|upload)\b",
    re.I,
)
HARD = re.compile(r"\b(must|shall|required|exactly|no more than|at least|never|do not|only)\b", re.I)
SOFT = re.compile(r"\b(prefer|ideally|if possible|optionally|may)\b", re.I)
FILE = re.compile(
    r"""(?:"([^"\n]+\.[a-zA-Z0-9]{1,8})"|'([^'\n]+\.[a-zA-Z0-9]{1,8})'|"""
    r"\x60([^\x60\n]+\.[a-zA-Z0-9]{1,8})\x60|(?<![\w.])((?:/|\.?/)?[\w./+-]+\.[A-Za-z][\w]{0,7}))(?![\w/])"
)
READ_ONLY = re.compile(
    r"\b(read|given|from|using|input|based on|refer to|supplied|source|in accordance with)\b", re.I
)
DENY = re.compile(
    r"(?:^|/)(?:\.git|\.ssh|\.env(?:\..*)?|proc|sys|dev|etc|root|verifier|grader|evaluator|\.aws|\.config|logs)(?:/|$)",
    re.I,
)


def destination(path: str, workdir: str = "/app") -> str:
    if (
        not isinstance(path, str)
        or not path.strip()
        or len(path.encode()) > 1024
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
        or "\\" in path
        or ".." in path.split("/")
        or "://" in path
        or path.startswith("//")
    ):
        raise ValueError("unsafe path")
    normalized = posixpath.normpath(posixpath.join(workdir, path))
    if DENY.search(normalized) or normalized in ("/", workdir, "/tmp"):
        raise ValueError("protected path")
    return normalized


def extract_paths(line: str) -> list[tuple[int, str]]:
    return [(m.start(), next(x for x in m.groups() if x is not None)) for m in FILE.finditer(line)]


@dataclass
class Contracts:
    instruction: str
    workdir: str
    outputs: dict[str, Requirement] = field(default_factory=dict)
    sources: set[str] = field(default_factory=set)
    constraints: list[Requirement] = field(default_factory=list)
    apps: list[str] = field(default_factory=list)
    ambiguous: set[str] = field(default_factory=set)

    @classmethod
    def parse(cls, text: str, workdir: str) -> Contracts:
        result = cls(text, workdir)
        context = ""
        for line in re.split(r"\n|(?<=[.!?])\s+", text):
            line = line.strip()
            if not line:
                continue
            if APPLICATION.search(line):
                result.apps.append(line[:400])
            if HARD.search(line) or SOFT.search(line):
                result.constraints.append(
                    Requirement(
                        stable("condition", line),
                        "",
                        "",
                        "hard" if HARD.search(line) else "soft",
                        None,
                        line[:700],
                    )
                )
            for start, name in extract_paths(line):
                try:
                    path = destination(name, workdir)
                except ValueError:
                    continue
                prefix = line[:start]
                last_read = max((m.start() for m in READ_ONLY.finditer(prefix)), default=-1)
                last_write = max((m.start() for m in ACTION.finditer(prefix)), default=-1)
                if last_read > last_write or (last_read == last_write and context == "read"):
                    result.sources.add(path)
                elif (
                    last_write > last_read
                    or context == "write"
                    or path.startswith(workdir + "/output/")
                ):
                    result.declare(path, line[:500], soft=bool(SOFT.search(prefix)))
                else:
                    result.ambiguous.add(path)
            if line.endswith(":"):
                context = (
                    "write"
                    if ACTION.search(line) or re.search("deliverable|outputs?", line, re.I)
                    else "read"
                    if READ_ONLY.search(line)
                    else ""
                )
            elif not re.match(r"^(?:[-*]|\d+\.)", line):
                context = ""
        return result

    def declare(self, path: str, predicate: str, *, soft: bool = False) -> Requirement:
        path = destination(path, self.workdir)
        item = Requirement(
            stable("req", path),
            PurePosixPath(path).name,
            path,
            "soft" if soft else "hard",
            True,
            predicate,
        )
        self.ambiguous.discard(path)
        return self.outputs.setdefault(path, item)

    def permit(self, path: str, *, scratch: str = "", explicit_update: bool = False) -> str:
        path = destination(path, self.workdir)
        if scratch and path.startswith(scratch.rstrip("/") + "/"):
            return path
        if path in self.sources and not (explicit_update and path in self.outputs):
            raise ValueError("supplied evidence protected")
        if path not in self.outputs:
            if not path.startswith(self.workdir.rstrip("/") + "/"):
                raise ValueError("outside task workdir and declared destinations")
            if (
                self.outputs
                and path not in self.ambiguous
                and not any(
                    posixpath.dirname(path) == posixpath.dirname(p)
                    and posixpath.dirname(p) != self.workdir
                    for p in self.outputs
                )
            ):
                raise ValueError("declare this output from the task first")
        return path

    def brief(self) -> dict:
        return {
            "outputs": sorted(self.outputs),
            "inputs": sorted(self.sources)[:60],
            "uncertain_paths": sorted(self.ambiguous)[:40],
            "actions": self.apps[:12],
            "constraints": [r.predicate for r in self.constraints[:20]],
        }
