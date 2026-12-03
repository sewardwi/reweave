"""AST normalization: erase names, keep behavior (D5 stage 1).

The whole trick is asymmetry. We want to be **blind to renaming** — `formatCurrency(amount)` and
`formatMoney(value)` are the same function — while staying **sensitive to behavior** — `a <= b`
and `a < b` are not.

The lexical baseline could not do both. Its normalizer replaced every identifier-shaped token
with a placeholder, which also flattened the distinctions that matter, and it scored four of its
false positives on exactly that: inverted sort comparators, inclusive versus exclusive bounds,
`==` versus `===`.

tree-sitter gives us most of the distinction for free. Identifiers and literals are *named* nodes
we can erase; operators and punctuation arrive as *anonymous* nodes whose type is the token
itself, so keeping every anonymous node preserves `<=`, `??`, `?.`, and `!==` while `amount` and
`value` both become a placeholder. Booleans, `null`, and `undefined` survive for the same reason
— they are anonymous token types, so `return true` and `return false` never collide.

**Identifiers are encoded by distance to their previous use, not flattened.** Erasing every name
to one `ID` also erases argument order, and `(a, b) => a - b` and `(a, b) => b - a` collapse
together — an ascending and a descending comparator scoring as identical. So each occurrence of a
name becomes the number of identifier positions back to that name's previous occurrence, and a
first occurrence becomes 0 (Baker's parameterized strings). That is fully rename-invariant and
keeps the data-flow shape: the two comparators encode as `^2 - ^2` and `^1 - ^3`.

v1 numbered names by first appearance instead (`ID0`, `ID1`, …). That has the same invariance
but not locality: one name inserted early renumbers every name after it, so two functions with
character-identical bodies scored 0.44 because one signature had an extra type alias. A distance
only changes for the occurrences whose span crosses the insertion.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from tree_sitter import Node

from reweave_engine.parsing.languages import get_parser
from reweave_shared import Language

#: Named node types that carry a programmer-chosen name. Erased to a placeholder.
_IDENTIFIER_TYPES: Final[frozenset[str]] = frozenset(
    {
        "identifier",
        "property_identifier",
        "type_identifier",
        "field_identifier",
        "shorthand_property_identifier",
        "shorthand_property_identifier_pattern",
        "statement_identifier",
        "namespace_import",
        "label_identifier",
    }
)

#: Named node types holding a value. Erased: the *presence* of a literal is structural, its
#: content usually is not. Booleans and null are excluded on purpose — see _LITERAL_KEEP.
_LITERAL_TYPES: Final[frozenset[str]] = frozenset(
    {
        "string",
        "string_fragment",
        "template_string",
        "integer",
        "float",
        "number",
        "concatenated_string",
        "regex",
        "regex_pattern",
        "char",
    }
)

#: Dropped with their entire subtree. Comments are not behavior, and including them lets a
#: docstring difference mask a code difference (or vice versa).
_SKIP_TYPES: Final[frozenset[str]] = frozenset({"comment", "line_comment", "block_comment"})

IDENTIFIER_PLACEHOLDER: Final = "ID"
LITERAL_PLACEHOLDER: Final = "LIT"


class IdentifierScheme(StrEnum):
    """How names are erased. The default is what the detector uses; the others exist so the
    schemes are compared on the benchmark rather than argued about."""

    DISTANCE = "distance"
    """Distance in identifier positions to the name's previous occurrence; 0 for the first."""

    FIRST_OCCURRENCE = "first_occurrence"
    """v1: names numbered by first appearance. One inserted early name renumbers all later ones."""

    FLAT = "flat"
    """Every name the same placeholder. Loses argument order."""


#: v1 only: distinct names beyond this many collapse to the unindexed placeholder. Without a cap,
#: a forty-variable function produces forty unique tokens and matches only itself, trading away
#: recall for a precision we do not need at that depth.
DEFAULT_MAX_INDEXED: Final = 12

#: Distances beyond this collapse to one token, for the same reason: a name last used forty
#: positions ago is a fragile fact about the function, since any name inserted in between moves
#: it, and an exact long distance mostly matches only itself.
DEFAULT_MAX_DISTANCE: Final = 16


