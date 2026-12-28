"""The forward pass of jina-embeddings-v2-base-code, in NumPy (ADR-0022).

Why our own forward pass rather than a runtime:

- **Speed.** Jina's ONNX export runs at 5 to 11 functions/s on an M1 Pro under onnxruntime, and
  Core ML at 1.6. NumPy hands matrix products to Accelerate (macOS) or OpenBLAS (Linux). On the
  same machine this runs at about 57 functions/s with batches in parallel, against 40 for
  PyTorch.
- **Nothing from the model repository executes.** The repository ships its architecture as
  Python that `transformers` runs. This file is that architecture rewritten. Weights load
  through safetensors, a format that cannot carry code.
- **Small dependencies.** No PyTorch, no onnxruntime.

The architecture is a BERT encoder with these differences:
- ALiBi attention biases instead of position embeddings;
- LayerNorm on the query and key projections;
- a GEGLU feed-forward;
- two LayerNorms per block.

Output is the mean of the final hidden states over real tokens, L2-normalised. The golden test
(`tests/test_embed.py`) pins agreement with the PyTorch reference at cosine ≥ 0.999. It
measured 1.0000000.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

type F32 = NDArray[np.float32]
type I64 = NDArray[np.int64]

#: Attention scores held at once, per batch, in float32 elements (32 MB). Heads are processed in
#: groups that fit. Materialising all twelve heads cost 200 MB per batch at 2,048 tokens, and
#: eight batches in parallel peaked at 7 GB.
ATTENTION_ELEMENTS = 1 << 23


@dataclass(frozen=True, slots=True)
class Config:
    """Shape of the encoder. Defaults are jina-embeddings-v2-base-code's `config.json`."""

    hidden: int = 768
    heads: int = 12
    layers: int = 12
    intermediate: int = 3072
    eps: float = 1e-12

    @property
    def head_dim(self) -> int:
        return self.hidden // self.heads


_INV_SQRT2 = np.float32(1.0 / math.sqrt(2.0))
#: Abramowitz & Stegun 7.1.26 coefficients; |erf error| < 1.5e-7, below float32 noise here.
_ERF_P = np.float32(0.3275911)
_ERF_A = (1.061405429, -1.453152027, 1.421413741, -0.284496736, 0.254829592)


def gelu(x: F32) -> F32:
    """Exact (erf) GELU, as PyTorch's `nn.GELU()`. NumPy has no erf, hence the approximation.

    `copysign` rather than `sign`: on Apple silicon NumPy's `sign` is ~25x slower than a multiply.
    """
    a = np.abs(x) * _INV_SQRT2
    t = 1.0 / (1.0 + _ERF_P * a)
    p = t * np.float32(_ERF_A[0])
    for coefficient in _ERF_A[1:]:
        p += np.float32(coefficient)
        p *= t
    np.multiply(a, a, out=a)
    np.negative(a, out=a)
    np.exp(a, out=a)
    p *= a
    y = np.copysign(1.0 - p, x)
    y += 1.0
    y *= x
    y *= 0.5
    return y


def layer_norm(x: NDArray[np.float32 | np.float64], weight: F32, bias: F32, eps: float) -> F32:
    """NumPy's stubs widen float32 arithmetic to float64; the arrays stay float32 throughout."""
    centred = x - x.mean(-1, keepdims=True)
    variance = (centred * centred).mean(-1, keepdims=True)
    normed = centred / np.sqrt(variance + np.float32(eps)) * weight + bias
    return normed.astype(np.float32, copy=False)


def alibi_slopes(heads: int) -> list[float]:
    """Per-head ALiBi slopes, as the reference computes them (powers of two, then interleaved)."""

    def power_of_two(n: int) -> list[float]:
        start = 2 ** (-(2 ** -(math.log2(n) - 3)))
        return [start * start**i for i in range(n)]

    if math.log2(heads).is_integer():
        return power_of_two(heads)
    closest = 2 ** math.floor(math.log2(heads))
    return power_of_two(closest) + alibi_slopes(2 * closest)[0::2][: heads - closest]


@dataclass(frozen=True, slots=True)
class _Layer:
    qkv_w: F32
    qkv_b: F32
    ln_q: tuple[F32, F32]
    ln_k: tuple[F32, F32]
    out_w: F32
    out_b: F32
    ln_out: tuple[F32, F32]
    ln_1: tuple[F32, F32]
    up_w: F32
    down_w: F32
    down_b: F32
    ln_2: tuple[F32, F32]


