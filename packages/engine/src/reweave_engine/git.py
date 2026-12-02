"""The engine's only way of running git.

Git is optional everywhere it is used: churn, divergence dates and file discovery each have a
fallback, so every caller gets ``None`` for "git could not answer" and never an exception. A
scan must not fail because a tarball has no history or a machine has no git.

Every call runs with two overrides and a cleaned environment:

* ``core.fsmonitor=false`` — the fsmonitor setting names a command that git runs on its own.
  The CLI runs git inside repositories we did not write, and a repository's local config must
  not be able to make us run something.
* ``core.quotePath=false`` — paths are printed as UTF-8 rather than octal-escaped, so a
  non-ASCII filename from git matches the same filename read from disk.
* Repository-locating variables (``GIT_DIR``, ``GIT_INDEX_FILE``, …) are removed, so ``-C root``
  is the only thing that decides which repository answers. Git exports these into hooks; run
  from one, we would otherwise read another repository's index and report its files.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Final

_OVERRIDES: Final = ("-c", "core.fsmonitor=false", "-c", "core.quotePath=false")

#: The output of ``git rev-parse --local-env-vars``: the variables git itself clears before
#: running a command in a different repository (it does this for submodules).
_REPO_LOCAL_ENV: Final = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CONFIG",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_OBJECT_DIRECTORY",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_GRAFT_FILE",
        "GIT_INDEX_FILE",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_REPLACE_REF_BASE",
        "GIT_PREFIX",
        "GIT_SHALLOW_FILE",
        "GIT_COMMON_DIR",
    }
)


@lru_cache(maxsize=1)
def git_executable() -> str | None:
    """Absolute path to git, or None when it is not installed.

    Resolved rather than invoked as a bare name: an absolute path is what makes the call
    unambiguous about which binary runs, and "git is missing" becomes an explicit branch instead
    of an OSError caught three frames later.
    """
    return shutil.which("git")


def run_git(root: Path, *args: str, timeout_seconds: float = 30.0) -> str | None:
    """Run ``git -C root <args>`` and return stdout, or None on any failure or non-zero exit."""
    git = git_executable()
    if git is None:
        return None
    try:
        result = subprocess.run(  # noqa: S603 - absolute path, fixed argv, no shell
            [git, *_OVERRIDES, "-C", str(root), *args],
            env={key: value for key, value in os.environ.items() if key not in _REPO_LOCAL_ENV},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout
