# Changelog

Notable changes, newest first. Updated in the same PR as the change it describes.

## Unreleased — Phase 1 (engine v1: semantic duplicate detection)

Phase 1's action points are largely built; its **exit criteria are not met**. See "Not yet
done" below before reading any number here as a product claim.

### Added
- **The D16 answer is scored, and the adjudicator is told how to give it** (`adjudicate/`,
  `benchmarks/run_adjudicator_bench.py`, corpus v1.5). No new paid run yet: the numbers below
  are the first paid run, re-scored for free from its cached answers.
  - The adjudicator bench now scores advice on the labelled duplicates it called duplicate:
    agreed, *unsafe* (consolidation recommended on code labelled leave-alone, the PR law 6
    forbids), over-cautious, and whether a shared decline names the same rule. A duplicate it
    missed has no advice and is not counted. Baseline: **29 of 36 agreed, 3 unsafe, 4
    over-cautious, 19 of 21 declines named the same rule.**
  - Two of the three unsafe answers came from the bench, not the model. Every authored side was
    shown as `src/left.py` beside `src/right.py`, so `d16-cross-service-config` (labelled
    cross_boundary, notes: `services/billing` and `services/search`) looked like one package,
    and the model said so. On the two mined cross_boundary pairs, which carry their real
    paths, it named cross_boundary both times. **Corpus v1.5** gives ten authored D16 pairs
    whose notes say where their sides live that path: six in train, four in the holdout, by one
    rule for both splits (one of the six is relabelled below).
    Stage 1 reads only the extension, so the paths move no gate number.
  - v1.5 relabels `py-d16-migration` from a duplicate kept apart as a migration to
    `not_duplicate` (owner's decision, 2026-12-28). The two migrations are identical except the
    table, so each alters a different one. The corpus already calls that a hard negative
    (`mined-click-042`: identical except the console stream). The first run's model said
    `not_duplicate` and was right. Stage 1 scores the pair 100% similar, so on train it costs
    stage 1 a true positive: authored **0.644 / 0.509 → 0.622 / 0.500** (28 TP / 17 FP / 28 FN
    / 18 TN), still above the 0.57 / 0.47 gate, which is unchanged. Re-scored on v1.5 labels,
    the first paid run's authored recall is 24 of 56 (0.429), not 24 of 57. The relabel leaves
    the corpus with no duplicate kept apart as a migration. That case still needs a pair.
  - Every discarded answer is now counted by why: the D16 rule it broke (the validator's own
    message), the field that failed, or the stop reason. The reason never includes the model's
    text, which can quote code. The bench stores it with each cached call.
  - The prompt now says that a reason to keep two units apart never makes them less the same,
    that a path is evidence for question 2, and that every decline names exactly one rule: doubt
    about a rewrite's safety is unresolved_call_sites, lost readability is requires_flag_param.
    It spells out the three valid answer shapes; a test checks each one validates. The old
    prompt asked for declines on readability and on doubt without saying which rule to name, and
    the validator discards a decline that names none. That is the likely cause of the first
    run's five rule-breaking answers; the next run will record which rule each broke.
  - Projected cost of the next full train run, with this prompt and stage 2 at 0.70: 163 calls,
    $2.87 at the mean measured output ($5.06 if every answer were as long as the longest).
- **Stage 2 in the pipeline** (`adjudicate/staged.py`, `embed/cache.py`, ADR-0022).
  - `StagedDetector` takes an optional embedder. A pair that stage 1 drops still reaches the
    adjudicator if its code embeddings have a cosine similarity of at least
    `embedding_floor`. Stage 2 only adds pairs; it never stops one that stage 1 forwards.
  - Every screened pair records its embedding similarity as a `Measurement` tagged
    `cosine:<embedder>` (D17). A negative cosine is reported as 0.
  - The default floor is 0.70, chosen on train. Down to 0.70, the pairs stage 2 adds are
    duplicates about as often as stage 1's own shortlist (41% against 42%); below it, half as
    often.
  - On train, stage 2 at 0.70 lifts the authored duplicates that reach the adjudicator from
    30 of 57 to 54 of 57. It adds 59 calls, about $0.97 at the mean measured cost. That count
    is a ceiling on recall, not recall: precision and recall need a paid run, which has not
    been made.
  - `CachedEmbedder` with `DiskVectorStore` caches vectors by a sha256 of the model's name and
    the text, one `.npy` per vector, written atomically. A damaged entry is recomputed, never
    trusted. It stores no text. The Postgres store for hosted scans comes with the scan wiring.
- **Stage-2 reach bench** (`benchmarks/run_stage2_bench.py`). Free and train-only. For each
  embedding floor it prints how many pairs reach the adjudicator, how many of each segment's
  duplicates are among them, and the cost at the mean of the paid calls on file. It uses
  `StagedDetector.reaches_stage_3` itself, so it measures the detector's own gate.
  `run_adjudicator_bench.py --embedding-floor F` adds stage 2 to the estimate and to paid runs.
- **Stage-2 embedder** (`packages/engine/src/reweave_engine/embed/`, ADR-0022). This is the
  model that stage 2 will rerank with. Nothing calls it yet. Gating, the cache and scan
  candidates come in the next two PRs, so detection and the bench are unchanged.
  - `JinaCodeEmbedder` runs jina-embeddings-v2-base-code at `516f4ba` locally. It turns each
    function into a 768-dimensional unit vector, truncating at 2,048 tokens. No third party
    sees code.
  - The forward pass is our own NumPy rewrite of the architecture. Neither ONNX export reached
    the ADR's 30 functions/s; this runs at 56.8 on an M1 Pro with 4 batches in parallel. On all
    357 train functions it matches the PyTorch reference at cosine 1.000000.
  - Attention runs in groups of heads capped at 32 MB per batch, which keeps the worst case at
    2.2 GB.
  - `ensure_weights` downloads the two pinned files from Hugging Face on first use. Each is
    verified by sha256 before it is kept. `verify` refuses to load anything else.
  - The golden test compares our vectors with ones the PyTorch reference produced. CI fetches
    the weights (cached by pin) so that test runs on every PR; locally it skips when the weights
    are absent.
  - New dependencies: `numpy` (the forward pass; 2.x uses Accelerate on macOS), `safetensors`
    (weights as data, no pickle) and `tokenizers<1` (the model's tokenizer; 1.0 removed
    `Tokenizer.encode`).
- **Adjudicator pair bench** (`benchmarks/run_adjudicator_bench.py`). Runs stage 1 and then the
  LLM adjudicator on the pairs that stage 1 shortlists, against the train split only. It is not
  in CI or `make check`, because every call costs money. The script has three modes:
  `--estimate` is free and uses token counting to project the cost of a full run;
  `--sample N` pays for N adjudications stratified by segment and label; with neither flag it
  scores the whole split per segment.
  - `--max-usd` is a hard cap. Before each call the script adds that call's worst case (its
    counted input plus every output token allowed) to what has been spent, and stops if the
    sum would pass the cap.
  - Answers are cached by a content hash of the model, effort, output ceiling, prompt, schema
    and both units, so a re-run pays only for pairs it has not seen.
  - It prints pair ids, verdicts, token counts and dollars. It never prints code, rationale or
    keys.
  - `StagedDetector` (`adjudicate/staged.py`) sends a pair to the adjudicator when stage 1 calls
    it a duplicate or scores it at or above a floor (default 0.55). It never pays for a pair
    stage 1 has ruled out.
