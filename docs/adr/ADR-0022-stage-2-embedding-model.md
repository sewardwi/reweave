# ADR-0022: Stage 2 embeds code locally with jina-embeddings-v2-base-code

- **Status:** Accepted, 2026-12-23. The owner chose the model after the bake-off below. How to
  run it is still open; it is settled by the stage-2 PR against the criteria under "Runtime".
- **Date:** 2026-12-23
- **Relates to:** [ADR-0005](ADR-0005-three-stage-detection.md) (stage 2 is the embedding
  rerank), [ADR-0010](ADR-0010-derived-data-only.md) (embeddings are derived data),
  [ADR-0011](ADR-0011-anthropic-metered.md) (Anthropic as the only model provider),
  [ADR-0013](ADR-0013-postgres-pgvector.md) (vectors in pgvector),
  [ADR-0021](ADR-0021-positioning-after-market-scan.md) (free-audit cost)

## Context

Stage 2 does not exist yet. On corpus v1.4 train, stage 1 plus the adjudicator reaches precision
1.000 but recall 0.421 on `authored` pairs, because 27 of the 57 authored duplicates never reach
the adjudicator. Stage 1 neither calls them duplicates nor scores them at the 0.55 floor. 18 of
the 27 score under 0.30 structural similarity: the same behaviour, written differently. Pillar 1
of the plan is about exactly that case.

Stage 2's job is to put those duplicates in front of the adjudicator without forwarding so many
non-duplicates that adjudication cost explodes. Each forwarded pair costs about $0.0164.

## Bake-off

**Question:** among the pairs stage 1 does not forward, which embedding model ranks the real
duplicates first?

**Data:** train split only. The 97 leftover pairs contain 27 duplicates. The nine dogfood pairs
are excerpts from the owner's own project, so they were left out to keep every model on the same
public set.

**Scoring:** cosine similarity of the two sides. AUC is the chance a duplicate scores above a
non-duplicate, so 0.5 is a coin flip.

**Cost:** each API model was called with about 13k tokens on a free tier, so $0 was spent. Local
models ran on an Apple M1 Pro CPU.

| Model | Runs | Licence | Duplicates in top 10 / 20 / 30 | AUC | CPU speed |
|---|---|---|---|---|---|
| Random pick | n/a | n/a | 2.8 / 5.6 / 8.4 | 0.50 | n/a |
| Stage-1 structural score | n/a | n/a | 0 / 1 / 2 | 0.23 | n/a |
| all-MiniLM-L6-v2 (general) | Local | Apache-2.0 | 2 / 3 / 4 | 0.47 | 270 functions/s |
| Qwen3-Embedding-0.6B | Local | Apache-2.0 | 3 / 7 / 9 | 0.64 | 5.8 functions/s |
| CodeRankEmbed | Local | MIT | 3 / 7 / 9 | 0.66 | 29 functions/s |
| gemini-embedding-2 | API | Proprietary | 4 / 8 / 10 | 0.69 | n/a |
| voyage-code-4 | API | Proprietary | 2 / 6 / 12 | 0.70 | n/a |
| **jina-embeddings-v2-base-code** | **Local** | **Apache-2.0** | **3 / 7 / 12** | **0.71** | **40 functions/s** |
| jina-code-embeddings-1.5b | API | Weights CC-BY-NC-4.0 | 4 / 9 / 13 | 0.73 | n/a |

Local speeds are for PyTorch via sentence-transformers. Revisions are pinned on Hugging Face:
Qwen3 `97b0c61`, CodeRankEmbed `3c4b608`, jina-v2-code `516f4ba`, MiniLM `1110a24`.

The bake-off script was a throwaway outside the repository, because its dependencies are not ours.
The stage-2 PR re-measures with the production embedder through `make bench`.

What the results say:

- **Code-specific models beat both a general model and structure.** The structural score and
  MiniLM do worse than random here, because the corpus deliberately contains look-alike
  non-duplicates.
- **The paid APIs bought nothing measurable.** The code models span AUC 0.66–0.73 and 9–13
  duplicates in the top 30. With 27 duplicates, gaps of 3–4 pairs are within noise.
- **The gain is modest.** The best model finds 12–13 of 27 in its top 30, against 8.4 by chance.
  Recovering half of them means forwarding about 35 pairs.
- **The 27 duplicates are all hand-written rewrites.** Mined code had no duplicates that stage 1
  failed to forward. How stage 2 behaves on real code is a question for the repo eval.

