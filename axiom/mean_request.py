"""Read two complete primary observations for an explicitly named physical mean.

The task and printed quantity names choose an identity. Units can reject a
choice but cannot supply a relationship, a direction or a constant rate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .checks.mean import ROLES, MeanBalance
from .evidence import exact_convert, exact_unit
from .forms import extension, positive_inputs
from .primary_record import Reading, record
from .quantity_language import LEADING, SOURCE, clauses
from .reductions import destination_line, expand, requested_unit
from .requirements import destination
from .scalar_syntax import LITERAL

_ASK = re.compile(
    r"(?:find|determine|calculate|compute|what is) (?:the )?([a-z][a-z _-]{1,48})\??",
    re.I | re.ASCII,
)
_TIME = ("elapsed time", "duration", "time interval")
_MASS = ("mass", "total mass")
_VOLUME = ("volume", "total volume")
_SECTION = ("cross sectional area", "cross section", "section area")


def normalized(label):
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", label).lower()
    return re.sub(r"^mean ", "average ", re.sub("[-_ ]+", " ", words))


@dataclass(frozen=True)
class Definition:
    units: tuple[str, str, str]
    total: tuple[str, ...]
    extent: tuple[str, ...]
    mean: tuple[str, ...]

    def role(self, label):
        name = normalized(label)
        return next((r for r in ROLES if name in getattr(self, r)), None)

    def unit(self, role):
        return self.units[ROLES.index(role)]

    def compatible(self, role, unit):
        return exact_unit(unit)[2] == self.unit(role)


# The total is an integral over one stated extent. For inverse problems
# the record itself must identify a mean. A point reading cannot fill in.
DEFINITIONS = (
    Definition(
        ("m", "s", "m/s"),
        ("distance", "total distance", "distance traveled", "distance travelled"),
        _TIME,
        ("average speed",),
    ),
    Definition(("J", "s", "W"), ("energy", "total energy"), _TIME, ("average power",)),
    Definition(("A*s", "s", "A"), ("net charge", "charge transferred"), _TIME, ("average current",)),
    Definition(
        ("m3", "s", "m3/s"),
        _VOLUME,
        _TIME,
        ("average volumetric flow rate", "average volume flow rate"),
    ),
    Definition(("kg", "s", "kg/s"), _MASS, _TIME, ("average mass flow rate",)),
    Definition(("kg", "m3", "kg/m3"), _MASS, _VOLUME, ("average density", "average mass density")),
    Definition(
        ("kg", "m", "kg/m"),
        _MASS,
        ("length", "total length"),
        ("average linear mass density", "average mass per unit length"),
    ),
    Definition(
        ("kg", "m2", "kg/m2"),
        _MASS,
        ("area", "total area"),
        ("average areal mass density", "average mass per unit area"),
    ),
    Definition(
        ("N", "m2", "Pa"),
        ("normal force", "total normal force"),
        ("contact area",),
        ("average contact pressure",),
    ),
    Definition(
        ("N", "m2", "Pa"),
        ("tensile force", "axial tension", "axial tensile force"),
        _SECTION,
        ("average tensile stress",),
    ),
    Definition(
        ("W", "m2", "W/m2"),
        ("heat transfer rate", "total heat transfer rate"),
        ("area", "surface area"),
        ("average heat flux",),
    ),
    Definition(
        ("A", "m2", "A/m2"), ("current", "total current"), _SECTION, ("average current density",)
    ),
)


@dataclass(frozen=True)
class Mean:
    definition: Definition
    target: str
    missing: str
    sources: tuple[tuple[str, str, Reading], ...]

    @property
    def kind(self):
        return normalized(self.target).replace(" ", "_")

    @property
    def formula(self):
        return {
            "total": "mean * extent",
            "mean": "total / extent",
            "extent": "total / mean",
        }[self.missing]

    def basis(self):
        d = self.definition
        return f"{d.total[0]} = {d.mean[0]} × {d.extent[0]}. Use the complete extent."

    def resolve(self, catalog, readings):
        if len(catalog) != 2 or catalog.keys() != readings.keys():
            raise ValueError("expected two independent measurement fields")
        aliases = {}
        for role, path, reading in self.sources:
            (key,) = (k for k, v in catalog.items() if reading.matches(v, path))
            row = readings[key]
            if row["frame"] or row["sources"] != [dict(path=path, field=reading.label)]:
                raise ValueError("ambiguous primary location for a physical mean")
            catalog[key]["label"] = reading.label
            aliases[role] = key
        relation = MeanBalance(
            "result",
            self.basis(),
            tuple(sorted(aliases.items())),
            self.definition.unit(self.missing),
            missing=self.missing,
            units=self.definition.units,
        )
        return aliases, (relation,)

    def confirms(self, fields, unit, answer):
        d = self.definition
        if (
            fields.keys() != set(ROLES) - {self.missing}
            or d.role(self.target) != self.missing
            or not d.compatible(self.missing, unit)
        ):
            return False
        values = {self.missing: exact_convert(answer, unit, d.unit(self.missing))}
        for role, path, reading in self.sources:
            item = fields[role]
            if (
                item.get("label") != reading.label
                or not reading.matches(item, path)
                or d.role(reading.label) != role
            ):
                return False
            values[role] = reading.as_unit(d.unit(role))
        return (
            values["extent"] > 0
            and values["total"] >= 0
            and (self.missing != "extent" or values["mean"] > 0)
            and values["total"] / values["extent"] == values["mean"]
        )


@dataclass(frozen=True)
class MeanBrief:
    target: str
    output: str
    unit: str
    show_unit: bool
    places: int | None

    @classmethod
    def match(cls, c):
        if (
            len(c.outputs) != 1
            or not 1 <= len(c.sources) <= 2
            or c.no_file_writes
            or c.require_issue
            or c.excluded
            or c.held_outputs
            or len(c.instruction) > 900
            or any(extension(path) not in {".txt", ".md"} for path in c.sources)
            or not (
                positive_inputs(c)
                or (LEADING.match(c.instruction) and positive_inputs(c, direct=LEADING))
            )
        ):
            return None
        text = " ".join(c.instruction.split()).removesuffix(".")
        text = re.sub(r"\? (?=(?:write|save|store|record|put) )", ". ", text, flags=re.I)
        parts = expand(clauses(text))
        if (
            len(parts) != 3
            or not (first := SOURCE.fullmatch(parts[0]))
            or not (ask := _ASK.fullmatch(parts[1]))
        ):
            return None
        listed = re.split(r", and |, | and ", first["sources"], flags=re.I)
        if len(listed) != len(c.sources) or {destination(p, c.workdir) for p in listed} != c.sources:
            return None
        if not (out := destination_line(parts[2])) or not (unit := requested_unit(None, out)):
            return None
        label, style = out["label"].lower(), out["style"]
        if (
            label not in LITERAL | {"the result", "the value"}
            or (label in LITERAL) == bool(style)
            or not any((r := d.role(ask[1])) and d.compatible(r, unit) for d in DEFINITIONS)
        ):
            return None
        path = c.permit(out["file"])
        if (
            path not in c.outputs
            or c.outputs[path].strength != "hard"
            or extension(path) not in {".txt", ".md"}
        ):
            return None
        return cls(
            ask[1],
            path,
            unit,
            "unit" in (style or label).lower(),
            int(out["places"]) if out["places"] else None,
        )

    def bind(self, blocks):
        evidence = [(path, item) for path, raw in sorted(blocks.items()) for item in record(raw)]
        if len(evidence) != 2:
            raise ValueError("review extra or missing measurements")
        matches = []
        for d in DEFINITIONS:
            missing = d.role(self.target)
            if not missing or not d.compatible(missing, self.unit):
                continue
            fields = tuple((d.role(item.label), path, item) for path, item in evidence)
            if {role for role, _, _ in fields} != set(ROLES) - {missing}:
                continue
            if all(d.compatible(role, item.unit) for role, _, item in fields):
                matches.append(Mean(d, self.target, missing, fields))
        (bound,) = matches
        return bound
