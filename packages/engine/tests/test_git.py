"""Everything that asks git: file discovery that honours .gitignore, and churn keyed to the scan
root rather than the repository top.

These build real throwaway repositories rather than mocking subprocess, because every bug they
guard against lived in how git's output lines up with paths on disk.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from reweave_engine.cluster import file_churn
from reweave_engine.git import run_git
from reweave_engine.scan import discover_files, scan

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

SOURCE = "def step(x):\n    y = x + 1\n    return y\n"


def git(root: Path, *args: str) -> None:
    """Run git for test setup, insulated from the developer's config and from any hook env."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Reweave Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
            "-C",
            str(root),
            *args,
        ],
        check=True,
        capture_output=True,
        env=env,
    )


def write(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


@needs_git
class TestDiscoveryInsideGit:
    def test_gitignored_files_are_not_scanned(self, tmp_path: Path) -> None:
        """The case that put another project's clones at the top of our own audit."""
        write(
            tmp_path,
            {".gitignore": ".cache/\n", "app.py": SOURCE, ".cache/clone/lib.py": SOURCE},
        )
        git(tmp_path, "init")
        assert set(discover_files(tmp_path)) == {"app.py"}

    def test_untracked_files_are_still_scanned(self, tmp_path: Path) -> None:
        """Work in progress is part of the codebase a developer is asking about."""
        write(tmp_path, {"app.py": SOURCE})
        git(tmp_path, "init")
        git(tmp_path, "add", "app.py")
        write(tmp_path, {"draft.py": SOURCE})
        assert set(discover_files(tmp_path)) == {"app.py", "draft.py"}

    def test_skip_dirs_still_apply_to_committed_vendor_trees(self, tmp_path: Path) -> None:
        write(tmp_path, {"app.py": SOURCE, "vendor/lib.py": SOURCE})
        git(tmp_path, "init")
        git(tmp_path, "add", "-A")
        assert set(discover_files(tmp_path)) == {"app.py"}

    def test_a_subdirectory_yields_paths_relative_to_it(self, tmp_path: Path) -> None:
        write(tmp_path, {"pkg/a.py": SOURCE, "other/b.py": SOURCE})
        git(tmp_path, "init")
        assert set(discover_files(tmp_path / "pkg")) == {"a.py"}

    def test_a_directory_its_enclosing_repo_ignores_is_still_scanned(self, tmp_path: Path) -> None:
        """A dotfiles repository that ignores `*` must not turn every scan beneath it empty."""
        write(tmp_path, {".gitignore": "ignored/\n", "ignored/project/a.py": SOURCE})
        git(tmp_path, "init")
        assert set(discover_files(tmp_path / "ignored" / "project")) == {"a.py"}

    def test_hook_environment_cannot_redirect_git(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Git exports GIT_DIR into hooks. Run from one, we must still read the repo we name."""
        target = write(tmp_path / "target", {"app.py": SOURCE})
        git(target, "init")
        other = write(tmp_path / "other", {"elsewhere.py": SOURCE})
        git(other, "init")
        git(other, "add", "-A")
        monkeypatch.setenv("GIT_DIR", str(other / ".git"))
        assert set(discover_files(target)) == {"app.py"}


@needs_git
class TestChurn:
    def test_paths_are_relative_to_the_scan_root(self, tmp_path: Path) -> None:
        """Scanning a subdirectory used to report zero commits for every file in it."""
        write(tmp_path, {"pkg/a.py": SOURCE, "top.py": SOURCE})
        git(tmp_path, "init")
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "--no-verify", "-m", "initial")
        assert file_churn(tmp_path / "pkg") == {"a.py": 1}
        assert file_churn(tmp_path) == {"pkg/a.py": 1, "top.py": 1}

    def test_a_subdirectory_scan_reports_real_churn(self, tmp_path: Path) -> None:
        twin = SOURCE.replace("step", "advance")
        write(tmp_path, {"pkg/a.py": SOURCE, "pkg/b.py": twin})
        git(tmp_path, "init")
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "--no-verify", "-m", "initial")
        report = scan(tmp_path / "pkg")
        assert report.clusters
        assert report.clusters[0].churn == 2

    def test_no_history_is_empty_rather_than_an_error(self, tmp_path: Path) -> None:
        write(tmp_path, {"a.py": SOURCE})
        assert file_churn(tmp_path) == {}


class TestRunGit:
    def test_failure_is_none_rather_than_an_exception(self, tmp_path: Path) -> None:
        assert run_git(tmp_path / "does-not-exist", "status") is None
