"""The interface stage 2 depends on, so the model behind it can change without the stage."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from reweave_engine.embed.model import F32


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
