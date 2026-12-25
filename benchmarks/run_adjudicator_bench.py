#!/usr/bin/env python
"""Paid pair benchmark: stage 1, then the LLM adjudicator on what it shortlists (D5, D12).

Not in CI and not in ``make check``. Every call that reaches the model costs money, so this runs
only by hand, under a dollar cap it refuses to cross: before each call it adds that call's worst
case (its counted input, plus every output token ``max_tokens`` allows) to what has been spent,
and stops if the sum would pass ``--max-usd``.

Three modes, cheapest first:

* ``--estimate`` spends nothing. Token counting is free, so it counts the exact input of every
  train pair that would reach the adjudicator, at several floors, and projects a full run from
  the output sizes that earlier paid calls measured (read back from the cache).
* ``--sample N`` pays for N adjudications spread over segments and labels. It measures what
  counting cannot: output and thinking tokens, and how often an answer is cut off. Its verdicts
  describe N pairs and say nothing about precision.
* neither: the whole train split, scored per segment like ``run_bench.py``.

Every answer is cached on disk under ``benchmarks/.cache/adjudications/``, keyed by a hash of the
model, effort, output ceiling, prompt, schema and both units. A re-run, or a full run after a
sample, pays only for pairs it has not seen. Only the train split is offered: the holdout is
scored at phase gates, and not by a script whose cost depends on how often it is re-run.

Credentials come from the environment the SDK reads (``ANTHROPIC_API_KEY`` or ``ant auth
login``). Nothing here prints them, and nothing prints code or the model's rationale: output is
pair ids, verdicts, token counts and dollars.

Usage:
    python benchmarks/run_adjudicator_bench.py --estimate
    python benchmarks/run_adjudicator_bench.py --sample 6 --max-usd 2 [--effort low]
    python benchmarks/run_adjudicator_bench.py --max-usd 8 [--floor 0.55]
    python benchmarks/run_adjudicator_bench.py --max-usd 3 --embedding-floor 0.70

``--embedding-floor`` adds stage 2 (ADR-0022): a pair stage 1 drops still reaches the
adjudicator if its code embeddings are at least that similar. ``run_stage2_bench.py`` shows,
for free, how many calls each floor adds and how many duplicates they bring.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final, cast

from corpus_schema import CACHE_ROOT, Advisability, LabeledPair, PairLabel, Split, load_corpus
from run_bench import SEGMENTS, Scores, combine, score_segments, to_loaded_unit
from run_stage2_bench import bench_embedder

from reweave_engine.adjudicate import (
    SYSTEM_PROMPT,
    Adjudication,
    AnthropicAdjudicator,
    Effort,
    StagedDetector,
    json_schema,
)
from reweave_engine.adjudicate.staged import DEFAULT_EMBEDDING_FLOOR, DEFAULT_FLOOR
from reweave_engine.detector import LoadedUnit
from reweave_engine.structural import AstStructuralDetector
from reweave_shared import Finding, Verdict

CACHE_DIR: Final = CACHE_ROOT / "adjudications"

#: Floors the estimate projects. 0.0 sends every pair to the adjudicator.
ESTIMATE_FLOORS: Final = (0.0, 0.50, 0.55, 0.60, 0.70)


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens, Anthropic's first-party rates."""

    input: float
    output: float
    cache_read: float

    @property
    def cache_write(self) -> float:
        """The five-minute cache, which is the one the adjudicator asks for."""
        return self.input * 1.25

    def cost(
        self,
        *,
        input_tokens: int = 0,
        cache_write_tokens: int = 0,
        cache_read_tokens: int = 0,
        output_tokens: int = 0,
    ) -> float:
        return (
            input_tokens * self.input
            + cache_write_tokens * self.cache_write
            + cache_read_tokens * self.cache_read
            + output_tokens * self.output
        ) / 1_000_000


#: Published rates as of 2026-11. A model missing here is refused rather than guessed at: a cost
#: report on an invented price is worse than none.
PRICES: Final[dict[str, Price]] = {
    "claude-opus-5": Price(input=5.00, output=25.00, cache_read=0.50),
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10),
}


@dataclass(frozen=True)
class CallRecord:
    """One billed call, as cached: what the cost report needs, the validated verdict, and why a
    discarded answer was discarded. ``discard`` is one of our own messages, never the model's
    text; answers cached before it was recorded load with ``None``."""

    model: str
    effort: str | None
    stop_reason: str
    input_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int
    output_tokens: int
    thinking_tokens: int
    cost_usd: float
    adjudication: dict[str, Any] | None
    discard: str | None = None


