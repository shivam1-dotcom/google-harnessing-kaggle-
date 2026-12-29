"""A task container double. Only the known promotion protocol is interpreted."""

import asyncio
import base64
import json
import shlex

from axiom.control import Budget
from axiom.io import PROMOTE, TaskIO, sha
from axiom.project import Project
from axiom.requirements import Contracts


class Memory:
    def __init__(self, files):
        self.files = dict(files)
        self.requests = []
        self.cancelled = asyncio.Event()
        self.promoted = []
        self.fail_index = None
        self.corrupt = False
        self.step = 0

    async def read_result(self, path):
        self.requests.append(("read", path))
        if path not in self.files:
            return {"ok": False, "error": "no such file or directory"}
        data = self.files[path]
        return {
            "ok": True,
            "size": len(data),
            "content_b64": base64.b64encode(data).decode(),
            "truncated": False,
        }

    async def write_file(self, path, raw, append=False):
        self.requests.append(("write", path))
        self.files[path] = (self.files.get(path, b"") if append else b"") + raw
        return len(self.files[path])

    async def exec(self, command, timeout_sec=120):
        args = shlex.split(command)
        if len(args) != 5 or args[:4] != ["python3", "-I", "-c", PROMOTE]:
            raise AssertionError("unexpected command in simulator")
        p = json.loads(args[-1])
        self.step += 1
        if not p["restore"] and any(
            sha(self.files.get(path)) != expected
            for path, expected in p.get("dependencies", {}).items()
        ):
            return {"exit_code": 1, "output": "changed dependency"}
        if not p["restore"]:
            for record in p["files"]:
                prev = record["old"]
                original = self.files.get(record["path"])
                if sha(original) != record["before"]:
                    return {"exit_code": 1, "output": "concurrent change"}
                if prev and self.files.setdefault(prev, original) != original:
                    return {"exit_code": 1, "output": "backup changed"}
        for i, record in enumerate(p["files"]):
            k = record["path"]
            if p["restore"]:
                if sha(self.files.get(k)) == record["before"]:
                    continue
                if record["old"]:
                    self.files[k] = self.files[record["old"]]
                else:
                    self.files.pop(k, None)
            else:
                if self.fail_index == (self.step, i):
                    return {"exit_code": 1, "output": "interrupted"}
                assert sha(self.files.get(k)) == record["before"]
                self.files[k] = self.files[record["new"]]
                self.promoted.append((self.step, k, self.files[k]))
                if self.corrupt == (self.step, i):
                    self.files[k] = b"external mutation"
        return {"exit_code": 0, "output": "committed\n", "truncated": False, "timed_out": False}


def project(files, instruction, policy="D"):
    memory = Memory(files)
    obj = Project(TaskIO(memory, Contracts.parse(instruction, "/app")), Budget(60, 200000), policy)
    return obj, memory
