"""AST-structural detector behavior at the pair level."""

import pytest

import reweave_engine.structural as structural
from reweave_engine.detector import LoadedUnit
from reweave_engine.normalize import IdentifierScheme
from reweave_engine.structural import AstStructuralDetector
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
        assert finding.metrics.structural.method == "normalized_ast_shingle_jaccard_v2"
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
        real = structural.normalize_source

        def counting(
            source: str,
            language: Language,
            *,
            tsx: bool = False,
            identifiers: IdentifierScheme = IdentifierScheme.DISTANCE,
        ) -> list[str]:
            seen.append(source)
            return real(source, language, tsx=tsx, identifiers=identifiers)

        monkeypatch.setattr(structural, "normalize_source", counting)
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
        real = structural.normalize_source

        def recording(
            source: str,
            language: Language,
            *,
            tsx: bool = False,
            identifiers: IdentifierScheme = IdentifierScheme.DISTANCE,
        ) -> list[str]:
            tokens = real(source, language, tsx=tsx, identifiers=identifiers)
            grammars[source] = tsx
            assert "ERROR" not in tokens
            return tokens

        monkeypatch.setattr(structural, "normalize_source", recording)
        plain = "export function f(x: unknown) {\n  const n = <number>x;\n  return n + 1;\n}"
        AstStructuralDetector().judge(
            load_at("src/Badge.tsx", BADGE_TSX), load_at("src/f.ts", plain)
        )
        assert grammars == {BADGE_TSX: True, plain: False}

    def test_memo_separates_grammars_for_identical_text(self) -> None:
        detector = AstStructuralDetector()
        detector.judge(load_at("a.tsx", BADGE_TSX), load_at("b.ts", BADGE_TSX))
        assert len(detector._token_memo) == 2  # pyright: ignore[reportPrivateUsage]
