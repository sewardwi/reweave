# ADR-0020: Corpus v1.3 adds the mined remainder and corrects four TSX labels

- **Status:** Proposed, 2026-12-05. Two decisions are open (below). No gate value was changed, so
  `make bench` fails on both precision gates until they are made.
- **Date:** 2026-12-05
- **Relates to:** [ADR-0019](ADR-0019-corpus-v1.2-tsx-and-segment-gates.md) (segments; its last
  consequence asks for exactly this re-measurement), [ADR-0018](ADR-0018-corpus-v1-and-gate-recalibration.md)
  (the recalibration procedure), [ADR-0016](ADR-0016-consolidation-advisability.md) (D16 labels)

## Context

This change does two pieces of labeling work.

**1. 91 mined pairs join the corpus** (`benchmarks/corpus/mined_v1_remainder.jsonl`). They are the
rest of the mining run that produced `mined_v1.jsonl`: same repositories, same commits, same
licenses. They had sat unlabeled in `benchmarks/inbox/` since corpus v1.

| Source | License | Commit | Pairs (train / holdout) | Duplicates |
|---|---|---|---|---|
| encode/httpx | BSD-3-Clause | `b5addb6` | 16 (11 / 5) | 5: four sync/async twins (leave alone, `requires_flag_param`), one byte-identical helper (consolidate) |
| pallets/click | BSD-3-Clause | `8b44edf` | 36 (23 / 13) | 0 |
| date-fns/date-fns | MIT | `a0a3922` | 36 (22 / 14) | 3, all one-line helpers (leave alone, `below_size_floor`) |
| axios/axios | MIT | `e6824ee` | 3 (2 / 1) | 0 |
| **Total** | | | **91 (58 / 33)** | **8 (6 train, 2 holdout)** |

**2. Four TSX labels change from duplicate to not duplicate** (`mined_tsx_v1.jsonl`). This is the
owner-confirmation pass ADR-0019 asked for, done as a second labeling pass:

| Pair | Split | Was | Why it is not a duplicate |
|---|---|---|---|
| `excalidraw-008` | holdout | duplicate, leave alone (`below_size_floor`) | `SidebarTab` stamps `data-testid={tab}`; `Sidebar.test.tsx` queries it |
| `superset-000` | holdout | duplicate, consolidate | a diverged copy: different metric sources, guards only one has, different wrapping of metric objects |
| `superset-024` | train | duplicate, consolidate | the confirm button's `data-test` differs, and `NativeFiltersModal.test.tsx` clicks it by test id |
| `superset-plugins-022` | train | duplicate, consolidate | `getCrossFilterValue` checks `typeof value === 'string'`; `getDrillFilterValue` calls `.trim()` unguarded |

The TSX duplicates go from 7 to 3. Four other notes were flagged LOW CONFIDENCE or RUBRIC
BOUNDARY (`superset-004`, `superset-plugins-004`, `superset-plugins-008`, `excalidraw-007`). Their
facts were checked in full source, and the flags were removed without a label change.

### How the new pairs were prepared

- **Spans re-anchored.** The old regex miner cut each side from a function's first line to just
  before the next function. That left 140 of 186 sides with trailing code or comments, or ending
  early. Each side now starts at the same line but ends where the outermost tree-sitter unit
  beginning there ends. That is the unit the scanner produces. Each side is named by its
  qualified name (`Client.send`) instead of its first line of code. Every side anchored cleanly.
- **Two exact repeats dropped.** `date-fns-029` repeats `-024`, and `-044` repeats `-039`, with
  identical text on both sides. The hash put each copy in the other split, which
  `test_no_pair_leaks_across_splits` rejects. The rule was to keep the lowest id.
- **Splits** use `sha256(pair_id) % 4 == 0 → holdout` (ADR-0019). The splits and the drop rule
  were fixed before any detector was run on these pairs. 33 of 91 landed in holdout, against 23
  expected. That is chance, since the rule is deterministic. The corpus is now 31% holdout (93 of
  301).
- The old miner chose the candidates by the lexical baseline's similarity, never by the detector
  under test. Every remaining candidate was labeled. None was dropped for being hard or easy.

