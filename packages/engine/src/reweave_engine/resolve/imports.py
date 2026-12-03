"""Import extraction and module resolution.

This is the layer that decides what "who calls this function?" can even mean. Everything
downstream — blast-radius ranking, and in Phase 4 the decision to rewrite a call site — rests on
it being right, and more importantly on it being **honest about what it could not work out**.

The governing rule is in PLAN.md §4: *unresolved references are counted, never guessed.* Every
construct we cannot follow — a dynamic `import()`, a path alias, a star re-export — produces an
`Unresolved` record with a reason, not a silent omission and not a plausible guess. A missing
call site that we know is missing costs us a slightly wrong blast-radius number. A missing call
site we don't know about costs a customer a broken build.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Final

from tree_sitter import Node

from reweave_engine.parsing.languages import get_parser, is_tsx_path
from reweave_shared import Language


class UnresolvedReason(StrEnum):
    """Why we could not follow a reference. Each of these is a known hole in the call graph."""

    DYNAMIC_IMPORT = "dynamic_import"
    """`import(expr)` or `require(expr)` with a non-literal specifier."""

    PATH_ALIAS = "path_alias"
    """A bare specifier that is neither relative nor an obvious package: a tsconfig `paths`
    alias, a workspace root, or a monorepo shortcut. Resolving these needs build config we
    deliberately do not parse in v1."""

    STAR_REEXPORT = "star_reexport"
    """`export * from './x'` — the exported names are not visible without following the chain."""

    WILDCARD_IMPORT = "wildcard_import"
    """Python `from x import *`. Same problem."""

    NAMESPACE_IMPORT = "namespace_import"
    """A whole module bound to a name, where the module is **inside the repository**:
    `import * as m from './x'`, `const m = require('./x')`, Python `import pkg.mod` and
    `from pkg import mod`. Calls arrive as `m.foo()`, which v1 does not follow, so a symbol we
    track may have callers we cannot see."""

    AMBIGUOUS_MODULE = "ambiguous_module"
    """An absolute Python module name that matches a file under more than one source root — two
    services in one repository that each have a top-level `app` package. Which file runs depends
    on `sys.path`, which we cannot see, so we follow neither."""

    EXTERNAL_PACKAGE = "external_package"
    """Resolves outside the repository. Recorded for the counts, but **not** a hole in our graph:
    a third-party package cannot define or call the repo-local symbols we track, so it never
    blocks remediation."""

    MISSING_TARGET = "missing_target"
    """A relative specifier that points at no file we can find."""

    ASSET_IMPORT = "asset_import"
    """`import styles from './x.module.css'`, a font, an image, a JSON file. Recorded for the
    counts, but **not** a hole: a non-code file cannot define or call a function. Without this,
    every CSS-module import read as a missing file and blocked remediation for nothing."""


#: Reasons that are recorded but cannot hide a caller of a symbol we track.
NOT_A_HOLE: Final[frozenset[UnresolvedReason]] = frozenset(
    {UnresolvedReason.EXTERNAL_PACKAGE, UnresolvedReason.ASSET_IMPORT}
)

#: Non-code files a bundler lets JS import. Deliberately narrow: formats that can carry code a
#: bundler compiles (`.vue`, `.svelte`, `.mdx`, `.md`, `.html`) are left out, so they still
#: decline as missing rather than being waved through.
_ASSET_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".css", ".scss", ".sass", ".less", ".styl",
        ".json", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".bmp",
        ".woff", ".woff2", ".ttf", ".otf", ".eot",
        ".mp3", ".mp4", ".wav", ".webm", ".ogg",
        ".txt", ".wasm",
    }
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ImportedName:
    """A name brought into a file, and where it came from."""

    local_name: str
    """The name as used in this file (after `as` aliasing)."""

    source_name: str
    """The name as exported by the target module. Equal to ``local_name`` when not aliased, and
    ``"default"`` for a JS/TS default import (`import money from './money'`)."""

    specifier: str
    """The raw module specifier, e.g. ``./money`` or ``httpx._client``."""

    line: int


@dataclass(frozen=True, slots=True)
class Unresolved:
    """Something we declined to follow, recorded rather than dropped."""

    reason: UnresolvedReason
    specifier: str
    path: str
    line: int


@dataclass(frozen=True, slots=True)
class NamespaceImport:
    """A whole-module import (`import * as m`, `import pkg.mod`), pending classification.

    Whether this is a hole depends on where the specifier points, and that needs the file list —
    which the extractor does not have. The graph pass decides: inside the repo it becomes a
    `NAMESPACE_IMPORT` hole, outside it is merely an external package.
    """

    specifier: str
    line: int


@dataclass(frozen=True, slots=True)
class ModuleExports:
    """The JS/TS exports whose public name differs from the local name that defines them.

    An importer asks a module for a public name, and the call graph stores definitions under
    local names. Most exports have the same name on both sides and need no record here. These
    are the ones that don't, and following them is what lets `import Button from './Button'`
    reach `function Button`, rather than guessing from what the importer chose to call it.
    """

    default_local: str | None = None
    """What `export default` names: `export default function Foo`, `export default Foo`, or
    `export { Foo as default }`. None when the default is an expression with no name, such as
    `export default memo(Foo)`; no tracked definition is reachable as that default."""

    aliases: dict[str, str] = field(default_factory=dict[str, str])
    """Public name → local name, from `export { local as public }`."""

    namespaces: dict[str, str] = field(default_factory=dict[str, str])
    """Public name → specifier, from `export * as ns from './x'`. Importing `ns` binds a whole
    module, so it is a namespace import for whoever imports it."""

    def local_name(self, public: str) -> str:
        if public == "default" and self.default_local is not None:
            return self.default_local
        return self.aliases.get(public, public)


@dataclass(frozen=True, slots=True)
class FileImports:
    imports: list[ImportedName]
    unresolved: list[Unresolved]
    namespace_imports: list[NamespaceImport] = field(default_factory=list[NamespaceImport])
    exports: ModuleExports | None = None
    """Set for JS/TS only. Python has no export syntax; a module's names are its bindings."""