class Encoder:
    """Weights in float32, laid out for `x @ W`. Thread-safe: `__call__` mutates nothing shared."""

    def __init__(self, tensors: Mapping[str, NDArray[np.generic]], config: Config) -> None:
        def get(name: str) -> F32:
            return np.ascontiguousarray(tensors[name], dtype=np.float32)

        def norm(prefix: str) -> tuple[F32, F32]:
            return get(f"{prefix}.weight"), get(f"{prefix}.bias")

        self.config = config
        self.word = get("embeddings.word_embeddings.weight")
        self.token_type = get("embeddings.token_type_embeddings.weight")[0]
        self.ln_embed = norm("embeddings.LayerNorm")
        self.layers: list[_Layer] = []
        for i in range(config.layers):
            p = f"encoder.layer.{i}"
            att = f"{p}.attention"
            projections = ("query", "key", "value")
            self.layers.append(
                _Layer(
                    qkv_w=np.ascontiguousarray(
                        np.concatenate([get(f"{att}.self.{n}.weight") for n in projections]).T
                    ),
                    qkv_b=np.concatenate([get(f"{att}.self.{n}.bias") for n in projections]),
                    ln_q=norm(f"{att}.self.layer_norm_q"),
                    ln_k=norm(f"{att}.self.layer_norm_k"),
                    out_w=np.ascontiguousarray(get(f"{att}.output.dense.weight").T),
                    out_b=get(f"{att}.output.dense.bias"),
                    ln_out=norm(f"{att}.output.LayerNorm"),
                    ln_1=norm(f"{p}.layer_norm_1"),
                    up_w=np.ascontiguousarray(get(f"{p}.mlp.up_gated_layer.weight").T),
                    down_w=np.ascontiguousarray(get(f"{p}.mlp.down_layer.weight").T),
                    down_b=get(f"{p}.mlp.down_layer.bias"),
                    ln_2=norm(f"{p}.layer_norm_2"),
                )
            )
        self.slopes = np.array(alibi_slopes(config.heads), dtype=np.float32)

    def __call__(self, ids: I64, mask: I64) -> F32:
        """Embed a padded batch: `ids` and `mask` are (batch, seq). Returns (batch, hidden)."""
        c = self.config
        b, s = int(ids.shape[0]), int(ids.shape[1])
        eps = c.eps
        x = layer_norm(self.word[ids] + self.token_type, *self.ln_embed, eps).reshape(b * s, -1)
        position = np.arange(s, dtype=np.float32)
        distance = np.abs(position[None, :] - position[:, None])  # (s, s)
        padding = np.where(mask[:, None, None, :] > 0, 0.0, -1e30).astype(np.float32)
        scale = np.float32(1.0 / math.sqrt(c.head_dim))
        group = max(1, min(c.heads, ATTENTION_ELEMENTS // (b * s * s)))

        def heads(t: F32, order: tuple[int, int, int, int]) -> F32:
            return np.ascontiguousarray(t.reshape(b, s, c.heads, c.head_dim).transpose(order))

        for layer in self.layers:
            qkv = x @ layer.qkv_w + layer.qkv_b
            q = heads(layer_norm(qkv[:, : c.hidden], *layer.ln_q, eps), (0, 2, 1, 3))
            k = heads(layer_norm(qkv[:, c.hidden : 2 * c.hidden], *layer.ln_k, eps), (0, 2, 3, 1))
            v = heads(qkv[:, 2 * c.hidden :], (0, 2, 1, 3))
            attended = np.empty((b, s, c.heads, c.head_dim), dtype=np.float32)
            for lo in range(0, c.heads, group):
                hi = min(lo + group, c.heads)
                scores = q[:, lo:hi] @ k[:, lo:hi]  # (b, hi - lo, s, s)
                scores *= scale
                scores -= self.slopes[lo:hi, None, None] * distance
                scores += padding
                scores -= scores.max(-1, keepdims=True)
                np.exp(scores, out=scores)
                scores /= scores.sum(-1, keepdims=True)
                attended[:, :, lo:hi] = (scores @ v[:, lo:hi]).transpose(0, 2, 1, 3)
            flat = attended.reshape(b * s, c.hidden)
            a = layer_norm(flat @ layer.out_w + layer.out_b + x, *layer.ln_out, eps)
            r = layer_norm(x + a, *layer.ln_1, eps)
            h = r @ layer.up_w
            mlp = (h[:, : c.intermediate] * gelu(h[:, c.intermediate :])) @ layer.down_w
            x = layer_norm(r + mlp + layer.down_b, *layer.ln_2, eps)

        weights = mask.astype(np.float32)[..., None]
        pooled = (x.reshape(b, s, c.hidden) * weights).sum(1) / np.maximum(weights.sum(1), 1e-9)
        unit = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        return unit.astype(np.float32, copy=False)