class CapReached(RuntimeError):
    """The next call's worst case would pass ``--max-usd``. The run stops; what was spent and
    cached is kept."""


class CallFailed(RuntimeError):
    """The API call itself failed: nothing was billed and there is no verdict. The adjudicator
    discards such pairs in production; a benchmark that did so would report a wrong number."""


def cache_key(adjudicator: AnthropicAdjudicator, left: LoadedUnit, right: LoadedUnit) -> str:
    """Everything that can change the answer, and nothing that cannot (the nonce is fresh per
    call and carries no meaning)."""
    material = {
        "model": adjudicator.model,
        "effort": adjudicator.effort,
        "max_tokens": adjudicator.max_tokens,
        "system": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "schema": hashlib.sha256(json.dumps(json_schema(), sort_keys=True).encode()).hexdigest(),
        "left": [left.unit.location, left.text],
        "right": [right.unit.location, right.text],
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


class MeteredAdjudicator:
    """Puts the cache and the dollar cap in front of a real adjudicator."""

    def __init__(
        self,
        inner: AnthropicAdjudicator,
        price: Price,
        *,
        max_usd: float,
        cache_dir: Path = CACHE_DIR,
    ) -> None:
        self.inner = inner
        self.price = price
        self.max_usd = max_usd
        self.cache_dir = cache_dir
        self.spent_usd = 0.0
        self.paid: list[CallRecord] = []
        self.cached: list[CallRecord] = []

    def worst_case_usd(self, left: LoadedUnit, right: LoadedUnit) -> float:
        counted = self.inner.count_input_tokens(left, right)
        return self.price.cost(cache_write_tokens=counted, output_tokens=self.inner.max_tokens)

    def adjudicate(self, left: LoadedUnit, right: LoadedUnit) -> Adjudication | None:
        path = self.cache_dir / f"{cache_key(self.inner, left, right)}.json"
        if path.exists():
            record = CallRecord(**json.loads(path.read_text(encoding="utf-8")))
            self.cached.append(record)
            return _verdict(record)

        worst = self.worst_case_usd(left, right)
        if self.spent_usd + worst > self.max_usd:
            msg = (
                f"stopping: ${self.spent_usd:.2f} spent, and the next call could cost up to "
                f"${worst:.2f}, which would pass the ${self.max_usd:.2f} cap"
            )
            raise CapReached(msg)

        budget = self.inner.budget
        before = (
            budget.calls,
            budget.input_tokens,
            budget.cache_write_tokens,
            budget.cache_read_tokens,
            budget.output_tokens,
            budget.thinking_tokens,
            budget.stop_reasons.copy(),
        )
        discards_before = self.inner.discards.copy()
        result = self.inner.adjudicate(left, right)
        if budget.calls == before[0]:
            msg = "the API call failed before anything was billed (key, network or model id?)"
            raise CallFailed(msg)

        input_tokens = budget.input_tokens - before[1]
        cache_write = budget.cache_write_tokens - before[2]
        cache_read = budget.cache_read_tokens - before[3]
        output = budget.output_tokens - before[4]
        [stop_reason] = list((budget.stop_reasons - before[6]).elements())
        discard = next((self.inner.discards - discards_before).elements(), None)
        record = CallRecord(
            model=self.inner.model,
            effort=self.inner.effort,
            stop_reason=stop_reason,
            input_tokens=input_tokens,
            cache_write_tokens=cache_write,
            cache_read_tokens=cache_read,
            output_tokens=output,
            thinking_tokens=budget.thinking_tokens - before[5],
            cost_usd=self.price.cost(
                input_tokens=input_tokens,
                cache_write_tokens=cache_write,
                cache_read_tokens=cache_read,
                output_tokens=output,
            ),
            adjudication=None if result is None else result.model_dump(mode="json"),
            discard=discard,
        )
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(record), indent=1), encoding="utf-8")
        self.paid.append(record)
        self.spent_usd += record.cost_usd
        return result


def _verdict(record: CallRecord) -> Adjudication | None:
    if record.adjudication is None:
        return None
    return Adjudication.model_validate(record.adjudication)


def segment_of(pair: LabeledPair) -> str:
    return next(name for name, belongs in SEGMENTS.items() if belongs(pair))


