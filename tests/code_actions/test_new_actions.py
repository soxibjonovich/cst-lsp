import textwrap

import libcst as cst
import pytest
from libcst.metadata import CodePosition, CodeRange

from cst_lsp.code_actions.convert import (
    DictCallToLiteral,
    DictLiteralToCall,
    FormatToFString,
    FStringToFormat,
    IfToGuardClause,
    InvertIf,
)
from cst_lsp.code_actions.extract_variable import ExtractConstant, ExtractVariable
from cst_lsp.code_actions.inline_variable import InlineVariable


def run(action, marked: str) -> str | None:
    """`<<…>>` marks a selection, `@@` a cursor."""
    source = textwrap.dedent(marked).lstrip("\n")
    marks = []
    clean_lines = []
    for line_no, line in enumerate(source.splitlines(), start=1):
        while True:
            hits = [(line.find(m), m) for m in ("<<", ">>", "@@") if m in line]
            if not hits:
                break
            col, mark = min(hits)
            marks.append((mark, CodePosition(line_no, col)))
            line = line[:col] + line[col + 2 :]
        clean_lines.append(line)
    code = "\n".join(clean_lines) + "\n"
    if marks[0][0] == "@@":
        code_range = CodeRange(marks[0][1], marks[0][1])
    else:
        code_range = CodeRange(marks[0][1], marks[1][1])
    module = cst.parse_module(code)
    if not action.is_valid(code, module, code_range):
        return None
    result = action.refactor(module, code_range)  # refusals must return None, not raise
    if result is not None:
        cst.parse_module(result)  # output must still be valid Python
    return result


def expect(text: str) -> str:
    return textwrap.dedent(text).lstrip("\n")


# --- Extract Variable -------------------------------------------------------


def test_extract_variable_call_named_after_callee():
    out = run(
        ExtractVariable(),
        """
        def f(user):
            send(<<build_message(user)>>, retries=3)
        """,
    )
    assert out == expect(
        """
        def f(user):
            message = build_message(user)
            send(message, retries=3)
        """
    )


def test_extract_variable_attribute_and_binop():
    out = run(
        ExtractVariable(),
        """
        def f(cfg):
            return <<cfg.timeout * 2>> + 1
        """,
    )
    assert out == expect(
        """
        def f(cfg):
            value = cfg.timeout * 2
            return value + 1
        """
    )
    out = run(ExtractVariable(), "x = <<self.config.timeout>>\n")
    assert out == "timeout = self.config.timeout\nx = timeout\n"


@pytest.mark.parametrize(
    "marked",
    [
        "x = a and <<a.b>>\n",  # short-circuit: a.b may never run
        "while <<n > 0>>:\n    n -= 1\n",  # loop test runs every iteration
        "ys = [<<y * 2>> for y in xs]\n",  # comprehension variable
        "<<a.b>> = 1\n",  # assignment target
        "x = 1 if c else <<g()>>\n",  # conditional branch
        "def f():\n    <<g()>>\n",  # whole statement
        "x = a<<.b>>\n",  # partial selection
        "if a:\n    pass\nelif <<b()>>:\n    pass\n",  # elif header
    ],
)
def test_extract_variable_refuses_behaviour_changes(marked):
    assert run(ExtractVariable(), marked) is None


# --- Extract Constant -------------------------------------------------------


def test_extract_constant_after_imports():
    out = run(
        ExtractConstant(),
        '''
        """Doc."""
        import os

        def f():
            return os.environ.get(<<"api-key">>)
        ''',
    )
    assert out == expect(
        '''
        """Doc."""
        import os
        API_KEY = "api-key"

        def f():
            return os.environ.get(API_KEY)
        '''
    )


def test_extract_constant_number_and_refusals():
    assert run(ExtractConstant(), "def f():\n    sleep(<<-3600>>)\n") == (
        "CONSTANT = -3600\ndef f():\n    sleep(CONSTANT)\n"
    )
    assert run(ExtractConstant(), 'x = <<f"{a}">>\n') is None
    assert run(ExtractConstant(), "x = <<a + 1>>\n") is None
    assert run(ExtractConstant(), '<<"""docstring""">>\n') is None


# --- Inline Variable --------------------------------------------------------


def test_inline_variable_from_definition_and_use():
    source = """
    def f(a, b):
        t@@otal = a + b
        print(total)
        return total * 2
    """
    expected = expect(
        """
        def f(a, b):
            print(a + b)
            return (a + b) * 2
        """
    )
    assert run(InlineVariable(), source) == expected
    assert (
        run(
            InlineVariable(),
            source.replace("t@@otal =", "total =").replace(
                "print(total)", "print(to@@tal)"
            ),
        )
        == expected
    )


