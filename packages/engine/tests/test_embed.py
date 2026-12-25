"""Stage-2 embedder (ADR-0022): the forward pass, the batching, and the pinned weights.

Two independent checks keep the NumPy forward pass honest:

- **Transcription.** On tiny random weights, the fast encoder must match a plain float64
  transcription of the PyTorch module, one head at a time with exact erf. This runs everywhere.
- **Golden vectors.** On the real weights, it must match vectors the PyTorch reference produced
  for four snippets written for this test. `data/jina_v2_golden.npy` came from
  sentence-transformers with `transformers<5`, the model at `516f4ba` and its code at `3baf9e3`,
  float32 on CPU, `max_seq_length=2048`. Tests never download: locally this runs only where the
  pinned weights are already on disk; CI fetches them first, so there it always runs.
"""

from __future__ import annotations

import hashlib
import math
import os
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

from reweave_engine.embed import (
    CachedEmbedder,
    Config,
    DiskVectorStore,
    Embedder,
    Encoder,
    JinaCodeEmbedder,
    WeightsError,
    default_model_dir,
    ensure_weights,
    load_jina_embedder,
    verify,
)
from reweave_engine.embed import model as model_module
from reweave_engine.embed import weights as weights_module
from reweave_engine.embed.model import alibi_slopes, gelu

TINY = Config(hidden=8, heads=2, layers=2, intermediate=12)
VOCAB = 20

type F16 = NDArray[np.float16]
type F64 = NDArray[np.float64]


def tiny_tensors(seed: int = 0) -> dict[str, F16]:
    """Random weights with the real file's names and float16 storage, at toy size."""
    rng = np.random.default_rng(seed)
    h, i = TINY.hidden, TINY.intermediate
    tensors: dict[str, F16] = {}

    def w(name: str, *shape: int) -> None:
        tensors[name] = (0.5 * rng.standard_normal(shape)).astype(np.float16)

    def norm(prefix: str) -> None:
        tensors[f"{prefix}.weight"] = (1 + 0.1 * rng.standard_normal(h)).astype(np.float16)
        tensors[f"{prefix}.bias"] = (0.1 * rng.standard_normal(h)).astype(np.float16)

    w("embeddings.word_embeddings.weight", VOCAB, h)
    w("embeddings.token_type_embeddings.weight", 2, h)
    norm("embeddings.LayerNorm")
    for layer in range(TINY.layers):
        p = f"encoder.layer.{layer}"
        a = f"{p}.attention"
        for n in ("query", "key", "value"):
            w(f"{a}.self.{n}.weight", h, h)
            w(f"{a}.self.{n}.bias", h)
        norm(f"{a}.self.layer_norm_q")
        norm(f"{a}.self.layer_norm_k")
        w(f"{a}.output.dense.weight", h, h)
        w(f"{a}.output.dense.bias", h)
        norm(f"{a}.output.LayerNorm")
        norm(f"{p}.layer_norm_1")
        norm(f"{p}.layer_norm_2")
        w(f"{p}.mlp.up_gated_layer.weight", 2 * i, h)
        w(f"{p}.mlp.down_layer.weight", h, i)
        w(f"{p}.mlp.down_layer.bias", h)
    return tensors


