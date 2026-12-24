#!/usr/bin/env python
"""Stage-2 reach: which duplicates get in front of the adjudicator, and at what cost (D5, D12).

Free: no model is called. Stage 1 scores every train pair. The embedder (ADR-0022, run locally)
scores the same pairs, and for each embedding floor this prints:

* how many pairs reach stage 3, and so how many adjudications a full run would pay for;
* how many of each segment's duplicates are among them.

That second count is the ceiling on stage-3 recall: a duplicate that never reaches the
adjudicator cannot be found by it. Precision is the adjudicator's job and needs a paid run
(``run_adjudicator_bench.py --embedding-floor``). The gate itself is
`StagedDetector.reaches_stage_3`, so this measures exactly what the detector does.

Vectors are cached under ``benchmarks/.cache/embeddings/`` by content hash, so a re-run embeds
nothing it has seen. The first run downloads the pinned weights (324 MB, verified by sha256) if
they are not already on disk. Only the train split is offered.

Usage:
    python benchmarks/run_stage2_bench.py [--floors 0.9 0.85] [--json reports/stage2.json]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from corpus_schema import CACHE_ROOT, LabeledPair, PairLabel, Split, load_corpus
from run_bench import SEGMENTS, to_loaded_unit

from reweave_engine.adjudicate import (
    DEFAULT_EMBEDDING_FLOOR,
    DEFAULT_FLOOR,
    DEFAULT_MODEL,
    Adjudication,
    StagedDetector,
)
from reweave_engine.detector import LoadedUnit
from reweave_engine.embed import CachedEmbedder, DiskVectorStore, ensure_weights, load_jina_embedder
from reweave_engine.structural import AstStructuralDetector
from reweave_shared import Finding

EMBEDDING_CACHE: Final = CACHE_ROOT / "embeddings"
#: Where `run_adjudicator_bench.py` caches paid answers; read here only for their mean cost.
ADJUDICATION_CACHE: Final = CACHE_ROOT / "adjudications"
#: Embedding floors the table shows, after a first row for stage 1 alone.
FLOORS: Final = (0.90, 0.85, 0.80, 0.75, 0.70, 0.65, 0.60)


def bench_embedder() -> CachedEmbedder:
    """The production embedder, with vectors cached for every bench that embeds the corpus."""
    embedder = load_jina_embedder(ensure_weights())
    return CachedEmbedder(
        embedder, DiskVectorStore(EMBEDDING_CACHE, dimensions=embedder.dimensions)
    )


class _NeverCalled:
    """This bench screens only. A call to the adjudicator here would be a bug that costs money."""

    def adjudicate(self, left: LoadedUnit, right: LoadedUnit) -> Adjudication | None:
        msg = "the stage-2 bench must never adjudicate"
        raise AssertionError(msg)


def segment_of(pair: LabeledPair) -> str:
    return next(name for name, belongs in SEGMENTS.items() if belongs(pair))


def mean_call_usd(model: str, cache_dir: Path = ADJUDICATION_CACHE) -> tuple[float, int] | None:
    """Mean cost of the paid adjudications on file for `model`, and how many there were."""
    records = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (sorted(cache_dir.glob("*.json")) if cache_dir.exists() else [])
    ]
    costs = [float(r["cost_usd"]) for r in records if r["model"] == model]
    return (statistics.mean(costs), len(costs)) if costs else None


@dataclass(frozen=True)
class Reach:
    """What reaches the adjudicator at one embedding floor (`None`: stage 1 alone)."""

    embedding_floor: float | None
    calls: int
    non_duplicates_forwarded: int
    #: Per segment: (duplicates that reach stage 3, duplicates in the segment).
    duplicates: dict[str, tuple[int, int]]

    @property
    def reached(self) -> int:
        return sum(r for r, _ in self.duplicates.values())

    @property
    def labelled(self) -> int:
        return sum(n for _, n in self.duplicates.values())


def reach(
    staged: StagedDetector,
    screened: Sequence[tuple[LabeledPair, Finding]],
    embedding_floor: float | None,
) -> Reach:
    staged.embedding_floor = math.inf if embedding_floor is None else embedding_floor
    forwarded = [pair for pair, finding in screened if staged.reaches_stage_3(finding)]
    duplicates: dict[str, tuple[int, int]] = {}
    for name in SEGMENTS:
        labelled = [p for p, _ in screened if segment_of(p) == name and _is_duplicate(p)]
        reached = [p for p in forwarded if segment_of(p) == name and _is_duplicate(p)]
        duplicates[name] = (len(reached), len(labelled))
    return Reach(
        embedding_floor=embedding_floor,
        calls=len(forwarded),
        non_duplicates_forwarded=sum(1 for p in forwarded if not _is_duplicate(p)),
        duplicates=duplicates,
    )


def _is_duplicate(pair: LabeledPair) -> bool:
    return pair.label is PairLabel.DUPLICATE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    parser.add_argument("--floors", type=float, nargs="+", default=list(FLOORS))
    parser.add_argument("--json", type=Path, help="write the result here")
    args = parser.parse_args(argv)

    pairs = load_corpus(Split.TRAIN)
    loaded = [
        (pair, to_loaded_unit(pair.left, pair, "left"), to_loaded_unit(pair.right, pair, "right"))
        for pair in pairs
    ]
    embedder = bench_embedder()
    texts = list(dict.fromkeys(unit.text for _, *sides in loaded for unit in sides))
    started = time.perf_counter()
    embedder.embed(texts)
    elapsed = time.perf_counter() - started
    cached, embedded = embedder.hits, embedder.misses
    rate = f", {embedded / elapsed:.1f}/s" if embedded else ""

    staged = StagedDetector(
        AstStructuralDetector(), _NeverCalled(), name="screen-only", embedder=embedder
    )
    screened = [(pair, staged.screen(left, right)) for pair, left, right in loaded]
    rows = [reach(staged, screened, None), *(reach(staged, screened, f) for f in args.floors)]
    per_call = mean_call_usd(DEFAULT_MODEL)

    print(f"\n  embedder   {embedder.name}")
    print(
        f"  vectors    {len(texts)} texts: {cached} cached, {embedded} embedded "
        f"in {elapsed:.1f} s{rate}"
    )
    print(
        f"  split      train ({len(pairs)} pairs); structural floor {DEFAULT_FLOOR:.2f}, "
        f"default embedding floor {DEFAULT_EMBEDDING_FLOOR:.2f}"
    )
    print(f"\n  emb floor   calls   non-dup   duplicates reaching stage 3{'':<24}cost at mean")
    header = "  ".join(f"{name:>9}" for name in SEGMENTS)
    print(f"  {'':<9}   {'':<5}   {'':<7}   {header}  {'all':>9}")
    for row in rows:
        label = "stage 1" if row.embedding_floor is None else f"{row.embedding_floor:.3f}"
        cells = "  ".join(f"{r:>4} / {n:<2}" for r, n in row.duplicates.values())
        cost = f"${row.calls * per_call[0]:6.2f}" if per_call else "   n/a"
        print(
            f"  {label:<9}   {row.calls:5d}   {row.non_duplicates_forwarded:7}   {cells}  "
            f"{row.reached:>4} / {row.labelled:<2}  {cost}"
        )
    if per_call:
        print(
            f"\n  Cost is calls x ${per_call[0]:.4f}, the mean of the {per_call[1]} paid"
            f"\n  {DEFAULT_MODEL} adjudications on file. A re-run pays only for pairs not cached."
        )
    print("\n  Reaching stage 3 is a ceiling on recall, not recall: the adjudicator still decides.")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        result = {"embedder": embedder.name, "split": "train", "rows": [asdict(r) for r in rows]}
        args.json.write_text(json.dumps(result, indent=2) + "\n")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
