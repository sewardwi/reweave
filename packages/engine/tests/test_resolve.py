"""Call-site resolution, and the property that matters more than coverage: never guess.

Several tests below assert that we *miss* a call site. That is the point. A construct we cannot
follow must mark its file unresolved so Phase 4 declines to rewrite it — the failure mode we are
protecting against is a confident wrong answer, not an incomplete one.
"""

from __future__ import annotations

from reweave_engine.resolve import (
    Unresolved,
    UnresolvedReason,
    build_symbol_graph,
    extract_imports,
    resolve_specifier,
)
from reweave_shared import Language

TS_FILES = {
    "src/money.ts": """
export function formatMoney(value: number): string {
  const rounded = Math.round(value * 100) / 100;
  return rounded.toFixed(2);
}
""",
    "src/cart.ts": """
import { formatMoney } from './money';
export function renderTotal(items: Item[]): string {
  const total = items.length;
  return formatMoney(total);
}
""",
    "src/invoice.ts": """
import { formatMoney as fmt } from './money';
export function renderInvoice(x: number): string {
  const label = fmt(x);
  return label;
}
""",
}

PY_FILES = {
    "pkg/money.py": """
def format_money(value):
    rounded = round(value * 100) / 100
    return f"{rounded:.2f}"
""",
    "pkg/cart.py": """
from .money import format_money

def render_total(items):
    total = len(items)
    return format_money(total)
""",
    "pkg/invoice.py": """
from pkg.money import format_money as fmt

def render_invoice(x):
    label = fmt(x)
    return label
""",
}


class TestSpecifierResolution:
    def test_relative_ts_resolves_through_extensions(self) -> None:
        known = frozenset({"src/money.ts"})
        path, reason = resolve_specifier("./money", "src/cart.ts", known, Language.TYPESCRIPT)
        assert path == "src/money.ts"
        assert reason is None

    def test_relative_ts_resolves_to_index_file(self) -> None:
        known = frozenset({"src/money/index.ts"})
        path, _ = resolve_specifier("./money", "src/cart.ts", known, Language.TYPESCRIPT)
        assert path == "src/money/index.ts"

    def test_parent_traversal(self) -> None:
        known = frozenset({"src/lib/money.ts"})
        path, _ = resolve_specifier("../lib/money", "src/ui/cart.ts", known, Language.TYPESCRIPT)
        assert path == "src/lib/money.ts"

    def test_bare_specifier_is_declined_not_guessed(self) -> None:
        """A tsconfig `paths` alias and an npm package look identical without build config."""
        path, reason = resolve_specifier(
            "@app/money", "src/cart.ts", frozenset(), Language.TYPESCRIPT
        )
        assert path is None
        assert reason is UnresolvedReason.PATH_ALIAS

    def test_missing_relative_target_is_reported(self) -> None:
        path, reason = resolve_specifier("./gone", "src/cart.ts", frozenset(), Language.TYPESCRIPT)
        assert path is None
        assert reason is UnresolvedReason.MISSING_TARGET

    def test_python_relative_import(self) -> None:
        known = frozenset({"pkg/money.py"})
        path, _ = resolve_specifier(".money", "pkg/cart.py", known, Language.PYTHON)
        assert path == "pkg/money.py"

    def test_python_package_init(self) -> None:
        known = frozenset({"pkg/money/__init__.py"})
        path, _ = resolve_specifier("pkg.money", "app/main.py", known, Language.PYTHON)
        assert path == "pkg/money/__init__.py"

    def test_python_third_party_is_external(self) -> None:
        path, reason = resolve_specifier("httpx", "pkg/cart.py", frozenset(), Language.PYTHON)
        assert path is None
        assert reason is UnresolvedReason.EXTERNAL_PACKAGE

    def test_python_src_layout_resolves(self) -> None:
        """Resolving only from the repository root filed this as a third-party package."""
        known = frozenset({"src/app/__init__.py", "src/app/money.py", "src/app/cart.py"})
        path, reason = resolve_specifier("app.money", "src/app/cart.py", known, Language.PYTHON)
        assert (path, reason) == ("src/app/money.py", None)

    def test_python_monorepo_package_roots_resolve(self) -> None:
        known = frozenset(
            {
                "packages/engine/src/engine/__init__.py",
                "packages/engine/src/engine/scan.py",
                "packages/shared/src/shared/__init__.py",
                "packages/shared/src/shared/findings.py",
            }
        )
        path, _ = resolve_specifier(
            "shared.findings", "packages/engine/src/engine/scan.py", known, Language.PYTHON
        )
        assert path == "packages/shared/src/shared/findings.py"

    def test_python_name_under_two_roots_is_ambiguous_not_guessed(self) -> None:
        """Two services, each with a top-level `app`. Which one runs depends on sys.path."""
        known = frozenset(
            {
                "billing/app/__init__.py",
                "billing/app/models.py",
                "search/app/__init__.py",
                "search/app/models.py",
            }
        )
        path, reason = resolve_specifier(
            "app.models", "billing/app/__init__.py", known, Language.PYTHON
        )
        assert path is None
        assert reason is UnresolvedReason.AMBIGUOUS_MODULE

    def test_python_missing_module_of_an_in_repo_package_is_not_external(self) -> None:
        known = frozenset({"src/app/__init__.py", "src/app/cart.py"})
        path, reason = resolve_specifier("app.gone", "src/app/cart.py", known, Language.PYTHON)
        assert path is None
        assert reason is UnresolvedReason.MISSING_TARGET

    def test_python_script_imports_its_sibling(self) -> None:
        """`python scripts/run.py` puts scripts/ first on sys.path."""
        known = frozenset({"scripts/run.py", "scripts/helpers.py"})
        path, _ = resolve_specifier("helpers", "scripts/run.py", known, Language.PYTHON)
        assert path == "scripts/helpers.py"

    def test_python_package_module_does_not_import_its_sibling_by_bare_name(self) -> None:
        """Inside a package, `import helpers` is absolute (Python 3) — not the sibling file."""
        known = frozenset({"pkg/__init__.py", "pkg/run.py", "pkg/helpers.py"})
        path, reason = resolve_specifier("helpers", "pkg/run.py", known, Language.PYTHON)
        assert path is None
        assert reason is UnresolvedReason.EXTERNAL_PACKAGE