### How the labels were made

- Claude labeled each pair on both questions (D16), with a note. When a pair's meaning depended on
  context, the full source at the pinned commit was read: callers, tests, control configs, and
  jest's test-id attribute.
- A **blind** second pass followed. A separate Claude agent labeled the same 93 re-anchored
  candidates and all 48 TSX pairs without seeing the first labels.
- New pairs: Q1 agreement **93/93**, Q2 **92/93**. The one Q2 split, `httpx-030`, was resolved to
  consolidate. `below_size_floor` is defined by import cost, and the two copies share a module
  (precedent: `click-002`).
- TSX: Q1 disagreed on **4 of 48**. These were exactly the four pairs above, all drafted as
  duplicates, and the full-source check sided with the blind pass on all four. There were no Q2
  disagreements.
- The four errors have one shape: a near-copy labeled duplicate despite a difference a caller can
  observe (an attribute a test reads, a guard, an input). The v1.2 drafts were wrong on 4 of
  their 7 TSX positives. The blind pass caught them.
- **Label independence: still none in the strict sense.** Both passes are Claude. The cheapest
  owner check is the 8 new positives and the 4 corrections.

## What v1.3 measures

Train split, 208 pairs, with the gates as they stand. Detector `ast_structural_v1`; counts are
TP / FP / FN / TN:

| Segment | Pairs | Precision | Recall | Counts | Gate | Result |
|---|---|---|---|---|---|---|
| `core` | 176 | 0.506 | 0.580 | 40 / 39 / 29 / 68 | 0.57 / 0.47 | **fails precision** |
| `tsx` | 32 | 0.077 | 0.500 | 1 / 12 / 1 / 18 | 0.14 / 0.45 | **fails precision** |
| all | 208 | 0.446 | 0.577 | 41 / 51 / 30 / 86 | ungated | |

Where the numbers come from (same detector, train):

| Population | Pairs | Positives | Precision | Recall | Counts |
|---|---|---|---|---|---|
| v1.2 `core` pairs, unchanged | 118 | 63 | 0.614 | 0.556 | 35 / 22 / 28 / 33 |
| new mined pairs | 58 | 6 | 0.227 | 0.833 | 5 / 17 / 1 / 35 |
| authored pairs (inline, no `.tsx`) | 86 | 57 | 0.659 | 0.509 | 29 / 15 / 28 / 14 |
| mined pairs, no `.tsx` (`mined_v1` + new) | 90 | 12 | 0.314 | 0.917 | 11 / 24 / 1 / 54 |
| `mined_v1` alone | 32 | 6 | 0.462 | 1.000 | 6 / 7 / 0 / 19 |
| `tsx`, v1.2 labels | 32 | 4 | 0.154 | 0.500 | 2 / 11 / 2 / 17 |
| `tsx`, corrected labels | 32 | 2 | 0.077 | 0.500 | 1 / 12 / 1 / 18 |

For comparison on the same segments: `ast_structural_v1_flat` scores `core` 0.410 / 0.594 and
`tsx` 0.095 / 1.000. `token_overlap_v1` scores `core` 0.459 / 0.493 and `tsx` 0.095 / 1.000.

Two findings:

1. **On real mined code, stage 1 is near 0.31 precision.** The authored pairs carried the 0.614
   `core` figure; on their own they score 0.659. The new false positives are stage 3's work by
   construction:
   - click command groups with empty bodies, whose docstrings (the part that differs) become
     `--help` text;
   - locale `formatDistance` functions that each read a module-level table with the same name
     but different contents;
   - `Result.output` vs `Result.stderr`, which read different buffers;
   - parse-test closures with different format strings.

   Normalization erases exactly the docstrings, strings and free variables that differ.
2. **The TSX gate was set on labels that were half wrong.** On the corrected labels, the
   unchanged detector scores 1 TP / 12 FP, and it scored the same on v1.2. The 0.154 the gate was
   set under was never this detector's precision.

## Decision 1: real mined code in `core`

1. **Recalibrate `core` to 0.50 / 0.47.** This is simple, but ADR-0019 rejected this shape. A
   lower pooled number weakens the gate on the authored pairs: a regression there from 0.659 to
   about 0.55 would pass.
