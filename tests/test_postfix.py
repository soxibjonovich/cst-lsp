import pytest

from cst_lsp.postfix import completions, expression_start


def apply(line: str, key: str) -> str | None:
    """Type `line` (cursor at its end), accept the `key` item."""
    for item in completions(line, len(line)):
        if item.label == key:
            return line[: item.start] + item.snippet
    return None


def test_print_on_attribute_chain_and_call():
    assert apply("    r.print", "print") == "    print(r)$0"
    assert apply("x = user.name.pri", "print") == "x = print(user.name)$0"
    assert apply("get(k, d[0]).len", "len") == "len(get(k, d[0]))$0"
    assert apply('"a,b".split(",").len', "len") == 'len("a,b".split(","))$0'
    assert apply('f"{a}".par', "par") == '(f"{a}")$0'


def test_statement_templates_need_line_start():
    assert apply("    user.if", "if") == "    if user:\n        $0"
    assert (
        apply("    user.notnone", "notnone") == "    if user is not None:\n        $0"
    )
    assert apply("items.for", "for") == "for ${1:item} in items:\n    $0"
    assert apply("calc().var", "var") == "${1:name} = calc()$0"
    assert apply("x = user.if", "if") is None
    assert apply("print(a.return", "return") is None


def test_detail_and_filter():
    item = next(i for i in completions("self.cfg.print", 14) if i.label == "print")
    assert (item.detail, item.filter_text, item.start) == (
        "print(self.cfg)",
        "self.cfg.print",
        0,
    )


def test_full_key_ranks_first():
    full = {i.label: i.sort_text for i in completions("r.print", 7)}
    assert full["print"] < "a" < full["len"]  # beats real members and snippets
    partial = completions("r.pri", 5)
    assert all(i.sort_text.startswith("~") for i in partial)


def test_snippet_escaping():
    assert apply('d["$x}"].print', "print") == 'print(d["\\$x}"])$0'


@pytest.mark.parametrize(
    "line",
    [
        "x = 1.",  # float
        "# r.print",  # comment
        "s = 'r.print",  # inside string
        "    .print",  # nothing before the dot
        "return.print",  # keyword
        "a..print",
        "f(a.print",  # cursor after unbalanced (: still fine, expr is `a`
    ],
)
def test_refusals_and_edges(line):
    labels = [i.label for i in completions(line, len(line))]
    if line.startswith("f(a"):
        assert "print" in labels and apply(line, "print") == "f(print(a)$0"
    else:
        assert labels == []


def test_expression_start():
    text = "x = foo(a)[1].bar"
    assert text[expression_start(text, len(text)) :] == "foo(a)[1].bar"
    assert expression_start("x = (a", 6) == 5
    assert expression_start("x = a)", 6) is None