class TestImportExtraction:
    def test_named_and_aliased_ts_imports(self) -> None:
        result = extract_imports(TS_FILES["src/invoice.ts"], "src/invoice.ts", Language.TYPESCRIPT)
        assert [(i.local_name, i.source_name) for i in result.imports] == [("fmt", "formatMoney")]

    def test_dynamic_import_is_recorded(self) -> None:
        source = "export async function lazy(n: string) {\n  return await import(n);\n}"
        result = extract_imports(source, "src/lazy.ts", Language.TYPESCRIPT)
        assert [u.reason for u in result.unresolved] == [UnresolvedReason.DYNAMIC_IMPORT]

    def test_static_import_call_is_not_flagged(self) -> None:
        source = "const m = require('./money');\nexport function f() { return m; }"
        result = extract_imports(source, "src/f.js", Language.JAVASCRIPT)
        assert result.unresolved == []

    def test_star_reexport_is_recorded(self) -> None:
        result = extract_imports("export * from './money';", "src/index.ts", Language.TYPESCRIPT)
        assert [u.reason for u in result.unresolved] == [UnresolvedReason.STAR_REEXPORT]

    def test_python_from_import_records_only_the_imported_names(self) -> None:
        """The module itself used to come back as an imported name too, double-counting every
        unresolved absolute from-import in the report's coverage figures."""
        result = extract_imports("from a.b import c, d as e\n", "pkg/x.py", Language.PYTHON)
        assert [(i.local_name, i.source_name, i.specifier) for i in result.imports] == [
            ("c", "c", "a.b"),
            ("e", "d", "a.b"),
        ]

    def test_python_wildcard_is_recorded(self) -> None:
        result = extract_imports("from .money import *", "pkg/star.py", Language.PYTHON)
        assert [u.reason for u in result.unresolved] == [UnresolvedReason.WILDCARD_IMPORT]

    def test_unparseable_input_does_not_raise(self) -> None:
        assert extract_imports("import { from", "src/x.ts", Language.TYPESCRIPT) is not None


