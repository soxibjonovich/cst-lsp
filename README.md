# CST-LSP

Supports refactoring with `libcst` via a LSP Server.

## Code actions

| Action | Trigger |
|---|---|
| Extract Method | select statements |
| Extract Variable | select an expression; name guessed from it (`build_message(u)` → `message`), rename after |
| Extract Constant | select a literal; becomes an UPPER_CASE module constant after the imports |
| Inline Variable | cursor on a variable assigned once |
| Convert f-string ↔ `.format()` | cursor in the string / call |
| Convert `dict(a=1)` ↔ `{"a": 1}` | cursor in the call / dict |
| Invert if | cursor on an `if` line that has an `else` |
| Convert if to guard clause | cursor on the last `if` of a function (`return`) or loop body (`continue`) |
| Import Symbol / Import All Missing | undefined name; needs `rg` (ripgrep) on PATH |

Every action is skipped, not applied, when it could change behaviour: e.g. extracting
the right side of `and`, a `while` condition or a comprehension variable; inlining a
variable assigned twice or in a branch, whose inputs are reassigned before a use, or
whose value is a call that would run twice or move into a loop.

## Postfix completion

Type a dot and a keyword after an expression, like PyCharm:

| Type | Becomes |
|---|---|
| `x.print` / `x.len` / `x.par` / `x.not` | `print(x)` / `len(x)` / `(x)` / `not x` |
| `x.return` / `x.var` | `return x` / `name = x` |
| `x.if` / `x.none` / `x.notnone` | `if x:` / `if x is None:` / `if x is not None:` |
| `x.for` | `for item in x:` |

`x` is any name, attribute chain, call, subscript or literal on the line. The
statement forms (`return`, `var`, `if`, `none`, `notnone`, `for`) are offered only
when the expression starts the line.