## Decision

Stage 2 uses **jina-embeddings-v2-base-code**, run **locally**, at Hugging Face revision
`516f4baf13dec4ddddda8631e019b5737c8bc250` (Apache-2.0).

- 768 dimensions, mean-pooled over tokens and L2-normalised.
- Each function is truncated at 2,048 tokens.
- Vectors are cached by content hash in pgvector (D13) and on disk for the CLI.

Rejected:

- **API models (Voyage, Gemini, Jina's API).** They were no better here. Each would make a second
  company a processor of customer code, which means changing `SECURITY.md`'s "Model providers"
  section. It would also break the plan's promise that the local CLI keeps private code on the
  machine.
- **jina-code-embeddings-1.5b.** Best on paper, but its weights are non-commercial, so in
  production it would be an API.
- **Qwen3-Embedding-0.6B.** No better, and seven times slower than jina-v2-code. At 5.8
  functions a second it would need about 20 minutes for a 300k-line repository, twice the whole
  scan budget.
- **CodeRankEmbed.** The runner-up. It has the same runtime caveats as jina-v2-code and is
  slightly weaker. It is the fallback if the runtime work below fails for jina-v2-code.

## Runtime: open, with criteria for the stage-2 PR

Three ways to run the model were measured or identified:

| Path | Matches the reference vectors | Speed (M1 Pro CPU) | Cost |
|---|---|---|---|
| PyTorch + sentence-transformers | It is the reference | 40 functions/s, about 2.8 min for 300k lines | PyTorch is a heavy dependency. It runs Python from the model repository (`jinaai/jina-bert-v2-qk-post-norm` at `3baf9e3`, scanned: no network, shell or file access beyond model loading). It needs `transformers` < 5. |
| Jina's official ONNX export (`onnx/model.onnx`, sha256 `63363fc1…`; int8 `onnx/model_quantized.onnx`, `ed458702…`) | Exact for fp32 (cosine 1.0000). int8 stays at or above 0.976, with the same top-30 counts and AUC 0.698–0.705. | **4.8–10.7 functions/s, 11–24 min: fails.** Call time grows steeply with length (23 ms at 8 tokens, 214 ms at 64, 2.5 s at 1,024). | `onnxruntime` and `tokenizers` only. No model-repository code runs. |
| Our own ONNX export from the pinned weights (not yet tried) | To measure | To measure | The repository's code runs once, at export time, never in a scan. Scans need `onnxruntime` and `tokenizers` only. |

The stage-2 PR must meet all of the following:

1. Vectors match the PyTorch reference at cosine ≥ 0.999 on every train-corpus function.
2. At least **30 functions/s** on an M1 Pro CPU. That is about 4 minutes for a 300k-line
   repository, at the 22.7 functions per thousand lines measured on excalidraw.
3. No code from a model repository runs during a scan.
4. Weights are pinned by sha256, and each new dependency has a one-line justification.

If no ONNX path meets criterion 2, the PR brings the PyTorch path back to the owner as a
decision, with its dependency cost stated. It does not adopt it silently.

`tokenizers` 1.0 changed its API (`Tokenizer.encode` is gone), so the PR pins the version it is
built against.

## Consequences

- No new model provider. `SECURITY.md` is unchanged, and stages 1 and 2 of the local CLI run
  offline.
- The weights are 162–642 MB depending on precision. How the CLI ships them is decided in the
  stage-2 PR: a first-run download verified by sha256, or a mirror we host. Apache-2.0 allows
  mirroring if the licence and notice travel with the weights. Hosted workers bake them into
  the image.
- Jina has deprecated this model in favour of its non-commercial code models. Pinning, and if
  needed mirroring, protects us against the weights disappearing.
- Expect stage 2 to raise recall modestly. It will not reach the recall gates on its own. Every
  pair it forwards costs an adjudication, so how many it forwards is budgeted under ADR-0011 and
  reported like the stage-3 cap in ADR-0021.

## Revisit when

- A commercially licensed local model beats this one by a clear margin (about 5 more duplicates
  in the top 30) on a larger corpus.
- The repo eval shows stage 2 forwarding mostly noise on real code.
- The runtime criteria above cannot be met.

---

*Superseding this ADR requires a new ADR that references it. Do not edit an accepted decision in
place — the record of what we believed and when is the point.*