#: Extensions tried, in order, when resolving a relative TS/JS specifier. Mirrors the resolution
#: order bundlers use; getting the order wrong resolves `./x` to `x.js` when `x.ts` exists.
_TS_EXTENSIONS: Final[tuple[str, ...]] = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
)
_INDEX_STEMS: Final[tuple[str, ...]] = ("index",)


def _text(node: Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Node) -> list[Node]:
    out: list[Node] = []
    stack = [node]
    while stack:
        current = stack.pop()
        out.append(current)
        stack.extend(current.children)
    return out


def _strip_quotes(raw: str) -> str:
    if len(raw) >= 2 and raw[0] in "\"'`" and raw[-1] == raw[0]:
        return raw[1:-1]
    return raw


def _declared_name(node: Node, source: bytes) -> str | None:
    name = node.child_by_field_name("name")
    return _text(name, source) if name is not None else None


def _js_local_exports(node: Node, source: bytes, exports: _ExportsBuilder) -> None:
    """Record what an `export` statement without a `from` clause makes public under which name."""
    if any(child.type == "default" for child in node.children):
        declaration = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        if declaration is not None:
            exports.default_local = _declared_name(declaration, source)
        elif value is not None and value.type == "identifier":
            exports.default_local = _text(value, source)
        else:
            exports.default_local = None
        return
    for clause in node.children:
        if clause.type != "export_clause":
            continue
        for specifier in clause.children:
            if specifier.type != "export_specifier":
                continue
            name_node = specifier.child_by_field_name("name")
            alias_node = specifier.child_by_field_name("alias")
            if name_node is None:
                continue
            local = _text(name_node, source)
            public = _text(alias_node, source) if alias_node is not None else local
            if public == "default":
                exports.default_local = local
            elif public != local:
                exports.aliases[public] = local