def stratified_sample(pairs: list[LabeledPair], size: int) -> list[LabeledPair]:
    """``size`` pairs taken in turn from each (segment, label) group, each group in a fixed
    hash order, so a sample is the same on every run and never favours one kind of pair."""
    groups: dict[tuple[str, str], list[LabeledPair]] = defaultdict(list)
    for pair in pairs:
        groups[(segment_of(pair), pair.label.value)].append(pair)
    queues = [
        sorted(members, key=lambda p: hashlib.sha256(p.pair_id.encode()).hexdigest())
        for _, members in sorted(groups.items())
    ]
    chosen: list[LabeledPair] = []
    while len(chosen) < size and any(queues):
        for queue in queues:
            if queue and len(chosen) < size:
                chosen.append(queue.pop(0))
    return chosen


def screen(
    staged: StagedDetector, pairs: list[LabeledPair]
) -> list[tuple[LabeledPair, LoadedUnit, LoadedUnit, Finding]]:
    """Stages 1 and 2 on every pair. Free: nothing here calls the adjudicator."""
    out: list[tuple[LabeledPair, LoadedUnit, LoadedUnit, Finding]] = []
    for pair in pairs:
        left, right = (
            to_loaded_unit(pair.left, pair, "left"),
            to_loaded_unit(pair.right, pair, "right"),
        )
        out.append((pair, left, right, staged.screen(left, right)))
    return out


@dataclass(frozen=True)
class Measured:
    """What earlier paid calls for one model and effort measured."""

    outputs: list[int]
    """Output tokens per call, thinking included."""
    cached_prefix: int
    """Tokens of the shared prompt the API cached: written by a run's first call, read by the
    rest. 0 until a paid call has shown it."""


def measured(model: str, effort: str | None, cache_dir: Path = CACHE_DIR) -> Measured:
    outputs: list[int] = []
    prefix = 0
    for path in sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []:
        record = CallRecord(**json.loads(path.read_text(encoding="utf-8")))
        if record.model == model and record.effort == effort:
            outputs.append(record.output_tokens)
            prefix = max(prefix, record.cache_read_tokens, record.cache_write_tokens)
    return Measured(outputs, prefix)


def projected_usd(price: Price, counted: list[int], prefix: int, output_tokens: int) -> float:
    """A run over pairs of these input sizes: the first call writes the shared prefix to the
    cache, every later one reads it, and the rest of each input is billed in full."""
    if not counted:
        return 0.0
    rest = sum(max(0, tokens - prefix) for tokens in counted)
    return price.cost(
        input_tokens=rest,
        cache_write_tokens=prefix,
        cache_read_tokens=prefix * (len(counted) - 1),
        output_tokens=output_tokens * len(counted),
    )


def estimate(
    staged: StagedDetector,
    adjudicator: AnthropicAdjudicator,
    price: Price,
    pairs: list[LabeledPair],
) -> None:
    screened = screen(staged, pairs)
    print(f"  counting input tokens for {len(screened)} train pairs (free)...", flush=True)
    counted = [adjudicator.count_input_tokens(left, right) for _, left, right, _ in screened]
    seen = measured(adjudicator.model, adjudicator.effort)
    effort = adjudicator.effort or "model default"

    print(f"\n  model      {adjudicator.model}  (effort: {effort})")
    print(
        f"  input      {statistics.median(counted):,.0f} tokens per call, median "
        f"(min {min(counted):,}, max {max(counted):,}); {seen.cached_prefix:,} of it cached"
    )
    if not seen.outputs:
        print("  output     not measured yet: run --sample first")
        return
    mean_output = round(statistics.mean(seen.outputs))
    print(
        f"  output     {mean_output:,} tokens per call, mean of {len(seen.outputs)} measured "
        f"(max {max(seen.outputs):,})"
    )
    print("\n  floor   calls   projected cost (mean output / max output)")
    for floor in ESTIMATE_FLOORS:
        staged.floor = floor
        chosen = [
            tokens
            for (_, _, _, finding), tokens in zip(screened, counted, strict=True)
            if staged.reaches_stage_3(finding)
        ]
        mean_usd = projected_usd(price, chosen, seen.cached_prefix, mean_output)
        high_usd = projected_usd(price, chosen, seen.cached_prefix, max(seen.outputs))
        print(f"  {floor:4.2f}   {len(chosen):5d}   ${mean_usd:6.2f} / ${high_usd:6.2f}")
    print(
        "\n  Assumes one unbroken run, so the cached prompt stays warm. Output is the uncertain"
        "\n  part: it is projected from the calls measured so far, at this model and effort."
    )


