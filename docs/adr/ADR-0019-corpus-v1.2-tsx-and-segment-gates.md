# ADR-0019: Corpus v1.2 adds React/TSX, gated per segment

- **Status:** Accepted (option 3), owner decision 2026-12-02. No gate value was lowered.
- **Date:** 2026-12-02
- **Relates to:** [ADR-0018](ADR-0018-corpus-v1-and-gate-recalibration.md) (the recalibration
  procedure), [ADR-0012](ADR-0012-eval-first-engineering.md) (eval-first),
  [ADR-0005](ADR-0005-three-stage-detection.md) (three-stage detection)

## Context

Our target customer writes React in TypeScript. Corpus v1.1 has **no `.tsx` pair**. That is how
a bug went unmeasured for all of Phase 1: every `.tsx` function was being fingerprinted and
compared with the plain TypeScript grammar, which parses JSX as a run of errors. That covered
44% of superset's frontend functions and 40% of excalidraw's. The fix changed nothing the
benchmark could see.

Corpus v1.2 adds **48 pairs mined from `.tsx` files** (32 train, 16 holdout), stored as pointers:

| Source | License | Commit | Pairs | Duplicates |
|---|---|---|---|---|
| excalidraw/excalidraw | MIT | `548eff0` | 19 | 1 (leave alone) |
| apache/superset, `superset-frontend/src` | Apache-2.0 | `d30affc` | 20 | 3 (consolidate) |
| apache/superset, `superset-frontend/plugins` | Apache-2.0 | `d30affc` | 9 | 3 (1 consolidate, 2 leave alone) |

How the pairs were chosen and labeled:

- Candidates came from `mine_candidates.py`. It now uses the engine's tree-sitter extractor, so
  each span is exactly the unit the scanner produces, and it takes `--ext` and `--within`.
  Selection used the lexical baseline's similarity, never the detector under test.
- Of 85 mined candidates, 37 were dropped. Most were near-repeats of a kept pair: the same
  menu-item, panel-button or Storybook pattern again. A few were trivially unrelated.
- Every kept pair was read in full and labeled on both questions (D16), with a note.
- Splits were assigned by `sha256(pair_id) % 4 == 0 → holdout`, decided before any detector was
  run on the pairs.
- **Label independence: none.** The labels were drafted by Claude, the same agent that wrote the
  TSX fix, though before scoring either detector on them. They need owner confirmation. The
  pairs marked LOW CONFIDENCE or RUBRIC BOUNDARY in their notes should be checked first.

## What v1.2 measures

Train split, 150 pairs (118 from v1.1 plus 32 TSX):

| Detector | Precision | Recall |
|---|---|---|
| `ast_structural_v1`, before the TSX fix | 0.545 | 0.537 |
| `ast_structural_v1`, after the TSX fix | **0.529** | **0.552** |
| `ast_structural_v1_flat`, after | 0.437 | 0.567 |
| `token_overlap_v1` | 0.449 | 0.463 |

The 32 TSX train pairs alone (4 positives):

| Detector | Precision | Recall | TP / FP / FN / TN |
|---|---|---|---|
| `ast_structural_v1`, before the fix | 0.111 | 0.250 | 1 / 8 / 3 / 20 |
| `ast_structural_v1`, after the fix | 0.154 | 0.500 | 2 / 11 / 2 / 17 |

Four positives is too few to read recall from. The fix's gain there is one pair.

The precision is the real finding. **On React code, stage 1 is at about 0.15 precision on
look-alike pairs.** JSX scaffolding dominates the normalized structure. Mirror twins (undo vs
redo, zoom in vs out), same-shape property panels and configuration-as-components all score
0.70–0.96 while rendering different things.

A second finding came out of the false negatives: the identifier-indexing cascade. Two
`cellOffset` functions with character-identical bodies score 0.44. The only difference is one
type alias in the signature. That alias takes an identifier index early, renumbering every
identifier after it, so most shingles stop matching. Any copy that differs in one early name
(an extra parameter, a type alias, a renamed import) loses its similarity the same way. It is
a stage-1 recall defect independent of TSX, and it should be its own change.

## The problem

Both the unchanged detector (0.545) and the fixed one (0.529) are below the 0.57 precision gate
on v1.2. Adding the corpus turns CI red. Under `CLAUDE.md`, lowering a gate needs an ADR and
owner approval.

### Options considered

1. **Recalibrate per ADR-0018: precision 0.57 → 0.52, recall 0.47 → 0.50.** The detector did not
   change to produce the drop; the instrument did. But a lower pooled number also weakens the
   gate on the 118 pairs it already measured well. A core regression from 0.614 to 0.53 would
   then pass. And this was the agent that wrote the TSX fix proposing to lower its own gate.
2. **Keep the gates and do not add the TSX pairs.** The build stays green and the benchmark stays
   blind to the customer's language. We have just seen what that costs.
3. **Gate per segment.** Keep 0.57 on the v1.1 pairs and add a separate TSX regression gate set
   just under the TSX numbers. This keeps the existing gate's strength, but adds a second number
   to defend and more harness code.
4. **Add the TSX pairs report-only, ungated, until stage 3 lands.** No goalposts move, but
   regressions on the code customers write go unguarded.

## Decision

**Option 3.** The draft of this ADR recommended option 1. The owner chose option 3 on review,
and the reasoning above is why that is right: the drop came entirely from the new segment, so
the fix is to measure that segment separately, not to loosen the gate on the old one.

The segments are defined in `benchmarks/run_bench.py` and partition the corpus:

| Segment | Definition | Train pairs | Measured (train) | Gate |
|---|---|---|---|---|
| `core` | no `.tsx` side; today exactly corpus v1.1 | 118 | 0.614 / 0.556 | **0.57 / 0.47**, unchanged |
| `tsx` | a `.tsx` side | 32 (4 positives) | 0.154 / 0.500 | **0.14 / 0.45**, new |

With 4 positives the TSX gate is coarse, so its arithmetic is recorded in `gates.toml`:
precision 0.14 tolerates exactly one more false positive at 2 true positives (2/14 = 0.143,
2/15 = 0.133). Recall 0.45 requires at least 2 of the 4 positives. It is a regression alarm on
the code customers write. It is not a quality claim.

The whole-corpus score (0.529 / 0.552) is still printed and written to `reports/bench.json`. It
gates nothing.

## Consequences

- `gates.toml` has `corpus_version = "v1.2"` and one `[gate.<segment>]` table per segment. The
  harness refuses a file that gates a segment it does not define or omits one it does. It fails
  a segment with no pairs in the scored split rather than passing it vacuously.
- Each gate is a ratchet on its own segment. Adding a segment later means another table here,
  set by the same re-measure-and-record procedure (ADR-0018).
- `reports/bench.json` keeps the whole-corpus score at the top level, so existing readers still
  work, and adds `corpus_version` and `segments`.
- The holdout stays sealed. Sixteen TSX pairs join it, and none of them was scored for this ADR.
- The Phase 1 bar (0.90 precision at 0.50 recall on the holdout) is unchanged, and v1.2 makes it
  harder to reach honestly. That bar was always stage 3's to meet. This ADR only shows how far
  stage 1 is from it on React code.
- The TSX labels were drafted by Claude and still need owner confirmation. A label change on a
  TSX train pair moves the TSX gate's measurement directly. Confirm the labels, then re-measure.

---

*Superseding this ADR requires a new ADR that references it. Do not edit an accepted decision in
place.*
