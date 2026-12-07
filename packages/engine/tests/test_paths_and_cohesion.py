"""Two fixes driven by a real-repo walkthrough that scored precision@10 = 0.20.

Five of eight false positives were duplicated test code, and one cluster had a non-duplicate
dragged in by transitive linking. These tests pin both behaviors.
"""

from __future__ import annotations

from pathlib import Path

from reweave_engine.cluster import measure_cohesion, rank_clusters
from reweave_engine.cluster.clustering import build_clusters
from reweave_engine.paths import is_test_path
from reweave_engine.scan import discover_files, scan
from reweave_shared import (
    ConsolidationAdvice,
    Finding,
    Language,
    Measurement,
    PairMetrics,
    Verdict,
)
from reweave_shared.findings import CodeUnit, Span

DUP_A = """
def format_money(value):
    rounded = round(value * 100) / 100
    return f"{rounded:.2f}"
"""

DUP_B = """
def format_cash(amount):
    scaled = round(amount * 100) / 100
    return f"{scaled:.2f}"
"""


def make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def unit(path: str, name: str, start: int = 1, lines: int = 10) -> CodeUnit:
    return CodeUnit(
        path=path,
        span=Span(start_line=start, end_line=start + lines - 1),
        language=Language.PYTHON,
        name=name,
        content_hash=f"sha256:{path}:{name}",
    )


def dup(left: CodeUnit, right: CodeUnit, structural: float = 1.0) -> Finding:
    return Finding(
        left=left,
        right=right,
        metrics=PairMetrics(
            structural=Measurement(value=structural, method="normalized_ast_shingle_jaccard_v1"),
            textual=Measurement(value=0.5, method="token_jaccard_v1"),
        ),
        verdict=Verdict.DUPLICATE,
        advice=ConsolidationAdvice(recommended=True, rationale="same package"),
    )


class TestIsTestPath:
    def test_recognises_test_directories(self) -> None:
        assert is_test_path("tests/test_dataset.py")
        assert is_test_path("src/__tests__/widget.spec.ts")
        assert is_test_path("app/spec/models_spec.rb")

    def test_recognises_test_filenames(self) -> None:
        assert is_test_path("pkg/test_configs.py")
        assert is_test_path("src/money.test.ts")
        assert is_test_path("src/money_test.go")
        assert is_test_path("conftest.py")

    def test_recognises_bare_test_modules(self) -> None:
        """date-fns keeps one `test.ts` beside each function's `index.ts`."""
        assert is_test_path("src/addDays/test.ts")
        assert is_test_path("src/locale/en-US/tests.ts")
        assert is_test_path("scripts/test.js")
        assert is_test_path("polls/tests.py")

    def test_leaves_production_code_alone(self) -> None:
        assert not is_test_path("src/click/core.py")
        assert not is_test_path("httpx/_client.py")
        assert not is_test_path("src/latest.py")
        assert not is_test_path("src/protest/manifest.py")
        assert not is_test_path("src/addDays/index.ts")
        assert not is_test_path("src/contest.ts")

    def test_a_bare_python_test_module_is_application_code(self) -> None:
        """hatch's `test` environment and superset's `test` command, both measured."""
        assert not is_test_path("src/hatch/env/internal/test.py")
        assert not is_test_path("superset/cli/test.py")


class TestScanExcludesTests:
    def test_tests_are_skipped_by_default(self, tmp_path: Path) -> None:
        root = make_repo(
            tmp_path,
            {"src/money.py": DUP_A, "tests/test_money.py": DUP_A, "src/cash.py": DUP_B},
        )
        assert set(discover_files(root)) == {"src/money.py", "src/cash.py"}

    def test_include_tests_restores_them(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"src/money.py": DUP_A, "tests/test_money.py": DUP_A})
        found = discover_files(root, include_tests=True)
        assert "tests/test_money.py" in found

    def test_duplicated_tests_do_not_become_clusters(self, tmp_path: Path) -> None:
        """The dominant real-world false positive: parallel test cases repeating on purpose."""
        cases = {
            f"tests/test_case_{i}.py": DUP_A.replace("format_money", f"test_thing_{i}")
            for i in range(5)
        }
        root = make_repo(tmp_path, cases)
        assert scan(root, use_git=False).clusters == []

    def test_the_same_duplication_is_found_when_opted_in(self, tmp_path: Path) -> None:
        cases = {
            f"tests/test_case_{i}.py": DUP_A.replace("format_money", f"test_thing_{i}")
            for i in range(5)
        }
        root = make_repo(tmp_path, cases)
        assert scan(root, use_git=False, include_tests=True).clusters


