"""Rearrange an explicitly stated equation for one named unknown.

Only move operations with a single inverse. The independent reader checks
the *original* balance and tests for degeneracy at the actual measurements.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from .checks.arithmetic import balanced, literal
from .evidence import expression
from .scalar_syntax import _RESERVED, NAME

_SIDE = r"[A-Za-z0-9_ +*/().-]{1,160}"
_REQUEST = re.compile(
    rf"(?:solve for|find|calculate|determine|compute) (?P<name>{NAME}) "
    rf"(?:using|from|given|such that|in) (?:(?:the )?equation )?(?P<left>{_SIDE})=(?P<right>{_SIDE})",
    re.ASCII | re.I,
)


def _mentions(tree, name):
    return sum(isinstance(n, ast.Name) and n.id == name for n in ast.walk(tree))


def _isolate(name, source, tree, other):
    """Peel the outer operation first. Preserve decimal literals verbatim."""
    while not isinstance(tree, ast.Name):
        if isinstance(tree, ast.UnaryOp):
            if isinstance(tree.op, ast.USub):
                other = f"-({other})"
            tree = tree.operand
            continue
        if not isinstance(tree, ast.BinOp) or isinstance(tree.op, ast.Pow):
            raise ValueError("the unknown needs an invertible arithmetic path")
        on_left = bool(_mentions(tree.left, name))
        argument, fixed = (tree.left, tree.right) if on_left else (tree.right, tree.left)
        known = ast.get_source_segment(source, fixed)
        if not known:
            raise ValueError("missing original operand")
        match tree.op:
            case ast.Add():
                other = f"({other})-({known})"
            case ast.Mult():
                other = f"({other})/({known})"
            case ast.Sub():
                other = f"({other})+({known})" if on_left else f"({known})-({other})"
            case ast.Div():
                other = f"({other})*({known})" if on_left else f"({known})/({other})"
            case _:
                raise ValueError("unrecognized operation")
        tree = argument
    if tree.id != name:
        raise ValueError("unknown disappeared")
    return other


@dataclass(frozen=True)
class Equation:
    kind: str
    left: str
    right: str
    formula: str

    def accepts(self, unit):
        # Dimension checks require the actual measurements.
        return bool(unit)

    def basis(self):
        return {"solve_for": self.kind, "equation": f"{self.left} = {self.right}"}

    def confirms(self, fields, unit, answer):
        if any(n.casefold() == self.kind.casefold() for n in fields):
            return False
        values = {name: (literal(f["value"]), f["unit"]) for name, f in fields.items()}
        values[self.kind] = (answer, unit)
        return balanced(self.left, self.right, values, self.kind)


def equation(parts):
    if len(parts) != 3 or not (m := _REQUEST.fullmatch(parts[1])):
        return None
    name = m["name"]
    left, right = m["left"].strip(), m["right"].strip()
    lhs, a = expression(left)
    rhs, b = expression(right)
    names = set(a) | set(b)
    if (
        not 2 <= len(names) <= 9
        or name not in names
        or len(names) != len({x.lower() for x in names})
        or any(x.lower() in _RESERVED | {"sqrt"} for x in names)
        or _mentions(lhs, name) + _mentions(rhs, name) != 1
    ):
        return None
    path = (left, lhs, right) if name in a else (right, rhs, left)
    formula = _isolate(name, *path)
    if len(formula) > 200 or set(expression(formula)[1]) != names - {name}:
        return None
    return Equation(name, left, right, formula), parts[-1]
