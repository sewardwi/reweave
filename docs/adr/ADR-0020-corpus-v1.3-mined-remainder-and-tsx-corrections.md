# ADR-0020: Corpus v1.3, real code gated on its own and splits assigned by function

- **Status:** Accepted, 2026-12-06. The owner chose options 1.2 and 2.1 below and approved setting
  the new gates as stage-1 floors, to be raised as later stages land.
- **Date:** proposed 2026-12-05, accepted 2026-12-06
- **Relates to:** [ADR-0019](ADR-0019-corpus-v1.2-tsx-and-segment-gates.md) (segments and the
  per-pair split rule this refines), [ADR-0018](ADR-0018-corpus-v1-and-gate-recalibration.md)
  (recalibration procedure), [ADR-0016](ADR-0016-consolidation-advisability.md) (D16 labels),
  [ADR-0005](ADR-0005-three-stage-detection.md) (the stages that must raise these gates)

## Context

Corpus v1.3 changes the corpus in five ways.

**1. 91 mined pairs join** (`benchmarks/corpus/mined_v1_remainder.jsonl`). They are the rest of
the mining run behind `mined_v1.jsonl`, at the same repositories, commits and licenses. They had
sat unlabeled in `benchmarks/inbox/` since corpus v1.

| Source | License | Commit | Pairs | Duplicates |
|---|---|---|---|---|
| encode/httpx | BSD-3-Clause | `b5addb6` | 16 | 5: four sync/async twins (leave alone, `requires_flag_param`), one byte-identical helper (consolidate) |
| pallets/click | BSD-3-Clause | `8b44edf` | 36 | 0 |
| date-fns/date-fns | MIT | `a0a3922` | 36 | 3, all one-line helpers (leave alone, `below_size_floor`) |
| axios/axios | MIT | `e6824ee` | 3 | 0 |

**2. `mined_v1.jsonl` is re-cut.** Its spans came from the old regex miner, which cut from a
function's first line to just before the next one. 31 of its 82 sides carried trailing code, 35
carried trailing blanks or comments, and 2 stopped before the function ended (`click-010`). Every
side now ends where the function the scanner reads ends, and is named by its qualified name.
`date-fns-009` is dropped. Both of its sides are bodiless TypeScript overload signatures, which
the extractor never reads as units, so no scan can produce that pair.

**3. Five labels change.**

| Pair | Was | Now | Why |
|---|---|---|---|
| `tsx-excalidraw-008` | duplicate, leave alone | not duplicate | `SidebarTab` stamps `data-testid={tab}`; `Sidebar.test.tsx` queries it |
| `tsx-superset-000` | duplicate, consolidate | not duplicate | a diverged copy: different metric sources, guards only one has, different wrapping of metric objects |
| `tsx-superset-024` | duplicate, consolidate | not duplicate | the confirm button's `data-test` differs, and `NativeFiltersModal.test.tsx` clicks it by test id |
| `tsx-superset-plugins-022` | duplicate, consolidate | not duplicate | `getCrossFilterValue` checks `typeof value === 'string'`; `getDrillFilterValue` calls `.trim()` unguarded |
| `click-002` | duplicate, consolidate | duplicate, leave alone (`below_size_floor`) | the formatting already lives once in `_format_possibilities`; what repeats is a one-expression conditional append |

The four TSX corrections take the TSX duplicates from 7 to 3. Four other TSX notes were flagged
low confidence (`superset-004`, `superset-plugins-004`, `superset-plugins-008`, `excalidraw-007`).
Their facts were checked in full source, and the flags came off without a label change.

**4. Splits are assigned by function, not by pair** (below).

**5. Gates are cut by provenance, and the TSX gate is re-set** (the decisions below).

### How the labels were made

- Claude labeled each pair on both questions (D16), with a note. When a label depended on
  context, the full source at the pinned commit was read: callers, tests, control configs, jest's
  test-id attribute.
- A **blind** second pass followed. A separate Claude agent saw the rubric and the code but not
  the first labels.

| Set | Q1 agreement (duplicate or not) | Q2 disagreements, resolved |
|---|---|---|
| 93 new candidates (91 kept) | 93 / 93 | `httpx-030`: kept consolidate |
| 48 TSX pairs | 44 / 48 | none. The 4 Q1 disagreements were the four TSX corrections; full source sided with the blind pass on all four. |
| 41 re-cut `mined_v1` pairs | 41 / 41 | `click-002`: changed to leave alone |

The two Q2 calls follow the owner's own precedents:
- **`below_size_floor` is for one trivial expression.** Precedents: `py-d16-tiny-getter` (`return
  user.full_name or user.email`) and `ts-d16-small-guard` (`s.trim() !== ''`).
- **A few statements of real logic are consolidated, because "a future change must otherwise land
  in both copies".** Precedent: `dp-gf2-rank-twin`, a 3-line numerical primitive.
- `httpx-030` duplicates the whole Basic-auth encoding (join, base64, prefix), so it is
  consolidated. A module-level helper needs no import.
- `click-002`'s substance is already shared, and only the conditional append repeats, so it is
  below the floor. `NoSuchCommand` is new in click 8.4.0 and was written with exactly that split.

