"""Conservation checks for a single ideal DC load or a clear, open flow area.

Bind printed roles and stated boundary conditions before reading the proposed
expression. Do not infer a circuit, density, direction or operating regime from
the dimension of an answer. The user's source-reading path remains independent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from ..evidence import number, unit
from .ramps import normal
from .relations import PhysicalRelation


@dataclass(frozen=True)
class SteadyBalance(PhysicalRelation):
    # Leave the dimensional hints alone. Correct proposals see the same schema
    # with or without this verifier. Reveal the specific law upon rejection.
    method_hint: ClassVar[bool] = False

    def candidate(self):
        return "*".join(key for _, key in self.factors)

    def expected(self, facts) -> Decimal:
        quantities = [facts[k] for _, k in self.factors]
        if len({q.frame for q in quantities if q.frame}) > 1:
            raise ValueError("mixed frames")
        electrical = self.unit in {"W", "J"}
        bases = ("V", "A", "s") if electrical else ("m", "m", "m/s", "kg/m3")
        amount = [
            q.in_units(label) for q, label in zip(quantities, bases[: len(quantities)], strict=True)
        ]
        if any(x <= 0 for x in amount):
            raise ValueError("positive magnitudes required")
        if electrical:
            potential, amperes = amount[:2]
            # Joules per coulomb times charge crossing the terminals in the
            # given interval, or in one second for watts.
            charge = amperes * (amount[2] if self.unit == "J" else Decimal(1))
            return potential * charge
        width, height, axial = amount[:3]
        swept = (axial * height) * width
        return swept * amount[3] if self.unit == "kg/s" else swept


QUALIFIED = re.compile(
    r"\b(?:not|never|instead|except|if|unless|whether|conditional|non[- ]?(?:uniform|ideal|steady|constant|axial)|"
    r"vary\w*|variable|changing|changes?|ramp\w*|initial|transient|peak|intermittent|"
    r"partial\w*|partly|oscillat\w*|multiple|several|parallel|series|separate loads?|"
    r"average of|difference|offset|additional|correction|factor\w*|efficien\w*|derat\w*|"
    r"reduc\w*|adjust\w*|signed|negative|reverse\w*|switch\w*|proportion\w*|"
    r"duty|pulse\w*|phase\w*|ripple|ac|rms|reactive|apparent|regenerat\w*|resistance|"
    r"drop\w*|batter\w*|conversion|motors?|branches|loads|circuits|net output|"
    r"standby|idle|dissipat\w*|recovery|return\w* energy|effective|assumed|unknown|unconfirmed|"
    r"blocked|blockage|baffle\w*|obstruct\w*|poros\w*|porous|screen\w*|"
    r"inclined|angle\w*|rotat\w*|swirl\w*|profile\w*|boundary layer|taper\w*|"
    r"external|outside|gross|jacket\w*|wall\w*|leak\w*|compressible|"
    r"ducts|channels|pipes|split\w*|loss\w*|"
    r"(?:avoid|without|no|ignore|unsupported|reject)\s+(?:(?:the|assuming|a|an|of)\s+){0,3}"
    r"(?:constant|steady|ideal|full|open|clear|normal|uniform|axial|dc|direct current))\b"
    r"|\d\s*(?:k?[wva]|s|min|h|mm|cm|m|m/s)\b|%",
)
IDEAL = re.compile(r"\bideal (?:dc|direct[- ]current)\b")
CONSTANT = re.compile(
    r"\b(?:steady(?:[- ]state)?|constant (?:electrical )?(?:input )?power|"
    r"constant (?:voltage and current|current and voltage))\b"
)
DUCT = re.compile(r"\brectangular (?:duct|channel|passage|section)\b")
AXIAL = re.compile(
    r"\buniform (?:(?:axial|normal) (?:flow )?(?:speed|velocity)|"
    r"(?:speed|velocity) (?:normal|perpendicular) to (?:it|the (?:cross[- ]?)?section))\b"
)
DENSE = re.compile(r"\b(?:uniform|constant) (?:air |fluid |gas |water )?density\b")

VOLTAGE = (r"voltage|supply_voltage|terminal_voltage|input_voltage", "V")
CURRENT = (r"current|input_current|load_current|supply_current", "A")
TIME = (r"duration|time|operating_time|operating_period|elapsed_time|interval", "s")
WIDTH = (r"width|internal_width|clear_width", "m")
HEIGHT = (r"height|internal_height|clear_height", "m")
SPEED = (r"speed|velocity|axial_speed|axial_velocity|normal_velocity|normal_speed", "m/s")
DENSITY = (r"density|air_density|fluid_density|water_density|gas_density", "kg/m3")


def printed(item, role, text):
    # A model-proposed variable is not sufficient to establish a role.
    # Require a printed field, an explicit attribute selector, or an ambiguous
    # generic measurement only when the instruction names that role as well.
    def supports(source):
        if not isinstance(source, dict) or not isinstance(source.get("match", {}), dict):
            return False
        field = normal(str(source.get("field", "")))
        if re.fullmatch(role, field):
            return True
        if field not in {"value", "reading", "number", "amount", "measurement"}:
            return False
        attributes = [
            normal(str(v))
            for k, v in (source.get("match") or {}).items()
            if str(k).casefold()
            in {"field", "parameter", "attribute", "measure", "property", "dimension"}
        ]
        if attributes:
            return len(attributes) == 1 and bool(re.fullmatch(role, attributes[0]))
        return bool(re.search(r"\b(?:" + role.replace("_", " ") + r")\b", text))

    sources = item.get("sources", [item])
    return isinstance(sources, (tuple, list)) and bool(sources) and all(supports(s) for s in sources)


def duplicate(catalog, aliases, key, role):
    """A second printed role is ambiguous even after a worker renames it."""
    for other in set(aliases.values()) - {key}:
        item = catalog[other]
        sources = item.get("sources", [item])
        if not isinstance(sources, (tuple, list)):
            return True
        for source in sources:
            if not isinstance(source, dict):
                return True
            if re.fullmatch(role, normal(str(source.get("field", "")))):
                return True
    return False


_MOTOR = re.compile(r"\bmotors?\b")
_TERMINAL_REQUEST = re.compile(
    r"\belectric(?:al)? (?:input power|power (?:at|supplied to) (?:the |an? )?"
    r"(?:(?:input|supply) terminals?|ideal (?:dc|direct[- ]current) motor input))\b"
)
_OTHER_POWER = re.compile(
    r"\b(?:shaft|mechanical|torque|output power|power output|energy|brake|rating|nameplate|"
    r"machines?|drive\w*|controllers?|converters?|pwm|inverters?|heater\w*|filter\w*|"
    r"windings?|armature|induct\w*|starting|startup|chopped|fluctuat\w*|alternating|"
    r"second motor|another|pair|two|both|exclude\w*)\b"
)


def terminal_supply(text, catalog, columns):
    """A single DC input port can be checked without assuming a motor model."""
    if (
        len(_MOTOR.findall(text)) != 1
        or not re.search(r"\bideal (?:dc|direct[- ]current) motor\b", text)
        or not _TERMINAL_REQUEST.search(text)
        or _OTHER_POWER.search(text)
        or len(re.findall(r"\bpower\b", text)) != 1
        or len(catalog) != 2
        or len(columns) != 1
    ):
        return False
    # Require two literal electrical roles on the same printed record.
    # Never combine an upstream supply with a downstream load behind a drive.
    record = None
    for item in catalog.values():
        sources = item.get("sources")
        if not isinstance(sources, (list, tuple)) or len(sources) != 1:
            return False
        source = sources[0]
        if not isinstance(source, dict) or not source.get("path"):
            return False
        if normal(str(source.get("field", ""))) not in {
            "terminal_voltage",
            "input_voltage",
            "supply_voltage",
            "load_current",
            "input_current",
            "supply_current",
        }:
            return False
        scope = {k: v for k, v in source.items() if k not in {"field", "unit_field"}}
        if record is not None and scope != record:
            return False
        record = scope
    return True


def bind_steady(instruction, catalog, aliases, columns) -> tuple[SteadyBalance, ...]:
    """Insufficient evidence leaves the ordinary sourced analysis available."""
    if not catalog or not columns or len(instruction) > 14000:
        return ()
    text = " ".join(instruction.casefold().split())
    if _MOTOR.search(text):
        if not terminal_supply(text, catalog, columns) or not CONSTANT.search(text):
            return ()
        # Only lift this one exclusion. Keep the remaining electrical
        # qualifications, printed role checks and positive magnitude checks.
        text = _MOTOR.sub("load", text)
    else:
        text = re.sub(r"\b(?:ignore|no|without) losses\b(?=[.,\s]|$)", "", text)
    if QUALIFIED.search(text):
        return ()
    electric = bool(IDEAL.search(text) and CONSTANT.search(text))
    # A local section flow rate uses only the given velocity field,
    # geometry and density. It makes no claim about a later time interval.
    local_rate = (
        DENSE.search(text)
        and all(unit(label)[2] in {"m3/s", "kg/s"} for _, label in columns.values())
        and not re.search(
            r"\b(?:unsteady|puls\w*|revers\w*|startup|shut[- ]?down|bypass\w*|outlets?|"
            r"inlets?|time\w*|averag\w*|cycle\w*|durations?|cumulative|periods?|integrat\w*|"
            r"per day|per year|over the|total volume|total mass|moving boundary)\b",
            text,
        )
    )
    stream = bool(
        DUCT.search(text)
        and AXIAL.search(text)
        and re.search(r"\b(?:internal|clear) dimensions\b", text)
        and re.search(r"\bfully open\b", text)
        and (re.search(r"\bsteady\b", text) or local_rate)
    )
    if electric == stream:
        return ()
    return tuple(SteadyBalance(*row) for row in rate_roles(text, catalog, aliases, columns, electric))


def rate_roles(text, catalog, aliases, columns, electric):
    """Resolve the requested rates and their printed operands, independently of direction."""
    if electric:
        roles = [VOLTAGE, CURRENT, TIME]
        rules = (
            (
                "W",
                r"(?:electrical_)?(?:input_)?power",
                r"\bpower\b",
                "check energy transfer per second at the DC terminals",
            ),
            (
                "J",
                r"(?:electrical_|input_)?energy(?:_consumed|_used)?",
                r"\benergy\b",
                "check electric potential times transferred charge",
            ),
        )
    else:
        roles = [WIDTH, HEIGHT, SPEED, DENSITY]
        rules = (
            (
                "m3/s",
                r"(?:(?:volume|volumetric)_)?flow(?:_rate)?",
                r"\b(?:volumetric|volume) (?:and mass )?flow\b",
                "check the volume crossing the clear section per second",
            ),
            (
                "kg/s",
                r"mass(?:_flow(?:_rate)?)?",
                r"\bmass flow\b",
                "check the mass crossing the clear section per second",
            ),
        )
    hits = []
    for j, (base, target, request, caption) in enumerate(rules):
        if not re.search(request, text) or (base == "kg/s" and not DENSE.search(text)):
            continue
        outputs = [
            key
            for key, (name, u) in columns.items()
            if re.fullmatch(target, normal(name)) and unit(u)[2] == base
        ]
        if len(outputs) != 1:
            continue
        factors = []
        for role, expected in roles[: len(roles) - 1 + j]:
            # Disallow disambiguating repeated roles by a suffix invented by
            # the symbolic table helper, even if only the first unit matches.
            matches = [
                (name, k)
                for name, k in aliases.items()
                if re.fullmatch(r"(?:" + role + r")(?:_\d+)?", normal(name))
            ]
            if len(matches) != 1:
                break
            ((name, k),) = matches
            item = catalog[k]
            if (
                not re.fullmatch(role, normal(name))
                or unit(item["unit"])[2] != expected
                or number(item["value"]) <= 0
                or not printed(item, role, text)
                or duplicate(catalog, aliases, k, role)
            ):
                break
            factors.append((name, k))
        else:
            if len(set(k for _, k in factors)) == len(factors):
                hits.append((outputs[0], caption, tuple(factors), base))
    return tuple(hits)
