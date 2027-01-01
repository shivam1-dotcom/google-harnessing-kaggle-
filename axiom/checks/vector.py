"""Check a distance using inner products in the selected common frame."""

from dataclasses import dataclass
from fractions import Fraction

from ..evidence import exact_convert

SYMBOLS = {
    "displacement": {"m", "cm", "mm", "km", "ft", "in"},
    "force": {"N", "kN", "MN", "lbf", "kip"},
    "velocity": {"m/s", "km/h", "mm/s", "ft/s", "cm/s"},
    "acceleration": {"m/s2", "ft/s2", "mm/s2", "cm/s2"},
}


def axis_order(names):
    """Recognize a consistent X/Y/Z prefix or suffix on one coordinate tuple."""
    if not 2 <= len(names) <= 3 or not all(isinstance(k, str) and k for k in names):
        return ()
    labels = tuple(k.casefold() for k in names)
    for indices, stems in (
        (tuple(x[0] for x in labels), {x[1:] for x in labels}),
        (tuple(x[-1] for x in labels), {x[:-1] for x in labels}),
    ):
        if len(stems) == 1 and len(set(indices)) == len(indices) and set(indices) <= set("xyz"):
            return indices
    return ()


def measure(label):
    return next((k for k, choices in SYMBOLS.items() if label.replace("²", "2") in choices), "")


def fits_square(square, answer, places):
    """Prove membership in one display interval, including an even tie."""
    if square < 0 or answer < 0:
        return False
    if places is None:
        return answer**2 == square
    if type(places) is not int or not 0 <= places <= 9:
        return False
    n = answer * 10**places
    if n != int(n):
        return False
    half = Fraction(1, 2 * 10**places)
    lower = max(0, answer - half) ** 2
    upper = (answer + half) ** 2
    if n % 2:
        return lower < square < upper
    return lower <= square <= upper


@dataclass(frozen=True)
class Vector:
    first: tuple[str, ...]
    second: tuple[str, ...]
    role: str

    @property
    def names(self):
        return self.first + self.second

    @property
    def kind(self):
        return "distance" if self.second else "magnitude"

    @property
    def formula(self):
        components = self.first
        if self.second:
            components = tuple(
                f"({end} - {start})" for start, end in zip(self.first, self.second, strict=True)
            )
        return "sqrt(" + " + ".join(f"{term}**2" for term in components) + ")"

    def basis(self):
        if self.second:
            return "Pair the Cartesian coordinates in their given order in one frame. Check both squared lengths and their dot product."
        return "The named components are perpendicular in one frame. Check the magnitude against the sum of their squares."

    def accepts(self, unit):
        kind = measure(unit)
        return (
            bool(kind)
            and (not self.role or kind == self.role)
            and (not self.second or kind == "displacement")
        )

    def aligned(self):
        """Do not silently repair conflicting axis names by permuting one point."""
        first, second = axis_order(self.first), axis_order(self.second)
        return not first or not second or first == second

    def confirms(self, fields, unit, answer, places=None):
        if (
            len(self.first) not in {2, 3}
            or self.second
            and len(self.second) != len(self.first)
            or set(self.names) != fields.keys()
            or not self.aligned()
            or len(set(k.casefold() for k in self.names)) != len(self.names)
            or not self.accepts(unit)
            or any(measure(item["unit"]) != measure(unit) for item in fields.values())
        ):
            return False
        frames = {v.get("frame", "") for v in fields.values()}
        files = {p for v in fields.values() for p in v["files"]}
        if len(frames) != 1 or not files or (len(files) > 1 and "" in frames):
            return False
        values = {
            key: exact_convert(value["value"], value["unit"], unit) for key, value in fields.items()
        }
        # The forward expression subtracts each pair before squaring.
        # Rebuild from the original magnitudes using ||a||² + ||b||² − 2 a·b.
        squared = sum(v * v for v in values.values())
        if self.second:
            squared -= 2 * sum(
                values[a] * values[b] for a, b in zip(self.first, self.second, strict=True)
            )
        return fits_square(squared, answer, places)