- **Same-body rule in stage 1** (`ast_structural_v2`, `normalize/same_body.py`). Two functions
  whose code is identical apart from their own name, comments, TypeScript type syntax and
  unused trailing JavaScript/TypeScript parameters are duplicates, whatever their shingle score.
  Short functions with one body scored 44% and 47% when a parameter's type was spelled
  differently or one side declared an `_options` it never read. Python gets no allowance, since
  its annotations and argument counts are observable at run time. The structural number still
  reports what it measured, and the rationale says when the body decided *(rationale text is
  user-visible — flagged for owner review)*. Units sharing a key also become LSH candidates,
  ranked first under the budget, since banding pairs a 45% match only three times in four.
  `--detector ast_v1` scores the detector without the rule.
- **Realism suite** (`make realism`, `benchmarks/run_realism.py`, `benchmarks/realism.toml`).
  Six pinned public repositories, each chosen for a shape where reading goes wrong: src-layout
  Python (flask), a flat package (starlette), a two-root Python monorepo (hatch), a React/TSX
  monorepo (excalidraw), CommonJS (express), and scale (superset, behind `--all`). Each run
  checks health bounds (per-grammar parse-error share, function count, fully-resolved share,
  cross-file references) and hand-checked facts (a caller that exists, a hole that is real, a
  file that should be read). A `known_gap` fact is reported rather than failed, and the run
  fails once it starts holding, so a fix cannot land without updating the record. Not in CI:
  it needs the network on first run.
- The report's coverage section counts functions per grammar and how many of them did not
  parse cleanly on their own (`units_by_language`, `unit_parse_errors_by_language`; additive,
  schema stays `reweave.audit/v2`). The CLI and HTML report say so when a grammar passes 2%.
  That is the number the TSX grammar bug would have moved, from about 1% to 44%.
- tree-sitter parsing for Python, JavaScript, TypeScript and TSX; function/method extraction
  with spans and sha256 content hashes (`parsing/`).
- AST normalization — alpha-renamed identifiers, erased literals, operators preserved —
  feeding structural fingerprints (`normalize/`).
- MinHash/LSH candidate generation: 128 permutations, 32 bands, a hard 50,000-pair budget, and
  a `CandidateSet` that reports truncation rather than hiding it (`fingerprint/minhash.py`).
- Conservative import/symbol resolution with an eight-value `UnresolvedReason` taxonomy.
  Unresolved references are counted and surfaced, never guessed (`resolve/`).
- Clustering with blast-radius ranking (`blast_radius_v1`, call sites × churn, formula
  published in the module) and cluster cohesion — `edge_density` and `weakest_edge` — so a
  group assembled by transitive linking is labeled as such instead of presented as
  interchangeable (`cluster/`).
- LLM adjudication: strict rubric, JSON schema carrying verdict, consolidation feasibility,
  consolidation advisability and which D16 rule fired, with repository content wrapped in
  nonce-delimited blocks per D11 (`adjudicate/`). It is **not wired into the scan path**. Its
  only live calls are the bench runs under Measured.
