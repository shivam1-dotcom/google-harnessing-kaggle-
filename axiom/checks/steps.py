"""Read each original equation again without the project evaluator or aliases."""

from io import StringIO
from tokenize import NAME, TokenError, generate_tokens

from ..evidence import Quantity
from .arithmetic import evaluate_terms, literal


def _spelling(formula, aliases):
    # Keep literal spellings, signs, powers and repeated operand positions.
    # Matching a set of names alone cannot tell which quantity was divided.
    if not isinstance(formula, str) or not 0 < len(formula) <= 512:
        raise ValueError("invalid expression")
    try:
        return tuple(
            (kind, aliases[word] if kind == NAME else word)
            for kind, word, *_ in generate_tokens(StringIO(formula).readline)
        )
    except (TokenError, SyntaxError) as exc:
        raise ValueError("incomplete expression") from exc


def check_steps(series, fields, project, unit, printed_name):
    if fields.keys() != set(series.sources) or not series.accepts(unit):
        raise ValueError("the original operands and requested units must agree")
    keys = {}
    for key, records in project.readings.items():
        names = {printed_name(r) for r in records}
        if len(names) != 1:
            raise ValueError("inconsistent measurement labels")
        name = names.pop()
        if name not in fields or name in keys or fields[name]["field"] != name:
            raise ValueError("ambiguous measurement")
        keys[name] = key
    if keys.keys() != fields.keys():
        raise ValueError("unobserved input")
    values = {k: (literal(row["value"]), row["unit"]) for k, row in fields.items()}
    for key, step in series.keyed():
        # Check the arrangement separately even when two operands are equal.
        expression = project.calcs[key]["expression"]
        if _spelling(step.formula, keys) != _spelling(expression, {k: k for k in keys.values()}):
            raise ValueError("step does not bind the original operands")
        target = step.unit or unit
        answer = evaluate_terms(
            step.formula, {name: values[name] for name in step.inputs}, target, limit=128
        )
        value = project.facts[key]
        if not isinstance(value, Quantity) or value.magnitude != answer or value.unit != target:
            raise ValueError("independent reading of an intermediate failed")
        values[step.name] = (answer, target)
        keys[step.name] = key
    return values[series.kind][0]
