# ADR-0023: The engine, not the model, decides `diverged_history` and `unresolved_call_sites`

- **Status:** Proposed, 2026-12-28. The owner decided the direction on 2026-12-28: the engine
  decides these two rules. This ADR proposes how, for review. Nothing is built until it is
  accepted.
- **Date:** proposed 2026-12-28
- **Amends:** [ADR-0016](ADR-0016-consolidation-advisability.md). That ADR has the adjudicator
  decide every D16 rule; this one moves two rules to the engine and adds one.
- **Relates to:** [ADR-0005](ADR-0005-three-stage-detection.md) (three stages),
  [ADR-0006](ADR-0006-precision-over-recall.md) (precision law),
  [ADR-0017](ADR-0017-named-measurements.md) (every number names its computation),
  [ADR-0021](ADR-0021-positioning-after-market-scan.md) (proposed: 30 adjudicated pairs per scan)

## Context

D16 has seven rules for leaving a real duplicate alone: ADR-0016's six, plus
`framework_contract`, which `reweave_shared/findings.py` added after a dogfood walkthrough. Five
of the seven can be judged from the two snippets and their paths: `cross_boundary`, `generated_or_vendored`, `requires_flag_param`,
`below_size_floor` and `framework_contract`. Two cannot:

- **`diverged_history`**: both sides were edited independently in the last 90 days. That is a
  fact about git history.
- **`unresolved_call_sites`**: we could not resolve every caller, so a rewrite risks a silent
  break. That is a fact about the call graph.

The adjudicator is shown neither. So it can name these two rules only by guessing from the code.
The evidence that this matters, from the first paid train run, re-scored for free (CHANGELOG,
corpus v1.4):

- Of the 36 duplicates the model called duplicate, 3 got *unsafe* advice: consolidation
  recommended on code labelled leave-alone. Two came from the bench hiding paths, fixed in corpus
  v1.5. The third, `py-d16-diverging-tax`, is labelled `diverged_history`. Two billing modules
  agree today and have each been edited twice this quarter. Nothing in the two snippets shows
  that, so the model said "merge".
- The prompt in PR #20 tells the model that doubt about a rewrite's safety is
  `unresolved_call_sites`. That gives the model's doubt somewhere to go. It also means the rule
  is shown as a fact we checked ("could not resolve the callers") when it is really the model
  saying it was unsure.

The engine already computes the facts these rules need. Neither reaches D16:

- `cluster/churn.py` reads git history for the 90-day window. Its docstring names
  `diverged_history` as one reason it exists.
- `resolve/graph.py` builds the conservative call graph. `call_site_count` and `holes_for` say
  which callers are resolved and which files could hide one.

## Options

**A. Give the model the facts.** Put each side's commit count and caller status in the prompt.
*Rejected.* The facts are computed exactly. Sending them through the model can only lose
accuracy, and we would then have to check whether the model copied them correctly. It also adds
input tokens to every call.

**B. The engine decides, and the model may still name both rules.** The engine only ever adds a
decline. *Rejected.* When the model names `diverged_history` and git shows no edits, we would
display a reason that we measured and found false (ADR-0017).

**C. The engine decides, and the model stops naming both rules.** The model gets one honest rule
for its own doubt. *Chosen.*

**D. Leave it as it is.** *Rejected:* that is how `py-d16-diverging-tax` got its unsafe answer.

## Decision

### 1. Who decides what

| Rule | Decided by | From |
|---|---|---|
| `cross_boundary`, `generated_or_vendored`, `requires_flag_param`, `below_size_floor`, `framework_contract` | the adjudicator | the two snippets and their paths |
| `diverged_history` | the engine | git history |
| `unresolved_call_sites` | the engine | the call graph |
| `insufficient_context` (new) | the adjudicator, the engine, and stage 1 | whichever of them could not see enough |

- The adjudicator's answer schema drops `diverged_history` and `unresolved_call_sites`.
  Structured output cannot produce a rule that is missing from the enum it is given.
- **`insufficient_context` is new.** It means "we could not see enough to recommend this."
  - The model uses it for doubt about question 2, which is what the prompt in #20 sends to
    `unresolved_call_sites` today.
  - The engine uses it when history is unavailable (section 3).
  - Stage 1 uses it in place of the `unresolved_call_sites` placeholder it returns today with
    "structural stage has no repository context".

  The rationale says which of the three set it.

### 2. The engine only ever turns a recommendation into a decline

The engine rules run after stage 3, on every finding the adjudicator calls a duplicate.

- **If the model recommended consolidation** and an engine rule fires, the advice becomes a
  decline that names the engine rule. If both rules fire, `unresolved_call_sites` is named,
  because it is the hard safety block.
- **If the model already declined,** its rule stands. Its reason comes from the code and is
  usually what a reader most needs to hear.
- **Either way, both engine results are recorded on the finding** as named measurements
  (ADR-0017). For example: "left: 3 commits in the last 90 days that did not touch the right
  side".
- **The engine never turns a decline into a recommendation.** `ExclusionRule` gains
  `insufficient_context`. The D16 validators in `reweave_shared/findings.py` are unchanged.

### 3. `diverged_history`, version 1

- **For each side,** the engine reads the commits in the 90-day window that changed that unit's
  lines: `git log -L<start>,<end>:<path>` with `--since`. Git follows the line range through
  history.
