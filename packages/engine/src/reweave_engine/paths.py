"""Path classification shared by every caller that needs it.

This module exists because the same rule was written twice and then diverged. The corpus miner
learned that test files swamp a candidate list and grew an exclusion; the scanner never did, and
a real-repo walkthrough later found that **five of eight false positives were duplicated test
code**. One rule, one place, imported by both.

Duplicated test code is real — parallel test cases genuinely repeat themselves — but it is
almost never something to consolidate. Each case pins a distinct contract, and merging them
produces one clever helper that obscures which case failed. D16 already names this
(``generated_or_vendored`` covers fixtures and test scaffolding); excluding it up front is the
cheaper form of the same judgment.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

#: Substrings that mark a path as test code. Matched against the POSIX path with a leading
#: slash, so ``/tests/`` matches a directory without also matching ``mytests.py``.
TEST_MARKERS: Final[tuple[str, ...]] = (
    "/test/",
    "/tests/",
    "/spec/",
    "/specs/",
    "/__tests__/",
    "/testing/",
    "/fixtures/",
    "/conftest.py",
    "test_",
    "_test.",
    ".test.",
    ".spec.",
)


def is_test_path(path: str | Path) -> bool:
    """True when a path looks like test code.

    Deliberately a path heuristic rather than content analysis: it has to be cheap enough to run
    on every file before parsing, and a false positive costs a skipped file rather than a wrong
    recommendation.
    """
    normalized = "/" + str(path).replace("\\", "/").lstrip("/")
    return any(marker in normalized for marker in TEST_MARKERS)
