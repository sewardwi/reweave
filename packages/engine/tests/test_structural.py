"""AST-structural detector behavior at the pair level."""

import pytest

import reweave_engine.structural as structural
from reweave_engine.detector import LoadedUnit
from reweave_engine.normalize import NormalizedUnit
from reweave_engine.structural import (
    DEFAULT_DUPLICATE_THRESHOLD as DUPLICATE_THRESHOLD,
)
from reweave_engine.structural import SAME_BODY_NOTE, AstStructuralDetector
from reweave_shared import Language, Verdict
from reweave_shared.findings import CodeUnit, Span


def load(name: str, text: str, language: Language = Language.PYTHON) -> LoadedUnit:
    suffix = "py" if language is Language.PYTHON else "ts"
    return LoadedUnit(
        unit=CodeUnit(
            path=f"src/{name}.{suffix}",
            span=Span(start_line=1, end_line=max(1, text.count("\n"))),
            language=language,
            name=name,
            content_hash=f"sha256:{name}",
        ),
        text=text,
    )


CLAMP_A = "def clamp(value, low, high):\n    if value < low:\n        return low\n    return value"
CLAMP_B = (
    "def bound(n, minimum, maximum):\n    if n < minimum:\n        return minimum\n    return n"
)
RANGE_INCLUSIVE = "def in_range(v, lo, hi):\n    return lo <= v <= hi\n"
RANGE_EXCLUSIVE = "def within(v, lo, hi):\n    return lo < v < hi\n"
UNRELATED = "def slugify(title):\n    return title.lower().replace(' ', '-')\n"


class TestVerdicts:
    def test_renamed_duplicate_is_found(self) -> None:
        finding = AstStructuralDetector().judge(load("a", CLAMP_A), load("b", CLAMP_B))
        assert finding.verdict is Verdict.DUPLICATE
        assert finding.metrics.structural.value == 1.0

    def test_unrelated_code_is_rejected(self) -> None:
        finding = AstStructuralDetector().judge(load("a", CLAMP_A), load("c", UNRELATED))
        assert finding.verdict is Verdict.NOT_DUPLICATE

    def test_bounds_difference_is_not_a_duplicate(self) -> None:
        finding = AstStructuralDetector().judge(
            load("a", RANGE_INCLUSIVE), load("b", RANGE_EXCLUSIVE)
        )
        assert finding.verdict is not Verdict.DUPLICATE


class TestContracts:
    def test_metrics_name_their_methods(self) -> None:
        finding = AstStructuralDetector().judge(load("a", CLAMP_A), load("b", CLAMP_B))
        assert finding.metrics.structural.method == "normalized_ast_shingle_jaccard_v1"
        assert finding.metrics.textual.method
        assert finding.metrics.embedding is None

    def test_never_recommends_consolidation(self) -> None:
        """Stage 1 has no repository context, so it cannot evaluate any D16 exclusion."""
        finding = AstStructuralDetector().judge(load("a", CLAMP_A), load("b", CLAMP_B))
        assert finding.advice is not None
        assert not finding.advice.recommended
        assert not finding.is_remediable

    def test_uncertain_band_discards_rather_than_guesses(self) -> None:
        detector = AstStructuralDetector(duplicate_threshold=0.99, uncertain_band=0.99)
        finding = detector.judge(load("a", CLAMP_A), load("c", UNRELATED))
        assert finding.verdict is Verdict.UNCERTAIN
        assert not finding.is_surfaceable

    def test_is_deterministic(self) -> None:
        detector = AstStructuralDetector()
        first = detector.judge(load("a", CLAMP_A), load("b", CLAMP_B))
        second = detector.judge(load("a", CLAMP_A), load("b", CLAMP_B))
        assert first.metrics == second.metrics
        assert first.verdict == second.verdict


