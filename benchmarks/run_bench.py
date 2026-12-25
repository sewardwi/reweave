#!/usr/bin/env python
"""Pair benchmark — the CI merge gate (D12).

**Split discipline, which is the whole point of this file.** The plan says never tune on the
holdout. A CI gate that scores the holdout on every PR *is* tuning on the holdout: you iterate
until it goes green, and the number stops meaning anything. So:

* ``make bench`` scores the **train** split. This runs on every PR and blocks merges.
* ``make bench -- --split holdout`` scores the holdout. Run it at phase gates only, record the
  result in the ADR or phase notes, and do not iterate against it.

**Segments (ADR-0019, ADR-0020).** The corpus is cut into segments and each is gated on its
own: ``authored`` (pairs we wrote), ``mined`` (pairs from real repositories, no ``.tsx`` side)
and ``tsx`` (every pair with a ``.tsx`` side). A whole-corpus gate let a new, harder segment
drag the established number down, and lowering that gate would have weakened it for code it
already measured well. The whole-corpus score is still printed, but it gates nothing.

Usage:
    python benchmarks/run_bench.py [--split train|holdout] [--json reports/bench.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import cast

from corpus_schema import (
    INLINE_SUFFIX,
    Advisability,
    LabeledPair,
    PairLabel,
    PointerSource,
    Source,
    Split,
    load_corpus,
    resolve_text,
)

from reweave_engine import LoadedUnit, TokenOverlapDetector
from reweave_engine.detector import PairDetector
from reweave_engine.structural import AstStructuralDetector
from reweave_shared import CodeUnit, Finding, Span, Verdict

GATES_PATH = Path(__file__).parent / "gates.toml"

#: Every detector the benchmark knows how to score. The default is what CI gates on; the others
#: exist so that "did that change help?" is answered by a number rather than by an argument.
DETECTORS: dict[str, Callable[[], PairDetector]] = {
    "ast": AstStructuralDetector,
    "ast_flat": lambda: AstStructuralDetector(indexed_identifiers=False),
    "ast_v1": lambda: AstStructuralDetector(same_body=False),
    "baseline": TokenOverlapDetector,
}
DEFAULT_DETECTOR = "ast"

GATE_KEYS = ("min_precision", "min_recall")


def _is_tsx_pair(pair: LabeledPair) -> bool:
    return any(
        isinstance(side, PointerSource) and side.path.endswith(".tsx")
        for side in (pair.left, pair.right)
    )


def _is_mined_pair(pair: LabeledPair) -> bool:
    return isinstance(pair.left, PointerSource) or isinstance(pair.right, PointerSource)


#: How the corpus is cut for gating. The segments must partition it: every pair lands in exactly
#: one, which ``score_segments`` checks. Each needs a ``[gate.<name>]`` table in gates.toml, and
#: ``load_gates`` refuses a file that gates a segment not listed here or skips one that is.
#:
#: Cut by provenance as well as grammar (ADR-0020). Precision depends on how many of a segment's
#: pairs are real duplicates. Authored pairs are mostly duplicates and real code mostly is not,
#: so pooling them makes the number move whenever the mix moves, with no change to the detector.
SEGMENTS: dict[str, Callable[[LabeledPair], bool]] = {
    "authored": lambda pair: not _is_mined_pair(pair),
    "mined": lambda pair: _is_mined_pair(pair) and not _is_tsx_pair(pair),
    "tsx": _is_tsx_pair,
}


@dataclass(frozen=True)
class Scores:
    detector: str
    split: str
    pairs: int
    true_positives: int
    false_positives: int
    false_negatives: int
    true_negatives: int
    discarded_uncertain: int
    precision: float
    recall: float
    f1: float
    advisability_correct: int
    advisability_total: int

    @property
    def advisability_accuracy(self) -> float:
        if self.advisability_total == 0:
            return 0.0
        return self.advisability_correct / self.advisability_total


def to_loaded_unit(source: Source, pair: LabeledPair, side: str) -> LoadedUnit:
    """A corpus side as the engine sees a unit.

    The path is what the scanner would report: the file's own path for a mined side; for an
    authored one, the path its notes give, else a neutral ``src/left.py``. It used to be
    ``corpus/<pair_id>/left``, and the adjudicator puts a unit's location in its prompt, where
    ids such as ``py-neg-param-order`` would have told the model the label. The extension still
    travels with the unit, because the engine picks a grammar from it: a `.tsx` side under any
    other suffix is parsed as plain TypeScript.
    """
    text = resolve_text(source)
    line_count = max(1, len(text.splitlines()))
    if isinstance(source, PointerSource):
        path = source.path
    else:
        path = source.path or f"src/{side}{INLINE_SUFFIX[pair.language]}"
    return LoadedUnit(
        unit=CodeUnit(
            path=path,
            span=Span(start_line=1, end_line=line_count),
            language=pair.language,
            name=source.name,
            content_hash=f"sha256:{hashlib.sha256(text.encode()).hexdigest()[:16]}",
        ),
        text=text,
    )


def score(
    detector: PairDetector,
    pairs: list[LabeledPair],
    split: Split,
    errors: list[str] | None = None,
    judged: list[tuple[LabeledPair, Finding]] | None = None,
) -> Scores:
    """Judge every pair once. ``judged``, when given, receives each pair with its finding."""
    tp = fp = fn = tn = discarded = 0
    advis_correct = advis_total = 0

    for pair in pairs:
        finding = detector.judge(
            to_loaded_unit(pair.left, pair, "left"),
            to_loaded_unit(pair.right, pair, "right"),
        )
        if judged is not None:
            judged.append((pair, finding))
        predicted_duplicate = finding.verdict is Verdict.DUPLICATE
        actually_duplicate = pair.label is PairLabel.DUPLICATE

        if finding.verdict is Verdict.UNCERTAIN:
            discarded += 1

        if predicted_duplicate and actually_duplicate:
            tp += 1
        elif predicted_duplicate and not actually_duplicate:
            fp += 1
            if errors is not None:
                errors.append(
                    f"    FP  {pair.pair_id:<28} structural="
                    f"{finding.metrics.structural.percent}%  {pair.notes[:60]}"
                )
        elif not predicted_duplicate and actually_duplicate:
            fn += 1
            if errors is not None:
                errors.append(
                    f"    FN  {pair.pair_id:<28} structural="
                    f"{finding.metrics.structural.percent}%  {pair.notes[:60]}"
                )
        else:
            tn += 1

        # D16 advisability, reported but not gated until a detector can actually evaluate it.
        if actually_duplicate and pair.should_consolidate is not Advisability.NOT_APPLICABLE:
            advis_total += 1
            recommended = finding.advice is not None and finding.advice.recommended
            if recommended == (pair.should_consolidate is Advisability.CONSOLIDATE):
                advis_correct += 1

    return _scores(
        detector.name,
        split.value,
        pairs=len(pairs),
        counts=(tp, fp, fn, tn),
        discarded=discarded,
        advisability=(advis_correct, advis_total),
    )


def _scores(
    detector: str,
    split: str,
    *,
    pairs: int,
    counts: tuple[int, int, int, int],
    discarded: int,
    advisability: tuple[int, int],
) -> Scores:
    tp, fp, fn, tn = counts
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return Scores(
        detector=detector,
        split=split,
        pairs=pairs,
        true_positives=tp,
        false_positives=fp,
        false_negatives=fn,
        true_negatives=tn,
        discarded_uncertain=discarded,
        precision=precision,
        recall=recall,
        f1=f1,
        advisability_correct=advisability[0],
        advisability_total=advisability[1],
    )


def score_segments(
    detector: PairDetector,
    pairs: list[LabeledPair],
    split: Split,
    errors: list[str] | None = None,
    judged: list[tuple[LabeledPair, Finding]] | None = None,
) -> dict[str, Scores]:
    """Score each segment separately, judging every pair exactly once."""
    members: dict[str, list[LabeledPair]] = {name: [] for name in SEGMENTS}
    for pair in pairs:
        names = [name for name, belongs in SEGMENTS.items() if belongs(pair)]
        if len(names) != 1:
            msg = f"{pair.pair_id} falls in segments {names}; segments must partition the corpus"
            raise ValueError(msg)
        members[names[0]].append(pair)
    return {
        name: score(detector, members[name], split, errors=errors, judged=judged)
        for name in SEGMENTS
    }


def combine(parts: list[Scores]) -> Scores:
    """The whole-corpus score, from per-segment counts rather than by judging pairs again."""
    first = parts[0]
    return _scores(
        first.detector,
        first.split,
        pairs=sum(p.pairs for p in parts),
        counts=(
            sum(p.true_positives for p in parts),
            sum(p.false_positives for p in parts),
            sum(p.false_negatives for p in parts),
            sum(p.true_negatives for p in parts),
        ),
        discarded=sum(p.discarded_uncertain for p in parts),
        advisability=(
            sum(p.advisability_correct for p in parts),
            sum(p.advisability_total for p in parts),
        ),
    )


@dataclass(frozen=True)
class Gate:
    min_precision: float
    min_recall: float


@dataclass(frozen=True)
class GateConfig:
    corpus_version: str
    segments: dict[str, Gate]


def load_gates(path: Path = GATES_PATH) -> GateConfig:
    """Read gates.toml, refusing any shape that would leave a segment silently ungated."""
    raw: dict[str, object] = tomllib.loads(path.read_text(encoding="utf-8"))
    version = raw.get("corpus_version")
    if not isinstance(version, str):
        msg = f"{path.name}: corpus_version must be a string"
        raise TypeError(msg)

    gate_raw = raw.get("gate")
    if not isinstance(gate_raw, dict):
        msg = f"{path.name}: [gate] must be a table of per-segment tables"
        raise TypeError(msg)
    gate = cast("dict[str, object]", gate_raw)
    if set(gate) != set(SEGMENTS):
        msg = (
            f"{path.name}: gated segments {sorted(gate)} must match the harness's "
            f"segments {sorted(SEGMENTS)} exactly"
        )
        raise ValueError(msg)

    segments: dict[str, Gate] = {}
    for name in SEGMENTS:
        table_raw = gate[name]
        if not isinstance(table_raw, dict):
            msg = f"{path.name}: [gate.{name}] must be a table"
            raise TypeError(msg)
        table = cast("dict[str, object]", table_raw)
        if set(table) != set(GATE_KEYS):
            msg = f"{path.name}: [gate.{name}] must set exactly {list(GATE_KEYS)}"
            raise ValueError(msg)
        values: list[float] = []
        for key in GATE_KEYS:
            value = table[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                msg = f"{path.name}: gate.{name}.{key} must be a number"
                raise TypeError(msg)
            values.append(float(value))
        segments[name] = Gate(min_precision=values[0], min_recall=values[1])
    return GateConfig(corpus_version=version, segments=segments)


def check_gates(by_segment: dict[str, Scores], config: GateConfig) -> list[str]:
    failures: list[str] = []
    for name, gate in config.segments.items():
        scores = by_segment[name]
        if scores.pairs == 0:
            failures.append(f"{name}: no pairs in this split, so its gate measures nothing")
            continue
        if scores.precision < gate.min_precision:
            failures.append(
                f"{name}: precision {scores.precision:.3f} < gate {gate.min_precision:.2f}"
            )
        if scores.recall < gate.min_recall:
            failures.append(f"{name}: recall {scores.recall:.3f} < gate {gate.min_recall:.2f}")
    return failures


def _row(label: str, scores: Scores, gate: Gate | None) -> str:
    def bound(value: float | None) -> str:
        return f"(≥ {value:.2f})" if value is not None else "(ungated)"

    precision = f"{scores.precision:.3f} {bound(gate.min_precision if gate else None):<10}"
    recall = f"{scores.recall:.3f} {bound(gate.min_recall if gate else None):<10}"
    counts = (
        f"{scores.true_positives:>3} {scores.false_positives:>3} "
        f"{scores.false_negatives:>3} {scores.true_negatives:>3}"
    )
    return f"  {label:<8} {scores.pairs:>5}   {precision}  {recall}  {scores.f1:.3f}  {counts}"


def render(
    by_segment: dict[str, Scores], overall: Scores, config: GateConfig, corpus_size: int
) -> str:
    lines = [
        "",
        f"  detector   {overall.detector}",
        f"  split      {overall.split}  ({overall.pairs} pairs of {corpus_size} total)",
        f"  gates      per segment, set on corpus {config.corpus_version} (ADR-0020)",
        "",
        "  segment  pairs   precision         recall            f1      TP  FP  FN  TN",
    ]
    lines.extend(_row(name, by_segment[name], config.segments[name]) for name in SEGMENTS)
    lines.extend(
        [
            _row("all", overall, None),
            "",
            "  FP is the column that costs customers (D6).",
            f"  discarded (uncertain)  {overall.discarded_uncertain}",
            f"  D16 advisability       {overall.advisability_accuracy:.3f} "
            f"({overall.advisability_correct}/{overall.advisability_total}), reported, not gated",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--split",
        choices=[s.value for s in Split],
        default=Split.TRAIN.value,
        help="which split to score (default: train; holdout is for phase gates only)",
    )
    parser.add_argument(
        "--detector",
        choices=sorted(DETECTORS),
        default=DEFAULT_DETECTOR,
        help=f"which detector to score (default: {DEFAULT_DETECTOR})",
    )
    parser.add_argument("--json", dest="json_out", help="also write the report here")
    parser.add_argument(
        "--show-errors",
        action="store_true",
        help="list the misclassified pairs — the fastest way to see what a change broke",
    )
    args = parser.parse_args(argv)

    split = Split(args.split)
    all_pairs = load_corpus()
    pairs = [p for p in all_pairs if p.split is split]

    if not pairs:
        print(f"error: corpus has no pairs in the '{split.value}' split", file=sys.stderr)
        return 1

    if split is Split.HOLDOUT:
        print(
            "\n  ⚠  Scoring the HOLDOUT split.\n"
            "     Record this number and stop. Iterating against it destroys the only unbiased\n"
            "     estimate we have (D12).",
            file=sys.stderr,
        )

    detector = DETECTORS[args.detector]()
    errors: list[str] = []
    by_segment = score_segments(detector, pairs, split, errors=errors)
    overall = combine(list(by_segment.values()))
    config = load_gates()

    print(render(by_segment, overall, config, corpus_size=len(all_pairs)))

    if args.show_errors and errors:
        print("  misclassified:")
        for line in errors:
            print(line)
        print("")

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        # The whole-corpus score stays at the top level so older readers of this file still work.
        report = {
            **asdict(overall),
            "corpus_version": config.corpus_version,
            "segments": {
                name: {**asdict(by_segment[name]), "gate": asdict(config.segments[name])}
                for name in SEGMENTS
            },
        }
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    failures = check_gates(by_segment, config) if split is Split.TRAIN else []

    if failures:
        for failure in failures:
            print(f"  FAIL  {failure}", file=sys.stderr)
        print("", file=sys.stderr)
        return 1

    print("  PASS\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