def transcription(tensors: dict[str, F16], ids: list[int]) -> F64:
    """The PyTorch module written out plainly: float64, one sequence, one head at a time."""
    f = {k: v.astype(np.float64) for k, v in tensors.items()}

    def linear(x: F64, name: str, *, bias: bool = True) -> F64:
        y = x @ f[f"{name}.weight"].T
        return y + f[f"{name}.bias"] if bias else y

    def norm(x: F64, name: str) -> F64:
        mu = x.mean(-1, keepdims=True)
        var = ((x - mu) ** 2).mean(-1, keepdims=True)
        return (x - mu) / np.sqrt(var + 1e-12) * f[f"{name}.weight"] + f[f"{name}.bias"]

    s, d = len(ids), TINY.head_dim
    x = f["embeddings.word_embeddings.weight"][ids]
    x = x + f["embeddings.token_type_embeddings.weight"][0]
    x = norm(x, "embeddings.LayerNorm")
    slopes = alibi_slopes(TINY.heads)
    distance = np.abs(np.arange(s)[None, :] - np.arange(s)[:, None]).astype(np.float64)
    for layer in range(TINY.layers):
        p = f"encoder.layer.{layer}"
        a = f"{p}.attention"
        q = norm(linear(x, f"{a}.self.query"), f"{a}.self.layer_norm_q")
        k = norm(linear(x, f"{a}.self.key"), f"{a}.self.layer_norm_k")
        v = linear(x, f"{a}.self.value")
        outputs: list[F64] = []
        for head in range(TINY.heads):
            cols = slice(head * d, (head + 1) * d)
            scores = q[:, cols] @ k[:, cols].T / math.sqrt(d) - slopes[head] * distance
            probs = np.exp(scores - scores.max(-1, keepdims=True))
            outputs.append((probs / probs.sum(-1, keepdims=True)) @ v[:, cols])
        attended = linear(np.concatenate(outputs, axis=1), f"{a}.output.dense") + x
        r = norm(x + norm(attended, f"{a}.output.LayerNorm"), f"{p}.layer_norm_1")
        gate = linear(r, f"{p}.mlp.up_gated_layer", bias=False)
        up, gated = gate[:, : TINY.intermediate], gate[:, TINY.intermediate :]
        erf = np.array([[math.erf(z / math.sqrt(2)) for z in row] for row in gated.tolist()])
        mlp = linear(up * 0.5 * gated * (1 + erf), f"{p}.mlp.down_layer")
        x = norm(r + mlp, f"{p}.layer_norm_2")
    pooled = x.mean(0)
    return pooled / np.linalg.norm(pooled)


def run(encoder: Encoder, sequences: list[list[int]]) -> NDArray[np.float32]:
    width = max(len(s) for s in sequences)
    ids = np.zeros((len(sequences), width), dtype=np.int64)
    mask = np.zeros_like(ids)
    for row, seq in enumerate(sequences):
        ids[row, : len(seq)] = seq
        mask[row, : len(seq)] = 1
    return encoder(ids, mask)


class TestNumerics:
    def test_gelu_is_exact_erf_gelu(self) -> None:
        x = np.linspace(-8, 8, 4001, dtype=np.float32)
        exact = [0.5 * z * (1 + math.erf(z / math.sqrt(2))) for z in x.tolist()]
        assert float(np.max(np.abs(gelu(x.copy()) - np.array(exact)))) < 1e-6

    def test_alibi_slopes_for_twelve_heads(self) -> None:
        expected = [2.0**-k for k in range(1, 9)] + [2.0 ** -(k + 0.5) for k in range(4)]
        assert alibi_slopes(12) == pytest.approx(expected)

    def test_encoder_matches_the_plain_transcription(self) -> None:
        tensors = tiny_tensors()
        ids = [3, 5, 7, 2, 9, 11, 4]
        got = run(Encoder(tensors, TINY), [ids])[0]
        assert np.allclose(got, transcription(tensors, ids), atol=1e-5)

    def test_attention_in_head_groups_changes_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        encoder = Encoder(tiny_tensors(), TINY)
        sequences = [[3, 5, 7], [2, 4, 6, 8, 10, 12]]
        whole = run(encoder, sequences)
        monkeypatch.setattr(model_module, "ATTENTION_ELEMENTS", 1)
        assert np.allclose(run(encoder, sequences), whole, atol=1e-6)

    def test_padding_does_not_move_a_vector(self) -> None:
        encoder = Encoder(tiny_tensors(), TINY)
        short, long = [3, 5, 7], [2, 4, 6, 8, 10, 12, 14, 16]
        together = run(encoder, [short, long])
        assert np.allclose(together[0], run(encoder, [short])[0], atol=1e-5)
        assert np.allclose(together[1], run(encoder, [long])[0], atol=1e-5)
        assert np.allclose(np.linalg.norm(together, axis=1), 1.0, atol=1e-6)


