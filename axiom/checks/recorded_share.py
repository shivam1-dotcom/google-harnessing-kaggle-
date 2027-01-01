"""Independent conservation for a distribution with a recorded recipient count."""

from dataclasses import dataclass

from .allocation import Allocation, quantity_kind
from .arithmetic import literal


def label(key):
    return key.casefold().replace("_", " ")


@dataclass(frozen=True)
class RecordedShare:
    pool: str
    excluded: str
    recipient: str
    measure: str
    kind = "share"

    @property
    def formula(self):
        return "(stock - reserved) / recipients" if self.excluded else "stock / recipients"

    def accepts(self, unit):
        return quantity_kind(unit) == self.measure and self.measure is not None

    def labels(self):
        keys = {"stock": self.pool, "recipients": self.recipient + " count"}
        if self.excluded:
            keys["reserved"] = self.excluded
        return keys

    def basis(self):
        return {
            "printed_fields": self.labels(),
            "check": "Multiply one exact share by the recorded count and add back any reservation to recover the original total.",
        }

    def resolve(self, catalog, readings):
        aliases = {}
        labels = self.labels()
        if len(catalog) != len(labels):
            raise ValueError("additional or missing allocation quantities")
        for alias, key in labels.items():
            (found,) = (
                k
                for k, item in catalog.items()
                if not item["match"] and label(item["field"]) == label(key)
            )
            # Never attach a reduction by order or by unit alone. Require all
            # printed occurrences to agree, including older source issues.
            locations = readings[found]["sources"]
            if not locations or not all(
                not loc.get("match") and label(loc["field"]) == label(key) for loc in locations
            ):
                raise ValueError("different allocation labels")
            aliases[alias] = found
        if len(set(aliases.values())) != len(labels):
            raise ValueError("one quantity cannot fill multiple allocation roles")
        return aliases

    def confirms(self, fields, unit, answer):
        roles = self.labels()
        if (
            fields.keys() != roles.keys()
            or len(set(map(label, roles.values()))) != len(roles)
            or not all(
                label(fields[k]["field"]) == label(v) and not fields[k]["match"]
                for k, v in roles.items()
            )
        ):
            return False
        count = fields["recipients"]
        amount = literal(count["value"])
        if count["unit"] != "1" or amount.denominator != 1:
            return False
        balance = Allocation(
            ("stock",), ("reserved",) if self.excluded else (), amount.numerator, self.measure
        )
        return balance.confirms({k: v for k, v in fields.items() if k != "recipients"}, unit, answer)
