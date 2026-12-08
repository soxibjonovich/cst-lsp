"""PyCharm-style postfix completion: `expr.print` → `print(expr)`.

Works on the current line's text, not the syntax tree: while typing, the file
usually does not parse (`r.pri` is fine, but `user.if` is a syntax error).
"""

from __future__ import annotations

import keyword
import re
from dataclasses import dataclass

_OPEN = {")": "(", "]": "[", "}": "{"}
_TYPED = re.compile(r"\.([A-Za-z]*)$")


@dataclass(frozen=True)
class Postfix:
    key: str
    description: str
    snippet: str  # `{x}` = the expression, `{body}` = newline + indented body
    statement: bool  # only valid when the expression starts the line


TEMPLATES = (
    Postfix("print", "print({x})", "print({x})$0", False),
    Postfix("len", "len({x})", "len({x})$0", False),
    Postfix("par", "({x})", "({x})$0", False),
    Postfix("not", "not {x}", "not {x}$0", False),
    Postfix("return", "return {x}", "return {x}$0", True),
    Postfix("if", "if {x}:", "if {x}:{body}", True),
    Postfix("none", "if {x} is None:", "if {x} is None:{body}", True),
    Postfix("notnone", "if {x} is not None:", "if {x} is not None:{body}", True),
    Postfix("for", "for item in {x}:", "for ${{1:item}} in {x}:{body}", True),
    Postfix("var", "name = {x}", "${{1:name}} = {x}$0", True),
)


@dataclass(frozen=True)
class Completion:
    label: str
    detail: str  # e.g. `print(user.name)`
    filter_text: str
    snippet: str
    start: int  # column where the expression starts; replace start..cursor
    sort_text: str


def _in_string_or_comment(text: str) -> bool:
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif text.startswith(quote, i):
                i += len(quote) - 1
                quote = None
        elif c == "#":
            return True
        elif c in "'\"":
            quote = text[i : i + 3] if text[i : i + 3] in ("'''", '"""') else c
            i += len(quote) - 1
        i += 1
    return quote is not None


def expression_start(text: str, end: int) -> int | None:
    """Start column of the expression ending at `end` (exclusive): names,
    attribute chains, calls, subscripts and literals, e.g. `a.b(c)[0]`."""
    i = end
    depth: list[str] = []
    while i > 0:
        c = text[i - 1]
        if depth:
            if c in _OPEN:
                depth.append(_OPEN[c])
            elif c == depth[-1]:
                depth.pop()
            elif c in "'\"":
                j = text.rfind(c, 0, i - 1)
                if j < 0:
                    return None
                i = j + 1
            i -= 1
            continue
        if c in _OPEN:
            depth.append(_OPEN[c])
        elif c in "'\"":
            j = text.rfind(c, 0, i - 1)
            if j < 0:
                return None
            i = j
            while i > 0 and text[i - 1].isalpha():  # string prefix: f"…", rb'…'
                i -= 1
            continue
        elif not (c.isalnum() or c in "_."):
            break
        i -= 1
    if depth or i == end:
        return None
    expr = text[i:end]
    if expr.startswith(".") or expr.endswith(".") or ".." in expr.replace("...", ""):
        return None
    head = re.match(r"[A-Za-z_]\w*", expr)
    if (
        head
        and keyword.iskeyword(head.group())
        and head.group() not in ("None", "True", "False")
    ):
        return None
    return i


def _escape(text: str) -> str:
    # outside a placeholder only `$` and `\` are special in LSP snippets
    return text.replace("\\", "\\\\").replace("$", "\\$")


def completions(line: str, column: int, indent_unit: str = "    ") -> list[Completion]:
    """Postfix items for the cursor at `column` of `line` (text of the whole line)."""
    before = line[:column]
    typed = _TYPED.search(before)
    if typed is None or _in_string_or_comment(before):
        return []
    dot = typed.start()
    start = expression_start(before, dot)
    if start is None:
        return []
    expr = before[start:dot]
    typed_key = typed.group(1)
    if expr[0].isdigit() and re.fullmatch(r"\d+", expr):
        return []  # `1.` is a float being typed
    indent = re.match(r"\s*", line).group()
    at_line_start = not before[:start].strip()
    body = "\n" + indent + indent_unit + "$0"
    out = []
    for t in TEMPLATES:
        if t.statement and not at_line_start:
            continue
        out.append(
            Completion(
                label=t.key,
                detail=t.description.format(x=expr),
                filter_text=f"{expr}.{t.key}",
                snippet=t.snippet.format(x=_escape(expr), body=body),
                start=start,
                # once the key is typed in full, rank above everything else
                # (e.g. a `print` snippet); until then, after real members
                sort_text=("!" if typed_key == t.key else "~") + t.key,
            )
        )
    return out
