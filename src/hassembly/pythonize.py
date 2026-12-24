"""Jinja expressions back to Python ones, for the importer."""

from __future__ import annotations

import keyword
from collections.abc import Callable
from typing import Any

from jinja2 import nodes

from . import expressions as ex
from .entities import ENTITY_ID

# How tightly Python binds each construct.
_COMPARE, _OR, _AND, _ADD, _MULTIPLY, _UNARY, _POWER, _ATOM = range(8)
_COMPARISONS = {"eq": "==", "ne": "!=", "lt": "<", "lteq": "<=", "gt": ">", "gteq": ">="}
_ARITHMETIC = {nodes.Add: ("+", _ADD), nodes.Sub: ("-", _ADD), nodes.Mul: ("*", _MULTIPLY), nodes.Div: ("/", _MULTIPLY),
               nodes.FloorDiv: ("//", _MULTIPLY), nodes.Mod: ("%", _MULTIPLY)}


class Untranslatable(Exception):
    """Keep this template as a string."""


class Pythonizer:
    """`entity` gives the constant for an entity id, `quote` writes a string literal."""

    def __init__(self, entity: Callable[[str], str], quote: Callable[[str], str]):
        self.entity, self.quote = entity, quote

    def parts(self, node: nodes.Node) -> list[str]:
        """The sides of a top-level `or`, or else `and`, to print on lines of their own."""
        kind = type(node)
        if kind not in (nodes.Or, nodes.And):
            return [self.code(node)]
        left = self.parts(node.left) if type(node.left) is kind else [self._at(node.left, _OR if kind is nodes.Or else _AND)]
        return [*left, self._at(node.right, _AND if kind is nodes.Or else _ADD)]

    def code(self, node: nodes.Node) -> str:
        return self._translate(node)[0]

    def _at(self, node: nodes.Node, level: int) -> str:
        code, own = self._translate(node)
        return code if own >= level else f"({code})"

    def _translate(self, node: nodes.Node) -> tuple[str, int]:
        kind = type(node)
        if kind in (nodes.Or, nodes.And):
            return (" | " if kind is nodes.Or else " & ").join(self.parts(node)), _OR if kind is nodes.Or else _AND
        if kind is nodes.Not:
            return f"~{self._base(node.node)}", _UNARY
        if kind is nodes.Neg:
            return f"-{self._at(node.node, _ATOM)}", _UNARY
        if kind is nodes.Compare and len(node.ops) == 1:
            return self._compare(node.expr, node.ops[0])
        if kind in _ARITHMETIC:
            sign, level = _ARITHMETIC[kind]
            return f"{self._at(node.left, level)} {sign} {self._at(node.right, level + 1)}", level
        if kind is nodes.Pow:
            return f"{self._at(node.left, _ATOM)} ** {self._at(node.right, _ATOM)}", _POWER
        if kind is nodes.CondExpr and node.expr2 is not None:
            return f"ex.if_({self.code(node.test)}, {self.code(node.expr1)}, {self.code(node.expr2)})", _ATOM
        if kind is nodes.Filter and node.node is not None:
            return self._filter(node), _ATOM
        if kind is nodes.Test:
            return f"{self._base(node.node)}.is_({self._arguments(node, node.name)})", _ATOM
        if kind is nodes.Call:
            return self._call(node), _ATOM
        if kind is nodes.Getattr:
            if keyword.iskeyword(node.attr) or hasattr(ex.Expr, node.attr):
                raise Untranslatable(node.attr)
            return f"{self._base(node.node)}.{node.attr}", _ATOM
        if kind is nodes.Getitem and not isinstance(node.arg, nodes.Slice):
            return f"{self._base(node.node)}[{self.code(node.arg)}]", _ATOM
        if kind is nodes.Name:
            return f"ex.{node.name}" if node.name in ex.VARIABLES else f"ex.var({self.quote(node.name)})", _ATOM
        if kind is nodes.Const:
            return self.quote(node.value) if isinstance(node.value, str) else repr(node.value), _ATOM
        if kind is nodes.List:
            return f"[{', '.join(map(self.code, node.items))}]", _ATOM
        if kind is nodes.Dict:
            return f"{{{', '.join(f'{self.code(p.key)}: {self.code(p.value)}' for p in node.items)}}}", _ATOM
        raise Untranslatable(kind.__name__)

    def _base(self, node: nodes.Node) -> str:
        """Something to take an attribute or filter of, so a plain value needs to become an expression first."""
        if isinstance(node, nodes.Literal):
            return f"ex.literal({self.code(node)})"
        return self._at(node, _ATOM)

    def _compare(self, left: nodes.Node, operand: nodes.Operand) -> tuple[str, int]:
        if operand.op in _COMPARISONS:
            return f"{self._at(left, _OR)} {_COMPARISONS[operand.op]} {self._at(operand.expr, _OR)}", _COMPARE
        if isinstance(left, nodes.Const) and not isinstance(operand.expr, nodes.Literal) and operand.op == "in":
            return f"{self._base(operand.expr)}.contains({self.code(left)})", _ATOM
        options = operand.expr
        listed = isinstance(options, nodes.List) and (
            len(options.items) > 1 or (len(options.items) == 1 and isinstance(options.items[0], nodes.Const)))
        inside = ", ".join(map(self.code, options.items)) if listed else self.code(options)
        return f"{self._base(left)}.{'in_' if operand.op == 'in' else 'not_in'}({inside})", _ATOM

    def _filter(self, node: nodes.Filter) -> str:
        args, plain = node.args, not node.kwargs
        if node.name in ("float", "int") and plain and len(args) <= 1:
            return f"{self._base(node.node)}.as_{node.name}({', '.join(map(self.code, args))})"
        if node.name == "round" and plain and len(args) == 1 and isinstance(args[0], nodes.Const) and type(args[0].value) is int:
            digits = f", {args[0].value}" if args[0].value else ""
            return f"round({self.code(node.node)}{digits})"
        if node.name == "abs" and plain and not args:
            return f"abs({self.code(node.node)})"
        if node.name in ("min", "max") and plain and not args and isinstance(node.node, nodes.List) and len(node.node.items) > 1:
            return f"ex.{node.name}({', '.join(map(self.code, node.node.items))})"
        return f"{self._base(node.node)}.filter({self._arguments(node, node.name)})"

    def _call(self, node: nodes.Call) -> str:
        if not isinstance(node.node, nodes.Name):
            return f"{self._base(node.node)}({self._arguments(node)})"
        name, args = node.node.name, node.args
        entity = self._entity(args[0]) if args else None
        if entity and not node.kwargs:
            if name == "states" and len(args) == 1:
                return f"{entity}.state"
            if name == "state_attr" and len(args) == 2:
                return f"{entity}.attr({self.code(args[1])})"
        if name in ex.FUNCTIONS:
            return f"ex.{name}({self._arguments(node, first=entity)})"
        return f"ex.call({self._arguments(node, name, first=entity)})"

    def _entity(self, node: nodes.Node) -> str | None:
        if isinstance(node, nodes.Const) and isinstance(node.value, str) and ENTITY_ID.match(node.value):
            return self.entity(node.value)
        return None

    def _arguments(self, node: Any, *names: str, first: str | None = None) -> str:
        if node.dyn_args or node.dyn_kwargs:
            raise Untranslatable("* arguments")
        args = [self.code(a) for a in node.args or []]
        if first:
            args[0] = first
        return ", ".join([*map(self.quote, names), *args, *(f"{k.key}={self.code(k.value)}" for k in node.kwargs or [])])