@dataclass
class _ExportsBuilder:
    default_local: str | None = None
    aliases: dict[str, str] = field(default_factory=dict[str, str])
    namespaces: dict[str, str] = field(default_factory=dict[str, str])

    def build(self) -> ModuleExports:
        return ModuleExports(self.default_local, self.aliases, self.namespaces)


def _js_imports(root: Node, source: bytes, path: str) -> FileImports:
    imports: list[ImportedName] = []
    unresolved: list[Unresolved] = []
    namespaces: list[NamespaceImport] = []
    exports = _ExportsBuilder()

    for node in _walk(root):
        line = node.start_point[0] + 1

        # `import(...)` and `require(...)`.
        if node.type == "call_expression":
            callee = node.child_by_field_name("function")
            if callee is None:
                continue
            callee_text = _text(callee, source)
            if callee_text in {"require", "import"}:
                args = node.child_by_field_name("arguments")
                literal = next(
                    (child for child in (args.children if args else []) if child.type == "string"),
                    None,
                )
                if literal is None:
                    unresolved.append(
                        Unresolved(UnresolvedReason.DYNAMIC_IMPORT, callee_text, path, line)
                    )
                else:
                    # `const m = require('./money')` binds the whole module, and the calls that
                    # follow are `m.formatMoney()`. Even destructured, `const { f } = require()`
                    # is not parsed as an import. Either way a caller can hide behind it — a hole
                    # when './money' is a repo file, nothing at all when it is a package.
                    specifier = _strip_quotes(_text(literal, source))
                    namespaces.append(NamespaceImport(specifier, line))
            continue

        if node.type != "import_statement" and node.type != "export_statement":
            continue

        source_node = node.child_by_field_name("source")
        if source_node is None:
            if node.type == "export_statement":
                _js_local_exports(node, source, exports)
            continue
        specifier = _strip_quotes(_text(source_node, source))

        # `export * from './x'` — we cannot know which names cross the boundary.
        if node.type == "export_statement" and any(c.type == "*" for c in node.children):
            unresolved.append(Unresolved(UnresolvedReason.STAR_REEXPORT, specifier, path, line))
            continue

        for child in _walk(node):
            if child.type == "import_clause":
                # The default import is the clause's bare identifier, beside any `{ named }` or
                # `* as ns` part: `import money, { round } from './money'`.
                for part in child.children:
                    if part.type == "identifier":
                        imports.append(
                            ImportedName(_text(part, source), "default", specifier, line)
                        )
            elif child.type == "namespace_import":
                # `import * as ns from 'x'` — usage is `ns.foo`, which we do not track. Whether
                # that hides one of our symbols depends on where 'x' points; the graph decides.
                namespaces.append(NamespaceImport(specifier, line))
            elif child.type == "namespace_export":
                # `export * as ns from 'x'` binds nothing here, but whoever imports `ns` gets a
                # whole module. The graph decides what that means for them.
                alias = next((c for c in child.children if c.type == "identifier"), None)
                if alias is not None:
                    exports.namespaces[_text(alias, source)] = specifier
            elif child.type == "import_specifier" or child.type == "export_specifier":
                name_node = child.child_by_field_name("name")
                alias_node = child.child_by_field_name("alias")
                if name_node is None:
                    continue
                source_name = _text(name_node, source)
                local_name = _text(alias_node, source) if alias_node else source_name
                imports.append(ImportedName(local_name, source_name, specifier, line))

    return FileImports(imports, unresolved, namespaces, exports.build())


