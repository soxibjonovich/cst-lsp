"""Inline Variable: cursor on a variable assigned once; its uses get the value.

Refuses (offers nothing) whenever inlining could change behaviour: several
assignments, a conditional assignment, a name in the value reassigned before a
use, or a call duplicated / moved into a loop, lambda or nested function.
"""

from __future__ import annotations

import libcst as cst
from libcst.metadata import (
    Assignment,
    ClassScope,
    CodeRange,
    ExpressionContext,
    ExpressionContextProvider,
)
from lsprotocol import types as lsp

from . import _tree
from .base import BaseCstLspCodeAction

_REPEATS = (
    cst.For,
    cst.While,
    cst.FunctionDef,
    cst.Lambda,
    cst.ListComp,
    cst.SetComp,
    cst.DictComp,
    cst.GeneratorExp,
)
_NO_PARENS_PARENTS = (
    cst.Arg,
    cst.Return,
    cst.Assign,
    cst.AnnAssign,
    cst.Expr,
    cst.Element,
    cst.DictElement,
    cst.Index,
)


def _has_effects(value: cst.BaseExpression) -> bool:
    found = False

    class Finder(cst.CSTVisitor):
        def on_visit(self, node):
            nonlocal found
            if isinstance(node, (cst.Call, cst.Await, cst.Yield, cst.NamedExpr)):
                found = True
            return not found

    value.visit(Finder())
    return found


def _loaded_names(value: cst.BaseExpression) -> set[str]:
    names: set[str] = set()

    class Finder(cst.CSTVisitor):
        def visit_Name(self, node):
            names.add(node.value)

        def visit_Attribute(self, node):
            node.value.visit(self)
            return False  # `.attr` is not a variable

    value.visit(Finder())
    return names


class _Inline(cst.CSTTransformer):
    def __init__(self, statement, small, uses, value):
        self.statement, self.small = statement, small
        self.uses, self.value = uses, value

    def on_leave(self, original_node, updated_node):
        updated_node = super().on_leave(original_node, updated_node)
        if original_node in self.uses:
            return self.uses[original_node]
        if original_node is self.statement:
            rest = [
                s
                for o, s in zip(original_node.body, updated_node.body)
                if o is not self.small
            ]
            if not rest:
                return cst.RemoveFromParent()
            rest[-1] = rest[-1].with_changes(semicolon=cst.MaybeSentinel.DEFAULT)
            return updated_node.with_changes(body=rest)
        return updated_node


class InlineVariable(BaseCstLspCodeAction):
    name = "Inline Variable"
    kind = lsp.CodeActionKind.RefactorInline

    def is_valid(self, source, module, code_range: CodeRange) -> bool:
        return True

    def refactor(self, module: cst.Module, code_range: CodeRange) -> str | None:
        wrapper = _tree.wrap(module)
        name_node = _tree.innermost_at(wrapper, code_range, (cst.Name,))
        if name_node is None:
            return None
        assignment = self._assignment(wrapper, name_node)
        if assignment is None or isinstance(assignment.scope, ClassScope):
            return None
        if len(assignment.scope.assignments[assignment.name]) != 1:
            return None

        target = assignment.node
        parent_of = _tree.parents(wrapper)
        assign_target = parent_of.get(target)
        small = (
            parent_of.get(assign_target)
            if isinstance(assign_target, cst.AssignTarget)
            else assign_target
        )
        if isinstance(small, cst.Assign):
            if len(small.targets) != 1 or small.targets[0].target is not target:
                return None
        elif not (
            isinstance(small, cst.AnnAssign) and small.target is target and small.value
        ):
            return None
        value = small.value
        statement = parent_of.get(small)
        if not isinstance(statement, cst.SimpleStatementLine):
            return None
        block = parent_of.get(statement)

        uses = [r.node for r in assignment.references]
        if not uses:
            return None
        contexts = wrapper.resolve(ExpressionContextProvider)
        pos = _tree.positions(wrapper)
        assign_end = pos[statement].end
        statement_ancestors = set(_tree.ancestors(wrapper, statement))
        effects = _has_effects(value)
        if effects and len(uses) > 1:
            return None
        for use in uses:
            if (
                not isinstance(use, cst.Name)
                or contexts.get(use) != ExpressionContext.LOAD
            ):
                return None
            if (pos[use].start.line, pos[use].start.column) < (
                assign_end.line,
                assign_end.column,
            ):
                return None
            use_ancestors = list(_tree.ancestors(wrapper, use))
            if block not in use_ancestors:
                return None  # assigned in a branch the use might not follow
            if effects:
                for p in use_ancestors:
                    if p in statement_ancestors:
                        break
                    if isinstance(p, _REPEATS):
                        return None
            if any(isinstance(p, cst.FormattedString) for p in use_ancestors) and any(
                isinstance(n, cst.BaseString) for n in _walk(value)
            ):
                return None
        last_use = max((pos[u].start.line, pos[u].start.column) for u in uses)
        if self._value_changes(assignment, value, pos, pos[statement].start, last_use):
            return None

        clean = value.with_changes(lpar=[], rpar=[]) if len(value.lpar) == 1 else value
        replacements = {
            use: clean
            if isinstance(parent_of.get(use), _NO_PARENS_PARENTS)
            else _tree.parenthesize(clean)
            for use in uses
        }
        return wrapper.module.visit(_Inline(statement, small, replacements, value)).code

    @staticmethod
    def _assignment(wrapper, name_node: cst.Name) -> Assignment | None:
        scope = _tree.scopes(wrapper).get(name_node)
        if scope is None:
            return None
        for assignment in scope.assignments[name_node.value]:
            if isinstance(assignment, Assignment) and assignment.node is name_node:
                return assignment
        for access in scope.accesses[name_node.value]:
            if access.node is name_node:
                found = [a for a in access.referents if isinstance(a, Assignment)]
                if len(found) == 1 and len(access.referents) == 1:
                    return found[0]
        return None

    @staticmethod
    def _value_changes(assignment, value, positions, start, last_use) -> bool:
        """A name the value reads is reassigned between the assignment and the
        last use (checked in the variable's own scope)."""
        scope = assignment.scope
        for name in _loaded_names(value):
            for other in scope.assignments[name]:
                node = getattr(other, "node", None)
                at = positions.get(node) if isinstance(node, cst.CSTNode) else None
                if at is None:
                    return True  # an import, builtin or unknown: be safe
                if (
                    (start.line, start.column)
                    < (at.start.line, at.start.column)
                    <= last_use
                ):
                    return True
        return False


def _walk(node: cst.CSTNode):
    yield node
    for child in node.children:
        yield from _walk(child)
