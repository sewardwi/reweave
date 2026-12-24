"""The stage-2 embedder: tokenize, batch by length, run the encoder in parallel (ADR-0022)."""

from __future__ import annotations

import os
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Final

import numpy as np
from safetensors.numpy import load_file  # pyright: ignore[reportUnknownVariableType]
from tokenizers import Tokenizer

from reweave_engine.embed.model import F32, Config, Encoder
from reweave_engine.embed.weights import REVISION, verify

#: Longest input per function. Longer functions are truncated, as the reference truncates.
MAX_TOKENS: Final = 2048
#: Padded tokens per batch. Measured best at 2048: larger batches pad more, smaller ones
#: underuse the matrix library.
BATCH_TOKENS: Final = 2048
#: Default parallel batches: the measured knee on an M1 Pro (see `JinaCodeEmbedder`).
WORKERS: Final = 4
#: Bump when this implementation changes what it computes, so cached vectors are not reused.
IMPLEMENTATION: Final = "numpy-v1"


class JinaCodeEmbedder:
    """Maps code to 768-dimensional, L2-normalised vectors. Deterministic for a given input.

    Batches run in parallel threads. NumPy releases the GIL in both its matrix products and
    its element-wise kernels. On the M1 Pro, 4 workers run at 57 functions/s against 24 for one,
    and more workers add little. Memory grows about 270 MB per worker when every function is at
    the 2,048-token cap. That is 2.2 GB in all at 4 workers, weights included.
    """

    def __init__(
        self,
        tokenizer: Tokenizer,
        encoder: Encoder,
        *,
        name: str,
        workers: int | None = None,
        batch_tokens: int = BATCH_TOKENS,
    ) -> None:
        self._tokenizer = tokenizer
        self._encoder = encoder
        self._name = name
        self._workers = workers or min(WORKERS, os.cpu_count() or 1)
        self._batch_tokens = batch_tokens

    @property
    def name(self) -> str:
        return self._name

    @property
    def dimensions(self) -> int:
        return self._encoder.config.hidden

    def embed(self, texts: Sequence[str]) -> F32:
        """One row per text, in input order."""
        out = np.zeros((len(texts), self.dimensions), dtype=np.float32)
        if not texts:
            return out
        encoded = [e.ids for e in self._tokenizer.encode_batch(list(texts))]
        by_length = sorted(range(len(texts)), key=lambda i: len(encoded[i]))
        batches = _batches(by_length, encoded, self._batch_tokens)

        def run(indices: list[int]) -> tuple[list[int], F32]:
            width = max(len(encoded[i]) for i in indices)
            ids = np.zeros((len(indices), width), dtype=np.int64)
            mask = np.zeros_like(ids)
            for row, i in enumerate(indices):
                ids[row, : len(encoded[i])] = encoded[i]
                mask[row, : len(encoded[i])] = 1
            return indices, self._encoder(ids, mask)

        with ThreadPoolExecutor(self._workers) as pool:
            for indices, vectors in pool.map(run, batches):
                out[indices] = vectors
        return out


def _batches(order: list[int], encoded: list[list[int]], budget: int) -> list[list[int]]:
    """Group length-sorted inputs so that rows x padded width stays within `budget` tokens."""
    batches: list[list[int]] = []
    current: list[int] = []
    for i in order:
        if current and (len(current) + 1) * len(encoded[i]) > budget:
            batches.append(current)
            current = []
        current.append(i)
    if current:
        batches.append(current)
    return batches


def load_jina_embedder(model_dir: Path, *, workers: int | None = None) -> JinaCodeEmbedder:
    """Load the pinned model from `model_dir`, verifying every file's hash first."""
    verify(model_dir)
    tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
    tokenizer.enable_truncation(MAX_TOKENS)  # pyright: ignore[reportUnknownMemberType]
    tokenizer.no_padding()
    encoder = Encoder(load_file(str(model_dir / "model.safetensors")), Config())
    name = f"jina-embeddings-v2-base-code@{REVISION[:7]}+{IMPLEMENTATION}"
    return JinaCodeEmbedder(tokenizer, encoder, name=name, workers=workers)