def normalize_node(
    node: Node,
    source: bytes,
    *,
    identifiers: IdentifierScheme = IdentifierScheme.DISTANCE,
    max_indexed: int = DEFAULT_MAX_INDEXED,
    max_distance: int = DEFAULT_MAX_DISTANCE,
) -> list[str]:
    """Pre-order walk producing the structural token sequence for a subtree."""
    out: list[str] = []
    names: dict[str, str] = {}
    last_seen: dict[str, int] = {}
    position = 0
    stack: list[Node] = [node]

    while stack:
        current = stack.pop()
        node_type = current.type

        if node_type in _SKIP_TYPES:
            continue

        if node_type in _IDENTIFIER_TYPES:
            if identifiers is IdentifierScheme.FLAT:
                out.append(IDENTIFIER_PLACEHOLDER)
                continue
            raw = source[current.start_byte : current.end_byte].decode("utf-8", errors="replace")
            if identifiers is IdentifierScheme.DISTANCE:
                previous = last_seen.get(raw)
                distance = 0 if previous is None else position - previous
                last_seen[raw] = position
                position += 1
                out.append(
                    f"{IDENTIFIER_PLACEHOLDER}^{distance}"
                    if distance <= max_distance
                    else f"{IDENTIFIER_PLACEHOLDER}^far"
                )
                continue
            placeholder = names.get(raw)
            if placeholder is None:
                placeholder = (
                    f"{IDENTIFIER_PLACEHOLDER}{len(names)}"
                    if len(names) < max_indexed
                    else IDENTIFIER_PLACEHOLDER
                )
                names[raw] = placeholder
            out.append(placeholder)
            continue

        if node_type in _LITERAL_TYPES:
            out.append(LITERAL_PLACEHOLDER)
            continue

        # Anonymous nodes are the literal tokens: operators, punctuation, keywords. Keeping
        # them verbatim is what makes this normalizer behavior-sensitive.
        out.append(node_type)

        # Reversed so the pre-order sequence reads left-to-right despite the stack.
        stack.extend(reversed(current.children))

    return out


@dataclass(frozen=True, slots=True)
class NormalizedUnit:
    tokens: list[str]
    parse_error: bool
    """The snippet's syntax tree contains an ERROR or MISSING node. Its tokens still compare, but
    on a partial tree, so its similarity scores are less trustworthy. A grammar chosen wrongly
    shows up here first: `.tsx` parsed as plain TypeScript put 44% of one repository's
    functions in this state, and no test noticed."""


def normalize_unit(
    source: str,
    language: Language,
    *,
    tsx: bool = False,
    identifiers: IdentifierScheme = IdentifierScheme.DISTANCE,
) -> NormalizedUnit:
    """Normalize a standalone snippet, and say whether it parsed cleanly.

    Snippets extracted mid-file (a method without its class) may not parse as a whole module;
    tree-sitter is error-tolerant and produces ERROR nodes rather than raising, which normalize
    to a stable token either way.
    """
    parser = get_parser(language, tsx=tsx)
    data = source.encode("utf-8")
    root = parser.parse(data).root_node
    return NormalizedUnit(normalize_node(root, data, identifiers=identifiers), root.has_error)


def normalize_source(
    source: str,
    language: Language,
    *,
    tsx: bool = False,
    identifiers: IdentifierScheme = IdentifierScheme.DISTANCE,
) -> list[str]:
    """The normalized tokens of a standalone snippet (see `normalize_unit`)."""
    return normalize_unit(source, language, tsx=tsx, identifiers=identifiers).tokens


def structural_hash(tokens: list[str]) -> str:
    """Exact structural identity. Two units with the same hash differ only in names, literals,
    comments, and whitespace."""
    joined = " ".join(tokens)
    return "ast1:" + hashlib.sha256(joined.encode("utf-8")).hexdigest()


def shingles(tokens: list[str], width: int = 4) -> set[str]:
    """Overlapping n-grams of the normalized stream, for similarity and MinHash.

    Width 4 rather than the baseline's 3: the AST stream is denser than a token stream (every
    node contributes, not just every lexeme), so a wider window is needed before a shingle
    carries real information.
    """
    if len(tokens) < width:
        return {" ".join(tokens)} if tokens else set()
    return {" ".join(tokens[i : i + width]) for i in range(len(tokens) - width + 1)}
