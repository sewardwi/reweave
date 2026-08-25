# Repo-level eval

The **ship gate** (ADR-0012). The pair benchmark next door is roughly balanced; production is
not, and this is where that difference gets measured: full scans of real repositories where
every surfaced finding is hand-labeled, reported as precision@k and findings-per-KLOC.

## Why the entries here look sparse

`partner-a` is a private repository belonging to a design partner. Its source, file paths and
symbol names are deliberately **not** recorded — only the per-cluster verdicts, the reason, and
the structural score. Precision@k needs labels, not identifiers, so nothing analytical is lost,
and the partner's code stays theirs.

The patterns behind these verdicts were re-authored as labeled pairs in
`benchmarks/corpus/partner_walkthrough_v1.jsonl`, which is where they become reusable.

## Labeling

Labels come from the repository's owner, reading their own code, answering the two questions
separately: is this the same observable behavior, and should it be consolidated. `label: true`
means both — a finding that a domain expert would act on. Anything they declined is `false`,
including true duplicates they would not merge, because a finding the customer rejects is a
finding that cost us their trust regardless of whether the detector was technically right.
