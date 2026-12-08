"""Extract Variable / Extract Constant: select an expression, get a name for it.

LSP code actions cannot ask for a name, so one is guessed from the expression
(made unique in the file); rename it afterwards with the language server.
"""

from __future__ import annotations

import ast
import re

import libcst as cst
from libcst.metadata import CodeRange, ExpressionContext, ExpressionContextProvider
from lsprotocol import types as lsp

from . import _tree
from .base import BaseCstLspCodeAction


class _Rewrite(cst.CSTTransformer):
    """Replace one expression and insert statements before one statement
    (or after the module's leading docstring/imports when `before` is None)."""

    def __init__(
        self,
        target: cst.BaseExpression,
        replacement: cst.BaseExpression,
        before: cst.BaseStatement | None,
        new: list[cst.BaseStatement],
    ):
        self.target, self.replacement = target, replacement
        self.before, self.new = before, new

    def on_leave(self, original_node, updated_node):
        updated_node = super().on_leave(original_node, updated_node)
        if original_node is self.target:
            return self.replacement.with_changes(
                lpar=updated_node.lpar, rpar=updated_node.rpar
            )
        return updated_node

    def _insert(self, original_body, updated_body) -> list:
        out = []
        for orig, upd in zip(original_body, updated_body):
            if orig is self.before:
                out.extend(self.new)
            out.append(upd)
        return out

    def leave_IndentedBlock(self, original_node, updated_node):
        return updated_node.with_changes(
            body=self._insert(original_node.body, updated_node.body)
        )

    def leave_Module(self, original_node, updated_node):
        if self.before is not None:
            return updated_node.with_changes(
                body=self._insert(original_node.body, updated_node.body)
            )
        at = _after_header(updated_node.body)
        body = list(updated_node.body)
        return updated_node.with_changes(body=[*body[:at], *self.new, *body[at:]])


def _is_header(stmt: cst.BaseStatement) -> bool:
    if not isinstance(stmt, cst.SimpleStatementLine):
        return False
    return all(
        isinstance(s, (cst.Import, cst.ImportFrom))
        or (isinstance(s, cst.Expr) and isinstance(s.value, cst.BaseString))
        for s in stmt.body
    )


def _after_header(body) -> int:
    at = 0
    while at < len(body) and _is_header(body[at]):
        at += 1
    return at


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _last_name(expr: cst.BaseExpression) -> str | None:
    if isinstance(expr, cst.Name):
        return expr.value
    if isinstance(expr, cst.Attribute):
        return expr.attr.value
    return None


_VERB = r"^(get|build|create|make|load|fetch|compute|calc|calculate|read|parse|find)_"


def suggest_variable(expr: cst.BaseExpression) -> str:
    if isinstance(expr, cst.Attribute):
        return expr.attr.value.lstrip("_") or "value"
    if isinstance(expr, cst.Call):
        callee = _last_name(expr.func)
        if callee:
            callee = re.sub(_VERB, "", callee.lstrip("_"))
            if callee and callee[0].isupper():
                return _snake(callee)
            if callee and callee not in dir(__import__("builtins")):
                return callee
        return "result"
    if isinstance(expr, cst.Subscript):
        return "item"
    if isinstance(expr, cst.BaseString):
        return "text"
    if isinstance(expr, (cst.Comparison, cst.BooleanOperation)):
        return "condition"
    return "value"


def suggest_constant(expr: cst.BaseExpression) -> str:
    if isinstance(expr, cst.SimpleString):
        text = str(expr.evaluated_value)
        words = re.findall(r"[A-Za-z0-9]+", text)
        if words and re.fullmatch(r"[A-Za-z][A-Za-z0-9_ .\-/]{0,29}", text):
            return "_".join(words).upper()
    return "CONSTANT"


def _unsafe_to_hoist(wrapper, expr, stmt) -> bool:
    """True when evaluating `expr` once, before `stmt`, could change behaviour."""
    context = wrapper.resolve(ExpressionContextProvider).get(expr)
    if context in (ExpressionContext.STORE, ExpressionContext.DEL):
        return True
    if isinstance(stmt, cst.While):
        return True
    if isinstance(_tree.parents(wrapper).get(expr), cst.Expr):
        return True  # the whole statement is the expression
    child = expr
    for parent in _tree.ancestors(wrapper, expr):
        if parent is stmt:
            return False
        if isinstance(
            parent,
            (cst.Lambda, cst.ListComp, cst.SetComp, cst.DictComp, cst.GeneratorExp),
        ):
            return True
        if isinstance(parent, cst.BooleanOperation) and child is parent.right:
            return True
        if isinstance(parent, cst.IfExp) and child is not parent.test:
            return True
        if isinstance(parent, (cst.If, cst.Else)) and parent is not stmt:
            return True  # inside an elif header: it may never run
        child = parent
    return True


class ExtractVariable(BaseCstLspCodeAction):
    name = "Extract Variable"
    kind = lsp.CodeActionKind.RefactorExtract

    def is_valid(self, source, module, code_range: CodeRange) -> bool:
        return not _tree.is_cursor(code_range)

    def refactor(self, module: cst.Module, code_range: CodeRange) -> str | None:
        wrapper = _tree.wrap(module)
        expr = _tree.selected_expression(wrapper, code_range)
        if expr is None or isinstance(expr, cst.Name):
            return None
        stmt = _tree.enclosing_statement(wrapper, expr)
        if stmt is None or _unsafe_to_hoist(wrapper, expr, stmt):
            return None
        name = _tree.unique_name(suggest_variable(expr), _tree.taken_names(wrapper))
        value = expr.with_changes(lpar=[], rpar=[]) if len(expr.lpar) == 1 else expr
        assign = cst.SimpleStatementLine(
            [cst.Assign([cst.AssignTarget(cst.Name(name))], value)]
        )
        return wrapper.module.visit(_Rewrite(expr, cst.Name(name), stmt, [assign])).code


LITERALS = (
    cst.SimpleString,
    cst.ConcatenatedString,
    cst.Integer,
    cst.Float,
    cst.Imaginary,
)


class ExtractConstant(BaseCstLspCodeAction):
    name = "Extract Constant"
    kind = lsp.CodeActionKind.RefactorExtract

    def is_valid(self, source, module, code_range: CodeRange) -> bool:
        return not _tree.is_cursor(code_range)

    def refactor(self, module: cst.Module, code_range: CodeRange) -> str | None:
        wrapper = _tree.wrap(module)
        expr = _tree.selected_expression(wrapper, code_range)
        literal = expr
        if isinstance(expr, cst.UnaryOperation) and isinstance(
            expr.operator, cst.Minus
        ):
            literal = expr.expression  # -1
        if not isinstance(literal, LITERALS):
            return None
        if isinstance(_tree.parents(wrapper).get(expr), cst.Expr):
            return None  # a docstring or bare literal line
        if isinstance(literal, cst.SimpleString) and "f" in literal.prefix.lower():
            return None
        try:
            ast.literal_eval(wrapper.module.code_for_node(expr).strip())
        except (ValueError, SyntaxError):
            return None  # e.g. an implicitly concatenated f-string
        name = _tree.unique_name(suggest_constant(literal), _tree.taken_names(wrapper))
        assign = cst.SimpleStatementLine(
            [
                cst.Assign(
                    [cst.AssignTarget(cst.Name(name))],
                    expr.with_changes(lpar=[], rpar=[]),
                )
            ]
        )
        return wrapper.module.visit(_Rewrite(expr, cst.Name(name), None, [assign])).code