def tiny_embedder(*, batch_tokens: int, workers: int) -> JinaCodeEmbedder:
    vocab = {"[UNK]": 0, **{f"t{i}": i for i in range(1, VOCAB)}}
    tokenizer = Tokenizer(WordLevel(vocab, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = Whitespace()
    encoder = Encoder(tiny_tensors(), TINY)
    return JinaCodeEmbedder(
        tokenizer, encoder, name="tiny", workers=workers, batch_tokens=batch_tokens
    )


class TestEmbedder:
    def test_is_an_embedder(self) -> None:
        assert isinstance(tiny_embedder(batch_tokens=8, workers=1), Embedder)

    def test_batches_in_parallel_without_reordering_or_changing_rows(self) -> None:
        texts = ["t1 t2 t3", "t4", "t5 t6 t7 t8 t9 t10", "t3 t1", "t11 t12 t13 t14", "t2"]
        batched = tiny_embedder(batch_tokens=6, workers=3).embed(texts)
        one_by_one = tiny_embedder(batch_tokens=10_000, workers=1)
        for row, text in zip(batched, texts, strict=True):
            assert np.allclose(row, one_by_one.embed([text])[0], atol=1e-5)

    def test_no_texts_is_an_empty_matrix(self) -> None:
        assert tiny_embedder(batch_tokens=8, workers=1).embed([]).shape == (0, TINY.hidden)


class CountingEmbedder:
    """Deterministic vectors from the text's hash; counts what it is asked to embed."""

    def __init__(self, name: str = "counting") -> None:
        self.name = name
        self.dimensions = 4
        self.asked: list[str] = []

    def embed(self, texts: Sequence[str]) -> NDArray[np.float32]:
        self.asked.extend(texts)
        out = np.zeros((len(texts), self.dimensions), dtype=np.float32)
        for row, text in enumerate(texts):
            seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8])
            vector = np.random.default_rng(seed).standard_normal(self.dimensions)
            out[row] = vector / np.linalg.norm(vector)
        return out


class TestCache:
    def test_embeds_each_text_once_and_keeps_input_order(self, tmp_path: Path) -> None:
        inner = CountingEmbedder()
        cached = CachedEmbedder(inner, DiskVectorStore(tmp_path, dimensions=4))
        first = cached.embed(["a", "b", "a"])
        again = cached.embed(["b", "c", "a"])
        assert inner.asked == ["a", "b", "c"]
        assert (cached.hits, cached.misses) == (2, 3)
        assert np.array_equal(first[0], first[2])
        assert np.array_equal(again[0], first[1])
        assert np.array_equal(again[2], first[0])
        assert isinstance(cached, Embedder)

    def test_survives_a_restart_and_stores_no_text(self, tmp_path: Path) -> None:
        CachedEmbedder(CountingEmbedder(), DiskVectorStore(tmp_path, dimensions=4)).embed(["x"])
        inner = CountingEmbedder()
        CachedEmbedder(inner, DiskVectorStore(tmp_path, dimensions=4)).embed(["x"])
        assert inner.asked == []
        stored = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert len(stored) == 1
        assert stored[0].suffix == ".npy"
        assert b"x" not in stored[0].read_bytes()[-16:]

    def test_another_model_never_reads_these_vectors(self, tmp_path: Path) -> None:
        store = DiskVectorStore(tmp_path, dimensions=4)
        CachedEmbedder(CountingEmbedder("model-a"), store).embed(["x"])
        other = CountingEmbedder("model-b")
        CachedEmbedder(other, store).embed(["x"])
        assert other.asked == ["x"]

    def test_a_damaged_entry_is_recomputed_not_trusted(self, tmp_path: Path) -> None:
        CachedEmbedder(CountingEmbedder(), DiskVectorStore(tmp_path, dimensions=4)).embed(["x"])
        (entry,) = [p for p in tmp_path.rglob("*.npy")]
        entry.write_bytes(b"not a vector")
        inner = CountingEmbedder()
        cached = CachedEmbedder(inner, DiskVectorStore(tmp_path, dimensions=4))
        vector = cached.embed(["x"])
        assert inner.asked == ["x"]
        assert np.allclose(np.linalg.norm(vector), 1.0)
        assert not list(tmp_path.rglob("*.part"))