def discard_counts(records: list[CallRecord]) -> dict[str, int]:
    """Why answers were discarded, most common first. Cached answers from before reasons were
    recorded have none and are not counted."""
    counts: dict[str, int] = defaultdict(int)
    for record in records:
        if record.discard is not None:
            counts[record.discard] += 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


@dataclass(frozen=True)
class AdviceScores:
    """The D16 answer, scored on the labelled duplicates the detector called duplicate.

    A duplicate the detector missed has no advice to score, so it is left out rather than counted
    as a correct "leave it alone". ``unsafe`` is the number that matters: consolidation
    recommended on code labelled leave-alone is the PR the restraint law (6) forbids.
    """

    called: int
    agreed: int
    unsafe: list[str]
    over_cautious: list[str]
    declined_together: int
    same_rule: int


def score_advice(judged: list[tuple[LabeledPair, Finding]]) -> AdviceScores:
    called = agreed = declined_together = same_rule = 0
    unsafe: list[str] = []
    over_cautious: list[str] = []
    for pair, finding in judged:
        advice = finding.advice
        if (
            pair.label is not PairLabel.DUPLICATE
            or finding.verdict is not Verdict.DUPLICATE
            or advice is None
        ):
            continue
        called += 1
        should = pair.should_consolidate is Advisability.CONSOLIDATE
        if advice.recommended == should:
            agreed += 1
            if not should:
                declined_together += 1
                same_rule += advice.exclusion is pair.exclusion
        elif advice.recommended:
            unsafe.append(pair.pair_id)
        else:
            over_cautious.append(pair.pair_id)
    return AdviceScores(
        called=called,
        agreed=agreed,
        unsafe=sorted(unsafe),
        over_cautious=sorted(over_cautious),
        declined_together=declined_together,
        same_rule=same_rule,
    )


def report_advice(advice: AdviceScores) -> None:
    print(f"\n  D16 advice on the {advice.called} labelled duplicates called duplicate")
    print(f"    agreed          {advice.agreed} of {advice.called}")
    for label, ids in (("unsafe", advice.unsafe), ("over-cautious", advice.over_cautious)):
        print(f"    {label:<15} {len(ids)}  {', '.join(ids)}".rstrip())
    print(f"    same rule       {advice.same_rule} of the {advice.declined_together} both declined")


def report_calls(metered: MeteredAdjudicator) -> dict[str, object]:
    records = metered.paid
    print(f"\n  calls      {len(records)} paid, {len(metered.cached)} from cache")
    if not records:
        return {"paid_calls": 0, "cached_calls": len(metered.cached), "spent_usd": 0.0}
    stops: dict[str, int] = defaultdict(int)
    for record in records:
        stops[record.stop_reason] += 1
    totals = {
        field: sum(cast(int, getattr(record, field)) for record in records)
        for field in (
            "input_tokens",
            "cache_write_tokens",
            "cache_read_tokens",
            "output_tokens",
            "thinking_tokens",
        )
    }
    costs = [record.cost_usd for record in records]
    print(f"  stops      {dict(sorted(stops.items()))}")
    discards = discard_counts([*records, *metered.cached])
    if discards:
        print("  discarded  " + "; ".join(f"{n} x {reason}" for reason, n in discards.items()))
    print(
        f"  tokens     input {totals['input_tokens']:,}  cache write "
        f"{totals['cache_write_tokens']:,}  cache read {totals['cache_read_tokens']:,}  "
        f"output {totals['output_tokens']:,} (thinking {totals['thinking_tokens']:,})"
    )
    print(
        f"  cost       ${metered.spent_usd:.4f} total, ${statistics.mean(costs):.4f} per call "
        f"(min ${min(costs):.4f}, max ${max(costs):.4f})"
    )
    return {
        "paid_calls": len(records),
        "cached_calls": len(metered.cached),
        "stop_reasons": dict(stops),
        "discards": discards,
        **totals,
        "spent_usd": round(metered.spent_usd, 6),
    }


