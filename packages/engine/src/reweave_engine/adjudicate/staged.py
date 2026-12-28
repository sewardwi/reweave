"""Stages 1, 2 and 3 as one `PairDetector` (D5).

Stage 1 judges every pair, cheaply. Only pairs it cannot rule out reach the adjudicator: those
with a structural score at or above ``floor``, or a stage-1 duplicate verdict, which the
same-body rule can give below the floor. Everything else keeps stage 1's verdict and costs
nothing.

The floor sits below stage 1's own 0.70 duplicate threshold on purpose. Once stage 3 decides
what is a duplicate, stage 1's job is to not lose one, and a pair it drops never reaches the
stage that could have caught it (see `reweave_engine.structural`).

Stage 2, when an embedder is given, rescues what stage 1 drops. A pair whose code embeddings
have a cosine similarity at or above ``embedding_floor`` reaches the adjudicator whatever its
structural score. These are duplicates written differently, which structure cannot see
(ADR-0022). Stage 2 never stops a pair that stage 1 forwards. It only adds pairs, and each one
costs an adjudication, so ``embedding_floor`` is a budget as much as a threshold.
"""

from __future__ import annotations

from typing import Final

import numpy as np

from reweave_engine.adjudicate.adjudicator import Adjudicator, to_finding
from reweave_engine.detector import LoadedUnit, PairDetector
from reweave_engine.embed import Embedder
from reweave_shared import Finding, Measurement, Verdict

#: Where structural.py's threshold note says the shortlist should start once stage 3 exists.
DEFAULT_FLOOR: Final = 0.55
#: Chosen on the train split (`benchmarks/run_stage2_bench.py`, 2026-12-23). Down to 0.70, the
#: pairs stage 2 adds are duplicates about as often as stage 1's own shortlist is (41% against
#: 42%). Below it, half as often. At 0.70 stage 2 adds 59 calls and lifts the authored
#: duplicates reaching stage 3 from 30 of 57 to 54.
DEFAULT_EMBEDDING_FLOOR: Final = 0.70


class StagedDetector:
    """Structural screening, an optional embedding rescue, then adjudication of what survives."""

    def __init__(
        self,
        structural: PairDetector,
        adjudicator: Adjudicator,
        *,
        name: str,
        floor: float = DEFAULT_FLOOR,
        embedder: Embedder | None = None,
        embedding_floor: float = DEFAULT_EMBEDDING_FLOOR,
    ) -> None:
        self._structural = structural
        self._adjudicator = adjudicator
        self._name = name
        self._embedder = embedder
        self.floor = floor
        self.embedding_floor = embedding_floor

    @property
    def name(self) -> str:
        stage_2 = f"+{self._embedder.name}@{self.embedding_floor:.2f}" if self._embedder else ""
        return f"{self._structural.name}{stage_2}+{self._name}@{self.floor:.2f}"

    def screen(self, left: LoadedUnit, right: LoadedUnit) -> Finding:
        """Stages 1 and 2: stage 1's finding, with the embedding similarity when there is one."""
        screened = self._structural.judge(left, right)
        if self._embedder is None:
            return screened
        similarity = embedding_similarity(self._embedder, left.text, right.text)
        metrics = screened.metrics.model_copy(update={"embedding": similarity})
        return screened.model_copy(update={"metrics": metrics})

    def reaches_stage_3(self, screened: Finding) -> bool:
        embedding = screened.metrics.embedding
        return (
            screened.verdict is Verdict.DUPLICATE
            or screened.metrics.structural.value >= self.floor
            or (embedding is not None and embedding.value >= self.embedding_floor)
        )

    def judge(self, left: LoadedUnit, right: LoadedUnit) -> Finding:
        screened = self.screen(left, right)
        if not self.reaches_stage_3(screened):
            return screened
        adjudication = self._adjudicator.adjudicate(left, right)
        return to_finding(left, right, screened.metrics, adjudication)


def embedding_similarity(embedder: Embedder, left: str, right: str) -> Measurement:
    """Cosine similarity of the two texts' vectors, tagged with the model that made them (D17).

    Vectors are unit length, so the cosine is their dot product. A negative cosine is reported
    as 0: a `Measurement` is a fraction, and for a shortlist anything at or below 0 is
    "unrelated".
    """
    vectors = embedder.embed([left, right])
    cosine = float(np.dot(vectors[0], vectors[1]))
    return Measurement(value=min(1.0, max(0.0, cosine)), method=f"cosine:{embedder.name}")
