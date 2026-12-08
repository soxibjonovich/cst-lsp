"""Small cursor conversions: f-string ↔ .format(), dict() ↔ {}, invert if, guard clause."""

from __future__ import annotations

import keyword
import string

import libcst as cst
from libcst.metadata import CodeRange
from lsprotocol import types as lsp

from . import _tree
from .base import BaseCstLspCodeAction


class _Replace(cst.CSTTransformer):
    def __init__(self, target: cst.CSTNode, replacement):
        self.target, self.replacement = target, replacement

    def on_leave(self, original_node, updated_node):
        updated_node = super().on_leave(original_node, updated_node)
        return self.replacement if original_node is self.target else updated_node


class _CursorAction(BaseCstLspCodeAction):
    """Finds the innermost node of `targets` under the cursor and swaps it for
    whatever `convert` returns (None = not applicable)."""

    kind = lsp.CodeActionKind.RefactorRewrite
    targets: tuple[type, ...]

    def is_valid(self, source, module, code_range: CodeRange) -> bool:
        return True

    def refactor(self, module: cst.Module, code_range: CodeRange) -> str | None:
        wrapper = _tree.wrap(module)
        for node in _tree.all_at(wrapper, code_range, self.targets):
            replacement = self.convert(wrapper, node, code_range)
            if replacement is not None:
                return wrapper.module.visit(_Replace(node, replacement)).code
        return None

    def convert(self, wrapper, node, code_range):
        raise NotImplementedError


# --- f-string ↔ .format() ---------------------------------------------------


class FStringToFormat(_CursorAction):
    name = "Convert f-string to .format()"
    targets = (cst.FormattedString,)

    def convert(self, wrapper, node: cst.FormattedString, code_range):
        template, args = [], []
        for part in node.parts:
            if isinstance(part, cst.FormattedStringText):
                template.append(part.value)
                continue
            if part.equal is not None:
                return None  # f"{x=}" has no .format() spelling
            field = "{"
            if part.conversion:
                field += "!" + part.conversion
            if part.format_spec:
                spec = []
                for piece in part.format_spec:
                    if not isinstance(piece, cst.FormattedStringText):
                        return None  # nested {width} in the spec
                    spec.append(piece.value)
                field += ":" + "".join(spec)
            template.append(field + "}")
            args.append(cst.Arg(part.expression.with_changes(lpar=[], rpar=[])))
        prefix = node.prefix.replace("f", "").replace("F", "")
        quote = node.start[len(node.prefix) :]
        literal = cst.SimpleString(f"{prefix}{quote}{''.join(template)}{node.end}")
        call = cst.Call(
            func=cst.Attribute(literal, cst.Name("format")), args=_commas(args)
        )
        return call.with_changes(lpar=node.lpar, rpar=node.rpar)


def _commas(args: list[cst.Arg]) -> list[cst.Arg]:
    comma = cst.Comma(whitespace_after=cst.SimpleWhitespace(" "))
    return [a.with_changes(comma=comma) for a in args[:-1]] + args[-1:]


class FormatToFString(_CursorAction):
    name = "Convert .format() to f-string"
    targets = (cst.Call,)

    def convert(self, wrapper, node: cst.Call, code_range):
        func = node.func
        if not (
            isinstance(func, cst.Attribute)
            and func.attr.value == "format"
            and isinstance(func.value, cst.SimpleString)
        ):
            return None
        literal = func.value
        if "b" in literal.prefix.lower():
            return None
        quote = literal.quote
        body = literal.value[len(literal.prefix) + len(quote) : -len(quote)]

        positional, named = [], {}
        for arg in node.args:
            if arg.star:
                return None
            code = wrapper.module.code_for_node(arg.value).strip()
            if "\\" in code or "\n" in code or quote[0] in code:
                return None  # not allowed inside an f-string before 3.12
            if arg.keyword is None:
                positional.append((arg.value, code))
            else:
                named[arg.keyword.value] = (arg.value, code)

        out, auto, used = [], 0, []
        try:
            fields = list(string.Formatter().parse(body))
        except ValueError:
            return None
        for text, field, spec, conversion in fields:
            out.append(text.replace("{", "{{").replace("}", "}}"))
            if field is None:
                continue
            if field == "":
                key, auto = auto, auto + 1
            elif field.isdigit():
                key = int(field)
            elif field.isidentifier():
                key = field
            else:
                return None  # {0.attr} / {x[0]}
            source = positional if isinstance(key, int) else None
            if source is not None:
                if key >= len(source):
                    return None
                expr, code = source[key]
            elif key in named:
                expr, code = named[key]
            else:
                return None
            used.append((key, expr))
            if "{" in spec:
                return None
            if not isinstance(
                expr, (cst.Name, cst.Attribute, cst.BaseNumber, cst.BaseString)
            ):
                code = f"({code})" if code.startswith("{") else code
            out.append(
                "{"
                + code
                + (f"!{conversion}" if conversion else "")
                + (f":{spec}" if spec else "")
                + "}"
            )

        keys = [k for k, _ in used]
        all_keys = list(range(len(positional))) + list(named)
        if sorted(map(str, set(keys))) != sorted(map(str, all_keys)):
            return None  # an argument is unused: dropping it could drop a side effect
        repeated = {k for k in keys if keys.count(k) > 1}
        for k, expr in used:
            if k in repeated and not isinstance(
                expr, (cst.Name, cst.Attribute, cst.BaseNumber)
            ):
                return None  # would evaluate a call twice
        text = f"f{func.value.prefix}{quote}{''.join(out)}{quote}"
        result = cst.parse_expression(text)
        return result.with_changes(lpar=node.lpar, rpar=node.rpar)


