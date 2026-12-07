# Repo-level eval

The **ship gate** (ADR-0012). The pair benchmark next door is roughly balanced; production is
not, and this is where that difference gets measured: full scans of real repositories where
every surfaced finding is hand-labeled, reported as precision@k and findings-per-KLOC.

## What is actually in here, and how much weight it can bear

One repository, scanned twice. `bb-neural-decoder` is the **author's own** public repo
(`github.com/sewardwi/bb-neural-decoder`) — a quantum-error-correction research project in
PyTorch. This is dogfooding, not customer contact.

Read the numbers with all three of these in view:

- **n = 1**, at 2.0 KLOC of parsed function bodies, with 10 surfaced findings per run. A single
  label moves precision@10 by 10 points.
- **The labeler is not independent.** The person who judged these findings wrote the detector
  that produced them. That is the weakest form of evidence this eval accepts, and it is worth
  roughly nothing as a predictor of how a stranger reacts.
- **It is not the ICP.** PLAN §1.2 targets TypeScript/JavaScript and Python web teams of 5–100
  developers. Research scripts are not that.

An earlier version of this file described `bb-neural-decoder` as "a private repository belonging
to a design partner." That was false in both halves — the repo is public and the author's own,
and there is no design partner. It was corrected in 2026-11; the entry stays, because a weak
measurement that is labeled weak is still useful and deleting it would hide the only full-repo
scan that has ever been run.

Source, file paths and symbol names are still not recorded here — precision@k needs labels, not
identifiers — but that is now a tidiness choice, not a confidentiality obligation.

The patterns behind these verdicts were re-authored as labeled pairs in
`benchmarks/corpus/dogfood_walkthrough_v1.jsonl`, which is where they become reusable. They
are also why this repository is **not held out**. Nine of those pairs are in the pair corpus's
train split, so anything tuned on train has seen its code. It cannot count toward the ship gate.
A repository added here must have no pair in the corpus, and a repository mined into the corpus
cannot later be added here (ADR-0020).

**This gate is unmet.** Phase 1 requires ≥ 0.70 precision@20; these runs score 0.200 and 0.300,
and at 10 findings each the printed "@20" is really @10. Closing it needs external repositories
and, above all, labels from someone who did not build the detector.

## Labeling

Labels come from whoever read the code, answering the two questions separately: is this the same
observable behavior, and should it be consolidated. `label: true` means both — a finding the
reader would act on. Anything declined is `false`, including true duplicates they would not
merge, because a finding the customer rejects is a finding that cost us their trust regardless
of whether the detector was technically right.

Every entry must record who labeled it and how independent they were (`label_independence` in
the manifest). A label from the detector's author is evidence about the detector; only a label
from someone else is evidence about the product.