class TestCohesion:
    def test_fully_matched_cluster_is_dense(self) -> None:
        a, b = unit("a.py", "f"), unit("b.py", "g")
        findings = [dup(a, b)]
        cluster = build_clusters(findings)[0]
        cohesion = measure_cohesion(cluster, findings)
        assert cohesion.edge_density == 1.0
        assert cohesion.is_fully_connected

    def test_transitive_chain_is_reported_as_sparse(self) -> None:
        """The real defect: A-B and B-C matched, A-C never did, yet all three ship as one
        cluster. Density exposes it; without this the report claims three interchangeable units.
        """
        a, b, c = unit("a.py", "f"), unit("b.py", "g"), unit("c.py", "h")
        findings = [dup(a, b), dup(b, c)]
        cluster = build_clusters(findings)[0]
        cohesion = measure_cohesion(cluster, findings)
        assert len(cluster.units) == 3
        assert cohesion.edge_density < 1.0
        assert not cohesion.is_fully_connected

    def test_weakest_edge_names_the_suspect_pair(self) -> None:
        a, b, c = unit("a.py", "f"), unit("b.py", "g"), unit("c.py", "h")
        findings = [dup(a, b, structural=1.0), dup(b, c, structural=0.72)]
        cohesion = measure_cohesion(build_clusters(findings)[0], findings)
        assert cohesion.weakest_edge == 0.72
        assert cohesion.weakest_pair == ("g", "h")

    def test_ranked_clusters_carry_cohesion(self) -> None:
        a, b, c = unit("a.py", "f"), unit("b.py", "g"), unit("c.py", "h")
        ranked = rank_clusters([dup(a, b), dup(b, c)])
        assert ranked[0].cohesion.edge_density < 1.0

    def test_report_exposes_cohesion(self, tmp_path: Path) -> None:
        root = make_repo(tmp_path, {"src/money.py": DUP_A, "src/cash.py": DUP_B})
        report = scan(root, use_git=False)
        assert report.clusters
        cluster = report.clusters[0]
        assert 0.0 <= cluster.edge_density <= 1.0
        assert 0.0 <= cluster.weakest_edge <= 1.0


class TestDispatchSignal:
    """The signal must inform, never decide. A rule that rejected self-dispatching bodies would
    have destroyed a real true positive found in the same audit that motivated the signal."""

    POLYMORPHIC = (
        "class MatchingDecoder:\n"
        "    def __init__(self, code, p):\n"
        "        self.code = code\n"
        "        self._built = self._build()\n"
    )

    PLAIN = (
        "def add_prices(items):\n"
        "    total = 0\n"
        "    for item in items:\n"
        "        total += item.price\n"
        "    return total\n"
    )

    def test_detects_self_dispatch(self) -> None:
        from reweave_engine.signals import dispatches_through_self

        assert dispatches_through_self(self.POLYMORPHIC, Language.PYTHON)

    def test_plain_code_is_not_flagged(self) -> None:
        from reweave_engine.signals import dispatches_through_self

        assert not dispatches_through_self(self.PLAIN, Language.PYTHON)

    def test_detects_this_in_typescript(self) -> None:
        from reweave_engine.signals import dispatches_through_self

        source = "class W { render() { const x = this.build(); return x; } }"
        assert dispatches_through_self(source, Language.TYPESCRIPT)

    def test_signal_does_not_change_the_verdict(self, tmp_path: Path) -> None:
        """Both units dispatch through self and are still reported as a duplicate cluster."""
        left = (
            "class A:\n"
            "    def decode_batch(self, shots):\n"
            "        out = []\n"
            "        for shot in shots:\n"
            "            out.append(self.decode(shot))\n"
            "        return out\n"
        )
        right = (
            "class B:\n"
            "    def decode_batch(self, samples):\n"
            "        results = []\n"
            "        for sample in samples:\n"
            "            results.append(self.decode(sample))\n"
            "        return results\n"
        )
        root = make_repo(tmp_path, {"src/a.py": left, "src/b.py": right})
        report = scan(root, use_git=False)
        assert report.clusters, "self-dispatch must not suppress a genuine duplicate"
        assert report.clusters[0].dispatches_through_self is True
