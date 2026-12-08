"""Shared lookups for the cursor/selection based code actions."""

from __future__ import annotations

import builtins
import keyword
from collections.abc import Iterator, Sequence

import libcst as cst
from libcst.metadata import (
    CodePosition,
    CodeRange,
    ParentNodeProvider,
    PositionProvider,
    ScopeProvider,
)

# Zed asks for code actions on every cursor move, and the server runs every
# action against the same parsed module: build the metadata once per module.
_cache: tuple[cst.Module, cst.MetadataWrapper] | None = None


def wrap(module: cst.Module) -> cst.MetadataWrapper:
    global _cache
    if _cache is None or _cache[0] is not module:
        _cache = (module, cst.MetadataWrapper(module))
    return _cache[1]


def positions(wrapper: cst.MetadataWrapper):
    return wrapper.resolve(PositionProvider)


def parents(wrapper: cst.MetadataWrapper):
    return wrapper.resolve(ParentNodeProvider)


def scopes(wrapper: cst.MetadataWrapper):
    return wrapper.resolve(ScopeProvider)


def _before(a: CodePosition, b: CodePosition) -> bool:
    return (a.line, a.column) <= (b.line, b.column)


def contains(outer: CodeRange, inner: CodeRange) -> bool:
    return _before(outer.start, inner.start) and _before(inner.end, outer.end)


def is_cursor(code_range: CodeRange) -> bool:
    return code_range.start == code_range.end


def _text(lines: Sequence[str], start: CodePosition, end: CodePosition) -> str:
    if (start.line, start.column) >= (end.line, end.column):
        return ""
    if start.line == end.line:
        return lines[start.line - 1][start.column : end.column]
    middle = lines[start.line : end.line - 1]
    return "\n".join(
        [
            lines[start.line - 1][start.column :],
            *middle,
            lines[end.line - 1][: end.column],
        ]
    )


def selected_expression(
    wrapper: cst.MetadataWrapper, code_range: CodeRange
) -> cst.BaseExpression | None:
    """The outermost expression the selection covers exactly (ignoring
    surrounding whitespace), or None for a cursor or a partial selection."""
    if is_cursor(code_range):
        return None
    lines = wrapper.module.code.splitlines()
    best: tuple[cst.BaseExpression, CodeRange] | None = None
    for node, pos in positions(wrapper).items():
        if not isinstance(node, cst.BaseExpression) or not contains(code_range, pos):
            continue
        if _text(lines, code_range.start, pos.start).strip():
            continue
        if _text(lines, pos.end, code_range.end).strip():
            continue
        if best is None or contains(pos, best[1]):
            best = (node, pos)
    return best[0] if best else None


def innermost_at(
    wrapper: cst.MetadataWrapper, code_range: CodeRange, kinds: tuple[type, ...]
) -> cst.CSTNode | None:
    """Innermost node of one of `kinds` whose range holds the cursor/selection."""
    best: tuple[cst.CSTNode, CodeRange] | None = None
    for node, pos in positions(wrapper).items():
        if (
            isinstance(node, kinds)
            and contains(pos, code_range)
            and (best is None or contains(best[1], pos))
        ):
            best = (node, pos)
    return best[0] if best else None


def all_at(
    wrapper: cst.MetadataWrapper, code_range: CodeRange, kinds: tuple[type, ...]
) -> list[cst.CSTNode]:
    """Nodes of `kinds` holding the cursor/selection, innermost first."""
    found = [
        (node, pos)
        for node, pos in positions(wrapper).items()
        if isinstance(node, kinds) and contains(pos, code_range)
    ]
    # later start first; same start → shorter (inner) first
    found.sort(
        key=lambda np: (
            -np[1].start.line,
            -np[1].start.column,
            np[1].end.line,
            np[1].end.column,
        )
    )
    return [node for node, _ in found]


def ancestors(wrapper: cst.MetadataWrapper, node: cst.CSTNode) -> Iterator[cst.CSTNode]:
    parent_of = parents(wrapper)
    while node in parent_of:
        node = parent_of[node]
        yield node


def enclosing_statement(
    wrapper: cst.MetadataWrapper, node: cst.CSTNode
) -> cst.BaseStatement | None:
    """The statement that holds `node` and sits directly in a module/block body."""
    child = node
    for parent in ancestors(wrapper, node):
        if isinstance(parent, (cst.Module, cst.IndentedBlock)) and isinstance(
            child, cst.BaseStatement
        ):
            return child
        child = parent
    return None


def taken_names(wrapper: cst.MetadataWrapper) -> set[str]:
    """Every name assigned or read anywhere in the file: new names avoid all of
    them, which is stricter than needed but never shadows anything."""
    taken = set(keyword.kwlist) | set(dir(builtins))
    for scope in set(scopes(wrapper).values()):
        if scope is None:
            continue
        taken.update(a.name for a in scope.assignments)
        taken.update(
            a.node.value for a in scope.accesses if isinstance(a.node, cst.Name)
        )
    return taken


def unique_name(base: str, taken: set[str]) -> str:
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base}{n}"
    return name


ATOMIC = (
    cst.Name,
    cst.Attribute,
    cst.Call,
    cst.Subscript,
    cst.BaseNumber,
    cst.BaseString,
    cst.List,
    cst.Tuple,
    cst.Dict,
    cst.Set,
    cst.ListComp,
    cst.SetComp,
    cst.DictComp,
    cst.GeneratorExp,
    cst.Ellipsis,
)


def parenthesize(expr: cst.BaseExpression) -> cst.BaseExpression:
    """Wrap in parentheses unless the expression binds tighter than any operator."""
    if expr.lpar or (isinstance(expr, ATOMIC) and not isinstance(expr, cst.Tuple)):
        return expr
    return expr.with_changes(lpar=[cst.LeftParen()], rpar=[cst.RightParen()])


_INVERSE: dict[type, type] = {
    cst.Equal: cst.NotEqual,
    cst.NotEqual: cst.Equal,
    cst.LessThan: cst.GreaterThanEqual,
    cst.GreaterThanEqual: cst.LessThan,
    cst.GreaterThan: cst.LessThanEqual,
    cst.LessThanEqual: cst.GreaterThan,
    cst.In: cst.NotIn,
    cst.NotIn: cst.In,
    cst.Is: cst.IsNot,
    cst.IsNot: cst.Is,
}


def negate(test: cst.BaseExpression) -> cst.BaseExpression:
    """`not x` → `x`, `a == b` → `a != b`, anything else → `not (…)`."""
    if isinstance(test, cst.UnaryOperation) and isinstance(test.operator, cst.Not):
        return test.expression
    if (
        isinstance(test, cst.Comparison)
        and len(test.comparisons) == 1
        and not test.lpar
    ):
        target = test.comparisons[0]
        inverse = _INVERSE.get(type(target.operator))
        if inverse is not None:
            op = target.operator
            operator = inverse(
                whitespace_before=op.whitespace_before,
                whitespace_after=op.whitespace_after,
            )
            return test.with_changes(
                comparisons=[target.with_changes(operator=operator)]
            )
    return cst.UnaryOperation(operator=cst.Not(), expression=parenthesize(test))
