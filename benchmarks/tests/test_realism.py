"""The realism suite's own logic, without the network.

The suite is only worth running if its verdicts are right: a fact that passes vacuously, or a
known gap that is fixed but never reported, would make a green run mean nothing.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from run_realism import (
    Observed,
    RepoSpec,
    evaluate,
    load_spec,
)

from reweave_engine.resolve import build_symbol_graph

FILES = {
    "pkg/money.py": (
        "def format_money(value):\n    rounded = round(value, 2)\n    return str(rounded)\n"
    ),
    "pkg/cart.py": (
        "from .money import format_money\n\n"
        "def total(items):\n    n = len(items)\n    return format_money(n)\n"
    ),
    "pkg/star.py": "from .money import *\n",
}
OBSERVED = Observed(build_symbol_graph(FILES), frozenset(FILES))
METRICS: dict[str, object] = {
    "parse_error_share": {"python": 0.0},
    "fully_resolved_share": 2 / 3,
    "cross_file_references": 1,
    "units": 2,
}
SHA = "0" * 40


def _repo(**fields: object) -> RepoSpec:
    return RepoSpec.model_validate(
        {"name": "t", "url": "u", "commit": SHA, "license": "MIT", "shape": "s", **fields}
    )


def _statuses(repo: RepoSpec) -> list[str]:
    return [check.status for check in evaluate(repo, METRICS, OBSERVED)]


class TestSpec:
    def test_the_checked_in_spec_loads(self) -> None:
        spec = load_spec()
        assert len({repo.name for repo in spec.repo}) == len(spec.repo)

    def test_every_repo_has_a_bound_or_a_fact(self) -> None:
        for repo in load_spec().repo:
            if repo.slow:
                continue
            assert repo.expect.max_parse_error_share or repo.fact, repo.name

    def test_commits_must_be_full_shas(self) -> None:
        with pytest.raises(ValidationError):
            _repo(commit="49943b5")

    def test_unknown_fields_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            _repo(expect={"max_parse_errors": {"python": 0.1}})


class TestBounds:
    def test_within_and_beyond(self) -> None:
        repo = _repo(expect={"max_parse_error_share": {"python": 0.01}, "min_units": 3})
        assert _statuses(repo) == ["pass", "FAIL"]

    def test_a_language_with_no_units_fails_rather_than_passing(self) -> None:
        repo = _repo(expect={"max_parse_error_share": {"tsx": 0.1}})
        assert _statuses(repo) == ["FAIL"]


class TestFacts:
    def test_call_sites(self) -> None:
        fact = {"kind": "call_sites", "path": "pkg/money.py", "name": "format_money", "why": "w"}
        assert _statuses(_repo(fact=[fact])) == ["pass"]
        assert _statuses(_repo(fact=[{**fact, "min": 2}])) == ["FAIL"]

    def test_a_named_caller_must_be_the_one_calling(self) -> None:
        fact = {
            "kind": "call_sites",
            "path": "pkg/money.py",
            "name": "format_money",
            "caller": "pkg/star.py",
            "why": "w",
        }
        assert _statuses(_repo(fact=[fact])) == ["FAIL"]

    def test_resolution_checks_the_reason_too(self) -> None:
        base = {"kind": "resolution", "path": "pkg/star.py", "fully_resolved": False, "why": "w"}
        assert _statuses(_repo(fact=[{**base, "reason": "wildcard_import"}])) == ["pass"]
        assert _statuses(_repo(fact=[{**base, "reason": "namespace_import"}])) == ["FAIL"]
        clean = {**base, "path": "pkg/cart.py", "fully_resolved": True}
        assert _statuses(_repo(fact=[clean])) == ["pass"]

    def test_scanned(self) -> None:
        fact = {"kind": "scanned", "path": "pkg/money.py", "scanned": True, "why": "w"}
        assert _statuses(_repo(fact=[fact])) == ["pass"]
        assert _statuses(_repo(fact=[{**fact, "path": "pkg/gone.py"}])) == ["FAIL"]


class TestKnownGaps:
    def test_a_known_gap_is_reported_not_failed(self) -> None:
        fact = {
            "kind": "scanned",
            "path": "pkg/gone.py",
            "scanned": True,
            "why": "w",
            "known_gap": "g",
        }
        assert _statuses(_repo(fact=[fact])) == ["known gap"]

    def test_a_fixed_gap_fails_until_the_record_is_updated(self) -> None:
        fact = {
            "kind": "scanned",
            "path": "pkg/money.py",
            "scanned": True,
            "why": "w",
            "known_gap": "g",
        }
        assert _statuses(_repo(fact=[fact])) == ["FIXED: remove known_gap"]
