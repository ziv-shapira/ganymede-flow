"""Helpers that turn parser internals into messages a person can act on (no Lark dependency)."""
from __future__ import annotations

PUNCT = {"LBRACE": "{", "RBRACE": "}", "LPAR": "(", "RPAR": ")", "LSQB": "[", "RSQB": "]",
         "COMMA": ",", "COLON": ":", "EQUAL": "=", "VBAR": "|", "DOT": "."}

FRIENDLY = {"NAME": "a name", "NUMBER": "a number", "ESCAPED_STRING": "a string",
            "QUANTITY": "a quantity such as $0.50 or 5min", "MUT": "`mut`", "IDEMPOTENT": "`idempotent`",
            "$END": "the end of the file"}


def describe_expected(names, texts: dict | None = None, limit: int = 6) -> str:
    """'`{`, `(`, a name' from the parser's terminal names. `texts` maps terminal name -> literal text."""
    texts = texts or {}
    out: list = []
    for n in sorted(names or ()):
        if n in texts:
            label = f"`{texts[n]}`"
        elif n in FRIENDLY:
            label = FRIENDLY[n]
        elif n in PUNCT:
            label = f"`{PUNCT[n]}`"
        elif n.startswith("__ANON"):
            continue
        elif n.isupper() and n.isidentifier():
            label = f"`{n.lower()}`"
        else:
            continue
        if label not in out:
            out.append(label)
    if not out:
        return ""
    more = len(out) - limit
    return ", ".join(out[:limit]) + (f", or {more} more" if more > 0 else "")


def brace_depth(source: str) -> int:
    """`{` minus `}` outside strings and // comments: positive means something was never closed."""
    depth, i, n = 0, 0, len(source)
    while i < n:
        c = source[i]
        if c == "/" and source[i:i + 2] == "//":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if c == '"':
            i += 1
            while i < n and source[i] != '"':
                i += 2 if source[i] == "\\" else 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return depth
