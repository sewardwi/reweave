"""The gate harness itself.

A gate that silently stops gating is worse than no gate, because the green build still reads as
a measurement. These pin the ways that could happen: a segment with no gate, a gate with no
segment, a segment that is empty in a split, and pairs scored twice or not at all.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from corpus_schema import Split, load_corpus
from run_bench import (
    SEGMENTS,
    Gate,
    GateConfig,
    Scores,
    check_gates,
    combine,
    load_gates,
)


def _scores(tp: int, fp: int, fn: int, tn: int) -> Scores:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return Scores(
        detector="d",
        split=Split.TRAIN.value,
        pairs=tp + fp + fn + tn,
        true_positives=tp,
        false_positives=fp,
        false_negatives=fn,
        true_negatives=tn,
        discarded_uncertain=0,
        precision=precision,
        recall=recall,
        f1=0.0,
        advisability_correct=0,
        advisability_total=0,
    )


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "gates.toml"
    path.write_text(body, encoding="utf-8")
    return path


VALID = """
corpus_version = "v9"
[gate.authored]
min_precision = 0.5
min_recall = 0.4
[gate.mined]
min_precision = 0.3
min_recall = 0.9
[gate.tsx]
min_precision = 0.1
min_recall = 0.2
"""


class TestSegments:
    def test_segments_partition_the_corpus(self) -> None:
        for pair in load_corpus():
            assert sum(belongs(pair) for belongs in SEGMENTS.values()) == 1, pair.pair_id

    def test_segments_follow_provenance_then_grammar(self) -> None:
        """Authored pairs are mostly duplicates and real code mostly is not; pooling them made
        precision move with the mix (ADR-0020)."""
        names = {
            pair.pair_id: next(name for name, belongs in SEGMENTS.items() if belongs(pair))
            for pair in load_corpus()
        }
        assert names["dup-exact-slugify"] == "authored"
        assert names["mined-httpx-001"] == "mined"
        assert names["mined-tsx-superset-028"] == "tsx"

    def test_every_segment_has_pairs_in_both_splits(self) -> None:
        corpus = load_corpus()
        for name, belongs in SEGMENTS.items():
            for split in Split:
                assert any(belongs(p) and p.split is split for p in corpus), (name, split)


class TestLoadGates:
    def test_the_checked_in_file_loads(self) -> None:
        config = load_gates()
        assert set(config.segments) == set(SEGMENTS)

    def test_reads_every_segment(self, tmp_path: Path) -> None:
        config = load_gates(_write(tmp_path, VALID))
        assert config.corpus_version == "v9"
        assert config.segments["tsx"] == Gate(min_precision=0.1, min_recall=0.2)

    def test_rejects_the_old_flat_shape(self, tmp_path: Path) -> None:
        body = 'corpus_version = "v1"\n[gate]\nmin_precision = 0.5\nmin_recall = 0.4\n'
        with pytest.raises(ValueError, match="must match"):
            load_gates(_write(tmp_path, body))

    def test_rejects_a_missing_segment(self, tmp_path: Path) -> None:
        body = VALID.split("[gate.tsx]")[0]
        with pytest.raises(ValueError, match="must match"):
            load_gates(_write(tmp_path, body))

    def test_rejects_an_unknown_segment(self, tmp_path: Path) -> None:
        body = VALID + "[gate.vue]\nmin_precision = 0.1\nmin_recall = 0.1\n"
        with pytest.raises(ValueError, match="must match"):
            load_gates(_write(tmp_path, body))

    def test_rejects_a_missing_key(self, tmp_path: Path) -> None:
        body = VALID.replace("min_recall = 0.2\n", "")
        with pytest.raises(ValueError, match="exactly"):
            load_gates(_write(tmp_path, body))

    def test_rejects_a_non_number(self, tmp_path: Path) -> None:
        body = VALID.replace("min_recall = 0.2", 'min_recall = "0.2"')
        with pytest.raises(TypeError, match="number"):
            load_gates(_write(tmp_path, body))

    def test_requires_a_corpus_version(self, tmp_path: Path) -> None:
        body = VALID.replace('corpus_version = "v9"', "")
        with pytest.raises(TypeError, match="corpus_version"):
            load_gates(_write(tmp_path, body))


class TestCheckGates:
    CONFIG = GateConfig(
        corpus_version="v9",
        segments={
            "authored": Gate(min_precision=0.5, min_recall=0.5),
            "tsx": Gate(min_precision=0.14, min_recall=0.45),
        },
    )

    def test_at_the_gate_passes(self) -> None:
        by_segment = {"authored": _scores(1, 1, 1, 0), "tsx": _scores(2, 11, 2, 17)}
        assert check_gates(by_segment, self.CONFIG) == []

    def test_each_segment_is_gated_on_its_own(self) -> None:
        # A strong segment must not carry a failing one, which a pooled gate would allow.
        by_segment = {"authored": _scores(90, 0, 10, 0), "tsx": _scores(2, 13, 2, 0)}
        failures = check_gates(by_segment, self.CONFIG)
        assert failures == ["tsx: precision 0.133 < gate 0.14"]

    def test_an_empty_segment_fails(self) -> None:
        by_segment = {"authored": _scores(1, 0, 0, 0), "tsx": _scores(0, 0, 0, 0)}
        failures = check_gates(by_segment, self.CONFIG)
        assert failures == ["tsx: no pairs in this split, so its gate measures nothing"]


def test_combine_pools_counts_not_ratios() -> None:
    overall = combine([_scores(35, 22, 28, 33), _scores(2, 11, 2, 17)])
    assert (overall.pairs, overall.true_positives, overall.false_positives) == (150, 37, 33)
    assert overall.precision == pytest.approx(37 / 70)
    assert overall.recall == pytest.approx(37 / 67)