- `reweave-audit` CLI producing JSON and a self-contained HTML report, with four documented
  exit codes and a `--no-code` flag that omits source excerpts.
- `ExclusionRule.FRAMEWORK_CONTRACT`, a seventh D16 rule: the duplication *is* an interface a
  framework demands by name, with nothing left to parameterize.
- A self-dispatch signal, deliberately reported as a signal and never a verdict — a test pins
  that it cannot reject a cluster on its own.
- Repo-level eval entries for the first two full-repo scans ever run (`benchmarks/repos/`).

### Changed
- **Stage-2 embedding model chosen** ([ADR-0022](docs/adr/ADR-0022-stage-2-embedding-model.md)):
  jina-embeddings-v2-base-code, Apache-2.0, run locally. Nothing is built yet.
  - **Bake-off.** It ran on the 97 train pairs stage 1 does not forward, which hold 27
    duplicates. Four local models were compared with three API models on free tiers, for $0.
    The code models span AUC 0.66–0.73 and find 9–13 duplicates in the top 30, against 8.4 by
    chance. The paid APIs were no better than the best local model.
  - **Why local.** It adds no model provider, so `SECURITY.md` is unchanged and the local CLI
    stays offline.
  - **Runtime is open.** Jina's ONNX export matches PyTorch exactly but runs at 5–11 functions a
    second. The stage-2 PR must reach 30 a second without running model-repository code.
- **Market scan and a proposed positioning ADR.** `docs/product/market-scan-2026-12.md`
  records the December 2026 market. Since mid-2026, GitHub Code Quality, Qodo and CodeAnt bundle
  or claim duplicate detection. None found publishes its precision, answers the D16 question, or
  ships a verified consolidation. Plan §1's "nobody detects AI-specific debt" is corrected, the
  price anchors are brought up to date, and the risk register gains the bundling risk.
  [ADR-0021](docs/adr/ADR-0021-positioning-after-market-scan.md) proposes three things for owner
  decision, and the price is unchanged:
  - lead with the fix and the measured precision;
  - test two pricing shapes with design partners;
  - cap stage 3 at the top 30 findings in the free audit, about $0.49.
- **The adjudicator's transport, after its first live calls.**
  - It calls `messages.create` with a JSON-schema output format and validates the answer
    itself. `messages.parse` raised on a truncated or malformed answer before the usage could
    be read, so a failed call was paid for and never counted.
  - Every unusable answer (truncated, refused or malformed) is still discarded, and its tokens
    and stop reason are recorded. A refusal is not retried on another model, because that would
    mix two models' judgments in one measurement.
  - `max_tokens` is raised from 2,048 to 16,000. Adaptive thinking counts against it, and
    2,048 left room for a truncated answer.
  - The system prompt is cached (2,214 tokens), and later calls read it at a tenth of the
    input price.
  - Effort is set from `ANTHROPIC_EFFORT`, and a typo is an error. The detector name records
    the model, and the effort when one is set (`anthropic_adjudicator_v1:claude-opus-5@low`).
  - `TokenBudget` counts cache writes, cache reads, thinking tokens and stop reasons.
  - The `anthropic` dependency floor is raised to 0.122, the first version tested with
    `transform_schema`.
- **Bench units get neutral paths.** An inline unit was located at `corpus/{pair_id}`, and
  pair ids such as `py-neg-param-default` name the label. Stage 1 never reads the path, but the
  adjudicator's prompt does. Inline sides are now `src/left.py` / `src/right.ts`, and pointer
  sides keep their real repository path. A test pins that no pair id reaches the prompt. Stage
  1 numbers are unchanged.
- Test code is excluded from scanning by default (`--include-tests` opts back in). Parallel
  test cases repeat themselves on purpose; merging them hides which case failed. The rule now
  lives in `reweave_engine.paths` so the scanner and the corpus miner cannot drift apart.
- Benchmark gates ratcheted up 0.55/0.38 → **0.57/0.47** when `ast_structural_v1` replaced the
  lexical baseline as the default detector.
- Corpus grown from 151 to **162 pairs** (118 train / 44 holdout); all seven exclusion rules
  now exercised.
- **Corpus v1.2: 162 → 210 pairs**, adding 48 mined from React/TSX code (excalidraw, MIT;
  apache/superset, Apache-2.0) — the first `.tsx` pairs in the corpus. Labels drafted by Claude
  and pending owner confirmation; splits assigned by hashing pair ids before any detector was run
  on them. `mine_candidates.py` now extracts with the engine's tree-sitter extractor (spans are
  exactly what the scanner produces) and takes `--ext` and `--within`.
- **Benchmark gates are per segment** (ADR-0019). v1.2 broke the pooled 0.57 precision gate, and
  every bit of the drop came from the new TSX pairs. Rather than lower it, the corpus is now
  gated as `core` (no `.tsx` side, today exactly v1.1) at the unchanged **0.57 / 0.47**, and
  `tsx` at a new **0.14 / 0.45**. The whole-corpus score is printed and gates nothing.
  `run_bench.py` rejects a `gates.toml` that leaves a segment ungated and fails an empty segment;
  `reports/bench.json` gains `corpus_version` and `segments`.