def run_sample(
    staged: StagedDetector,
    metered: MeteredAdjudicator,
    pairs: list[LabeledPair],
    size: int,
) -> dict[str, object]:
    shortlisted = [
        pair for pair, _, _, finding in screen(staged, pairs) if staged.reaches_stage_3(finding)
    ]
    chosen = stratified_sample(shortlisted, size)
    print(
        f"  sample     {len(chosen)} of the {len(shortlisted)} train pairs at or above floor "
        f"{staged.floor:.2f}; verdicts below describe these pairs only\n"
    )
    print(f"  {'pair':<42} {'segment':<9} {'label':<14} stage 1   adjudicated")
    rows: list[dict[str, object]] = []
    for pair in chosen:
        left, right = (
            to_loaded_unit(pair.left, pair, "left"),
            to_loaded_unit(pair.right, pair, "right"),
        )
        finding = staged.judge(left, right)
        print(
            f"  {pair.pair_id:<42} {segment_of(pair):<9} {pair.label.value:<14} "
            f"{finding.metrics.structural.percent:>5}%    {finding.verdict.value}"
        )
        rows.append(
            {"pair_id": pair.pair_id, "label": pair.label.value, "verdict": finding.verdict.value}
        )
    return {"sample": rows, **report_calls(metered)}


def run_full(
    staged: StagedDetector, metered: MeteredAdjudicator, pairs: list[LabeledPair]
) -> dict[str, object]:
    judged: list[tuple[LabeledPair, Finding]] = []
    by_segment = score_segments(staged, pairs, Split.TRAIN, judged=judged)
    overall = combine(list(by_segment.values()))
    print("  segment  pairs   precision   recall   TP  FP  FN  TN  discarded")
    for name, scores in [*by_segment.items(), ("all", overall)]:
        print(
            f"  {name:<8} {scores.pairs:5d}   {scores.precision:9.3f}   {scores.recall:6.3f}  "
            f"{scores.true_positives:3d} {scores.false_positives:3d} {scores.false_negatives:3d} "
            f"{scores.true_negatives:3d}  {scores.discarded_uncertain:9d}"
        )
    advice = score_advice(judged)
    report_advice(advice)
    return {
        "segments": {name: _scores_json(s) for name, s in by_segment.items()},
        "advice": asdict(advice),
        **report_calls(metered),
    }


def _scores_json(scores: Scores) -> dict[str, object]:
    return {k: v for k, v in asdict(scores).items() if k not in {"detector", "split"}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--estimate", action="store_true", help="count tokens and project; free")
    mode.add_argument("--sample", type=int, metavar="N", help="pay for N adjudications")
    parser.add_argument("--max-usd", type=float, help="hard cap for this run (required to pay)")
    parser.add_argument("--model", help="model id (default: ANTHROPIC_MODEL, else the engine's)")
    parser.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument("--floor", type=float, default=DEFAULT_FLOOR)
    parser.add_argument(
        "--embedding-floor", type=float, help="add stage 2 at this cosine floor (default: off)"
    )
    parser.add_argument("--json", type=Path, help="write the result here")
    args = parser.parse_args(argv)

    from anthropic import Anthropic  # only a run that calls the API needs the SDK client

    adjudicator = AnthropicAdjudicator(client=Anthropic())
    if args.model:
        adjudicator.model = args.model
    if args.effort:
        adjudicator.effort = cast(Effort, args.effort)
    price = PRICES.get(adjudicator.model)
    if price is None:
        print(f"no price on file for {adjudicator.model}; add it to PRICES", file=sys.stderr)
        return 2

    pairs = load_corpus(Split.TRAIN)
    print(f"\n  adjudicator  {adjudicator.name}  (max_tokens {adjudicator.max_tokens:,})")
    if not args.estimate and args.max_usd is None:
        print("a paid run needs --max-usd", file=sys.stderr)
        return 2

    metered = MeteredAdjudicator(adjudicator, price, max_usd=args.max_usd or 0.0)
    embedder = None if args.embedding_floor is None else bench_embedder()
    staged = StagedDetector(
        AstStructuralDetector(),
        metered,
        name=adjudicator.name,
        floor=args.floor,
        embedder=embedder,
        embedding_floor=args.embedding_floor or DEFAULT_EMBEDDING_FLOOR,
    )
    if embedder:
        print(f"  stage 2      {embedder.name} at {staged.embedding_floor:.2f}")
    if args.estimate:
        estimate(staged, adjudicator, price, pairs)
        return 0
    print(f"  cap          ${args.max_usd:.2f}\n")
    try:
        result = (
            run_sample(staged, metered, pairs, args.sample)
            if args.sample
            else run_full(staged, metered, pairs)
        )
    except (CapReached, CallFailed) as stopped:
        print(f"\n  {stopped}", file=sys.stderr)
        report_calls(metered)
        return 1
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"detector": staged.name, **result}, indent=2) + "\n")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
