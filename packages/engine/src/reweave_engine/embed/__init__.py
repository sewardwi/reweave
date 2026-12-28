"""Stage 2 (D5): code embeddings, computed locally, never by a third party (ADR-0022)."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from reweave_engine.embed.jina import JinaCodeEmbedder, load_jina_embedder
from reweave_engine.embed.model import F32, Config, Encoder
from reweave_engine.embed.weights import (
    MODEL_ID,
    REVISION,
    WeightsError,
    default_model_dir,
    ensure_weights,
    verify,
)


@runtime_checkable
class Embedder(Protocol):
    """Maps texts to L2-normalised vectors, so cosine similarity is a dot product."""

    @property
    def name(self) -> str:
        """Stable identifier; it keys cached vectors, so it changes whenever the vectors would."""
        ...

    @property
    def dimensions(self) -> int: ...

    def embed(self, texts: Sequence[str]) -> F32:
        """One row per text, in input order. Deterministic for identical input."""
        ...


__all__ = [
    "F32",
    "MODEL_ID",
    "REVISION",
    "Config",
    "Embedder",
    "Encoder",
    "JinaCodeEmbedder",
    "WeightsError",
    "default_model_dir",
    "ensure_weights",
    "load_jina_embedder",
    "verify",
]
