"""Same body: two functions whose code is identical apart from their own names (D5 stage 1).

Stage 1 scores structure by shingle overlap, and in a short function one small difference in the
signature changes a large share of the shingles. Two copies of a chart helper that differed only
in how one parameter's type was written scored below the duplicate threshold. So did two locale
functions, one of which declared an `_options` parameter it never read. A reviewer would call
both pairs duplicates on sight.

The key is the function's source tokens kept verbatim: names, literals, operators, keywords. Left
out are the function's own name, comments, whitespace, and two things that cannot change what a
call does:

* **TypeScript type syntax.** The compiler erases annotations, type parameters and type
  arguments.
* **Unused trailing parameters in JavaScript and TypeScript.** JavaScript ignores surplus
  arguments, so a trailing parameter that is a bare name, has no default and is never mentioned
  in the body is left out. The exception is a body that reads `arguments` or calls `eval`, since
  either could see the parameter.

Python gets neither. Its annotations are read at run time (FastAPI, pydantic and
`functools.singledispatch` all act on them), and calling a function with the wrong number of
arguments raises. Everything that is kept is kept exactly, so swapped parameters, a changed
default, or an extra parameter the body uses all change the key.

Known blind spot of the second rule: dropping a parameter changes `Function.length`, and a few
frameworks read it. Express treats a four-argument middleware as an error handler, so
`(err, req, res, _next)` and `(err, req, res)` with one body behave differently there but share a
key here. Free names are compared as text, as `structural_hash` already compares them, so two
modules whose `LIMIT` constants differ also share a key for `n > LIMIT`.

Only a snippet that is exactly one function, optionally bound by `const` or `export`, and that
parses cleanly gets a key. Anything else gets none, and a missing key costs recall, never
precision. JavaScript and TypeScript class methods are in that group today: cut out of their
class, they do not parse as methods.
"""

from __future__ import annotations

import hashlib
from typing import Final

from tree_sitter import Node

from reweave_shared import Language

#: Node types a whole-function snippet can parse to.
_FUNCTION_TYPES: Final[frozenset[str]] = frozenset(
    {
        "function_definition",
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "generator_function",
        "arrow_function",
    }
)

#: Syntax with a single meaningful child that leads to the function.
_PASS_THROUGH: Final[frozenset[str]] = frozenset(
    {"program", "module", "expression_statement", "parenthesized_expression"}
)

_COMMENT_TYPES: Final[frozenset[str]] = frozenset(
    {"comment", "line_comment", "block_comment", "html_comment"}
)

#: TypeScript syntax the compiler erases.
_TS_TYPE_ONLY: Final[frozenset[str]] = frozenset(
    {
        "type_annotation",
        "type_predicate_annotation",
        "asserts_annotation",
        "type_parameters",
        "type_arguments",
    }
)

#: What a parameter that is only a name may contain: the name, a type, and TypeScript's `?`.
_PLAIN_PARAMETER_PARTS: Final[frozenset[str]] = frozenset({"identifier", "type_annotation", "?"})

#: Names whose presence means the body may read parameters it never names.
_READS_ALL_ARGUMENTS: Final[frozenset[str]] = frozenset({"arguments", "eval"})

_SEPARATOR: Final = "\x1f"


def _text(node: Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _leaves(node: Node, source: bytes, skip: frozenset[str]) -> list[str]:
    """The source text of every leaf under ``node``, left to right, minus skipped subtrees."""
    out: list[str] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in skip:
            continue
        if current.child_count == 0:
            out.append(_text(current, source))
            continue
        stack.extend(reversed(current.children))
    return out


def _unit_function(root: Node) -> Node | None:
    """The function a snippet consists of, or None if it is anything more or less than one."""
    node: Node | None = root
    while node is not None and node.type not in _FUNCTION_TYPES:
        if node.type in _PASS_THROUGH:
            inner = [child for child in node.named_children if child.type not in _COMMENT_TYPES]
            node = inner[0] if len(inner) == 1 else None
        elif node.type in {"lexical_declaration", "variable_declaration"}:
            declarators = [c for c in node.named_children if c.type == "variable_declarator"]
            node = declarators[0] if len(declarators) == 1 else None
        elif node.type == "variable_declarator":
            node = node.child_by_field_name("value")
        elif node.type == "export_statement":
            node = node.child_by_field_name("declaration") or node.child_by_field_name("value")
        else:
            return None
    return node


def _plain_name(parameter: Node, source: bytes) -> str | None:
    """The name of a parameter that is nothing but a name, else None."""
    if parameter.type == "identifier":
        return _text(parameter, source)
    if parameter.type not in {"required_parameter", "optional_parameter"}:
        return None
    pattern = parameter.child_by_field_name("pattern")
    if pattern is None or pattern.type != "identifier":
        return None
    if any(child.type not in _PLAIN_PARAMETER_PARTS for child in parameter.children):
        return None
    return _text(pattern, source)


def body_key(root: Node, source: bytes, language: Language) -> str | None:
    """A key equal for two snippets exactly when the module docstring calls them the same body.

    None when the snippet is not exactly one cleanly parsed function.
    """
    if root.has_error:
        return None
    function = _unit_function(root)
    if function is None:
        return None
    scripted = language is not Language.PYTHON
    skip = _COMMENT_TYPES | _TS_TYPE_ONLY if scripted else _COMMENT_TYPES

    signature = function.child_by_field_name("parameters") or function.child_by_field_name(
        "parameter"
    )
    body = function.child_by_field_name("body")
    if signature is None or body is None:
        return None
    if signature.type in {"formal_parameters", "parameters"}:
        parameters = [
            child
            for child in signature.children
            if child.type not in {"(", ")", ","} and child.type not in _COMMENT_TYPES
        ]
    else:
        # `x => x + 1`: a lone parameter with no parentheses, the same as `(x) => x + 1`.
        parameters = [signature]

    if scripted:
        mentioned = set(_leaves(body, source, skip))
        if not mentioned & _READS_ALL_ARGUMENTS:
            while parameters:
                name = _plain_name(parameters[-1], source)
                if name is None or name in mentioned:
                    break
                parameters.pop()

    tokens: list[str] = []
    for index, child in enumerate(function.children):
        field = function.field_name_for_child(index)
        if field == "name":
            continue
        if field in {"parameters", "parameter"}:
            tokens.append("(")
            for position, parameter in enumerate(parameters):
                if position:
                    tokens.append(",")
                tokens.extend(_leaves(parameter, source, skip))
            tokens.append(")")
            continue
        tokens.extend(_leaves(child, source, skip))

    joined = _SEPARATOR.join(tokens)
    return "body1:" + hashlib.sha256(joined.encode("utf-8")).hexdigest()
