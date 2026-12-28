"""Corpus integrity.

A benchmark corpus is a dataset, and datasets rot silently: duplicate ids, leaked pairs across
splits, labels that drifted from the schema. These tests are the corpus's own CI, and they run
on every PR alongside everything else.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections import Counter
from email.message import Message
from pathlib import Path

import corpus_schema
import pytest
from corpus_schema import (
    Advisability,
    InlineSource,
    LabeledPair,
    PairLabel,
    PointerSource,
    Split,
    assign_split,
    code_components,
    hashed_split,
    load_corpus,
    resolve_text,
)
from corpus_schema import _download as download  # pyright: ignore[reportPrivateUsage]

from reweave_shared import Language

CORPUS = load_corpus()

#: The plan's floor (PLAN.md Phase 0). Reached in corpus v1; this is now a regression guard
#: rather than a to-do, and it may only ever be raised.
PLANNED_MINIMUM = 150


class TestIntegrity:
    def test_corpus_is_not_empty(self) -> None:
        assert CORPUS

    def test_pair_ids_are_unique(self) -> None:
        counts = Counter(p.pair_id for p in CORPUS)
        assert [pid for pid, n in counts.items() if n > 1] == []

    def test_no_code_appears_in_both_splits(self) -> None:
        """The holdout is worthless if code it scores was tuned on in train (ADR-0020).

        Checked per function, not per pair: one function paired once in each split leaks as
        surely as a repeated pair. `code_components` says what counts as the same code and how
        a new pair's split is chosen.
        """
        mixed = [
            sorted(p.pair_id for p in group)
            for group in code_components(CORPUS)
            if len({p.split for p in group}) > 1
        ]
        assert mixed == []

    def test_both_splits_are_populated(self) -> None:
        by_split = Counter(p.split for p in CORPUS)
        assert by_split[Split.TRAIN] > 0
        assert by_split[Split.HOLDOUT] > 0

    def test_holdout_is_a_meaningful_fraction(self) -> None:
        holdout = sum(1 for p in CORPUS if p.split is Split.HOLDOUT)
        assert 0.15 <= holdout / len(CORPUS) <= 0.40


def _pair(pair_id: str, split: Split, left: str, right: str) -> LabeledPair:
    return LabeledPair(
        pair_id=pair_id,
        split=split,
        language=Language.PYTHON,
        label=PairLabel.NOT_DUPLICATE,
        left=InlineSource(name="l", text=left),
        right=InlineSource(name="r", text=right),
    )


class TestAssignSplit:
    """A new pair follows its code into a split (ADR-0020)."""

    TRAIN_PAIR = _pair("a", Split.TRAIN, "def f():\n    return 1", "def g():\n    return 2")
    HOLDOUT_PAIR = _pair("b", Split.HOLDOUT, "def h():\n    return 3", "def k():\n    return 4")

    def test_code_already_in_train_pulls_the_pair_into_train(self) -> None:
        new = _pair("new-0", Split.HOLDOUT, "def f():\n    return 1", "def z():\n    return 9")
        assert assign_split(new, [self.TRAIN_PAIR, self.HOLDOUT_PAIR]) is Split.TRAIN

    def test_code_already_in_the_holdout_pulls_the_pair_into_it(self) -> None:
        new = _pair("new-1", Split.TRAIN, "def z():\n    return 9", "def k():   return 4")
        assert assign_split(new, [self.TRAIN_PAIR, self.HOLDOUT_PAIR]) is Split.HOLDOUT

    def test_new_code_takes_the_hashed_split(self) -> None:
        for pair_id in ("new-0", "new-1"):
            new = _pair(pair_id, Split.TRAIN, "def y():\n    return 8", "def z():\n    return 9")
            assert assign_split(new, [self.TRAIN_PAIR]) is hashed_split(pair_id)
        assert hashed_split("new-0") is Split.HOLDOUT
        assert hashed_split("new-1") is Split.TRAIN

    def test_code_in_both_splits_is_refused(self) -> None:
        new = _pair("new-2", Split.TRAIN, "def f():\n    return 1", "def k():\n    return 4")
        with pytest.raises(ValueError, match="both splits"):
            assign_split(new, [self.TRAIN_PAIR, self.HOLDOUT_PAIR])


class TestBalance:
    def test_has_hard_negatives(self) -> None:
        """Without negatives, precision is unmeasurable — and precision is the product law (D6)."""
        negatives = sum(1 for p in CORPUS if p.label is PairLabel.NOT_DUPLICATE)
        assert negatives / len(CORPUS) >= 0.25

    def test_has_duplicates_that_should_be_left_alone(self) -> None:
        """D16 is unmeasurable without pairs that are duplicates we should not consolidate."""
        leave_alone = sum(1 for p in CORPUS if p.should_consolidate is Advisability.LEAVE_ALONE)
        assert leave_alone >= 5

    def test_exclusion_rules_are_varied(self) -> None:
        """One rule exercised five times teaches the adjudicator less than five rules once each."""
        rules = {p.exclusion for p in CORPUS if p.exclusion is not None}
        assert len(rules) >= 4

    def test_covers_every_supported_language(self) -> None:
        languages = {p.language for p in CORPUS}
        assert len(languages) >= 2

    def test_covers_react_tsx(self) -> None:
        """TSX is TypeScript to the schema but a different grammar to the engine. With no `.tsx`
        pair the benchmark could not see every `.tsx` function being parsed as errors (ADR-0019)."""
        tsx = [
            p
            for p in CORPUS
            if any(
                isinstance(side, PointerSource) and side.path.endswith(".tsx")
                for side in (p.left, p.right)
            )
        ]
        assert len(tsx) >= 40
        assert {p.split for p in tsx} == {Split.TRAIN, Split.HOLDOUT}
        assert any(p.label is PairLabel.DUPLICATE for p in tsx)


class TestSources:
    def test_inline_sources_carry_text(self) -> None:
        for pair in CORPUS:
            for side in (pair.left, pair.right):
                if isinstance(side, InlineSource):
                    assert side.text.strip()

    def test_pointers_pin_a_commit_and_record_a_license(self) -> None:
        """Pointer records must be reproducible and license-attributed (D12, LICENSE)."""
        for pair in CORPUS:
            for side in (pair.left, pair.right):
                if not isinstance(side, InlineSource):
                    assert len(side.commit) >= 7
                    assert side.license
                    assert side.end_line >= side.start_line


class _Response:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _status(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("u", code, "Backend.max_conn reached", Message(), None)


class TestFetch:
    """Mined pairs are read from raw.githubusercontent.com, which turns connections away when
    busy. A 503 there failed CI on 2026-12-28 with nothing wrong in the change under test."""

    SOURCE = PointerSource(
        name="m",
        repo="https://github.com/owner/name",
        commit="a" * 40,
        path="src/m.py",
        start_line=2,
        end_line=3,
        license="MIT",
    )

    @staticmethod
    def serve(monkeypatch: pytest.MonkeyPatch, outcomes: list[bytes | Exception]) -> list[str]:
        calls: list[str] = []

        def urlopen(url: str, timeout: float) -> _Response:
            calls.append(url)
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return _Response(outcome)

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        return calls

    def test_a_busy_server_is_tried_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = self.serve(monkeypatch, [_status(503), _status(429), b"body"])
        waits: list[float] = []
        assert download("https://u", sleep=waits.append) == b"body"
        assert waits == [1, 2]
        assert len(calls) == 3

    def test_a_dropped_connection_is_tried_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.serve(monkeypatch, [urllib.error.URLError("reset"), TimeoutError(), b"body"])
        waits: list[float] = []
        assert download("https://u", sleep=waits.append) == b"body"
        assert waits == [1, 2]

    def test_it_gives_up_after_the_last_try(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = self.serve(monkeypatch, [_status(503)] * 4)
        waits: list[float] = []
        with pytest.raises(urllib.error.HTTPError):
            download("https://u", sleep=waits.append)
        assert waits == [1, 2, 4]
        assert len(calls) == 4

    def test_only_https_is_fetched(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = self.serve(monkeypatch, [b"body"])
        with pytest.raises(ValueError, match="https only"):
            download("file:///etc/passwd")
        assert calls == []

    def test_a_wrong_path_is_not_tried_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = self.serve(monkeypatch, [_status(404)])
        waits: list[float] = []
        with pytest.raises(urllib.error.HTTPError):
            download("https://u", sleep=waits.append)
        assert waits == []
        assert len(calls) == 1

    def test_a_file_is_fetched_once_and_kept_whole(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(corpus_schema, "SOURCES_ROOT", tmp_path)
        calls = self.serve(monkeypatch, [b"one\ntwo\nthree\nfour\n"])
        assert resolve_text(self.SOURCE) == "two\nthree"
        assert resolve_text(self.SOURCE) == "two\nthree"
        assert calls == [f"https://raw.githubusercontent.com/owner/name/{'a' * 40}/src/m.py"]
        assert [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()] == [
            f"owner/name/{'a' * 40}/src/m.py"
        ]

    def test_a_failed_fetch_leaves_nothing_behind(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(corpus_schema, "SOURCES_ROOT", tmp_path)
        self.serve(monkeypatch, [_status(404)])
        with pytest.raises(urllib.error.HTTPError):
            resolve_text(self.SOURCE)
        assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_corpus_reaches_the_planned_minimum() -> None:
    assert len(CORPUS) >= PLANNED_MINIMUM


class TestProvenance:
    def test_includes_real_mined_code(self) -> None:
        """Authored pairs are cleaner than reality and will flatter any detector.

        A corpus made only of code we wrote ourselves measures how well the engine handles our
        imagination. Mined pairs from real repositories are the corrective, so the corpus must
        keep a meaningful share of them.
        """
        mined = sum(1 for p in CORPUS if not isinstance(p.left, InlineSource))
        assert mined / len(CORPUS) >= 0.20

    def test_mined_pairs_span_multiple_repositories(self) -> None:
        repos = {p.left.repo for p in CORPUS if not isinstance(p.left, InlineSource)}
        assert len(repos) >= 3
