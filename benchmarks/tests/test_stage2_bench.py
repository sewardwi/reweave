"""The stage-2 bench measures the detector's own gate, and never pays for anything."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from corpus_schema import PairLabel, Split, load_corpus
from run_stage2_bench import mean_call_usd, reach

from reweave_engine.adjudicate import Adjudication, StagedDetector
from reweave_engine.detector import LoadedUnit
from reweave_engine.structural import AstStructuralDetector
from reweave_shared import Finding, Language, Measurement, PairMetrics, Verdict
from reweave_shared.findings import CodeUnit, Span


class _Unused:
    def adjudicate(self, left: LoadedUnit, right: LoadedUnit) -> Adjudication | None:
        raise AssertionError


def screened(structural: float, embedding: float) -> Finding:
    unit = CodeUnit(
        path="src/a.py",
        span=Span(start_line=1, end_line=2),
        language=Language.PYTHON,
        name="a",
        content_hash="sha256:a",
    )
    return Finding(
        left=unit,
        right=unit,
        metrics=PairMetrics(
            structural=Measurement(value=structural, method="s"),
            textual=Measurement(value=0.0, method="t"),
            embedding=Measurement(value=embedding, method="e"),
        ),
        verdict=Verdict.NOT_DUPLICATE,
        rationale="test",
    )


def test_reach_counts_what_the_gate_forwards() -> None:
    pairs = load_corpus(Split.TRAIN)
    duplicate = next(p for p in pairs if p.label is PairLabel.DUPLICATE)
    distinct = next(p for p in pairs if p.label is not PairLabel.DUPLICATE)
    rows = [(duplicate, screened(0.2, 0.9)), (distinct, screened(0.6, 0.1))]
    staged = StagedDetector(AstStructuralDetector(), _Unused(), name="x")

    stage_1 = reach(staged, rows, None)
    assert (stage_1.calls, stage_1.non_duplicates_forwarded, stage_1.reached) == (1, 1, 0)
    with_stage_2 = reach(staged, rows, 0.8)
    assert (with_stage_2.calls, with_stage_2.reached, with_stage_2.labelled) == (2, 1, 1)


def test_mean_cost_counts_only_the_named_model(tmp_path: Path) -> None:
    assert mean_call_usd("m", tmp_path) is None
    for i, (model, cost) in enumerate([("m", 0.01), ("m", 0.03), ("other", 9.0)]):
        record = {"model": model, "cost_usd": cost}
        (tmp_path / f"{i}.json").write_text(json.dumps(record), encoding="utf-8")
    mean = mean_call_usd("m", tmp_path)
    assert mean is not None
    assert mean[0] == pytest.approx(0.02)
    assert mean[1] == 2