class TestTokenMemo:
    def test_each_unit_is_normalized_once_across_its_pairs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A unit in thirteen candidate pairs used to be parsed thirteen times."""
        seen: list[str] = []
        real = structural.normalize_unit

        def counting(
            source: str, language: Language, *, tsx: bool = False, indexed: bool = True
        ) -> NormalizedUnit:
            seen.append(source)
            return real(source, language, tsx=tsx, indexed=indexed)

        monkeypatch.setattr(structural, "normalize_unit", counting)
        detector = AstStructuralDetector()
        a, b, c = load("a", CLAMP_A), load("b", CLAMP_B), load("c", UNRELATED)
        detector.judge(a, b)
        detector.judge(a, c)
        detector.judge(b, c)
        assert sorted(seen) == sorted([CLAMP_A, CLAMP_B, UNRELATED])

    def test_memo_is_keyed_by_text_not_by_the_callers_hash(self) -> None:
        """`content_hash` is whatever the caller wrote — the benchmark writes placeholders.
        Two different bodies sharing one must not share tokens."""
        detector = AstStructuralDetector()
        first, second = load("same", CLAMP_A), load("same", UNRELATED)
        assert first.unit.content_hash == second.unit.content_hash
        assert detector.judge(first, second).verdict is Verdict.NOT_DUPLICATE


BADGE_TSX = """export function Badge({ count }: { count: number }) {
  const label = count > 99 ? "99+" : String(count);
  return (
    <span className="badge" title={label}>
      {count > 0 && <strong>{label}</strong>}
    </span>
  );
}"""


def load_at(path: str, text: str) -> LoadedUnit:
    return LoadedUnit(
        unit=CodeUnit(
            path=path,
            span=Span(start_line=1, end_line=max(1, text.count("\n"))),
            language=Language.TYPESCRIPT,
            name=path,
            content_hash=f"sha256:{path}",
        ),
        text=text,
    )


class TestTsxGrammar:
    """The plain TypeScript grammar reads JSX as a run of parse errors. Every `.tsx` unit was
    normalized that way until the grammar followed the file extension."""

    def test_tsx_units_are_normalized_with_the_tsx_grammar(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grammars: dict[str, bool] = {}
        real = structural.normalize_unit

        def recording(
            source: str, language: Language, *, tsx: bool = False, indexed: bool = True
        ) -> NormalizedUnit:
            normalized = real(source, language, tsx=tsx, indexed=indexed)
            grammars[source] = tsx
            assert "ERROR" not in normalized.tokens
            return normalized

        monkeypatch.setattr(structural, "normalize_unit", recording)
        plain = "export function f(x: unknown) {\n  const n = <number>x;\n  return n + 1;\n}"
        AstStructuralDetector().judge(
            load_at("src/Badge.tsx", BADGE_TSX), load_at("src/f.ts", plain)
        )
        assert grammars == {BADGE_TSX: True, plain: False}

    def test_memo_separates_grammars_for_identical_text(self) -> None:
        detector = AstStructuralDetector()
        detector.judge(load_at("a.tsx", BADGE_TSX), load_at("b.ts", BADGE_TSX))
        assert len(detector._unit_memo) == 2  # pyright: ignore[reportPrivateUsage]


ORDINAL_WITH_OPTIONS = """const ordinalNumber: LocalizeFn<number> = (dirtyNumber, _options) => {
  const number = Number(dirtyNumber);
  return number + ".";
};"""
ORDINAL = ORDINAL_WITH_OPTIONS.replace("(dirtyNumber, _options)", "(dirtyNumber)")


class TestSameBody:
    """Two short functions with one body score low on shingles when their signatures differ."""

    def test_a_same_body_is_a_duplicate_whatever_it_scores(self) -> None:
        left = load("sl", ORDINAL_WITH_OPTIONS, Language.TYPESCRIPT)
        right = load("de", ORDINAL, Language.TYPESCRIPT)
        finding = AstStructuralDetector().judge(left, right)
        assert finding.metrics.structural.value < DUPLICATE_THRESHOLD
        assert finding.verdict is Verdict.DUPLICATE
        assert finding.rationale.endswith(SAME_BODY_NOTE)

    def test_the_structural_score_reports_what_it_measured(self) -> None:
        """The verdict changes; the number does not (D17)."""
        left = load("sl", ORDINAL_WITH_OPTIONS, Language.TYPESCRIPT)
        right = load("de", ORDINAL, Language.TYPESCRIPT)
        with_rule = AstStructuralDetector().judge(left, right)
        without = AstStructuralDetector(same_body=False).judge(left, right)
        assert with_rule.metrics == without.metrics
        assert without.verdict is Verdict.NOT_DUPLICATE

    def test_stays_advisory(self) -> None:
        left = load("sl", ORDINAL_WITH_OPTIONS, Language.TYPESCRIPT)
        right = load("de", ORDINAL, Language.TYPESCRIPT)
        finding = AstStructuralDetector().judge(left, right)
        assert finding.advice is not None
        assert not finding.advice.recommended

    def test_the_note_appears_only_when_the_body_decided(self) -> None:
        finding = AstStructuralDetector().judge(load("a", CLAMP_A), load("b", CLAMP_A))
        assert finding.verdict is Verdict.DUPLICATE
        assert SAME_BODY_NOTE not in finding.rationale

    def test_swapped_parameters_are_not_rescued(self) -> None:
        left = load("a", "def change(old, new):\n    return (new - old) / old\n")
        right = load("b", "def change(new, old):\n    return (new - old) / old\n")
        finding = AstStructuralDetector().judge(left, right)
        assert SAME_BODY_NOTE not in finding.rationale

    @pytest.mark.parametrize(
        ("kwargs", "name"),
        [
            ({}, "ast_structural_v2"),
            ({"same_body": False}, "ast_structural_v1"),
            ({"indexed_identifiers": False}, "ast_structural_v2_flat"),
        ],
    )
    def test_the_name_says_which_rules_ran(self, kwargs: dict[str, bool], name: str) -> None:
        assert AstStructuralDetector(**kwargs).name == name