class TestSymbolGraph:
    def test_finds_call_sites_across_files(self) -> None:
        graph = build_symbol_graph(TS_FILES)
        assert graph.call_site_count("src/money.ts", "formatMoney") == 2

    def test_follows_import_aliases(self) -> None:
        """`import { formatMoney as fmt }` then `fmt(x)` is a call site of formatMoney."""
        graph = build_symbol_graph(TS_FILES)
        callers = {ref.from_path for ref in graph.call_sites("src/money.ts", "formatMoney")}
        assert callers == {"src/cart.ts", "src/invoice.ts"}

    def test_python_relative_and_absolute_imports(self) -> None:
        graph = build_symbol_graph(PY_FILES)
        callers = {ref.from_path for ref in graph.call_sites("pkg/money.py", "format_money")}
        assert callers == {"pkg/cart.py", "pkg/invoice.py"}

    def test_recursive_calls_are_not_call_sites(self) -> None:
        files = {
            "pkg/f.py": (
                "def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\n"
            )
        }
        graph = build_symbol_graph(files)
        assert graph.call_site_count("pkg/f.py", "fact") == 0

    def test_method_calls_are_out_of_scope_not_unresolved(self) -> None:
        """Counting every `self.x()` as unresolved would bury the genuine holes."""
        files = {
            "pkg/c.py": (
                "class Client:\n"
                "    def send(self, request):\n"
                "        prepared = self.prepare(request)\n"
                "        return prepared\n"
            )
        }
        graph = build_symbol_graph(files)
        assert graph.unresolved == []
        assert graph.is_fully_resolved("pkg/c.py")


class TestNeverGuess:
    """The load-bearing property: a hole we cannot see through marks the file unresolved."""

    def test_wildcard_import_hides_a_call_and_says_so(self) -> None:
        files = dict(PY_FILES)
        files["pkg/star.py"] = (
            "from .money import *\n\ndef render(x):\n    return format_money(x)\n"
        )
        graph = build_symbol_graph(files)

        # We genuinely miss this call site...
        assert "pkg/star.py" not in {
            ref.from_path for ref in graph.call_sites("pkg/money.py", "format_money")
        }
        # ...and we know it, so Phase 4 will not rewrite this file.
        assert not graph.is_fully_resolved("pkg/star.py")

    def test_namespace_import_hides_a_call_and_says_so(self) -> None:
        files = dict(PY_FILES)
        files["pkg/ns.py"] = (
            "import pkg.money\n\ndef render(x):\n    return pkg.money.format_money(x)\n"
        )
        graph = build_symbol_graph(files)
        assert not graph.is_fully_resolved("pkg/ns.py")

    def test_aliased_namespace_import_hides_a_call_and_says_so(self) -> None:
        """`import pkg.money as m` used to keep " as m" in the specifier, match no file, and be
        filed as an external package — so the file read as fully traced while `m.format_money()`
        went uncounted."""
        files = dict(PY_FILES)
        files["pkg/alias.py"] = (
            "import pkg.money as m\n\ndef render(x):\n    return m.format_money(x)\n"
        )
        graph = build_symbol_graph(files)
        assert not graph.is_fully_resolved("pkg/alias.py")
        assert [(item.reason, item.specifier) for item in graph.unresolved_for("pkg/alias.py")] == [
            (UnresolvedReason.NAMESPACE_IMPORT, "pkg.money")
        ]

    def test_aliased_external_import_is_not_a_hole(self) -> None:
        """`import numpy as np` cannot hide a caller of repo code, and must not block the file."""
        files = dict(PY_FILES)
        files["pkg/ext.py"] = "import numpy as np\n\ndef render(x):\n    return np.round(x)\n"
        graph = build_symbol_graph(files)
        assert graph.is_fully_resolved("pkg/ext.py")

    def test_from_import_of_a_submodule_hides_a_call_and_says_so(self) -> None:
        """`from pkg import money` binds a module; `money.format_money()` is a call we miss."""
        files = dict(PY_FILES)
        files["pkg/sub.py"] = (
            "from pkg import money\n\ndef render(x):\n    return money.format_money(x)\n"
        )
        graph = build_symbol_graph(files)
        assert [(item.reason, item.specifier) for item in graph.unresolved_for("pkg/sub.py")] == [
            (UnresolvedReason.NAMESPACE_IMPORT, "pkg.money")
        ]

    def test_relative_from_import_of_a_submodule_says_so(self) -> None:
        files = dict(PY_FILES)
        files["pkg/rel.py"] = "from . import money as m\n\ndef render(x):\n    return m.f(x)\n"
        graph = build_symbol_graph(files)
        assert [(item.reason, item.specifier) for item in graph.unresolved_for("pkg/rel.py")] == [
            (UnresolvedReason.NAMESPACE_IMPORT, ".money")
        ]

    def test_from_import_of_a_function_is_not_a_hole(self) -> None:
        graph = build_symbol_graph(PY_FILES)
        assert graph.is_fully_resolved("pkg/cart.py")
        assert graph.is_fully_resolved("pkg/invoice.py")

    def test_src_layout_call_sites_are_counted(self) -> None:
        """Every absolute import in a src layout used to read as external: the file looked fully
        traced while its calls into the repository were never counted."""
        files = {
            "src/app/__init__.py": "",
            "src/app/money.py": PY_FILES["pkg/money.py"],
            "src/app/cart.py": PY_FILES["pkg/cart.py"].replace(".money", "app.money"),
        }
        graph = build_symbol_graph(files)
        assert graph.call_site_count("src/app/money.py", "format_money") == 1
        assert graph.is_fully_resolved("src/app/cart.py")

    def test_commonjs_require_of_a_repo_file_hides_calls_and_says_so(self) -> None:
        files = dict(TS_FILES)
        files["src/legacy.js"] = (
            "const money = require('./money');\nfunction r(x) { return money.formatMoney(x); }\n"
        )
        holes = build_symbol_graph(files).unresolved_for("src/legacy.js")
        assert [(item.reason, item.specifier) for item in holes] == [
            (UnresolvedReason.NAMESPACE_IMPORT, "./money")
        ]

    def test_require_of_a_package_is_classified_like_an_import_of_it(self) -> None:
        """Not a namespace hole: whatever a bare specifier is, it is not a repo file."""
        required = build_symbol_graph({"src/a.js": "const m = require('lodash/chunk');\n"})
        imported = build_symbol_graph({"src/a.js": "import * as m from 'lodash/chunk';\n"})
        assert [u.reason for u in required.unresolved] == [u.reason for u in imported.unresolved]
        assert UnresolvedReason.NAMESPACE_IMPORT not in required.unresolved_by_reason

    def test_ts_namespace_import_is_unresolved(self) -> None:
        files = dict(TS_FILES)
        files["src/ns.ts"] = (
            "import * as money from './money';\n"
            "export function r(x: number) { return money.formatMoney(x); }"
        )
        graph = build_symbol_graph(files)
        assert not graph.is_fully_resolved("src/ns.ts")

    def test_clean_files_stay_fully_resolved(self) -> None:
        graph = build_symbol_graph(TS_FILES)
        assert all(graph.is_fully_resolved(path) for path in TS_FILES)

    def test_unresolved_records_carry_a_reason_and_location(self) -> None:
        files = {"src/lazy.ts": "export async function f(n: string) {\n  return import(n);\n}"}
        graph = build_symbol_graph(files)
        assert len(graph.unresolved) == 1
        item = graph.unresolved[0]
        assert item.reason is UnresolvedReason.DYNAMIC_IMPORT
        assert item.path == "src/lazy.ts"
        assert item.line > 0

    def test_graph_is_deterministic(self) -> None:
        first = build_symbol_graph(TS_FILES)
        second = build_symbol_graph(TS_FILES)
        assert first.references == second.references
        assert first.unresolved == second.unresolved