- **Corpus v1.3 (ADR-0020): 210 → 300 pairs, gated by provenance.**
  - Adds 91 mined pairs from httpx, click, date-fns and axios, the unlabeled remainder of the v1
    mining run.
  - Re-cuts every mined span to end where the function the scanner reads ends. 31 of
    `mined_v1`'s 82 sides carried trailing code. `date-fns-009` is dropped: overload signatures
    are not units.
  - Corrects five labels after blind second labeling passes: four TSX near-copies to not
    duplicate, and `click-002` to leave alone.
  - Splits are now assigned by function: pairs that share code share a split, and `label.py`
    assigns new pairs that way. 16 groups had code in both splits, two of them already on main.
  - `core` is replaced by `authored` (unchanged 0.57 / 0.47) and `mined` (new, 0.39 / 0.90),
    because precision tracks the share of duplicates and the two populations differ fourfold.
  - `tsx` is re-set 0.14 → 0.07, since 0.14 was set on two wrong labels. Both lowered numbers are
    stage-1 floors, approved by the owner, which stages 2 and 3 must raise.
  - The labels are Claude's, checked by a blind second Claude pass.
- **Corpus v1.4: 300 → 305 pairs.** Five authored hard negatives with identical bodies whose
  parameters are swapped (Python, TypeScript), whose defaults differ (Python, TypeScript), or
  one of which requires an extra argument it never reads (Python). Splits from `assign_split`:
  four train, one holdout. Gates **raised** for the same-body rule: `mined` 0.39/0.90 →
  **0.41/0.95**, `tsx` 0.07/0.45 → **0.13/0.95**; `authored` unchanged.
- The CLI's documented example writes its report outside the scanned tree, and `audit.json` /
  `audit.html` are gitignored. A report embeds verbatim excerpts of whatever was scanned.
- **Report wording now claims only what stage 1 checked** *(user-visible copy — flagged for
  owner review)*. "Safe to consolidate" / "Needs review" became "Imports traced" / "Untraced
  imports". That badge only ever meant every import in the cluster's own files could be
  followed. It never meant a merge was safe, and stage 1 cannot judge that. "Removable lines" is
  now "lines in extra copies", "copies of one behavior" is "structurally similar functions", and
  the CLI and HTML both say up front that clusters match on structure and have not been checked
  for behavior or advisability.
- File discovery asks git (`ls-files --cached --others --exclude-standard`) inside a work tree,
  so `.gitignore` is honoured exactly; `SKIP_DIRS` still applies on top. Outside git, the walk
  now prunes skipped directories instead of visiting and discarding everything inside them.
  Scanning this repository no longer picks up the corpus miner's gitignored OSS clones — 131 of
  the 192 files it used to scan, and nearly every cluster it reported.
- Under the candidate budget, the pairs kept are those that collided in the most LSH bands —
  the most similar — instead of the lowest-indexed, which favoured files that sort first.
- Oversized LSH buckets are reported (`oversized_buckets`, `units_in_oversized_buckets` in
  coverage; a note in the CLI and HTML), including on an otherwise empty result, where a silent
  gap would read as a clean bill.
- Each file is parsed once by the call graph (was three times), each unit is normalized once per
  scan by the structural detector (was once per candidate pair), and each file is read once.
- **Report schema `reweave.audit/v2`.** `safely_remediable` is now `imports_traced` and
  `blocked_reasons` is `untraced_reasons`, so the JSON names the fact it checks rather than a
  remediation decision. The check covers the cluster's own files only: a caller elsewhere that
  reaches a member through a namespace import is not seen, so Phase 4 must not use it as a
  rewrite gate as it stands. `untraced_reasons` no longer lists `external_package`, which was
  shown whenever the same file also had a real hole.
- New `UnresolvedReason.AMBIGUOUS_MODULE`: an absolute Python module name that matches files
  under two source roots (two services each with a top-level `app`). Followed neither way.
- `SymbolGraph` lookups (`call_sites`, `unresolved_for`, `holes_for`, `is_fully_resolved`) go
  through an index built once, instead of scanning every reference or unresolved record per
  query. On main, report assembly asked `is_fully_resolved` 81,883 times over ~18,000 records on
  superset's Python backend: 70 of the scan's 112 seconds.
- All git calls go through `reweave_engine.git.run_git`, which disables `core.fsmonitor` (a repo's
  local config must not make us run a command), prints paths unquoted, and clears the
  repository-locating variables git exports into hooks.

### Fixed
- `make realism` failed on main because two excalidraw facts (default imports, imports through
  barrel re-exports) still carried `known_gap` after PR #7 fixed them, which is the suite working
  as designed. The two lines are deleted and the excalidraw measurements updated. 30 pass, 5
  known gaps, 0 failing.
- Churn read zero for every file when scanning a subdirectory of a repository: git printed
  paths from the repository top, the scan keyed them from the scan root, and nothing matched.
  The false zeros also skewed blast-radius ranking. `git log --relative` fixes it. A directory
  with no readable history now reports churn as unavailable rather than as zero.
