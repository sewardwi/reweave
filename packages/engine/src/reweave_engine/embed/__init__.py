"""Stage 2 (D5): code embeddings, computed locally, never by a third party (ADR-0022)."""

from reweave_engine.embed.base import Embedder
from reweave_engine.embed.cache import CachedEmbedder, DiskVectorStore, VectorStore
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

__all__ = [
    "F32",
    "MODEL_ID",
    "REVISION",
    "CachedEmbedder",
    "Config",
    "DiskVectorStore",
    "Embedder",
    "Encoder",
    "JinaCodeEmbedder",
    "VectorStore",
    "WeightsError",
    "default_model_dir",
    "ensure_weights",
    "load_jina_embedder",
    "verify",
]
