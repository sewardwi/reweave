"""Stage 1 then stage 3, as one `PairDetector` (D5).

Stage 1 judges every pair, cheaply. Only the pairs it cannot rule out reach the adjudicator: a
structural score at or above ``floor``, or a stage-1 duplicate verdict, which the same-body rule
can give below the floor. Everything else keeps stage 1's verdict and costs nothing.

The floor sits below stage 1's own 0.70 duplicate threshold on purpose. Once stage 3 decides
what is a duplicate, stage 1's job is to not lose one, and a pair it drops never reaches the
stage that could have caught it (see `reweave_engine.structural`).
"""

from __future__ import annotations

from typing import Final

from reweave_engine.adjudicate.adjudicator import Adjudicator, to_finding
from reweave_engine.detector import LoadedUnit, PairDetector
from reweave_shared import Finding, Verdict

#: Where structural.py's threshold note says the shortlist should start once stage 3 exists.
DEFAULT_FLOOR: Final = 0.55


class StagedDetector:
    """Structural screening, then adjudication of what survives it."""

    def __init__(
        self,
        structural: PairDetector,
        adjudicator: Adjudicator,
        *,
        name: str,
        floor: float = DEFAULT_FLOOR,
    ) -> None:
        self._structural = structural
        self._adjudicator = adjudicator
        self._name = name
        self.floor = floor

    @property
    def name(self) -> str:
        return f"{self._structural.name}+{self._name}@{self.floor:.2f}"

    def reaches_stage_3(self, screened: Finding) -> bool:
        return (
            screened.verdict is Verdict.DUPLICATE or screened.metrics.structural.value >= self.floor
        )

    def judge(self, left: LoadedUnit, right: LoadedUnit) -> Finding:
        screened = self._structural.judge(left, right)
        if not self.reaches_stage_3(screened):
            return screened
        adjudication = self._adjudicator.adjudicate(left, right)
        return to_finding(left, right, screened.metrics, adjudication)