- Test files named plainly `test.ts`, `tests.ts`, `test.js` (any JS/TS extension) or `tests.py`
  were scanned as product code. date-fns keeps one beside every function, 274 files at
  a0a3922 that a scan compared with each other and with the code they test. They are now test
  code. A bare Python `test.py` is deliberately still read: hatch and superset both use it for
  application code (the `test` environment, the `test` command). The five realism repositories
  scan the same files and units as before; the corpus has no pair from such a file.
- Python `import pkg.mod as m` was recorded with the specifier `pkg.mod as m`, which matched no
  file, so an in-repo module was filed as an external package. The file then read as fully
  traced while every `m.fn()` call into the repo went uncounted. The module name is now taken
  from the import's `name` field and correctly recorded as a namespace-import hole.
- `.tsx` functions were fingerprinted and compared with the plain TypeScript grammar, which reads
  JSX as a run of parse errors. Extraction and the call graph already used the TSX grammar; the
  three places that normalize code did not. 44% of the functions in superset's frontend (1,613 of
  3,663) and 40% of excalidraw's (437 of 1,095) were being compared as error-laden parses; with
  the TSX grammar 50 and 81 remain, all object-literal methods that do not parse standalone. The
  grammar now follows the file extension everywhere (`parsing.is_tsx_path`), the structural
  detector's memo is keyed by grammar, and the pair benchmark passes a pointer's file extension
  through so a `.tsx` corpus pair reaches the same grammar.
- Absolute Python imports resolved only from the repository root, so in a src-layout or
  monorepo project every in-repo import was filed as a third-party package. An external package
  is not a hole, so those files read as fully traced while none of their calls into the
  repository were counted. Source roots are now inferred from the files (the parent of each
  top-level package), a script's own directory is searched as Python would, and an import that
  starts with an in-repo package name but matches no file is a missing target, not external.
- Python `from pkg import money` binding a *module* was recorded as a named import, so
  `money.format_money()` went uncounted while the file read as traced. It is now a namespace
  hole, absolute or relative.
- CommonJS `require('./money')` and literal `import('./money')` were not recorded at all; calls
  through the bound module were invisible. A literal specifier now resolves like an ES namespace
  import: a hole when it names a repo file, nothing when it names a package.
- Every Python `from a.b import c` also recorded `a.b` as an imported name (an identity check on
  tree-sitter nodes never matched), double-counting unresolved absolute from-imports in the
  report's coverage figures.
- Circular import between `report.html` and `scan` (snippet reading moved to
  `report.snippets`); import order is now covered by tests.
- **JS/TS default imports were never recorded.** `import Button from './Button'` produced no
  binding, so calls through it vanished while the file still read as fully resolved — a caller
  Phase 4 could neither see nor know it was missing. When one *was* looked up, the importer's
  local name was matched against the target module, which could bind a different function that
  happened to share the name. A default now resolves through the module's `export default`.
  Every import is followed to the definition behind it: through `export { a as b }`, barrel
  re-exports (`export { default as Button } from './Button'`), and a Python package's own
  imports in `__init__.py`. An import whose chain passes through `export *`, a wildcard, a path
  alias or a missing module marks **the importer** unresolved, not only the barrel.
- Asset imports (`import styles from './x.module.css'`, fonts, images, JSON) read as missing
  files. They are now `asset_import`, counted but not a hole: a stylesheet cannot call a function.
- Repo-eval provenance: the ship-gate record described the scanned repository as "a private
  repository belonging to a design partner." It is `bb-neural-decoder`, it is public, and it
  belongs to the author. Corrected across manifests, directory names, the corpus filename,
  eleven corpus notes and an `ExclusionRule` docstring; manifests now carry
  `label_independence`.
- Repo-eval run 01 reported `kloc: 5.6` against a basis string copy-pasted from run 02, so its
  findings/KLOC did not reproduce from its own stated computation (D17). Re-running the scan at
  the same upstream commit reproduces 52 files / 221 units exactly and yields 3088 units-LOC:
  kloc 3.088, findings/KLOC 1.79 → 3.24. Run 02 refined 2.0 → 2.029 (5.00 → 4.93).

### Measured
- **Stage 1 + adjudicator, `claude-opus-5`, default effort, floor 0.55, corpus v1.4 train.**
  This is the first full live run. It is train only, and the holdout is untouched.

  | Segment | Stage 1 alone (P / R) | With adjudicator (P / R) | TP / FP / FN / TN | Discarded |
  | --- | --- | --- | --- | --- |
  | `authored` | 0.644 / 0.509 | **1.000 / 0.421** | 24 / 0 / 33 / 34 | 5 |
  | `mined` | 0.429 / 1.000 | **1.000 / 0.833** | 10 / 0 / 2 / 68 | 3 |
  | `tsx` | 0.143 / 1.000 | **1.000 / 1.000** | 2 / 0 / 0 / 30 | 1 |
  | all | 0.494 / 0.606 | **1.000 / 0.507** | 36 / 0 / 35 / 132 | 9 |

  - All 44 of stage 1's false positives were removed. Zero false positives among 36 called
    duplicates bounds the false-positive share at about 8% (rule of three, 95%), so precision
    on train is at least about 0.92, subject to the label caveat below.
  - The `mined` and `tsx` labels were drafted by Claude and still await owner confirmation, and
    the adjudicator is Claude. Agreement on those segments partly measures Claude agreeing with
    itself. The `authored` pairs were built with known answers and are the stronger evidence.
  - Recall drops because the adjudicator turned down 8 of the 43 duplicates stage 1 had found.
    It rescued 1 that stage 1 had missed.
    - Six of the eight carry a D16 exclusion label: the same behaviour, deliberately kept
      apart. The right answer is "duplicate, leave it, rule X". The model said `not_duplicate`
      once and `uncertain` three times, and two answers were discarded, as described next.
    - Five answers ended normally but broke a rule the schema enforces, so they were discarded:
      either a duplicate verdict that declines consolidation without naming a D16 rule, or a
      consolidation recommended while a rule applies. The cache does not keep the raw answer,
      so which rule each one broke is not recorded.
    - Lost: `dp-diverging-fallback`, `dp-framework-hooks`, `py-d16-migration`,
      `py-d16-unresolved-plugin`, `ts-d16-diverging-feature`, `ts-sem-debounce`,
      `mined-axios-005`, `mined-httpx-017`.
  - If this detector were the one CI gated, it would fail the `authored` recall gate (0.47)
    and the `mined` recall gate (0.95). Both gates are stage-1 floors (ADR-0020). CI still
    gates stage 1.
- **Adjudicator cost, same configuration.** List prices are $5 / $25 per million input /
  output tokens, $0.50 per million cache reads and $6.25 per million cache writes. Total spend
  to date is **$1.71**.
  - Free count: a call's input is a median of 2,524 tokens (2,391 to 3,961), and 2,214 of them
    are the cached system prompt. The projection for the full run was $1.67 to $2.42 for 104
    calls.
  - Paid sample: 6 pairs, one per segment and label, for $0.1064 ($0.0177 a call, including the
    one cache write). Output averaged 511 tokens.
  - Full run: 98 paid calls and 6 from the cache. All 98 ended `end_turn`, with none
    truncated. It cost **$1.6077, or $0.0164 a call** ($0.0087 to $0.0287). Tokens: 41,274
    input, 214,758 cache read and 51,206 output, of which 12,209 were thinking.
  - At $0.016 a call, adjudicating every stage-1 finding in a repository the size of
    excalidraw (607 findings at 0.70) would cost about $10. The plan's Phase 2 target is under
    $0.50 an audit, so stage 3 needs stage 2, a cheaper model or a cap on calls before it runs
    on customer scans. The top 30 findings would cost about $0.49.
- **Corpus v1.4, train split (203 pairs):**
  - `ast_structural_v1`: `authored` **0.644 / 0.509** (29 / 16 / 28 / 18). The new false positive
    is `py-neg-param-default`: a flipped default is one token, which stage 1 scores 91% similar.
    `mined` and `tsx` are unchanged from v1.3.
  - `ast_structural_v2`: `authored` unchanged; `mined` **0.429 / 1.000** (12 / 16 / 0 / 52);
    `tsx` **0.143 / 1.000** (2 / 12 / 0 / 18). Two pairs flip, both to correct:
    `mined-tsx-superset-plugins-008` and `mined-date-fns-039`. None of the four new negatives in
    train is rescued by the rule, and no train pair whose two sides share a key is labeled a
    non-duplicate (23 of 203 pairs share one).
- **Corpus v1.3, train split (199 pairs), unchanged `ast_structural_v1`:**
  - `authored` **0.659 / 0.509** (29 TP / 15 FP / 28 FN / 15 TN).
  - `mined` **0.407 / 0.917** (11 / 16 / 1 / 52).
  - `tsx` **0.077 / 0.500** (1 / 12 / 1 / 18).
- Before the split change, the unchanged detector failed v1.2's gates on the new corpus: `core`
  0.506 against 0.57, `tsx` 0.077 against 0.14.
- **Stage 1 is not worse on real code; the share of duplicates is.** On mined pairs it catches
  11 of 12 duplicates and wrongly flags 24% of non-duplicates. On authored pairs it catches 51%
  and wrongly flags 50%. Precision is lower on mined code only because 15% of those pairs are
  duplicates, against 66% of authored ones.
- `mined` was 0.314 on the per-pair split. The regrouping moved 10 false positives to the
  holdout and 2 back, so the two numbers measure different train sets.
- Label agreement with the blind passes, on duplicate vs not: 93/93 on the new candidates, 41/41
  on re-cut `mined_v1`, 44/48 on TSX (all four corrected). Holdout (101 pairs) not scored.
- Realism suite, first run (main at `146f2a8`): 36 pass, 7 known gaps, 0 failing. **Plain
  TypeScript functions fail to parse on their own at 20% (excalidraw) and 24% (superset)**,
  against 0% for Python. A class or object-literal method read outside its class does not
  parse (`public destroy(): void {`), so its similarity is computed on an error-recovered
  tree. Recorded as a bound; the fix (parse methods inside a wrapper) is a detection change
  for its own PR. The known gaps are bugs the suite found on the first run:
  `SKIP_DIRS` drops any directory named `build` or `venv`, even a Python package, so hatch's
  `build` command and virtualenv code were never scanned; `is_test_path` drops hatch's
  `cli/test` command; `require('..')` naming the repository root resolves to nothing;
  bare package names (`require('content-type')`) read as possible path aliases. Two more are
  fixed by PR #7 (default imports, barrel re-exports).
