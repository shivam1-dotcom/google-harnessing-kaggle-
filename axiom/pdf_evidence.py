"""Small task-local store of successful native PDF extractions.

An entry contains only a decoder observation, never a project decision.
The caller must reopen authorized bytes and compute the same content key
before it can look up a page or an entire register. Identity, lineages and
engineering decisions are checked again on every access.
"""

from __future__ import annotations

import json
from collections import OrderedDict


class PDFEvidence:
    MAX_BYTES = 2 * 1024 * 1024
    MAX_ENTRIES = 128
    MAX_ENTRY = 128 * 1024

    def __init__(self):
        self.entries: OrderedDict[tuple, bytes] = OrderedDict()
        self.used = 0
        self.reused = 0

    def view(self, current: dict) -> PDFView:
        return PDFView(self, current)

    def remember(self, key, observation):
        if observation is None or key in self.entries:
            return
        encoded = json.dumps(observation, separators=(",", ":"), allow_nan=False).encode()
        if len(encoded) > min(self.MAX_ENTRY, self.MAX_BYTES):
            return
        while len(self.entries) >= self.MAX_ENTRIES or self.used + len(encoded) > self.MAX_BYTES:
            self.used -= len(self.entries.popitem(last=False)[1])
        self.entries[key] = encoded
        self.used += len(encoded)


class PDFView:
    """Keep the existing per-read limits and negative results local to that read."""

    def __init__(self, store: PDFEvidence, local: dict):
        self.store = store
        self.local = local

    def __len__(self):
        return len(self.local)

    def __contains__(self, key):
        return key in self.local or key in self.store.entries

    def __getitem__(self, key):
        if key in self.local:
            return self.local[key]
        # A caller cannot change a later review by editing its local dictionary.
        value = json.loads(self.store.entries[key])
        self.store.entries.move_to_end(key)
        self.store.reused += 1
        return value

    def __setitem__(self, key, value):
        self.local[key] = value
        self.store.remember(key, value)
