"""Necessary conditions on paired flow rates when speed does not establish direction."""

from __future__ import annotations

import re
from typing import ClassVar

from ..evidence import decimal_view, exact_convert
from .ramps import normal
from .relations import PhysicalRelation
from .steady import AXIAL, DENSE, DUCT, QUALIFIED, rate_roles

LIMITATION = (
    "The speed gives an upper bound on the volume rate magnitude. Mass and volume rates "
    "must agree at the stated density. The normal component was not specified, so these "
    "checks do not establish a unique flow rate."
)

OTHER = re.compile(
    r"\b(?:axial|normal|perpendicular|tangential|along|inclination|oblique|direction\w*|"
    r"vector\w*|component\w*|local|maximum|minimum|axially|bypass\w*|leak\w*|"
    r"perforat\w*|outlets|inlets|sections|contractions?|expansions?|discharge coefficient|"
    r"pressure differential|two[- ]phase|counterflow|compressibility|"
    r"unsteady|partially|irregular|exhaust and supply|mass fraction|mixture|humidity)\b"
)


def canonical(q, label):
    return exact_convert(q.magnitude, q.unit, label)


class FlowConstraint(PhysicalRelation):
    """A limit for volume, then a signed constant-density comparison with its paired result."""

    method_hint: ClassVar[bool] = False
    limitation: ClassVar[str] = LIMITATION

    def expected(self, facts):
        inputs = [facts[k] for _, k in self.factors]
        frames = {q.frame for q in inputs + [facts[k] for k in self.targets] if q.frame}
        if len(frames) > 1 or any(q.magnitude <= 0 for q in inputs):
            raise ValueError("incompatible frames or magnitudes")
        if self.unit == "m3/s":
            width, height, speed = inputs
            return canonical(width, "m") * canonical(height, "m") * canonical(speed, "m/s")
        _, _, _, density = inputs
        (volume,) = self.related
        return canonical(density, "kg/m3") * canonical(facts[volume], "m3/s")

    def assess(self, facts):
        # No floating-point slack across a physical bound. Compare the
        # exact rationals before formatting either side for inspection.
        observed = canonical(facts[self.target], self.unit)
        expected = self.expected(facts)
        if self.unit == "m3/s":
            return (
                abs(observed) <= expected,
                decimal_view(abs(observed)),
                f"at most {decimal_view(expected)}",
                "exact",
            )
        return observed == expected, decimal_view(observed), decimal_view(expected), "exact"


def same_record(items):
    """Do not combine unrelated channels, row identifiers or source versions."""
    scopes = []
    for item in items:
        if "sources" in item:
            sources = item["sources"]
            if len(sources) != 1 or not sources[0].get("path"):
                return False
            scopes.append({k: v for k, v in sources[0].items() if k not in {"field", "unit_field"}})
        else:
            # Form rows already group one exact identifier on a single snapshot.
            files = item.get("files")
            if not files or len(files) != 1:
                return False
            scopes.append((files, item.get("match"), item.get("issues")))
    return bool(scopes) and all(scope == scopes[0] for scope in scopes)


def bind_continuity(instruction, catalog, aliases, columns) -> tuple[FlowConstraint, ...]:
    if not catalog or not columns or len(instruction) > 14000:
        return ()
    text = " ".join(instruction.casefold().split())
    if (
        not DUCT.search(text)
        or not DENSE.search(text)
        or not re.search(r"\buniform speed\b", text)
        or not re.search(r"\b(?:internal|clear) dimensions\b", text)
        or not re.search(r"\bfully open\b", text)
        or not re.search(r"\bsteady\b", text)
        or AXIAL.search(text)
        or QUALIFIED.search(text)
        or OTHER.search(text)
    ):
        return ()
    roles = rate_roles(text, catalog, aliases, columns, False)
    if len(roles) != 2:
        return ()
    (flow, _, geometry, _), (mass, _, all_factors, _) = roles
    role, speed = geometry[-1]
    # Explicit directional labels require interpretation of that direction.
    # Do not tell the user the normal component was missing in such a case.
    observation = catalog[speed]
    if normal(role) not in {"speed", "velocity"} or any(
        normal(str(source.get("field", ""))) not in {"speed", "velocity"}
        for source in observation.get("sources", [observation])
    ):
        return ()
    if (
        flow == mass
        or geometry != all_factors[:3]
        or not same_record(catalog[k] for _, k in all_factors)
    ):
        return ()
    return (
        FlowConstraint(
            flow, "the volume rate magnitude cannot exceed area times speed", geometry, "m3/s"
        ),
        FlowConstraint(
            mass,
            "compare the signed mass rate with the volume rate times density",
            all_factors,
            "kg/s",
            related=(flow,),
        ),
    )