- `ast_structural_v1`, corpus v1.1 **train split (118 of 162 pairs): precision 0.614, recall
  0.556**, f1 0.583 — 35 TP / 22 FP / 28 FN / 33 TN.
- Comparison on the same split: `token_overlap_v1` 0.583/0.444 (fails the recall gate);
  `ast_structural_v1_flat` 0.530/0.556 (fails the precision gate).
- Repo-level eval, `bb-neural-decoder`, hand-labeled 10/10 both runs: **precision@10 0.200**
  with tests included, **0.300** with tests excluded. The printed "@20" is really @10 — only
  ten findings exist per run.
- The corpus grew 151 → 162 in the walkthrough commit without the re-measurement
  `gates.toml` requires of itself; the header's recorded figures were stale (0.600/0.517) and
  are now corrected. Gate *values* were deliberately left at 0.57/0.47 pending a decision —
  raising them is a ratchet change, not a cleanup.
- Holdout (44 pairs) deliberately not scored. It stays sealed until the Phase 1 gate.
- 225 tests pass; `pyright --strict` reports 0 errors.
- Scan hygiene changes: **pair benchmark unchanged** (train 0.614 / 0.556). Scanning the same
  tree before and after yields identical clusters, pairs and coverage; only churn values differ,
  which was the bug. File discovery on this repository: 2.61 s → 0.06 s. Full self-scan:
  8.9 s → 0.6 s, though most of that is no longer scanning 131 gitignored files. On an identical
  file set (`benchmarks/.cache`, 131 files) a scan went 3.9 s → 3.3 s.

- TSX grammar fix: **pair benchmark unchanged** on corpus v1.1 (train 0.614 / 0.556), which
  contains no `.tsx` pair — the benchmark was blind to the bug. Measured on the 48 mined TSX pairs
  proposed as corpus v1.2 (separate change, pending a gate decision): on its 32 train pairs,
  precision 0.111 → 0.154 and recall 0.250 → 0.500. Four positives; one pair of difference.
- Corpus v1.2, train split (150 pairs): `ast_structural_v1` **0.529 precision / 0.552 recall**
  pooled (0.545 / 0.537 before the TSX grammar fix). Per segment: `core` 0.614 / 0.556 (118 pairs,
  identical to v1.1) and `tsx` **0.154 / 0.500** (32 pairs, 4 positives).
  Stage 1 is near 0.15 precision on React look-alikes: JSX scaffolding dominates normalized
  structure. Two `cellOffset` functions with character-identical bodies score 0.44 because one
  type alias in the signature shifts every later identifier index — a recall defect in
  identifier indexing, recorded in ADR-0019 for its own fix.
- Resolver fixes: **pair benchmark unchanged** (train 0.614 / 0.556; resolution feeds ranking
  and the traced badge, not detection). Files with every import traced, before → after:
  flask 35/35 → 23/35, starlette 48/48 → 46/48 (both src-layout, public, shallow clones at
  `49943b5` and `3b1f01e`); this repository's `packages/` stays 35/35 but its resolved call
  sites go 77 → 99. Each new flask and starlette hole was read by hand: `from . import typing`,
  `from . import json`, `from starlette import status` and a generated `_version` module.
- Default-import and re-export resolution: **pair benchmark unchanged** (train 0.614 / 0.556).
  Same clones as above plus excalidraw `548eff0` and superset `d30affc`. Resolved call sites:
  excalidraw 5629 → 5655, superset `superset-frontend/src` 3143 → 3240, flask 64 → 90,
  starlette 114 → 114. Files fully resolved: excalidraw 164 → 128, superset 247 → 242, flask
  23 → 23, starlette 46 → 45. Every newly unresolved JS file is unresolved only by `path_alias`,
  a default import from a bare package name (`import clsx from "clsx"`) that the existing rule
  cannot tell from a tsconfig alias. The starlette file imports `__version__` through a
  generated `_version` module. Clusters are unchanged; excalidraw cluster call sites 527 → 530.