class TestLookupIndex:
    """Lookups go through an index built once; it must never answer from a stale graph."""

    def test_index_matches_a_linear_scan(self) -> None:
        files = dict(PY_FILES)
        files["pkg/star.py"] = (
            "from .money import *\n\ndef render(x):\n    return format_money(x)\n"
        )
        graph = build_symbol_graph(files)
        for path in files:
            assert graph.unresolved_for(path) == [u for u in graph.unresolved if u.path == path]
        expected = [
            r
            for r in graph.references
            if r.target_path == "pkg/money.py" and r.name == "format_money"
        ]
        assert graph.call_sites("pkg/money.py", "format_money") == expected

    def test_records_added_after_a_query_are_seen(self) -> None:
        graph = build_symbol_graph(TS_FILES)
        assert graph.is_fully_resolved("src/cart.ts")
        graph.unresolved.append(
            Unresolved(UnresolvedReason.DYNAMIC_IMPORT, "import", "src/cart.ts", 3)
        )
        assert not graph.is_fully_resolved("src/cart.ts")

    def test_returned_lists_do_not_alias_the_index(self) -> None:
        graph = build_symbol_graph(TS_FILES)
        graph.call_sites("src/money.ts", "formatMoney").clear()
        assert graph.call_site_count("src/money.ts", "formatMoney") == 2
