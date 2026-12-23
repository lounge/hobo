"""Sums worked out without the model, which gets them wrong (`Info.calculate`): Python's
arithmetic alone, read by `ast` and never run, with numbers kept to a size that answers at
once."""

from __future__ import annotations

import ast
import math
import operator
import re

from .base import ToolError

_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_EXAMPLE = "Use numbers with + - * / ** and brackets, for example 0.15 * 240."
# Every number on the way to an answer stays within this, so none is costly to work out
# (each fits in a few hundred bits) and none is too long to say.
LARGEST = 1e100
MOST_PLACES = 15  # what round() may round to, either side of the decimal point


def _round(value: float, places: float | None = None) -> float:
    if places is None:
        return round(value)
    # round(1, -10**9) would first work out 10 to the power of a billion.
    if not isinstance(places, int) or abs(places) > MOST_PLACES:
        raise ToolError(f"Round to a whole number of places, at most {MOST_PLACES}.")
    return round(value, places)


_FUNCTIONS = {"sqrt": math.sqrt, "round": _round, "abs": abs}


def _checked(value: float) -> float:
    """A number that can be said, or a refusal."""
    if isinstance(value, complex):  # (-8) ** (1/3)
        raise ToolError("That has no answer in ordinary numbers. For the root of a negative "
                        "number, take the root of the positive number and make it negative.")
    if isinstance(value, float) and math.isnan(value) or abs(value) > LARGEST:
        raise ToolError("The result is too large.", final=True)
    return value


def _value(node: ast.AST) -> float:
    """Work out one part of a sum. Anything but arithmetic is refused, not run."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return _checked(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left, right = _value(node.left), _value(node.right)
        # A power's size is known before it is worked out: its number of digits.
        if (isinstance(node.op, ast.Pow) and left
                and right * math.log10(abs(left)) > math.log10(LARGEST)):
            raise ToolError("That power is too large to work out.", final=True)
        return _checked(_OPERATORS[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
        return _checked(_OPERATORS[type(node.op)](_value(node.operand)))
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS and not node.keywords):
        return _checked(_FUNCTIONS[node.func.id](*(_value(a) for a in node.args)))
    raise ToolError(f"Not a sum that can be worked out. {_EXAMPLE}")


def _as_python(expression: str) -> str:
    """The ways a sum gets written that are not Python's."""
    s = expression.replace("×", "*").replace("÷", "/").replace("^", "**").replace("−", "-")
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)  # 1,000
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\b", r"(\1/100)*", s, flags=re.IGNORECASE)  # 15% of 240
    return re.sub(r"(\d+(?:\.\d+)?)\s*%(?!\s*[\d(])", r"(\1/100)", s)  # a percentage at the end


def work_out(expression: str) -> str:
    if len(expression) > 200:
        raise ToolError("That is too long to work out.", final=True)
    try:
        value = _value(ast.parse(_as_python(expression).strip(), mode="eval").body)
    except ToolError:
        raise
    except ZeroDivisionError:
        raise ToolError("That divides by zero.", final=True) from None
    except OverflowError:
        raise ToolError("The result is too large.", final=True) from None
    except Exception:  # noqa: BLE001 - a syntax error, sqrt(-1), too deep: all the same here
        raise ToolError(f"Not a sum that can be worked out. {_EXAMPLE}") from None
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        value = int(value)
    if isinstance(value, float):
        tiny_or_huge = abs(value) >= 1e15 or 0 < abs(value) < 1e-6
        return f"{value:.6g}" if tiny_or_huge else f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)
