"""Recent churn, read from git history.

Churn is half of blast radius: duplicated logic in a file nobody touches costs little, while the
same duplication in a file edited weekly costs on every edit. It is also the signal behind D16's
``diverged_history`` exclusion, so it earns its place twice.

Reading git is best-effort by design. A shallow clone, a tarball, or a non-repository directory
yields zero churn rather than an error — a scan must not fail because history is unavailable.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Final

from reweave_engine.git import run_git

#: Window for "recent". Ninety days matches the D16 divergence rule, so the two use one notion of
#: recency rather than drifting apart.
DEFAULT_WINDOW_DAYS: Final = 90


def file_churn(
    repo_root: Path,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    timeout_seconds: float = 30.0,
) -> dict[str, int]:
    """Return ``path -> commit count`` over the window. Empty when history is unavailable.

    Paths are relative to ``repo_root``, which need not be the top of the repository.
    ``--relative`` is what makes that true: without it git prints paths from the repository
    top, so scanning ``packages/`` looked up ``engine/x.py`` in a table keyed
    ``packages/engine/x.py`` and every file reported zero commits — a false zero that also
    reordered the ranking.
    """
    output = run_git(
        repo_root,
        "log",
        f"--since={window_days}.days.ago",
        "--name-only",
        "--pretty=format:",
        "--no-renames",
        "--relative",
        timeout_seconds=timeout_seconds,
    )
    if output is None:
        return {}

    counts: Counter[str] = Counter()
    for line in output.splitlines():
        path = line.strip()
        if path:
            counts[path] += 1
    return dict(counts)


def last_touched(
    repo_root: Path,
    paths: list[str],
    *,
    timeout_seconds: float = 30.0,
) -> dict[str, str]:
    """Return ``path -> ISO date of last commit``. Used by the D16 divergence check."""
    out: dict[str, str] = {}
    for path in paths:
        output = run_git(
            repo_root, "log", "-1", "--format=%cI", "--", path, timeout_seconds=timeout_seconds
        )
        if output is not None and output.strip():
            out[path] = output.strip()
    return out
