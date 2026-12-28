"""Where the stage-2 model's files come from, and proof they are the ones we measured (ADR-0022).

Two files at one pinned Hugging Face revision, each verified by sha256:
- the weights, as safetensors (data only, so loading them cannot run code);
- the tokenizer.

Nothing here runs at import. A download happens only when a caller asks for one, so a scan
never touches the network on its own. Nothing is sent: these are public files fetched by
revision.
"""

from __future__ import annotations

import hashlib
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Final

MODEL_ID: Final = "jinaai/jina-embeddings-v2-base-code"
REVISION: Final = "516f4baf13dec4ddddda8631e019b5737c8bc250"
LICENSE: Final = "Apache-2.0"

#: File name → sha256 at `REVISION`. The weights' hash is Hugging Face's LFS object id.
FILES: Final[dict[str, str]] = {
    "model.safetensors": "8b53bfd4ae2cd586004a6ca4a16551b630a2a1b1d655ff1ee9be1286a1781c5b",
    "tokenizer.json": "b01c78a902aa4facb2f47f95449f48e2f7bbfea5d2472ee2f6ce92323c6f86e5",
}

type Fetch = Callable[[str, Path], None]


class WeightsError(RuntimeError):
    """The model files are missing, incomplete, or not the pinned ones."""


def default_model_dir() -> Path:
    """`$REWEAVE_MODEL_DIR`, else `$XDG_CACHE_HOME/reweave/models/...`, else `~/.cache/...`."""
    if explicit := os.environ.get("REWEAVE_MODEL_DIR"):
        return Path(explicit)
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "reweave" / "models" / MODEL_ID.split("/")[1] / REVISION[:7]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(model_dir: Path) -> None:
    """Raise `WeightsError` unless every pinned file is present with its pinned hash."""
    for name, expected in FILES.items():
        path = model_dir / name
        if not path.is_file():
            msg = f"{name} is missing from {model_dir}; fetch it with ensure_weights()"
            raise WeightsError(msg)
        if sha256_of(path) != expected:
            msg = f"{name} in {model_dir} does not match the pinned sha256"
            raise WeightsError(msg)


def _download(url: str, dest: Path) -> None:
    with urllib.request.urlopen(url, timeout=60) as response, dest.open("wb") as out:  # noqa: S310
        while chunk := response.read(1 << 20):
            out.write(chunk)


def ensure_weights(model_dir: Path | None = None, *, fetch: Fetch = _download) -> Path:
    """Download whatever pinned file is missing or wrong, verify it, and return the directory.

    Each file is written to a `.part` file and renamed only after its hash checks out. An
    interrupted or tampered download never looks complete.
    """
    directory = model_dir or default_model_dir()
    directory.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        path = directory / name
        if path.is_file() and sha256_of(path) == expected:
            continue
        partial = path.with_name(f"{name}.part")
        fetch(f"https://huggingface.co/{MODEL_ID}/resolve/{REVISION}/{name}", partial)
        if sha256_of(partial) != expected:
            partial.unlink(missing_ok=True)
            msg = f"downloaded {name} does not match the pinned sha256; nothing was kept"
            raise WeightsError(msg)
        partial.replace(path)
    return directory
