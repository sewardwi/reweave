"""Vectors cached by content hash, so each function is embedded once per model (D5, ADR-0022).

Only vectors are stored, never text. The key is a sha256 of the embedder's name and the exact
text embedded. A new model revision, or a change to what the forward pass computes, changes the
name, so stale vectors are never served.

Embeddings are derived from code but are not a privacy guarantee (D10): a vector can leak
approximate content. Stores live where the rest of a scan's derived data lives: the user's
machine for the CLI, and Postgres for hosted scans.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

import numpy as np

from reweave_engine.embed.base import Embedder
from reweave_engine.embed.model import F32


class VectorStore(Protocol):
    def get(self, keys: Sequence[str]) -> dict[str, F32]:
        """The vectors held for `keys`. Keys not held are simply absent."""
        ...

    def put(self, vectors: Mapping[str, F32]) -> None: ...


class DiskVectorStore:
    """One `.npy` file per vector under `root`, each written atomically.

    A file that cannot be read back as a vector of the expected size counts as a miss and is
    rewritten. A damaged cache costs a recompute, never a wrong answer.
    """

    def __init__(self, root: Path, *, dimensions: int) -> None:
        self.root = root
        self.dimensions = dimensions

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.npy"

    def get(self, keys: Sequence[str]) -> dict[str, F32]:
        found: dict[str, F32] = {}
        for key in keys:
            path = self._path(key)
            if not path.is_file():
                continue
            try:
                vector = np.load(path, allow_pickle=False)
            except (OSError, ValueError):
                continue
            if vector.shape == (self.dimensions,) and vector.dtype == np.float32:
                found[key] = vector
        return found

    def put(self, vectors: Mapping[str, F32]) -> None:
        for key, vector in vectors.items():
            path = self._path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(f"{key}.{os.getpid()}.{threading.get_ident()}.part")
            with partial.open("wb") as handle:
                np.save(handle, np.asarray(vector, dtype=np.float32), allow_pickle=False)
            partial.replace(path)


class CachedEmbedder:
    """An `Embedder` that asks its store first and embeds only what the store lacks."""

    def __init__(self, embedder: Embedder, store: VectorStore) -> None:
        self._embedder = embedder
        self._store = store
        self.hits = 0
        self.misses = 0

    @property
    def name(self) -> str:
        return self._embedder.name

    @property
    def dimensions(self) -> int:
        return self._embedder.dimensions

    def key(self, text: str) -> str:
        return hashlib.sha256(f"{self.name}\0{text}".encode()).hexdigest()

    def embed(self, texts: Sequence[str]) -> F32:
        keys = [self.key(text) for text in texts]
        unique = dict(zip(keys, texts, strict=True))
        found = self._store.get(list(unique))
        missing = [key for key in unique if key not in found]
        self.hits += len(unique) - len(missing)
        self.misses += len(missing)
        if missing:
            computed = self._embedder.embed([unique[key] for key in missing])
            fresh = dict(zip(missing, computed, strict=True))
            self._store.put(fresh)
            found.update(fresh)
        out = np.zeros((len(texts), self.dimensions), dtype=np.float32)
        for row, key in enumerate(keys):
            out[row] = found[key]
        return out