class TestWeights:
    @pytest.fixture
    def pinned(self, monkeypatch: pytest.MonkeyPatch) -> bytes:
        payload = b"the pinned bytes"
        files = {"weights.bin": hashlib.sha256(payload).hexdigest()}
        monkeypatch.setattr(weights_module, "FILES", files)
        return payload

    def test_downloads_once_verifies_and_leaves_no_partial_file(
        self, tmp_path: Path, pinned: bytes
    ) -> None:
        fetched: list[str] = []

        def fetch(url: str, dest: Path) -> None:
            fetched.append(url)
            dest.write_bytes(pinned)

        ensure_weights(tmp_path, fetch=fetch)
        ensure_weights(tmp_path, fetch=fetch)
        assert len(fetched) == 1
        assert fetched[0].endswith(f"/resolve/{weights_module.REVISION}/weights.bin")
        assert (tmp_path / "weights.bin").read_bytes() == pinned
        assert not list(tmp_path.glob("*.part"))
        verify(tmp_path)

    def test_a_wrong_download_is_refused_and_not_kept(self, tmp_path: Path, pinned: bytes) -> None:
        def fetch(url: str, dest: Path) -> None:
            dest.write_bytes(b"something else")

        with pytest.raises(WeightsError, match="does not match"):
            ensure_weights(tmp_path, fetch=fetch)
        assert not list(tmp_path.iterdir())

    def test_verify_names_the_missing_and_the_altered(self, tmp_path: Path, pinned: bytes) -> None:
        with pytest.raises(WeightsError, match="missing"):
            verify(tmp_path)
        (tmp_path / "weights.bin").write_bytes(b"altered")
        with pytest.raises(WeightsError, match="does not match"):
            verify(tmp_path)

    def test_model_dir_follows_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("REWEAVE_MODEL_DIR", str(tmp_path))
        assert default_model_dir() == tmp_path
        monkeypatch.delenv("REWEAVE_MODEL_DIR")
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
        assert default_model_dir().is_relative_to(tmp_path / "reweave" / "models")


GOLDEN_SNIPPETS = [
    "def total_price(items):\n    total = 0\n    for item in items:\n"
    "        total += item.price * item.quantity\n    return total\n",
    "export function totalPrice(items: Item[]): number {\n"
    "  return items.reduce((sum, item) => sum + item.price * item.quantity, 0);\n}\n",
    "def parse_port(value: str) -> int:\n    port = int(value)\n    if not 0 < port < 65536:\n"
    '        raise ValueError(f"port out of range: {port}")\n    return port\n',
    # 9,613 tokens: exercises truncation at 2,048, which must match the reference's.
    "def long_pipeline(state):\n"
    + "".join(
        f"    value_{i} = compute_step({i}, state)\n    state = update(state, value_{i})\n"
        for i in range(400)
    )
    + "    return state\n",
]


def _weights_present() -> bool:
    directory = default_model_dir()
    return all((directory / name).is_file() for name in weights_module.FILES)


#: CI fetches the weights before the tests run, so there the test must run, never skip.
@pytest.mark.skipif(
    not _weights_present() and not os.environ.get("CI"),
    reason="pinned weights not on disk; tests never fetch",
)
def test_matches_the_pytorch_reference_on_the_real_weights() -> None:
    golden = np.load(Path(__file__).parent / "data" / "jina_v2_golden.npy")
    vectors = load_jina_embedder(default_model_dir()).embed(GOLDEN_SNIPPETS)
    cosines = (vectors * golden).sum(axis=1)
    assert float(cosines.min()) >= 0.999, cosines
