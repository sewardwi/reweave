"""Corpus schema and loader for the pair benchmark (D12).

Two source kinds, for a reason that matters legally as well as technically:

* ``inline`` — pairs we authored. We own them, so the text lives in the repo.
* ``pointer`` — pairs mined from open-source repositories. We store **only** a URL, commit SHA,
  path, and span. Third-party code is never vendored into this proprietary repo; it is fetched
  on demand and cached under ``benchmarks/.cache/sources/`` (gitignored). This keeps us clean on OSS
  license obligations and is the same discipline D10 applies to customer code.

Every pair carries two independent labels:

* ``label`` — are these the same behavior? (the detection question)
* ``should_consolidate`` — should they be merged? (the D16 advisability question)

Labeling both at once costs almost nothing, because the expensive part is reading the code.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Iterable, Iterator
from enum import StrEnum
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reweave_shared import ExclusionRule, Language

CORPUS_ROOT = Path(__file__).parent / "corpus"
CACHE_ROOT = Path(__file__).parent / ".cache"
#: Fetched pointer files, apart from the benches' other caches so CI can cache exactly these.
SOURCES_ROOT = CACHE_ROOT / "sources"
#: Tries per file. raw.githubusercontent.com turns connections away when busy (HTTP 503
#: "Backend.max_conn reached" failed CI on 2026-12-28); a short wait usually clears it.
FETCH_ATTEMPTS: Final = 4
_RETRYABLE_STATUS: Final = frozenset({429, 500, 502, 503, 504})


class Split(StrEnum):
    TRAIN = "train"
    """Tune here. Freely."""

    HOLDOUT = "holdout"
    """Sacred. Evaluated at phase gates only, never in the per-PR loop (see run_bench.py)."""


class PairLabel(StrEnum):
    DUPLICATE = "duplicate"
    NOT_DUPLICATE = "not_duplicate"


class Advisability(StrEnum):
    CONSOLIDATE = "consolidate"
    LEAVE_ALONE = "leave_alone"
    NOT_APPLICABLE = "not_applicable"
    """Only meaningful for pairs labeled ``duplicate``."""


class InlineSource(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["inline"] = "inline"
    name: str
    text: str = Field(min_length=1)


class PointerSource(BaseModel):
    """A span of third-party code, referenced but not stored."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["pointer"] = "pointer"
    name: str
    repo: str = Field(description="e.g. https://github.com/owner/name")
    commit: str = Field(min_length=7, description="pinned SHA — a branch ref would drift")
    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    license: str = Field(description="SPDX id of the source repo, recorded at mining time")


Source = InlineSource | PointerSource


class LabeledPair(BaseModel):
    model_config = ConfigDict(frozen=True)

    pair_id: str = Field(min_length=1)
    split: Split
    language: Language
    label: PairLabel
    should_consolidate: Advisability = Advisability.NOT_APPLICABLE
    exclusion: ExclusionRule | None = None
    left: Source = Field(discriminator="kind")
    right: Source = Field(discriminator="kind")
    notes: str = ""

    @model_validator(mode="after")
    def _labels_are_coherent(self) -> Self:
        if self.label is PairLabel.NOT_DUPLICATE:
            if self.should_consolidate is not Advisability.NOT_APPLICABLE:
                msg = f"{self.pair_id}: non-duplicates cannot carry a consolidation label"
                raise ValueError(msg)
        elif self.should_consolidate is Advisability.NOT_APPLICABLE:
            msg = f"{self.pair_id}: duplicates must be labeled consolidate/leave_alone (D16)"
            raise ValueError(msg)

        if self.should_consolidate is Advisability.LEAVE_ALONE and self.exclusion is None:
            msg = f"{self.pair_id}: leave_alone requires naming which D16 rule applies"
            raise ValueError(msg)
        if self.should_consolidate is not Advisability.LEAVE_ALONE and self.exclusion is not None:
            msg = f"{self.pair_id}: exclusion set but pair is not labeled leave_alone"
            raise ValueError(msg)
        return self