2. **Gate by provenance (recommended).**
   - `core` keeps its name and its 0.57 / 0.47 values, but narrows to authored pairs (inline
     sources, no `.tsx` side). Measured: 0.659 / 0.509.
   - A new `mined` segment holds pairs from real repositories with no `.tsx` side: 90 train pairs,
     12 positives, measured 0.314 / 0.917. Its gate sits just below that measurement. Precision
     **0.30** tolerates exactly one more false positive at 11 TP (11/36 = 0.306, 11/37 = 0.297).
     Recall **0.90** fails on the first lost positive (10/12 = 0.833).
   - Provenance is a real kind of code. `test_corpus.py` already requires a mined share because
     "authored pairs are cleaner than reality and will flatter any detector."
   - The trade-offs: a third gate to defend, and `mined_v1`'s 32 train pairs move from the pooled
     0.57 gate to a 0.30 one. On their own they measured 0.462, so the pooled number never held
     them to 0.57.
3. **Keep the new pairs out of the gate**, either unadded or reported only. The benchmark stays
   flattering. ADR-0019 rejected the TSX version of this option, and the harness refuses an
   ungated segment.
4. **Hold the corpus until a detector change brings `core` back to 0.57 with the new pairs.** The
   misses are what stage 3 exists for. Stage 1 normalizes away the strings that tell these pairs
   apart.

## Decision 2: the TSX gate after the corrections

1. **Re-set the TSX gate on the corrected labels, by ADR-0019's arithmetic (recommended).**
   Precision 0.14 → **0.07**: at 1 TP it tolerates exactly one more false positive (1/14 = 0.071,
   1/15 = 0.067). Recall stays at 0.45: 1 of 2 positives gives 0.50, and losing it gives 0. This
   lowers a gate value, which only the owner can approve. The case for it is that the detector
   did not change, and 0.14 encodes a precision it never had.
2. **Revert the corrections to keep 0.14 green.** This keeps labels known to be wrong. Rejected.
3. **Keep 0.14 and leave the bench red until stage 3 raises TSX precision.** This blocks every
   merge.
4. **Grow the TSX positives first, then re-gate.** This is right in the long run, because with
   two positives recall is a coin toss. It is also slow, and something like option 1 is still
   needed in the meantime. Recommended as a follow-up.

## Consequences

If options 1.2 and 2.1 are accepted:

- `run_bench.py` gains a `mined` segment (pointer source, no `.tsx` side), and `core` becomes
  inline-only.
- `gates.toml` gets `[gate.mined]` at 0.30 / 0.90 and `tsx` at 0.07 / 0.45, with
  `corpus_version = "v1.3"` and the arithmetic written out.
- Each segment stays a ratchet on its own pairs. No segment's gate is set below that segment's own
  measurement under correct labels.

Whatever is decided:

- `gates.toml` still says `corpus_version = "v1.2"`. Its gate values were set on v1.2, and none
  was re-set here.
- The holdout stays sealed. 33 new pairs join it, and two v1.2 holdout labels changed. None of
  them was scored.
- Follow-ups, each its own change:
  - **Re-anchor `mined_v1.jsonl`.** It has the same span defect: 31 of its 82 sides carry
    trailing code. Re-anchoring changes what was labeled, so it needs the same two-pass
    re-verification.
  - **Decide whether to assign splits by function, not by pair.** The hash splits pairs, so 24
    functions now appear in both a train pair and a holdout pair, 23 of them through the new
    pairs. The pair-level leak test passes. Stage 1 is unaffected, but stage 3 prompts iterated
    on train could learn them. A rule for the next mining run should be decided before any
    detector runs on that run's pairs.
  - **Fix `is_test_path` for date-fns.** It misses `src/<fn>/test.ts`, so those tests are scanned
    as code. This is an engine change, checked by the realism suite.
  - **Re-measure PR #10 on the corrected TSX labels.** Its identifier-distance encoding numbers
    were taken on v1.2's labels.

---

*Superseding this ADR requires a new ADR that references it. Do not edit an accepted decision in
place.*
