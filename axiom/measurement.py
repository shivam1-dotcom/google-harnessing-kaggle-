"""Provable single-step numeric transformations of named application readings.

The application never supplies an instruction, operation or destination.
Only a complete, affirmative request can bind the operation. A preview
is available to the worker, never an instruction to publish.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, DecimalException, Inexact, localcontext
from fractions import Fraction
from pathlib import PurePosixPath

from .checks import Check, State, result
from .evidence import UNITS, Calculation, Deliverable, Quantity, exact_unit, stable, unit
from .requirements import FILE, Contracts
from .transfer import Transfer, after_read, fingerprint, scalar

# Use a deliberately small grammar. Leave open-ended arithmetic to the worker.
NUMBER = r"[+-]?(?:[0-9]{1,36}(?:\.[0-9]{1,36})?|\.[0-9]{1,36})(?:[eE][+-]?[0-9]{1,2})?"
UNIT = r"[a-zA-Z][a-zA-Z0-9²³⁴]{0,10}(?:/[a-zA-Z][a-zA-Z0-9²³⁴]{0,10})?"
ITEM = r"(?:(?:the |this )?(?:returned |observed )?(?:number|reading|value|result)|it)"
START = re.compile(
    r"(?:please )?(?:read|call|use|query|fetch|retrieve|invoke) (?:the tool )?"
    r"([A-Za-z0-9_-]+)(?:\. | and |, then )(.+)",
    re.I | re.ASCII,
)
OUTPUT = r"(?:save|write|put|store|place) "
TO = r" (?:to|in|into|as) (?:the file )?@"
SUFFIX = re.compile(
    r"(.+?)(?:\. | and |, then )"
    + OUTPUT
    + r"(?:(?:only|just) )?(?:the |a )?(?:remaining |single )?(?:result|number|value)"
    + r"(?: (?:of|in) ("
    + UNIT
    + r"))?(?: alone| only| as a single number)?"
    + TO,
    re.I | re.ASCII,
)


def factors(label: str) -> tuple[Decimal, Decimal]:
    """Keep a quotient exact, including units such as km/h."""
    direct = label.translate(str.maketrans("²³⁴", "234"))
    if direct not in UNITS and not (
        direct.count("/") == 1 and all(part in UNITS for part in direct.split("/"))
    ):
        raise ValueError("no exact conversion ratio")
    scale = exact_unit(direct)[0]
    return Decimal(scale.numerator), Decimal(scale.denominator)


def numeric(text: str) -> Decimal:
    if len(text) > 82 or not re.fullmatch(NUMBER, text):
        raise ValueError("expected a bounded decimal")
    value = Decimal(text)
    if not value.is_finite() or abs(value.adjusted()) > 90:
        raise ValueError("extreme reading")
    return value


@dataclass(frozen=True)
class Operation:
    action: str
    original: str = ""
    target: str = ""
    amount: Decimal = Decimal(0)

    def formula(self) -> str:
        if self.action == "convert":
            return f"convert x from {self.original} to {self.target}"
        return f"x {self.action} {self.amount}" + (f" {self.target}" if self.target else "")

    def propose(self, x: Decimal) -> bytes:
        with localcontext() as ctx:
            ctx.prec = 120
            ctx.traps[Inexact] = True
            match self.action:
                case "convert":
                    a, b = factors(self.original)
                    c, d = factors(self.target)
                    value = x * a * d / (b * c)
                case "*":
                    value = x * self.amount
                case "/":
                    value = x / self.amount
                case "+":
                    value = x + self.amount
                case "-":
                    value = x - self.amount
                case _:
                    raise ValueError("unsupported arithmetic")
            text = format(value.normalize(), "f") if value else "0"
            numeric(text)
            return text.encode("ascii")

    def valid(self, x: Decimal, y: Decimal) -> bool:
        """Inverse relation on exact rationals, without calling the renderer."""
        a, b, k = Fraction(x), Fraction(y), Fraction(self.amount)
        match self.action:
            case "convert":
                if unit(self.original)[1] != unit(self.target)[1]:
                    return False
                return a * Fraction(*map(Fraction, factors(self.original))) == (
                    b * Fraction(*map(Fraction, factors(self.target)))
                )
            case "*":
                return b / k == a if k else b == 0
            case "/":
                return k != 0 and b * k == a
            case "+":
                return b - k == a
            case "-":
                return b + k == a
        return False


def parse(operation: str, stated: str | None) -> Operation | None:
    flags = re.I | re.ASCII
    change = re.fullmatch(rf"convert (?:{ITEM} )?from ({UNIT}) (?:to|into) ({UNIT})", operation, flags)
    if change:
        src, dst = change.groups()
        if (stated and stated != dst) or unit(src)[1] != unit(dst)[1]:
            return None
        factors(src)
        factors(dst)
        return Operation("convert", src, dst)
    scale = re.fullmatch(rf"(multiply|divide) {ITEM} by ({NUMBER})", operation, flags)
    if scale and not stated:
        amount = numeric(scale[2])
        if scale[1].lower() == "divide":
            return Operation("/", amount=amount) if amount else None
        return Operation("*", amount=amount)
    offset = re.fullmatch(
        rf"{ITEM} is in ({UNIT})\. (add|subtract) (?:the )?({NUMBER}) ({UNIT})(?: allowance)?",
        operation,
        flags,
    )
    if offset and offset[1] == offset[4] and (not stated or stated == offset[1]):
        unit(offset[1])
        return Operation(
            "+" if offset[2].lower() == "add" else "-", offset[1], offset[4], numeric(offset[3])
        )
    return None


def requested(c: Contracts, queries: dict[str, str]) -> Operation | None:
    """Only one explicitly named zero-argument query, one operation and one file."""
    if (
        len(queries) != 1
        or len(c.outputs) != 1
        or len(c.instruction) > 600
        or c.ambiguous
        or c.apps
        or c.denied
        or c.sources
        or c.members
        or c.conditions
        or "@" in c.instruction
        or not after_read(c)
    ):
        return None
    ((path, req),) = c.outputs.items()
    if (
        req.strength != "hard"
        or PurePosixPath(path).suffix.lower() != ".txt"
        or not path.startswith(c.workdir.rstrip("/") + "/")
    ):
        return None
    text, n = FILE.subn("@", c.instruction)
    words = " ".join(text.split()).removesuffix(".")
    start = START.fullmatch(words)
    if not start or n != 1 or start[1] not in queries:
        return None
    try:
        c.permit(path)
        ending = SUFFIX.fullmatch(start[2])
        if ending:
            return parse(ending[1], ending[2])
        scale = re.fullmatch(
            OUTPUT + r"(twice|half of|double) " + ITEM + r" as a single number" + TO,
            start[2],
            re.I | re.ASCII,
        )
        if scale:
            return Operation("/" if scale[1].lower() == "half of" else "*", amount=Decimal(2))
    except (ValueError, DecimalException):
        return None
    return None


@dataclass(kw_only=True)
class Measurement(Transfer):
    op: Operation
    preview: bytes
    calc: str

    @classmethod
    def prepare(
        cls, c: Contracts, queries: dict[str, str], response: dict, credential: str
    ) -> Measurement | None:
        op = requested(c, queries)
        observed = scalar(response, credential)
        if not op or observed is None:
            return None
        try:
            x = numeric(observed)
            preview = op.propose(x)
            if credential and credential.encode() in preview:
                return None
            if not op.valid(x, numeric(preview.decode("ascii"))):
                return None
        except (ValueError, DecimalException, ZeroDivisionError):
            return None

        (key,) = queries.values()
        (req,) = c.outputs.values()
        calc = stable("app-op", key, req.id, op.formula())
        proof = cls(key, req, op=op, preview=preview, calc=calc)
        graph = proof.graph
        graph.put(req)
        graph.put(Deliverable(proof.target, proof.path, "text", (), (calc,)))
        graph.link(proof.target, "satisfies", req.id)
        proof.observe(key, {}, response, credential)
        qty = graph.put(
            Quantity(
                stable("reading", proof.source),
                x,
                op.original,
                unit(op.original)[2] if op.original else "",
                lineage=(proof.source,),
                kind="observed",
            )
        )
        graph.link(qty, "derived-from", proof.source)
        graph.put(
            Calculation(calc, op.formula(), (qty,), 120, (), (proof.target,), ("application/inverse",))
        )
        graph.link(calc, "derived-from", qty)
        graph.link(calc, "written-to", proof.target)
        return proof

    def repair(self, current: bytes | None) -> None:
        # Even a proven number requires a separate decision by the worker.
        return None

    def verify(self, raw: bytes | None) -> Check:
        if self.uncertain or self.value is None or self.calc in self.graph.stale:
            state = State.UNKNOWN
            reason = "No single consistent reading for this calculation."
        else:
            try:
                if raw is None or len(raw) > 84:
                    raise ValueError("one decimal expected")
                text = raw.decode("ascii").removesuffix("\n")
                if raw.endswith(b"\r\n"):
                    text = text[:-1]
                ok = self.op.valid(numeric(self.value.decode("ascii")), numeric(text))
            except (ValueError, DecimalException, ZeroDivisionError):
                ok = False
            state = State.PASS if ok else State.FAIL
            reason = "" if ok else "Expected one number satisfying " + self.op.formula()
        return result(
            "application/inverse",
            state,
            fingerprint(raw) if raw is not None else "missing",
            self.op.formula(),
            unit=self.op.target,
            tolerance="exact",
            evidence=(self.source, self.calc),
            outputs=(self.path,),
            reason=reason,
        )

    def record(self, raw: bytes) -> None:
        if self.verify(raw).state != State.PASS:
            raise ValueError("unverified application calculation")
        self.graph.put(
            Deliverable(self.target, self.path, "text", (), (self.calc,), fingerprint(raw), "PASS")
        )
        self.graph.confirm(self.target)