# --- dict() ↔ {} ------------------------------------------------------------


class DictCallToLiteral(_CursorAction):
    name = "Convert dict() to {}"
    targets = (cst.Call,)

    def convert(self, wrapper, node: cst.Call, code_range):
        if not (isinstance(node.func, cst.Name) and node.func.value == "dict"):
            return None
        if any(a.star or a.keyword is None for a in node.args):
            return None
        scope = _tree.scopes(wrapper).get(node.func)
        if scope is not None and scope.assignments["dict"]:
            return None  # `dict` is shadowed here
        elements = [
            cst.DictElement(cst.SimpleString(f'"{a.keyword.value}"'), a.value)
            for a in node.args
        ]
        comma = cst.Comma(whitespace_after=cst.SimpleWhitespace(" "))
        elements = [e.with_changes(comma=comma) for e in elements[:-1]] + elements[-1:]
        return cst.Dict(elements, lpar=node.lpar, rpar=node.rpar)


class DictLiteralToCall(_CursorAction):
    name = "Convert {} to dict()"
    targets = (cst.Dict,)

    def convert(self, wrapper, node: cst.Dict, code_range):
        args = []
        for element in node.elements:
            if not isinstance(element, cst.DictElement) or not isinstance(
                element.key, cst.SimpleString
            ):
                return None
            key = element.key.evaluated_value
            if (
                not isinstance(key, str)
                or not key.isidentifier()
                or keyword.iskeyword(key)
            ):
                return None
            args.append(
                cst.Arg(
                    element.value,
                    keyword=cst.Name(key),
                    equal=cst.AssignEqual(
                        cst.SimpleWhitespace(""), cst.SimpleWhitespace("")
                    ),
                )
            )
        if len({a.keyword.value for a in args}) != len(args):
            return None  # duplicate keys
        scope = _tree.scopes(wrapper).get(node)
        if scope is not None and scope.assignments["dict"]:
            return None
        return cst.Call(cst.Name("dict"), _commas(args), lpar=node.lpar, rpar=node.rpar)


# --- if ---------------------------------------------------------------------


def _on_if_header(wrapper, node: cst.If, code_range: CodeRange) -> bool:
    """The cursor is on the `if …:` line itself, not somewhere in its body."""
    return (
        _tree.positions(wrapper)[node.test].start.line
        <= code_range.start.line
        <= _tree.positions(wrapper)[node.test].end.line
    )


class InvertIf(_CursorAction):
    name = "Invert if"
    targets = (cst.If,)

    def convert(self, wrapper, node: cst.If, code_range):
        if not _on_if_header(wrapper, node, code_range):
            return None
        if not isinstance(node.orelse, cst.Else):
            return None  # no else, or an elif chain
        if not isinstance(node.body, cst.IndentedBlock) or not isinstance(
            node.orelse.body, cst.IndentedBlock
        ):
            return None
        if isinstance(_tree.parents(wrapper).get(node), cst.If):
            return None  # this is an elif
        return node.with_changes(
            test=_tree.negate(node.test),
            body=node.orelse.body,
            orelse=node.orelse.with_changes(body=node.body),
        )


class IfToGuardClause(_CursorAction):
    name = "Convert if to guard clause"
    targets = (cst.If,)

    def convert(self, wrapper, node: cst.If, code_range):
        if not _on_if_header(wrapper, node, code_range) or node.orelse is not None:
            return None
        if not isinstance(node.body, cst.IndentedBlock):
            return None
        parent_of = _tree.parents(wrapper)
        block = parent_of.get(node)
        owner = parent_of.get(block)
        if not isinstance(block, cst.IndentedBlock) or block.body[-1] is not node:
            return None  # only the last statement can become "exit early, then go on"
        if isinstance(owner, cst.FunctionDef):
            exit_stmt = cst.Return()
        elif isinstance(owner, (cst.For, cst.While)):
            exit_stmt = cst.Continue()
        else:
            return None
        guard = cst.If(
            test=_tree.negate(node.test),
            body=cst.IndentedBlock([cst.SimpleStatementLine([exit_stmt])]),
            leading_lines=node.leading_lines,
        )
        return cst.FlattenSentinel([guard, *node.body.body])