def _python_imports(root: Node, source: bytes, path: str) -> FileImports:
    imports: list[ImportedName] = []
    unresolved: list[Unresolved] = []
    namespaces: list[NamespaceImport] = []

    for node in _walk(root):
        line = node.start_point[0] + 1

        if node.type == "import_from_statement":
            module_node = node.child_by_field_name("module_name")
            specifier = _text(module_node, source) if module_node else ""

            if any(child.type == "wildcard_import" for child in node.children):
                unresolved.append(
                    Unresolved(UnresolvedReason.WILDCARD_IMPORT, specifier, path, line)
                )
                continue

            # The imported names are the statement's `name` fields. Walking all children and
            # skipping `child is module_node` never skipped anything — tree-sitter hands out a
            # fresh wrapper per access — so `from a.b import c` also imported a bogus `a.b`, and
            # every unresolved absolute from-import was counted twice.
            for child in node.children_by_field_name("name"):
                if child.type == "dotted_name":
                    name = _text(child, source)
                    imports.append(ImportedName(name, name, specifier, line))
                elif child.type == "aliased_import":
                    name_node = child.child_by_field_name("name")
                    alias_node = child.child_by_field_name("alias")
                    if name_node is None or alias_node is None:
                        continue
                    source_name = _text(name_node, source)
                    imports.append(
                        ImportedName(_text(alias_node, source), source_name, specifier, line)
                    )

        elif node.type == "import_statement":
            # `import a.b.c` / `import a.b as c` — usage is attribute access (`c.func()`), which
            # v1 does not follow. Only a hole when a.b.c is a repo file; `import ssl` is not.
            for child in node.children:
                if child.type == "dotted_name":
                    namespaces.append(NamespaceImport(_text(child, source), line))
                elif child.type == "aliased_import":
                    # The module is the `name` field. Taking the whole node's text made the
                    # specifier `a.b as c`, which matched no file, so an in-repo module was
                    # filed as an external package and the file read as fully traced.
                    name_node = child.child_by_field_name("name")
                    if name_node is not None:
                        namespaces.append(NamespaceImport(_text(name_node, source), line))

    return FileImports(imports, unresolved, namespaces)


def extract_imports(source: str, path: str, language: Language) -> FileImports:
    """Parse a file's imports. Never raises: an unparseable file yields nothing."""
    parser = get_parser(language, tsx=is_tsx_path(path))
    data = source.encode("utf-8")
    return imports_from_tree(parser.parse(data).root_node, data, path, language)


def imports_from_tree(root: Node, data: bytes, path: str, language: Language) -> FileImports:
    """`extract_imports` for a caller that has already parsed the file."""
    if language is Language.PYTHON:
        return _python_imports(root, data, path)
    return _js_imports(root, data, path)


def resolve_specifier(
    specifier: str,
    importing_path: str,
    known_files: frozenset[str],
    language: Language,
) -> tuple[str | None, UnresolvedReason | None]:
    """Map a module specifier to a repo-relative file path.

    Returns ``(path, None)`` on success or ``(None, reason)`` on a decline. **There is no third
    outcome** — in particular there is no "best guess" — because a wrong edge in the call graph
    is worse than a missing one we can count.
    """
    if language is Language.PYTHON:
        return _resolve_python(specifier, importing_path, known_files)
    return _resolve_js(specifier, importing_path, known_files)


def _candidates_js(base: PurePosixPath) -> list[str]:
    out = [str(base)]
    out += [f"{base}{ext}" for ext in _TS_EXTENSIONS]
    out += [f"{base}/{stem}{ext}" for stem in _INDEX_STEMS for ext in _TS_EXTENSIONS]
    return out


def _resolve_js(
    specifier: str, importing_path: str, known_files: frozenset[str]
) -> tuple[str | None, UnresolvedReason | None]:
    # Bundler queries (`./logo.svg?react`, `./x.css?inline`) do not change what the file is.
    bare_path = specifier.split("?", 1)[0].split("#", 1)[0]
    if PurePosixPath(bare_path).suffix.lower() in _ASSET_EXTENSIONS:
        return None, UnresolvedReason.ASSET_IMPORT
    if not specifier.startswith("."):
        # Bare specifier. Could be an npm package or a tsconfig `paths` alias — telling them
        # apart requires build config we do not parse, so we decline rather than guess.
        reason = (
            UnresolvedReason.PATH_ALIAS
            if specifier.startswith("@") or "/" not in specifier
            else UnresolvedReason.EXTERNAL_PACKAGE
        )
        return None, reason

    base = (PurePosixPath(importing_path).parent / specifier).as_posix()
    normalized = PurePosixPath(_normalize(base))
    for candidate in _candidates_js(normalized):
        if candidate in known_files:
            return candidate, None
    return None, UnresolvedReason.MISSING_TARGET


