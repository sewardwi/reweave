"""Cheap structural signals that qualify a similarity score without overriding it.

A signal is not a verdict. It is a fact about a code unit that changes how much a *human or an
adjudicator* should trust the structural number, and it is reported rather than acted on.

The distinction is load-bearing, and a real example proved it. Two byte-identical constructors
were correctly rejected because ``self._build()`` dispatches differently per subclass — identical
text, different behavior. The tempting rule is "bodies that call through ``self`` are not
duplicates." That rule is wrong: in the same audit, a genuine true positive (two ``decode_batch``
implementations that loop per shot and dispatch through ``self.decode``) would have been
destroyed by it. So the signal is surfaced and never allowed to change a verdict on its own.
"""

from __future__ import annotations

from tree_sitter import Node

from reweave_engine.parsing.languages import get_parser
from reweave_shared import Language

_SELF_NAMES: frozenset[str] = frozenset({"self", "this", "cls"})


def _walk(node: Node) -> list[Node]:
    out: list[Node] = []
    stack = [node]
    while stack:
        current = stack.pop()
        out.append(current)
        stack.extend(current.children)
    return out


def dispatches_through_self(source: str, language: Language, *, tsx: bool = False) -> bool:
    """True when the unit calls a method on ``self`` / ``this`` / ``cls``.

    Such a call is resolved by the runtime type, not by the text, so two identical bodies can
    behave differently in different subclasses. Treat it as a reason to look harder, never as a
    reason to reject.
    """
    parser = get_parser(language, tsx=tsx)
    data = source.encode("utf-8")
    root = parser.parse(data).root_node

    call_types = {"call"} if language is Language.PYTHON else {"call_expression"}
    for node in _walk(root):
        if node.type not in call_types:
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type not in {"attribute", "member_expression"}:
            continue
        receiver = callee.child_by_field_name("object")
        if receiver is None:
            continue
        text = data[receiver.start_byte : receiver.end_byte].decode("utf-8", errors="replace")
        if text in _SELF_NAMES:
            return True
    return False