def test_inline_variable_keeps_other_statements_on_line():
    assert run(
        InlineVariable(), "def f():\n    x@@ = 1; y = 2\n    return x + y\n"
    ) == ("def f():\n    y = 2\n    return 1 + y\n")


@pytest.mark.parametrize(
    "marked",
    [
        "def f():\n    x@@ = 1\n    x = 2\n    return x\n",  # assigned twice
        "def f(c):\n    if c:\n        x@@ = 1\n    return x\n",  # conditional
        "def f(a):\n    x@@ = a\n    a = 5\n    return x\n",  # input changes
        "def f():\n    x@@ = g()\n    return x + x\n",  # call duplicated
        "def f(xs):\n    x@@ = g()\n    for i in xs:\n        use(x)\n",  # call moved into loop
        "class C:\n    x@@ = 1\n    y = x\n",  # class attribute
        "def f():\n    x@@ = 1\n",  # unused
    ],
)
def test_inline_variable_refuses(marked):
    assert run(InlineVariable(), marked) is None


# --- f-string ↔ .format() ---------------------------------------------------


def test_fstring_to_format_and_back():
    out = run(FStringToFormat(), 'msg = f"user {na@@me!r} has {n:>3} items {{x}}"\n')
    assert out == 'msg = "user {!r} has {:>3} items {{x}}".format(name, n)\n'
    back = run(FormatToFString(), out.replace("msg = ", "msg = @@"))
    assert back == 'msg = f"user {name!r} has {n:>3} items {{x}}"\n'


def test_format_to_fstring_named_and_indexed():
    out = run(FormatToFString(), "s = '{0}-{who}-{0}'.form@@at(a, who=user.name)\n")
    assert out == "s = f'{a}-{user.name}-{a}'\n"


@pytest.mark.parametrize(
    "marked",
    [
        's = "{}".format(@@a, b)\n',  # unused arg
        's = "{0}{0}".format(@@g())\n',  # call evaluated twice
        's = "{0.x}".format(@@a)\n',  # attribute field
        's = "{}".format(@@*args)\n',
        's = "{}".format(@@d["k"])\n',  # same quote inside
    ],
)
def test_format_to_fstring_refuses(marked):
    assert run(FormatToFString(), marked) is None


def test_fstring_with_debug_equals_refused():
    assert run(FStringToFormat(), 'x = f"{a@@=}"\n') is None


# --- dict() ↔ {} ------------------------------------------------------------


def test_dict_round_trip():
    out = run(DictCallToLiteral(), "d = di@@ct(a=1, b=x)\n")
    assert out == 'd = {"a": 1, "b": x}\n'
    assert (
        run(DictLiteralToCall(), 'd = {"a": 1, @@"b": x}\n') == "d = dict(a=1, b=x)\n"
    )
    assert run(DictLiteralToCall(), 'd = {"class": 1@@}\n') is None
    assert run(DictLiteralToCall(), "d = {k@@: 1}\n") is None
    assert run(DictCallToLiteral(), "d = di@@ct(pairs)\n") is None


# --- if ---------------------------------------------------------------------


def test_invert_if():
    out = run(
        InvertIf(),
        """
        if us@@er is None:
            a()
        else:
            b()
        """,
    )
    assert out == expect(
        """
        if user is not None:
            b()
        else:
            a()
        """
    )
    assert run(InvertIf(), "if not (a or b@@):\n    x()\nelse:\n    y()\n") == (
        "if (a or b):\n    y()\nelse:\n    x()\n"
    )
    assert run(InvertIf(), "if a@@:\n    x()\nelif b:\n    y()\n") is None
    assert (
        run(InvertIf(), "if a:\n    x@@()\nelse:\n    y()\n") is None
    )  # cursor in body


def test_guard_clause():
    out = run(
        IfToGuardClause(),
        """
        def f(user):
            setup()
            if user.@@active:
                send(user)
                log(user)
        """,
    )
    assert out == expect(
        """
        def f(user):
            setup()
            if not user.active:
                return
            send(user)
            log(user)
        """
    )
    loop = run(IfToGuardClause(), "for x in xs:\n    if x @@> 0:\n        use(x)\n")
    assert loop == "for x in xs:\n    if x <= 0:\n        continue\n    use(x)\n"
    assert (
        run(IfToGuardClause(), "def f(a):\n    if a@@:\n        x()\n    y()\n") is None
    )