The errors this caught have one shape: a near-copy labeled duplicate despite a difference a
caller can observe. **Label independence is still none in the strict sense.** Both passes are
Claude. The cheapest owner check is the new positives and the five corrections.

### Splits by function

Before v1.3, the split was decided per pair (`sha256(pair_id) % 4 == 0 → holdout`, ADR-0019), and
the leak test compared whole pairs. A function can sit in a train pair and a holdout pair under
that rule, and both checks pass. Stage 1 is not affected, but anything iterated on train (stage
3's prompt, thresholds) can learn code the holdout then scores. With the new pairs, **16 groups of
pairs shared code across the two splits.** Two of the groups were already on main:
`dp-diverging-fallback` with `dp-overmerge-third`, and `httpx-010` with `httpx-015`.

The rule, in `corpus_schema.code_components` and `assign_split`:

- **Same code** means identical text after collapsing whitespace, or overlapping lines in the
  same file at the same commit. A nested function and its parent share lines: `click-003`'s
  inner `decorator` sits inside `click-010`'s `Group.command`.
- Pairs that share code form a group, and **a group sits in one split**.
  `test_no_code_appears_in_both_splits` replaces the pair-level leak test.
- **A group holding any pair already in train stays in train,** so nothing tuned on enters the
  holdout. Otherwise a group holding a holdout pair stays in the holdout. A group of only new
  pairs takes the ADR-0019 split of its smallest pair id, which for a lone pair is the old rule.
  The rule never looks at a label.
- `label.py` now assigns each newly labeled pair's split this way, and refuses a pair whose code
  is already in both splits. The miner's `"split": "train"` is a placeholder.

24 pairs moved. Every train-to-holdout move is a new pair that no detector change was ever
measured on. Two v1.2 holdout pairs moved to train (`dp-overmerge-third`, `httpx-015`). The
holdout is 101 of 300 pairs (0.337). One consequence is lumpy: a group moves whole. Ten date-fns
`formatDistance` locales are byte-identical functions reading different tables, and they are now
all in the holdout.

The other evaluation sets were checked the same way:
- **Engine and app code, and their tests:** they contain no corpus function's text.
- **The adjudicator prompt:** it has no code examples.
- **The realism suite:** its repositories (superset and excalidraw among them) carry no detection
  labels, so there is nothing to leak.
- **The repo-level eval (the ship gate) does overlap:** `dogfood_walkthrough_v1.jsonl` was
  re-authored from its only repository's findings (`benchmarks/repos/README.md`). Its findings
  record no identifiers, so the overlap cannot be checked function by function. That repository
  cannot count as held-out evidence for the ship gate. It already counted for little: n = 1, and
  labeled by the detector's author.

## Why precision fell: the share of duplicates, not the detector

Precision answers "of what was flagged, how much was right". It depends on how often the
detector fires on duplicates and on non-duplicates. It also depends on how many duplicates the
segment holds, which is a property of the corpus, not of the detector. The v1.2 `core` gate
pooled two populations that differ sharply in that share.

Train split, `ast_structural_v1`:

| | Authored pairs | Mined pairs (no `.tsx`) |
|---|---|---|
| Real duplicates | 57 of 87 (66%) | 12 of 80 (15%) |
| Duplicates caught (recall) | 29 of 57 (51%) | 11 of 12 (92%) |
| Non-duplicates wrongly flagged | 15 of 30 (50%) | 16 of 68 (24%) |
| Precision | 0.659 | 0.407 |

On real code, stage 1 catches more of the real duplicates and wrongly flags fewer of the
non-duplicates. Its precision is lower anyway. Swap the duplicate shares and the gap reverses:
- **Stage 1's behavior on mined code, at the authored mix,** would score 0.88 precision.
- **Its behavior on authored pairs, at the mined mix,** would score 0.15.

So a pooled gate moves whenever the corpus's mix moves, even with the detector unchanged. That is
what failed `core`: 58 real-code pairs pulled the blend from 0.614 to 0.506.

The samples are small:
- The recall gap is clear. The false-alarm gap (30 authored non-duplicates against 68 mined)
  is about 2.5 standard errors.
- The two kinds of negative are built differently. Authored ones are designed to fool the
  detector; mined ones are look-alikes the miner selected.
- Read the comparison as "no worse at telling them apart, probably better on real code."

Production has a far smaller share of duplicates than either segment. A repository holds
billions of candidate pairs and perhaps hundreds of duplicates. Stage 1's precision there will
be lower still, as `run_repo_eval.py` and ADR-0005 have always said. Stage 1 is the cheap,
high-recall net. The new numbers measure the size of stage 3's job. On real code, it has to
reject about 3 in 5 of stage 1's candidates (16 of 27 flagged here).

The TSX change is not like this. Its 0.154 counted `superset-024` as a hit, and that label was
wrong. Stage 1 really is weaker on React components than v1.2 recorded. With 2 positives the
number is noise-dominated, but ADR-0019 said the same thing.

## What v1.3 measures

Final corpus, train split, 199 pairs (holdout not scored). Counts are TP / FP / FN / TN:

| Segment | Pairs | `ast_structural_v1` (default) | Counts | `ast_flat` | `token_overlap_v1` |
|---|---|---|---|---|---|
| `authored` | 87 | 0.659 / 0.509 | 29 / 15 / 28 / 15 | 0.644 / 0.509 | 0.714 / 0.439 |
| `mined` | 80 | 0.407 / 0.917 | 11 / 16 / 1 / 52 | 0.261 / 1.000 | 0.308 / 1.000 |
| `tsx` | 32 | 0.077 / 0.500 | 1 / 12 / 1 / 18 | 0.095 / 1.000 | 0.095 / 1.000 |
| all | 199 | 0.488 / 0.577 | 41 / 43 / 30 / 85 | 0.384 / 0.606 | 0.411 / 0.549 |

`mined` was 0.314 when this ADR was proposed, before the re-cut and the regrouping. The number
improved without the detector changing, and here is exactly why. False positives went 24 → 16:
- **Regrouping:** 10 false positives went to the holdout with their groups (the `formatDistance`
  locales, click's example `cli` commands), and 2 came back.
- **Re-cut spans:** `httpx-010` and `httpx-015` flipped from correct to false positive. Without
  the trailing code, the two exception `__init__` bodies look closer.
- **Drop:** `date-fns-009`, a false positive on a pair no scan can produce.

The holdout got harder by the same amount. Neither 0.314 nor 0.407 is a better estimate; they
measure different train sets.

## Decision 1: real code in `core`

1. **Recalibrate `core` to 0.50 / 0.47.** Rejected. A lower pooled number weakens the gate on the
   authored pairs (a regression from 0.659 to about 0.55 would pass), and it keeps the gate
   hostage to the mix.
2. **Gate by provenance. Accepted.**
   - `core` is retired. Keeping the name for a different population would make its numbers look
     comparable across versions when they are not.
   - **`authored`** holds inline pairs and inherits `core`'s **0.57 / 0.47 unchanged**
     (measured 0.659 / 0.509).
   - **`mined`** holds pointer pairs with no `.tsx` side, and is new: **0.39 / 0.90**.
     Precision tolerates exactly one more false positive at 11 TP (11/28 = 0.393, 11/29 =
     0.379). Recall fails on the first lost positive (10/12 = 0.833).
   - Provenance is a real kind of code. `test_corpus.py` already requires a mined share
     because "authored pairs are cleaner than reality and will flatter any detector."
3. **Keep the new pairs out of the gate.** Rejected. ADR-0019 rejected the TSX version of this,
   and the harness refuses an ungated segment.
4. **Hold the corpus until a detector change brings `core` back to 0.57.** Rejected. The misses
   are what stage 3 exists for.

## Decision 2: the TSX gate after the corrections

1. **Re-set on the corrected labels by ADR-0019's arithmetic. Accepted.** Precision 0.14 →
   **0.07**. At 1 TP it tolerates exactly one more false positive (1/14 = 0.071, 1/15 = 0.067).
   Recall stays **0.45**, which needs 1 of the 2 positives. This lowers a gate value. The owner
   approved it because the detector did not change, and 0.14 encoded a precision it never had.
2. **Revert the corrections to keep 0.14 green.** Rejected: it keeps labels known to be wrong.
3. **Keep 0.14 and leave the bench red until stage 3.** Rejected: it blocks every merge.
4. **Grow the TSX positives, then re-gate.** Right in the long run, because with two positives
   recall is a coin toss. Kept as a follow-up.

## Consequences

- `run_bench.py` has three segments: `authored`, `mined`, `tsx`. `gates.toml` is at
  `corpus_version = "v1.3"` with the arithmetic written out.
- **These gates are stage-1 floors.** They pass the stage-1 detector and claim nothing more. The
  embedding rerank (stage 2) and the adjudicator (stage 3) must each re-measure every segment
  and raise the gates to just below what they achieve. The quality bar is unchanged: Phase 1
  exits at ≥ 0.90 precision at ≥ 0.50 recall on the holdout.
- **Corpus v1.2 and v1.3 numbers are not comparable**, by segment or in total. The populations,
  the spans and the splits all changed.
- The holdout stays sealed. Its membership changed: 43 new pairs (33 by the pair rule, then 16 in
  and 6 out with their groups), 2 v1.2 pairs moved to train, and two v1.2 holdout labels
  corrected. 101 pairs in all, none of them scored.
- Follow-ups:
  - **Grow the TSX positives.** With 2 in train, one pair halves or doubles the number.
  - **Print recall and false-alarm rate per segment in `make bench`.** Unlike precision, they do
    not depend on the share of duplicates, so they compare across segments and versions.
  - **Re-measure PR #10.** Its identifier-distance numbers were taken on v1.2's labels and
    segments. Nothing from it is recorded on main.
  - **`is_test_path` misses date-fns's `test.ts` files.** This is fixed separately (PR #13) with
    no effect on the corpus: no pair has a side in such a file.

---

*Superseding this ADR requires a new ADR that references it. Do not edit an accepted decision in
place.*