@dataclass(frozen=True, slots=True)
class _PythonLayout:
    """Where absolute Python imports can start from, inferred from the files alone."""

    roots: tuple[str, ...]
    """Directories that hold a top-level package: the repository root, plus the parent of every
    package directory whose own parent is not a package — `src/` in a src layout,
    `packages/engine/src/` in a monorepo."""

    top_level_names: frozenset[str]
    """First segments that name something in this repository. An import starting with one of
    these that matches no file is a missing in-repo module, not a third-party package."""


def _parent(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _join(root: str, path: str) -> str:
    return f"{root}/{path}" if root else path


@lru_cache(maxsize=8)
def _python_layout(known_files: frozenset[str]) -> _PythonLayout:
    python_files = [path for path in known_files if path.endswith(".py")]
    package_dirs = {_parent(path) for path in python_files if path.endswith("/__init__.py")}
    roots = {""} | {_parent(d) for d in package_dirs if _parent(d) not in package_dirs}
    names: set[str] = set()
    for path in python_files:
        for root in roots:
            if root and not path.startswith(f"{root}/"):
                continue
            # The first segment under a root, whether a package, a namespace package (a directory
            # with no `__init__.py`) or a plain module.
            relative = path[len(root) + 1 :] if root else path
            names.add(relative.split("/", 1)[0].removesuffix(".py"))
    return _PythonLayout(tuple(sorted(roots)), frozenset(names))


def _module_files(base: str, known_files: frozenset[str]) -> list[str]:
    return [
        candidate for candidate in (f"{base}.py", f"{base}/__init__.py") if candidate in known_files
    ]


def _resolve_python(
    specifier: str, importing_path: str, known_files: frozenset[str]
) -> tuple[str | None, UnresolvedReason | None]:
    if specifier.startswith("."):
        # Relative: each leading dot is one package level up.
        dots = len(specifier) - len(specifier.lstrip("."))
        remainder = specifier[dots:]
        base = PurePosixPath(importing_path).parent
        for _ in range(dots - 1):
            base = base.parent
        target = base / remainder.replace(".", "/") if remainder else base
        found = _module_files(_normalize(target.as_posix()), known_files)
        return (found[0], None) if found else (None, UnresolvedReason.MISSING_TARGET)

    # Absolute. Resolving only from the repository root misfiled every import in a src-layout
    # or monorepo project as a third-party package — and an external package is not a hole, so
    # those files read as fully traced while none of their calls into the repo were counted.
    layout = _python_layout(known_files)
    roots = list(layout.roots)
    script_dir = _parent(importing_path)
    if _join(script_dir, "__init__.py") not in known_files and script_dir not in roots:
        # A file outside any package is run as a script, and Python puts its own directory
        # first on `sys.path`: `import helpers` beside `scripts/run.py` is `scripts/helpers.py`.
        roots.append(script_dir)

    module = specifier.replace(".", "/")
    found = sorted(
        {match for root in roots for match in _module_files(_join(root, module), known_files)}
    )
    if len(found) == 1:
        return found[0], None
    if found:
        return None, UnresolvedReason.AMBIGUOUS_MODULE
    if specifier.split(".", 1)[0] in layout.top_level_names:
        return None, UnresolvedReason.MISSING_TARGET
    # Matches nothing we have and starts with no name we know: a third-party package.
    return None, UnresolvedReason.EXTERNAL_PACKAGE


def _normalize(path: str) -> str:
    """Collapse `.` and `..` segments without touching the filesystem."""
    parts: list[str] = []
    for part in path.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)