- **A commit that changed both units counts for neither.** Moving together is not diverging.
- **The rule fires when each side has at least one commit of its own** in the window.
- **History is unavailable** when there is no git, a shallow clone does not reach back 90 days,
  or the call times out. Then the rule is *not evaluated*, and the advice declines with
  `insufficient_context` and the measurement "history unavailable". We never claim two sides
  diverged without having looked.
- **Hosted scans** must clone with at least the window's history, using `--shallow-since`. That
  requirement on the scan worker is part of this decision.
- **Cost and limits.** Each side needs one git call, and only adjudicated duplicates are checked,
  so a scan makes at most 60 calls under ADR-0021's proposed cap. Every call goes through `run_git`, with
  `--no-ext-diff --no-textconv` added so a repository's local config cannot make us run a diff
  driver. Only commit ids and dates are kept. Diff text is never logged or stored (law 3).
  Asking git for no patch output is preferred; whether every supported git version honours that
  together with `-L` is checked when this is built.

### 4. `unresolved_call_sites`, version 1

The rule fires for a pair when, for either side, any of these is true:

- **The unit is a method or a nested function.** The v1 graph resolves only bare-name calls to
  module-level definitions, so those units' callers are outside it.
- **The unit has zero resolved call sites.** A duplicate nobody calls by name is either called
  some other way (entry points, a plugin loader, a string key) or not at all. Either way we
  cannot see the callers we would rewrite. `py-d16-unresolved-plugin` is labelled for exactly
  this.
- **Some file in the repository has a hole that could reach the unit.** A hole is a construct
  the graph cannot follow, as `holes_for` reports it. It counts when it points at the unit's file
  (for example `import * as m` from it), or when its target cannot be determined (a wildcard, a
  dynamic `import()`, an unresolved alias, or an ambiguous module).

This replaces what the `imports_traced` docstring in `cluster/clustering.py` asks of Phase 4:
check incoming namespace imports before using it as a rewrite gate.

**This rule will block a lot, and the first PR measures how much** before anything is wired in.
If it blocks most adjudicated duplicates on the realism repos, the fix is to grow the resolver,
not to relax the rule: read tsconfig path aliases first, then method calls on known classes.
A false "every caller resolved" is a silent break in a customer's build.

### 5. Measuring it

- **Engine rules can't be scored from snippets alone.** Corpus v1.6 gives each authored
  duplicate two fixtures per side:
  - `history`: commits of its own in the window, and commits shared with the other side;
  - `callers`: resolved, or the kind of hole.

  The bench runs the engine rules through the same function a scan uses, with the fixtures in
  place of git and the graph.
- **The pairs labelled with these rules** get fixtures that match their notes. That is 5 for
  `diverged_history` (4 train, 1 holdout) and 3 for `unresolved_call_sites` (1 train, 2
  holdout). Every other authored duplicate gets quiet history and resolved callers.
- **So the bench tests how the rules combine with the model's answer, not whether the facts are
  right.** Whether the engine reads history and callers correctly on real code is checked by
  `make realism`, with new hand-checked facts on the pinned repos. Those clones are fetched at
  depth 1 today (`run_realism.py`), so they will need the window's history.
- **The model's advice and the final advice are both recorded,** so every disagreement between
  model and engine stays visible.

### 6. Rollout

1. **Engine rules and measurements, free.** The rules module, corpus v1.6 fixtures, bench
   scoring, and a realism report of the block rate per rule. Nothing changes in findings yet.
2. **Wiring and prompt.** The engine rules go into the pipeline, the schema and prompt change as
   in section 1, and stage 1 switches to `insufficient_context`. Then one paid train run, with
   its cap approved first.
3. **Phase 4** uses `unresolved_call_sites` as its gate for rewriting callers.

## Consequences

- **Advice gets more conservative.** We should see fewer recommendations, mostly from
  `unresolved_call_sites` on methods and on repositories full of aliases. That trade is ADR-0006
  working as intended. Step 1 measures it before anything ships.
- **The next paid run should wait for step 2.** Changing the prompt invalidates every cached
  answer, so a run on #20's prompt would be paid for twice. One run after step 2 measures
  stage 2, the #20 prompt fix and this decision together.
- **ADR-0016's list grows by one** (`insufficient_context`), and two of its rules change hands.
  Their meaning is unchanged.
- **`dp-diverging-fallback` needs a decision in the corpus PR.** It is labelled
  `diverged_history` because of a TODO in the code, not because of its history. The model can
  read a TODO. The engine reads git. The corpus PR will choose its label and history fixture.
  The real history can be checked, because the pair comes from the owner's own repository.
- **Zero model cost.** The prompt loses two rules and gains one, about the same length.

## Not decided here

- **Whether the 90-day window is right.** It is ADR-0016's number and stays.
- **The same fix applied twice.** ADR-0016's rule also fires when one fix was applied to both
  sides in separate commits, which is the strongest case *for* consolidating. Telling that apart
  from real divergence means comparing the two diffs. Design-partner feedback should decide
  whether that is worth building.
- **Callers outside the repository.** A library's public function has callers we can never see.
  That is closer to `cross_boundary` than to this rule, and is left for its own decision.

---

*Superseding this ADR requires a new ADR that references it. Do not edit an accepted decision in
place — the record of what we believed and when is the point.*
