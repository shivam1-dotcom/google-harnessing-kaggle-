"""One vertical point load on a statically determinate simple span.

The primary roles need printed evidence. Both the original problem and the
probe cases must be checked on a physical span between the two supports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from ..evidence import exact_convert, exact_unit
from .ramps import normal
from .relations import BeamResult
from .statics import reduce_loads

_LOAD = re.compile(
    r"\b(?:one|a single|single|only one) (?:vertical )?downward (?:point|concentrated) (?:load|force)\b"
)
_BEAM = re.compile(r"\bsimply[- ]supported (?:horizontal )?beam\b")
_EXCLUDE = re.compile(
    r"\b(?:not|no|without|never|unless|if|except|instead|ignore|neglect|disregard|exclude|"
    r"non|assume away|rather than|omit\w*|remove\w*|lose|loss|lost|missing|absent|"
    r"shouldn['’]t|don['’]t|doesn['’]t|isn['’]t|isnt|cannot|can['’]t|dont|"
    r"inclined|sloping|overhang\w*|"
    r"continuous|intermediate|hinge\w*|axial|uplift|horizontal force|couple\w*|moment\w*|"
    r"line load|uniform|distributed|udl|eccentric\w*|weight|additional|second|two loads|"
    r"factored|factor|combine\w*|fixed|cantilever\w*|multi[- ]?span|moving|dynam\w*|"
    r"signed|negative|settlement\w*|spring\w*|reverse\w*|outside|support movement|"
    r"inclination|incline|partial\w*|impact|vibration\w*|midspan|centre|center|quarter|"
    r"coefficient|percent|plus|extra|another|other loads?|superimposed|dead loads?|"
    r"and (?:an? )?(?:upward|downward|vertical|applied|external) forces?|or|"
    r"divided|multiple|half|notional|rotat\w*|point loads|steel weight|mass\w*|gravity|"
    r"bias|torque|thrust|preload\w*|wind|seism\w*|cable\w*|lateral|switch|"
    r"swap\w*|reference axis|subtract\w*|counter\w*|maximum|minimum|envelope|"
    r"left[- ]hand datum|right[- ]hand datum)\b|"
    r"\d\s*(?:m|mm|cm|in|ft|n|kn|mn|kip\w*|lb\w*|kg\w*|kilos?|tons?)\b|[%+]"
)
_ROLES = {
    "span": ("m", r"span|span_length|support_spacing|distance_between_supports"),
    "load": ("N", r"point_load|concentrated_force|concentrated_load|downward_force|load|point_force"),
    "left": (
        "m",
        r"(?:offset|distance|load_distance|load_offset|distance_to_load)_from_left(?:_support)?",
    ),
    "right": (
        "m",
        r"(?:offset|distance|load_distance|load_offset|distance_to_load)_from_right(?:_support)?",
    ),
}
_ATTRIBUTE = {"field", "parameter", "attribute", "measure", "property", "dimension"}
_TARGET = re.compile(r"(?P<side>left|right)(?:_support)?(?:_reaction)?|reaction_(?P<after>left|right)")


def role_of(name):
    return next((k for k, (_, pattern) in _ROLES.items() if re.fullmatch(pattern, normal(name))), None)


def inputs(catalog, aliases):
    """Bind all labels, including superseded issues, to the same three roles."""
    if len(aliases) != 3 or len(set(aliases.values())) != 3:
        return None
    roles = {}
    entities = set()
    for alias, key in aliases.items():
        item = catalog[key]
        found = set()
        sources = item.get("sources", [item])
        if not isinstance(sources, (list, tuple)) or not sources:
            return None
        for source in sources:
            if not isinstance(source, dict) or not isinstance(source.get("match", {}), dict):
                return None
            label = source.get("field")
            if not isinstance(label, str):
                return None
            marker = []
            attrs = []
            for k, v in source.get("match", {}).items():
                if not isinstance(k, str) or not isinstance(v, str):
                    return None
                if k.casefold() in _ATTRIBUTE:
                    attrs.append(v)
                else:
                    marker.append((k.casefold(), v))
            if attrs:
                if len(attrs) != 1 or normal(label) not in {
                    "reading",
                    "value",
                    "amount",
                    "measurement",
                }:
                    return None
                label = attrs[0]
            if header := re.fullmatch(r"(.+?)\s*(?:\[([a-zA-Z]+)\]|\(([a-zA-Z]+)\))", label.strip()):
                try:
                    if exact_unit(header[2] or header[3])[1] != exact_unit(item["unit"])[1]:
                        return None
                except ValueError:
                    return None
                label = header[1]
            found.add(role_of(label))
            entities.add(tuple(sorted(marker)))
        if len(found) != 1 or None in found or len(entities) > 1:
            return None
        (role,) = found
        if role in roles or exact_unit(item["unit"])[2] != _ROLES[role][0]:
            return None
        roles[role] = (alias, key)
    if not {"span", "load"} <= roles.keys():
        return None
    (origin,) = roles.keys() - {"span", "load"}
    return origin, (roles["span"], roles["load"], roles[origin])


def stated(instruction):
    if not isinstance(instruction, str) or len(instruction) > 6000:
        return False
    text = " ".join(instruction.casefold().split())
    if not _BEAM.search(text) or len(_LOAD.findall(text)) != 1:
        return False
    # The absence of a second line in a file cannot waive dead weight.
    text, count = re.subn(
        r"\b(?:ignore|neglect|disregard|exclude) (?:the )?(?:beam(?:'s)? |self[- ]?)weight\b|\bweightless\b",
        "",
        text,
    )
    if count != 1 or _EXCLUDE.search(text):
        return False
    remainder = _LOAD.sub("", text)
    # A file called loads.txt is a locator, not a second force.
    remainder = re.sub(r"\b(?:forces?|loads?)\.(?:txt|csv|tsv|xlsx|json|md)\b", "", remainder)
    remainder = re.sub(r"\bsupport forces?\b", "", remainder)
    if re.search(r"\b(?:forces?|loads?|loadings?|weights?)\b", remainder):
        return False
    if not re.search(r"\b(?:reaction\w*|support forces?)\b", text):
        return False
    return bool(re.search(r"\b(?:upward|magnitudes?)\b", text))


def magnitude(fact, unit):
    return exact_convert(fact.magnitude, fact.unit, unit)


@dataclass(frozen=True)
class PointReaction(BeamResult):
    origin: str = "left"

    def primary(self, facts):
        length, load, arm = (facts[k] for _, k in self.factors)
        return magnitude(length, "m"), magnitude(load, "N"), magnitude(arm, "m")

    def domain_error(self, facts):
        span, load, arm = self.primary(facts)
        if span <= 0 or load <= 0:
            return "A positive span and a positive downward load magnitude are required."
        if not 0 <= arm <= span:
            return "The measured distance must lie between the two supports."
        if self.component not in ("left", "right") or self.origin not in ("left", "right"):
            return "Name the supports for both the distance and the reaction."
        return ""

    def expected(self, facts):
        span, load, arm = self.primary(facts)
        zero = Fraction(0)
        actions = reduce_loads(
            a=zero,
            b=span,
            start=zero,
            end=zero,
            line_from=zero,
            line_to=zero,
            point=-load,
            at=arm if self.origin == "left" else span - arm,
        )
        left, right = actions.reactions()
        return left if self.component == "left" else right

    def assess(self, facts):
        seen = magnitude(facts[self.target], "N")
        expect = self.expected(facts)
        return seen == expect, seen, expect, "0"

    def candidate(self):
        span, load, arm = (k for _, k in self.factors)
        distance = f"({span}-{arm})" if self.origin == self.component else arm
        return f"{load}*{distance}/{span}"

    def variations(self, facts):
        length, force, distance = (k for _, k in self.factors)
        # Scaling the original arm misses a zero reading and can push a
        # legitimate near-end position off the beam. Choose interior stations.
        for what, changes in [
            ("load magnitude", {force: Fraction(31, 30)}),
            ("support spacing", {length: Fraction(29, 28)}),
        ]:
            variant = dict(facts)
            for key, factor in changes.items():
                variant[key] = facts[key].with_exact(facts[key].magnitude * factor)
            yield "an independent change in " + what, variant
        span, _, _ = self.primary(facts)
        q = facts[distance]
        for station in (Fraction(1, 3), Fraction(3, 4)):
            variant = dict(facts)
            variant[distance] = q.with_exact(exact_convert(span * station, "m", q.unit))
            yield "a change in point load position", variant
        variant = dict(facts)
        variant[force] = facts[force].with_exact(facts[force].magnitude * Fraction(19, 20))
        variant[length] = facts[length].with_exact(facts[length].magnitude * Fraction(9, 8))
        variant[distance] = q.with_exact(exact_convert(span * Fraction(7, 8), "m", q.unit))
        yield "a joint change of force, span and position", variant


def bind_point(instruction, catalog, aliases, columns):
    if not stated(instruction) or not columns or not (roles := inputs(catalog, aliases)):
        return ()
    origin, factors = roles
    other = "left" if origin == "right" else "right"
    if re.search(
        r"\b(?:from|about|relative to|origin (?:at|is)|datum (?:at|is)|referenced to) "
        r"(?:(?:the|its) )?" + other + r"\b",
        " ".join(instruction.split()),
        re.I,
    ):
        return ()
    equations = []
    for target, (name, label) in columns.items():
        if not (m := _TARGET.fullmatch(normal(name))):
            continue
        if exact_unit(label)[2] != "N":
            continue
        side = m["side"] or m["after"]
        caption = (
            f"balance a single point load measured from the {origin} support for the {side} reaction"
        )
        equations.append(PointReaction(target, caption, factors, "N", component=side, origin=origin))
    return tuple(equations)
