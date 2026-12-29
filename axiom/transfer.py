"""Provenance for explicit, lossless copies from an application's read result.

Only an observed response to a model-requested read can supply bytes. This path
does not issue application calls or interpret an instruction in a tool result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import PurePosixPath

from .checks import Check, State, result
from .evidence import Deliverable, Graph, Requirement, Source, stable
from .requirements import EXAMPLE, FILE, SOFT, Contracts

READ = re.compile(r"\b(call|invoke|retrieve|fetch|query|read|look up|use)\b", re.I)
DENIED = re.compile(
    r"\b(never|do not|don['’]t|avoid|must not|without|no need to)\b[^.;\n]{0,64}"
    r"\b(call|invoke|retrieve|fetch|query|read|look up|use|write|save|copy|include)\b",
    re.I,
)
TRANSFORM = re.compile(
    r"\b(?:if|unless|instead|except|choose|either|example|optional|summari[sz]\w*|explain\w*|"
    r"capitaliz\w*|uppercase|lowercase|revers\w*|reformat\w*|translat\w*|convert\w*|round\w*|"
    r"extract\w*|first|last|hash\w*|prefix\w*|suffix\w*|encod\w*|decod\w*|append\w*|"
    r"calculat\w*|comput\w*|derive\w*|multipl\w*|divid\w*|minus|plus|redact\w*|truncat\w*|"
    r"twice|half|doubl\w*|tripl\w*|scaled?|times|add\w*|subtract\w*|square\w*|reciprocal|"
    r"absolute|average\w*|sum|product|total|difference|percent\w*|offset|normalized?|"
    r"substitut\w*|replac\w*|mask\w*|compare\w*|format\w*|concatenat\w*)\b",
    re.I,
)
# The copy requirement has to describe the artifact itself. A concise final
# answer alone does not impose a file-content contract.
COPY = re.compile(
    r"\b(?:verbatim|unchanged|unmodified|as[- ]is|exact copy|"
    r"(?:single|only|exact|just|raw|entire)\s+(?:the\s+)?(?:returned\s+)?"
    r"(?:line|value|word|identifier|code|text|number|response|result|output|reading|token))\b",
    re.I,
)
ORIGIN = re.compile(
    r"\b(?:returns?|returned|retrieved|responds?|response|result|from (?:this |the )?(?:tool|app|service)|tool output)\b",
    re.I,
)
ATOM = re.compile(r"[\w./:+%@=-]{1,240}")
WRITE = re.compile(r"\b(?:write|save|put|store|record|create|place|copy)\b", re.I)
# Match the entire object of the output verb. Finding a phrase such as
# "single number" elsewhere does not prove that the requested operation is a copy.
SUBJECT = re.compile(
    r"(?:(?:just|only|exactly) )?(?:(?:the|a|one) )?"
    r"(?:(?:single|only|entire|raw|exact) )?(?:(?:returned|retrieved|observed|tool) )?"
    r"(?:value|identifier|code|word|text|number|token|result|response|reading|output|line)"
    r"(?: (?:the |this )?(?:tool|app|service) returns)?"
    r"(?: (?:verbatim|as[- ]is|unchanged|unmodified))?",
    re.I,
)
CONTENT = re.compile(
    r"(?:(?:a |the )?(?:text )?file (?:named |called )?)?@"
    r"(?: in the (?:current )?working directory(?: \(/[\w/.-]+\))?)?"
    r"(?: whose (?:entire )?contents? (?:is|are)| containing| with) (.+)",
    re.I,
)


def direct_copy(predicate: str) -> bool:
    """Require one complete, affirmative write clause and an exact scalar subject."""
    if len(predicate) >= 500 or len(FILE.findall(predicate)) != 1 or "@" in predicate:
        return False
    text = FILE.sub("@", predicate).replace(chr(96), "")
    verbs = list(WRITE.finditer(text))
    if len(verbs) != 1:
        return False
    request = " ".join(text[verbs[0].end() :].strip().rstrip(".!").split())
    clause = CONTENT.fullmatch(request)
    if clause:
        subject = clause[1]
    else:
        target = re.fullmatch(r"(.+) (?:to|into|in|at|as) (?:the file )?@", request, re.I)
        if not target:
            return False
        subject = target[1]
    return bool(SUBJECT.fullmatch(subject) and COPY.search(subject) and ORIGIN.search(subject))


def fingerprint(data: bytes) -> str:
    return sha256(data).hexdigest()


@dataclass
class Transfer:
    query: str
    contract: Requirement
    graph: Graph = field(default_factory=Graph)
    value: bytes | None = None
    uncertain: bool = False

    @property
    def path(self):
        return self.contract.destination

    @property
    def source(self):
        return stable("application-read", self.query)

    @property
    def target(self):
        return stable("transfer", self.path)

    @classmethod
    def bind(cls, contracts: Contracts, queries: dict[str, str]) -> Transfer | None:
        if (
            len(queries) != 1
            or len(contracts.outputs) != 1
            or contracts.ambiguous
            or contracts.apps
            or contracts.sources
            or contracts.members
            or contracts.conditions
        ):
            return None
        (requirement,) = contracts.outputs.values()
        (name,) = queries
        path = requirement.destination
        text = FILE.sub(" ", contracts.instruction)
        if (
            requirement.strength != "hard"
            or PurePosixPath(path).suffix.lower() != ".txt"
            or path in contracts.denied
            or not path.startswith(contracts.workdir.rstrip("/") + "/")
            or name not in re.findall(r"[A-Za-z0-9_-]+", text)
            or not READ.search(text)
            or not direct_copy(requirement.predicate)
            or any(rule.search(text) for rule in (DENIED, EXAMPLE, SOFT, TRANSFORM))
        ):
            return None
        contracts.permit(path)
        binding = cls(queries[name], requirement)
        binding.graph.put(requirement)
        binding.graph.put(Deliverable(binding.target, path, "text", (), (binding.source,)))
        binding.graph.link(binding.target, "satisfies", requirement.id)
        return binding

    def observe(self, key: str, args: dict, response: dict, credential: str) -> None:
        if key != self.query:
            return
        text = response.get("text")
        structured = response.get("data")
        one = text[0] if isinstance(text, list) and len(text) == 1 else None
        if one is None and text == [] and type(structured) in (int, str):
            one = str(structured)
        if (
            args
            or not isinstance(one, str)
            or not ATOM.fullmatch(one)
            or (credential and credential in one)
            or (
                structured is not None
                and (type(structured) not in (str, int) or str(structured) != one)
            )
        ):
            self.uncertain = True
            if self.source in self.graph.nodes:
                self.graph.invalidate(self.source)
            return
        raw = one.encode("utf-8")
        version = fingerprint(raw)
        self.graph.put(
            Source(self.source, self.query, version, "observed", "scalar", "MCP", "task", self.source)
        )
        self.graph.link(self.source, "written-to", self.target)
        if self.value is not None and self.value != raw:
            self.uncertain = True
            self.graph.invalidate(self.source)
        self.value = raw

    def verify(self, raw: bytes | None) -> Check:
        # Allow one conventional text line terminator. Extra lines, extra
        # spaces, altered case and lossy conversions are discrepancies.
        if self.uncertain or self.value is None:
            state = State.UNKNOWN
            reason = "Read the named application value first. Multiple or conflicting results cannot verify a copy."
        else:
            correct = raw in (self.value, self.value + b"\n", self.value + b"\r\n")
            state = State.PASS if correct else State.FAIL
            reason = "" if correct else "Expected exactly the observed application value."
        return result(
            "application/copy",
            state,
            fingerprint(raw) if raw is not None else "missing",
            fingerprint(self.value) if self.value is not None and not self.uncertain else "unknown",
            evidence=(self.query,),
            outputs=(self.path,),
            reason=reason,
        )

    def repair(self, current: bytes | None) -> bytes | None:
        """Only create a missing declared file with known, unambiguous text."""
        if (
            current is not None
            or self.value is None
            or self.uncertain
            or self.graph.outputs(self.source) != (self.path,)
        ):
            return None
        return self.value

    def record(self, raw: bytes) -> None:
        if self.verify(raw).state != State.PASS:
            raise ValueError("unverified application transfer")
        self.graph.put(
            Deliverable(self.target, self.path, "text", (), (self.source,), fingerprint(raw), "PASS")
        )
        self.graph.confirm(self.target)