def iter_pairs(root: Path = CORPUS_ROOT) -> Iterator[LabeledPair]:
    """Load every ``*.jsonl`` under the corpus root, in stable filename order."""
    for path in sorted(root.rglob("*.jsonl")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("//"):
                continue
            try:
                yield LabeledPair.model_validate(json.loads(stripped))
            except Exception as exc:
                msg = f"{path}:{lineno}: invalid corpus record: {exc}"
                raise ValueError(msg) from exc


def load_corpus(split: Split | None = None, root: Path = CORPUS_ROOT) -> list[LabeledPair]:
    pairs = list(iter_pairs(root))
    if split is not None:
        pairs = [p for p in pairs if p.split is split]
    return pairs


def resolve_text(source: Source) -> str:
    """Return the source text for a pair side, fetching and caching pointers as needed."""
    if isinstance(source, InlineSource):
        return source.text
    return _fetch_pointer(source)


def code_components(pairs: Iterable[LabeledPair]) -> list[list[LabeledPair]]:
    """Group pairs that share code. Every group must sit in one split (ADR-0020).

    Two sides are the same code when their whitespace-normalized text is identical, or when they
    point into the same file at the same commit with overlapping line ranges: a nested function
    and its parent share lines. A pair joins its two sides, so the groups are the connected
    components of "shares code with". A pair-level check misses all of this. One function paired
    once in train and once in holdout puts code in the holdout that was tuned on in train.

    Assigning splits by group: a group holding any pair already in train stays in train, so
    nothing tuned on moves into the holdout. Otherwise a group holding a pair already in the
    holdout stays in the holdout. A group of only new pairs takes the ADR-0019 split of its
    smallest pair id, which for a lone pair is the pair rule itself.
    """
    ordered = list(pairs)
    parent: dict[tuple[str, str], tuple[str, str]] = {}

    def find(node: tuple[str, str]) -> tuple[str, str]:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a: tuple[str, str], b: tuple[str, str]) -> None:
        parent[find(a)] = find(b)

    by_text: dict[str, tuple[str, str]] = {}
    spans: dict[tuple[str, str, str], list[tuple[int, int, tuple[str, str]]]] = {}
    for pair in ordered:
        left, right = (pair.pair_id, "left"), (pair.pair_id, "right")
        union(left, right)
        for node, side in ((left, pair.left), (right, pair.right)):
            normalized = " ".join(resolve_text(side).split())
            digest = hashlib.sha256(normalized.encode()).hexdigest()
            union(node, by_text.setdefault(digest, node))
            if isinstance(side, PointerSource):
                key = (side.repo, side.commit, side.path)
                spans.setdefault(key, []).append((side.start_line, side.end_line, node))
    for in_file in spans.values():
        in_file.sort()
        for i, (_, end, node) in enumerate(in_file):
            for other_start, _, other in in_file[i + 1 :]:
                if other_start > end:
                    break
                union(node, other)

    groups: dict[tuple[str, str], list[LabeledPair]] = {}
    for pair in ordered:
        groups.setdefault(find((pair.pair_id, "left")), []).append(pair)
    return list(groups.values())


def hashed_split(pair_id: str) -> Split:
    """ADR-0019's rule for a pair that shares no code with the corpus: one id in four is holdout."""
    digest = int(hashlib.sha256(pair_id.encode()).hexdigest(), 16)
    return Split.HOLDOUT if digest % 4 == 0 else Split.TRAIN


def assign_split(pair: LabeledPair, corpus: Iterable[LabeledPair]) -> Split:
    """The split a pair joining ``corpus`` must take so that no code sits in both splits.

    It follows its code: into train if it shares code with a train pair, into the holdout if it
    shares code only with holdout pairs, and by ``hashed_split`` if it shares none. A pair whose
    code is already in both splits cannot be added without moving one side, which is refused
    rather than decided silently.
    """
    existing = [p for p in corpus if p.pair_id != pair.pair_id]
    group = next(g for g in code_components([*existing, pair]) if pair in g)
    splits = {p.split for p in group if p.pair_id != pair.pair_id}
    if splits == {Split.TRAIN, Split.HOLDOUT}:
        others = sorted(p.pair_id for p in group if p.pair_id != pair.pair_id)
        msg = f"{pair.pair_id} shares code with pairs in both splits: {others}"
        raise ValueError(msg)
    if splits:
        return splits.pop()
    return hashed_split(pair.pair_id)


def _cache_path(source: PointerSource) -> Path:
    owner_repo = source.repo.rstrip("/").split("/")[-2:]
    return SOURCES_ROOT / "/".join(owner_repo) / source.commit / source.path


def _download(
    url: str,
    *,
    attempts: int = FETCH_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    """GET ``url``, retrying a busy server or a dropped connection, waiting 1 s, 2 s, 4 s.

    A status that will not change on retry (404 for a wrong path, 403) raises at once.
    """
    import urllib.error  # local imports: only the network path pays for them
    import urllib.request

    if not url.startswith("https://"):
        msg = f"pointer sources are fetched over https only, not {url.split(':', 1)[0]}:"
        raise ValueError(msg)
    attempt = 0
    while True:
        attempt += 1
        try:
            with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - https only, checked above
                body: bytes = response.read()
                return body
        except urllib.error.HTTPError as error:
            if error.code not in _RETRYABLE_STATUS or attempt >= attempts:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt >= attempts:
                raise
        sleep(2 ** (attempt - 1))


def _fetch_pointer(source: PointerSource) -> str:
    """Fetch a pinned span from GitHub, caching the whole file under ``SOURCES_ROOT``.

    Every run that loads the mined pairs needs these, CI included: the tests and the merge gate
    both read them. CI keeps ``SOURCES_ROOT`` in its cache, so a run downloads only files it has
    not seen. A file is pinned by commit, so a cached copy never goes stale. It is written
    whole or not at all, so a failed download leaves nothing behind to be trusted later.
    """
    cached = _cache_path(source)
    if not cached.exists():
        owner_repo = "/".join(source.repo.rstrip("/").split("/")[-2:])
        url = f"https://raw.githubusercontent.com/{owner_repo}/{source.commit}/{source.path}"
        body = _download(url)
        cached.parent.mkdir(parents=True, exist_ok=True)
        partial = cached.with_name(f".{cached.name}.{os.getpid()}.part")
        partial.write_bytes(body)
        partial.replace(cached)

    lines = cached.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[source.start_line - 1 : source.end_line])
