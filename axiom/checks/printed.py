"""Corroborate mandatory PDF phrases inside the bounded native parser."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from hashlib import sha256
from pathlib import PurePosixPath
from time import perf_counter

from ..archive import unpack


def _request(raw, page, required):
    if (
        type(page) is not int
        or not 1 <= page <= 10000
        or not isinstance(required, (list, tuple))
        or not 1 <= len(required) <= 64
        or not all(isinstance(p, str) and p.strip() and len(p) <= 512 for p in required)
    ):
        return None
    return sha256(raw).hexdigest(), page, tuple(dict.fromkeys(required))


class PrintedPhrases:
    """A task-local cache. No file paths, raw documents or open handles persist."""

    def __init__(self):
        self._received = OrderedDict()

    def verified(self, raw, page, required):
        return self._received.get(_request(raw, page, required), frozenset())

    async def prepare(self, path, raw, options, seconds):
        deadline = perf_counter() + min(seconds, 12)
        ext = PurePosixPath(path).suffix.lower()
        if not raw or seconds <= 0:
            return
        if ext == ".pdf":
            await self._page(path, raw, options, deadline)
        elif ext == ".zip":
            members = options.get("members")
            if not isinstance(members, dict) or len(members) > 64:
                return
            selected = [
                (p, opts)
                for p, opts in members.items()
                if isinstance(p, str)
                and PurePosixPath(p).suffix.lower() == ".pdf"
                and isinstance(opts, dict)
                and opts.get("required")
            ]
            if not selected:
                return
            try:
                files = await asyncio.to_thread(unpack, raw)
            except Exception:
                # The format reader will report the archive fault independently.
                return
            for name, opts in selected:
                if name in files and perf_counter() < deadline:
                    await self._page(path + "!" + name, files[name], opts, deadline)

    async def _page(self, path, raw, options, deadline):
        from ..parsers import isolated

        key = _request(raw, options.get("page", 1), options.get("required"))
        if key is None:
            return
        if key in self._received:
            self._received.move_to_end(key)
            return
        digest, page, phrases = key
        remaining = deadline - perf_counter()
        if remaining <= 0:
            return
        try:
            reply = await isolated(
                "printed_phrases",
                path,
                raw,
                {"page": page, "phrases": list(phrases)},
                seconds=remaining,
            )
            flags = reply["verified"]
            if (
                reply["digest"] != digest
                or type(reply["page"]) is not int
                or reply["page"] != page
                or not isinstance(flags, list)
                or len(flags) != len(phrases)
                or not all(type(x) is bool for x in flags)
            ):
                return
        except (ImportError, KeyError, TypeError, ValueError, OSError, RuntimeError):
            # A failed decoder cannot justify an approval. Cancellation propagates.
            return
        self._received[key] = frozenset(p for p, ok in zip(phrases, flags, strict=True) if ok)
        if len(self._received) > 32:
            self._received.popitem(last=False)