- **Scale, stage 1:** first scans above 191 files. Apache Superset at `d30affc` (public, shallow
  clone), MacBook Pro M1 Pro (10 cores, 32 GB), `reweave-audit scan <tree> --json out.json
  --quiet`, wall time from `/usr/bin/time -l`, tests excluded (the default); lines are newlines
  in the scanned files:

  | Tree | Files | Lines | main | after | Peak RSS | Complete? |
  |---|---|---|---|---|---|---|
  | `superset-frontend/src` | 1,391 | 268k | 31 s | 26 s | 515 MB | yes |
  | `superset-frontend` | 2,829 | 482k | 48 s | 42 s | 851 MB | yes |
  | `superset` (Python) | 1,715 | 430k | 112 s | 41 s | 852 MB | budget hit; 3 oversized buckets |
  | whole repository | 4,711 | 956k | 137 s | 83 s | 1.7 GB | budget hit; 4 oversized buckets |

  "after" includes the resolver change, whose rewrite of the untraced-reasons loop removed most of
  the Python backend's quadratic cost on its own (41.4 s); the lookup index adds 0.7 s there and
  removes the remaining per-query scans that grow with repository size. Output with and without
  the index is identical; a re-run of the same scan is byte-identical apart from its timestamp.
  Lifting the 50,000-pair budget (judging all 146,793 / 180,491 candidates) costs 9 s / 15 s and
  yields **identical cluster sets**: the strongest-first budget lost nothing here. The oversized
  buckets (939 / 1,179 functions skipped) are a real coverage gap the budget does not touch.
  MinHash signatures are now the largest stage (27 s of the Python backend's 41 s), pure Python.

### Not yet done (Phase 1 exit criteria, none met)
- **Embedding rerank (D5 stage 2) runs on the pair bench only.** Scans do not use it yet, and
  finding candidate pairs across a whole repository needs a per-scan budget: a cosine floor
  alone does not bound how many pairs a large repository sends on.
- **Two D16 rules rest on facts no stage is shown.** `diverged_history` needs git history and
  `unresolved_call_sites` needs resolved call sites. The adjudicator sees two snippets and
  their paths, so it can name those rules only by inference from the code. The engine computes
  churn and the symbol graph for the report, but passes neither to the adjudicator. The owner
  decided on 2026-12-28 that the engine, not the model, will decide these two rules. ADR-0023
  proposes how.
- **Adjudication (D5 stage 3) is not wired in.** The shipped pipeline is stage 1 alone, which a
  threshold sweep shows saturates near 0.77 precision — short of the 0.90 gate by construction.
- Pair gate: 0.90 precision at 0.50 recall on the **holdout**. Train precision on corpus v1.5
  with `ast_structural_v2` is 0.622 on authored pairs, 0.429 on mined code and 0.143 on mined
  TSX. The gates are stage-1 floors (ADR-0020); each later stage must raise them. With the
  adjudicator added, the first paid run re-scored on v1.5 labels is 1.000 / 0.514 overall and
  0.429 recall on authored pairs (see Measured, which gives it on the v1.4 labels it was paid
  for). The holdout has not been scored with it.
- Ship gate: ≥ 0.70 precision@20 on the repo eval. Measured 0.300, on one non-ICP repository
  labeled by the detector's own author.
- 300k-LOC scan in ≤ 10 min: **met for stage 1 only** (see Measured). Stages 2 and 3, which will
  spend most of the budget, do not run yet.
- Per-scan LLM cost measured and logged: **measured per call on the bench only** (see
  Measured). The scan path makes no model call, so nothing is logged per scan.
- Three pairs from the walkthrough landed in the holdout — 3 of its 21 negatives — from the
  same run whose adjudications wrote the new rules. Whether that compromises the split is an
  open question, deliberately left for a decision rather than quietly resolved.

## Unreleased — Phase 0 (foundations)

### Added
- Monorepo scaffold per `docs/PLAN.md` §5: engine, remediation, shared, API, workers, web,
  benchmarks, sandbox, infra, ops.
- `packages/shared` finding schema that enforces two product laws as model validators: an
  `UNCERTAIN` verdict cannot be surfaced (D6), and consolidation cannot be recommended while a
  D16 exclusion applies.
- `packages/engine` baseline detector (`token_overlap_v1`) and the `PairDetector` protocol the
  benchmark scores everything against.
- Benchmark harness: corpus schema (pointer + inline sources), pair benchmark with train/holdout
  split discipline, repo-level eval scaffold, gates ratchet, corpus integrity tests, and mining
  and labeling CLIs.
- Corpus v0: 31 hand-authored labeled pairs including semantic reimplementations, hard negatives,
  and duplicates that should be left alone.
- Toolchain: uv + ruff + pyright strict + pytest; pnpm + eslint + prettier + `tsc --strict`;
  pre-commit with conventional commits; CI running lint, typecheck, tests, and the bench gate.
- Docker Compose dev stack: Postgres/pgvector, Redis, Django API, Celery worker.
- `CLAUDE.md`, `SECURITY.md`, and ADR-0001..0017 seeding decisions D1–D17.

### Changed
- Corpus grown to v1: **151 pairs** (110 train / 41 holdout), of which 41 are mined from
  date-fns, axios, httpx, and click and stored as pointers. All six D16 exclusion rules are now
  exercised; labels split 81 duplicate / 70 not-duplicate across Python, TypeScript, and JavaScript.
- `mine_candidates.py` gained diversity caps and test-file exclusion. The first run returned 23 of
  60 candidates from a single date-fns locale file and 26 of 60 from one httpx module; axios and
  click candidates were almost entirely test files. Candidates are now capped per chunk, per file,
  and per file-pair, and drawn round-robin from similarity bands.
- Benchmark gates recalibrated to 0.55 / 0.38 against corpus v1, with `corpus_version` recorded in
  `gates.toml`. See ADR-0018 — the detector did not change, the measuring instrument did.

### Measured
- Baseline `token_overlap_v1`, corpus v0 train split (23 pairs): precision 0.667, recall 0.571.
- Baseline `token_overlap_v1`, **corpus v1 train split (110 pairs): precision 0.585, recall
  0.414**, same detector, unchanged. The larger corpus with real mined code is the more truthful
  measurement; the drop is concentrated in recall, on semantic reimplementations sitting at
  28–47% structural similarity that no lexical method can reach.
- Holdout deliberately not scored. It stays sealed until the Phase 1 gate.
