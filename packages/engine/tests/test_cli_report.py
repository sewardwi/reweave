"""The scan pipeline, the report, and the CLI.

The HTML report is a file a developer may forward to their lead, so it is treated as an
untrusted-input renderer: repository content reaches it, and repository content is attacker
controlled on a public-repo audit.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from reweave_engine.cli import (
    EXIT_FINDINGS,
    EXIT_NOTHING_TO_SCAN,
    EXIT_OK,
    EXIT_USAGE,
    main,
)
from reweave_engine.fingerprint import DEFAULT_MAX_BUCKET
from reweave_engine.report import SCHEMA_VERSION, Coverage, render_html
from reweave_engine.scan import discover_files, scan
from reweave_engine.structural import SAME_BODY_NOTE

DUPLICATED = """
def format_money(value):
    rounded = round(value * 100) / 100
    return f"{rounded:.2f}"


def render_total(items):
    total = len(items)
    return format_money(total)
"""

DUPLICATE_TWIN = """
def format_cash(amount):
    scaled = round(amount * 100) / 100
    return f"{scaled:.2f}"
"""

UNIQUE = """
def slugify(title):
    lowered = title.lower()
    return lowered.replace(" ", "-")
"""


def make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


class TestDiscovery:
    def test_finds_supported_sources(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"a.py": UNIQUE, "b.ts": "export const x = 1;"})
        assert set(discover_files(root)) == {"a.py", "b.ts"}

    def test_skips_vendored_and_generated_trees(self, tmp_path: Path) -> None:
        root = make_repo(
            tmp_path,
            {
                "a.py": UNIQUE,
                "node_modules/pkg/index.js": "export const y = 2;",
                ".venv/lib/mod.py": UNIQUE,
                "dist/bundle.js": "var z = 3;",
            },
        )
        assert set(discover_files(root)) == {"a.py"}

    def test_ignores_unsupported_languages(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"a.py": UNIQUE, "main.rs": "fn main() {}", "README.md": "hi"})
        assert set(discover_files(root)) == {"a.py"}


class TestScan:
    def test_finds_a_duplicate_cluster(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        report = scan(root, use_git=False)
        assert report.clusters
        assert report.total_removable_lines > 0

    def test_clean_repo_reports_no_clusters(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"a.py": UNIQUE})
        report = scan(root, use_git=False)
        assert report.clusters == []
        assert report.coverage.units_extracted == 1

    def test_churn_is_none_when_git_is_unavailable(self, tmp_path: Path) -> None:
        """Unavailable is not zero — a report showing '0 commits' for history it never read
        is stating something false."""
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        report = scan(root, use_git=False)
        assert report.coverage.churn_available is False
        assert all(cluster.churn is None for cluster in report.clusters)

    def test_top_limits_clusters(self, tmp_path: Path) -> None:
        files = {f"m{i}.py": DUPLICATE_TWIN.replace("format_cash", f"format_{i}") for i in range(6)}
        root = make_repo(tmp_path, files)
        assert len(scan(root, use_git=False, max_clusters=1).clusters) == 1

    def test_coverage_counts_are_reported(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        coverage = scan(root, use_git=False).coverage
        assert coverage.files_scanned == 2
        assert coverage.units_extracted == 3
        assert coverage.total_possible_pairs == 3

    def test_untraced_reasons_name_holes_not_external_packages(self, tmp_path: Path) -> None:
        """`import os` cannot hide a caller of repo code, so it never appears as a reason — it
        used to, whenever the same file had a real hole."""
        files = {
            "money.py": "import os\nimport helpers\n" + DUPLICATED,
            "cash.py": DUPLICATE_TWIN,
            "helpers.py": UNIQUE,
        }
        [cluster] = scan(make_repo(tmp_path, files), use_git=False).clusters
        assert not cluster.imports_traced
        assert cluster.untraced_reasons == ["namespace_import"]

    def test_finds_twins_that_differ_only_in_type_annotations(self, tmp_path: Path) -> None:
        """They score 45% structurally, where banding pairs them about three times in four.
        The same-body key makes them candidates, and duplicates, every time."""
        typed = (
            "export function barWidth({ value, extent }: "
            "{ value: number; extent: [number, number] }) {\n"
            "  const [low, high] = extent;\n"
            "  return Math.round(((value - low) / (high - low)) * 100);\n"
            "}\n"
        )
        files = {"table.ts": typed, "grid.ts": typed.replace("[number, number]", "Extent")}
        [cluster] = scan(make_repo(tmp_path, files), use_git=False).clusters
        [evidence] = cluster.evidence
        assert evidence.structural_percent < 70
        assert evidence.rationale.endswith(SAME_BODY_NOTE)

    def test_scan_is_deterministic(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        first, second = scan(root, use_git=False), scan(root, use_git=False)
        assert [c.cluster_id for c in first.clusters] == [c.cluster_id for c in second.clusters]
        assert first.total_removable_lines == second.total_removable_lines


class TestJson:
    def test_is_valid_and_schema_versioned(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        payload = json.loads(scan(root, use_git=False).to_json())
        assert payload["schema_version"] == SCHEMA_VERSION

    def test_measurements_carry_their_method(self, tmp_path: Path) -> None:
        """D17: no number appears without naming how it was computed."""
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        payload = json.loads(scan(root, use_git=False).to_json())
        cluster = payload["clusters"][0]
        assert cluster["score_method"]
        evidence = cluster["evidence"][0]
        assert evidence["structural_method"]
        assert evidence["textual_method"]

    def test_output_is_byte_stable_across_runs(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})

        def normalized() -> str:
            payload = json.loads(scan(root, use_git=False).to_json())
            payload.pop("generated_at")
            payload.pop("duration_seconds")
            return json.dumps(payload, sort_keys=True)

        assert normalized() == normalized()


class TestHtml:
    def test_escapes_hostile_repository_content(self, tmp_path: Path) -> None:
        """A repo is attacker-controlled input on a public audit; a shared report must not
        become a script-injection vector.

        The payload has to be *valid* source, or the parser rejects it and it never reaches the
        renderer — which would make this test pass for the wrong reason. So it rides in a string
        literal inside a function that really does get extracted, clustered, and quoted into the
        evidence block.
        """
        payload = '</pre></script><script>alert("xss")</script><img src=x onerror=alert(1)>'
        hostile = (
            f'def render_banner(value):\n    marker = "{payload}"\n    return marker + str(value)\n'
        )
        twin = f'def render_header(item):\n    token = "{payload}"\n    return token + str(item)\n'
        root = make_repo(tmp_path, {"evil.py": hostile, "twin.py": twin})
        report = scan(root, use_git=False)

        # The payload must actually be in the report, or this proves nothing.
        assert report.clusters, "fixture failed to produce a cluster"
        page = render_html(report, root=root)
        assert "alert(&quot;xss&quot;)" in page or "alert(" in page.replace("<script>", "")

        # Nothing executable survives.
        assert '<script>alert("xss")</script>' not in page
        assert "onerror=alert(1)>" not in page
        assert "&lt;script&gt;" in page

    def test_is_self_contained(self, tmp_path: Path) -> None:
        """No network at render or view time — the whole point of a local CLI (D10)."""
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        page = render_html(scan(root, use_git=False), root=root)
        assert "http://" not in page
        assert "https://" not in page
        assert "<link" not in page

    def test_renders_a_designed_empty_state(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"a.py": UNIQUE})
        page = render_html(scan(root, use_git=False), root=root)
        assert "No duplicate logic found" in page
        assert "proof of absence" in page

    def test_shows_unavailable_churn_as_a_dash(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        page = render_html(scan(root, use_git=False), root=root)
        assert "Commit counts are unavailable" in page

    def test_ships_a_table_view(self, tmp_path: Path) -> None:
        """Accessibility: every value reachable without reading a bar."""
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        page = render_html(scan(root, use_git=False), root=root)
        assert "Table view" in page
        assert "<table>" in page

    def test_defines_both_themes(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        page = render_html(scan(root, use_git=False), root=root)
        assert "prefers-color-scheme: dark" in page
        assert '[data-theme="dark"]' in page

    def test_can_omit_source_snippets(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        page = render_html(scan(root, use_git=False), root=root, with_code=False)
        assert "format_cash" in page  # names still shown
        assert "<pre>" not in page  # bodies are not


class TestCli:
    def test_no_subcommand_prints_help(self) -> None:
        assert main([]) == EXIT_USAGE

    def test_missing_directory_is_a_usage_error(self, tmp_path: Path) -> None:
        assert main(["scan", str(tmp_path / "nope")]) == EXIT_USAGE

    def test_directory_without_sources_exits_unavailable(self, tmp_path: Path) -> None:
        (tmp_path / "notes.md").write_text("hello", encoding="utf-8")
        assert main(["scan", str(tmp_path)]) == EXIT_NOTHING_TO_SCAN

    def test_clean_scan_exits_zero(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"a.py": UNIQUE})
        assert main(["scan", str(root), "--no-git", "--quiet"]) == EXIT_OK

    def test_findings_alone_do_not_fail(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        assert main(["scan", str(root), "--no-git", "--quiet"]) == EXIT_OK

    def test_fail_on_findings_exits_one(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        code = main(["scan", str(root), "--no-git", "--quiet", "--fail-on-findings"])
        assert code == EXIT_FINDINGS

    def test_fail_on_findings_is_quiet_when_clean(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"a.py": UNIQUE})
        code = main(["scan", str(root), "--no-git", "--quiet", "--fail-on-findings"])
        assert code == EXIT_OK

    def test_writes_both_outputs(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        out_json = tmp_path / "out" / "audit.json"
        out_html = tmp_path / "out" / "audit.html"
        main(
            [
                "scan",
                str(root),
                "--no-git",
                "--quiet",
                "--json",
                str(out_json),
                "--html",
                str(out_html),
            ]
        )
        assert json.loads(out_json.read_text())["schema_version"] == SCHEMA_VERSION
        assert out_html.read_text().startswith("<!doctype html>")


class TestWording:
    """Stage 1 compares structure. Nothing the report prints may claim more than that — not
    identical behavior, and not that a merge would be safe or wise (D16, D17)."""

    OVERCLAIMS = ("safe to consolidate", "copies of one behavior", "needs review")

    def test_html_claims_only_what_was_checked(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        page = render_html(scan(root, use_git=False), root=root).lower()
        for phrase in self.OVERCLAIMS:
            assert phrase not in page
        assert "these clusters match on structure" in page
        assert "imports traced" in page or "untraced imports" in page

    def test_cli_summary_claims_only_what_was_checked(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED, "cash.py": DUPLICATE_TWIN})
        main(["scan", str(root), "--no-git"])
        out = capsys.readouterr().out.lower()
        for phrase in (*self.OVERCLAIMS, "[safe]"):
            assert phrase not in out
        assert "matched on structure only" in out


class TestIncompleteScans:
    """A clean-looking result from an incomplete scan is the case where the note matters most."""

    @staticmethod
    def generated_family(tmp_path: Path) -> Path:
        # One more structurally identical function than a bucket may hold: every band bucket
        # overflows, so no pair is enumerated and nothing is found.
        body = "".join(
            f"def handler_{i}(event):\n    payload = event + 1\n    return payload\n\n\n"
            for i in range(DEFAULT_MAX_BUCKET + 1)
        )
        return make_repo(tmp_path, {"generated.py": body})

    def test_oversized_groups_reach_the_report(self, tmp_path: Path) -> None:
        report = scan(self.generated_family(tmp_path), use_git=False)
        assert report.clusters == []
        assert report.coverage.units_in_oversized_buckets == DEFAULT_MAX_BUCKET + 1
        assert report.coverage.oversized_buckets > 0

    def test_empty_html_still_says_the_scan_was_incomplete(self, tmp_path: Path) -> None:
        root = self.generated_family(tmp_path)
        page = render_html(scan(root, use_git=False), root=root)
        assert "No duplicate logic found" in page
        assert "This scan was incomplete" in page
        assert "Some matches were not compared" in page

    def test_empty_cli_summary_still_says_the_scan_was_incomplete(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["scan", str(self.generated_family(tmp_path)), "--no-git"])
        assert "too large to compare" in capsys.readouterr().out


class TestTsxScan:
    BADGE = """export function Badge({ count }: { count: number }) {
  const label = count > 99 ? "99+" : String(count);
  return (
    <span className="badge" title={label}>
      {count > 0 && <strong>{label}</strong>}
    </span>
  );
}
"""

    def test_scan_fingerprints_and_inspects_tsx_with_the_tsx_grammar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import reweave_engine.scan as scan_module

        inspected: list[bool] = []
        real_dispatch = scan_module.dispatches_through_self

        def dispatch(source: str, language: object, *, tsx: bool = False) -> bool:
            inspected.append(tsx)
            return real_dispatch(source, language, tsx=tsx)  # type: ignore[arg-type]

        monkeypatch.setattr(scan_module, "dispatches_through_self", dispatch)
        twin = self.BADGE.replace("Badge", "Pill").replace("label", "text")
        root = make_repo(tmp_path, {"Badge.tsx": self.BADGE, "Pill.tsx": twin})
        report = scan(root, use_git=False)
        assert report.clusters
        # The plain TypeScript grammar reads JSX as errors, so a clean parse is the evidence.
        assert report.coverage.units_by_language == {"tsx": 2}
        assert report.coverage.unit_parse_errors_by_language == {}
        assert inspected and all(inspected)


class TestParseErrorCoverage:
    """How many functions were compared on a partial syntax tree, per grammar. A wrong grammar
    once put 44% of a repository's functions there, and nothing in the report said so."""

    # Class methods with TypeScript annotations do not parse outside their class.
    METHODS = "".join(
        f"class Store{i} {{\n"
        f"  public load{i}(key: string): number {{\n"
        "    const size = key.length;\n"
        "    return size + 1;\n"
        "  }\n"
        "}\n"
        for i in range(3)
    )

    def test_counts_reach_the_report(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"store.ts": self.METHODS, "money.py": DUPLICATED})
        coverage = scan(root, use_git=False).coverage
        assert coverage.units_by_language["typescript"] == 3
        assert coverage.unit_parse_errors_by_language == {"typescript": 3}
        assert "python" not in coverage.unit_parse_errors_by_language

    def test_summary_names_only_languages_over_the_line(self) -> None:
        coverage = Coverage(
            files_scanned=10,
            units_extracted=1200,
            lines_in_units=9000,
            candidate_pairs=0,
            total_possible_pairs=0,
            candidates_truncated=False,
            files_fully_resolved=10,
            units_by_language={"python": 1000, "typescript": 200},
            # 1% of the Python is under the line; 17% of the TypeScript is over it.
            unit_parse_errors_by_language={"python": 10, "typescript": 34},
        )
        assert coverage.parse_error_summary() == "TypeScript 34 of 200 (17%)"

    def test_cli_and_html_say_so(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        root = make_repo(tmp_path, {"store.ts": self.METHODS})
        main(["scan", str(root), "--no-git"])
        assert "did not parse cleanly" in capsys.readouterr().out
        page = render_html(scan(root, use_git=False), root=root)
        assert "Some functions did not parse cleanly" in page
        assert "TypeScript 3 of 3 (100%)" in page

    def test_a_clean_scan_says_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = make_repo(tmp_path, {"money.py": DUPLICATED})
        main(["scan", str(root), "--no-git"])
        assert "parse cleanly" not in capsys.readouterr().out
