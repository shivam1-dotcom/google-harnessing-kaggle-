"""Falsify coincidental agreement of independently proposed equations.

Artificial readings here are probes only. They never enter the evidence
graph or a reported value. Agreement on a finite set cannot prove identity,
and two proposals by the same model are not independent physical evidence.
"""

from fractions import Fraction

from .arithmetic import evaluate_terms, literal


def supports(first, second):
    """Require a response to each operand on two different backgrounds.

    Compare exact pre-display results. A coincidentally correct zero, a factor
    cancelled on both sides or an inadmissible probe cannot establish support.
    """
    a, b = first.spec, second.spec
    if (
        a.unit != b.unit
        or first.fields != second.fields
        or first.versions != second.versions
        or first.expected != second.expected
        or not 2 <= len(first.fields) <= 8
    ):
        return False
    try:
        original = {k: (literal(v["value"]), v["unit"]) for k, v in sorted(first.fields.items())}

        def compare(values):
            x = evaluate_terms(a.formula, values, a.unit, limit=128)
            y = evaluate_terms(b.formula, values, b.unit, limit=128)
            if x != y:
                raise ValueError("proposed equations disagree")
            return x

        actual = compare(original)
        if any(offer.project.facts["result"].magnitude != actual for offer in (first, second)):
            return False
        for step in (1, 2):
            sample = {}
            for pos, (name, (value, unit)) in enumerate(original.items(), 1):
                # Keep signs and approximate scale for nonzero observations.
                change = Fraction(37 + pos * step, 37)
                sample[name] = (value * change if value else change - 1, unit)
            common = compare(sample)
            for name, (value, unit) in sample.items():
                changed = {**sample, name: (value * Fraction(13 + step, 13), unit)}
                if common == compare(changed):
                    return False
        return True
    except (ArithmeticError, KeyError, ValueError, TypeError):
        return False
