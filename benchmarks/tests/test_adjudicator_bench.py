"""The paid benchmark's money handling, tested without spending any.

A cap that can be crossed, a cache that misses, or a failed call scored as a verdict would each
cost money or report a wrong number. A fake client stands in for the API.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from anthropic.types import Message, MessageTokensCount
from corpus_schema import Split, load_corpus
from run_adjudicator_bench import (
    PRICES,
    CallFailed,
    CapReached,
    MeteredAdjudicator,
    cache_key,
    projected_usd,
    segment_of,
    stratified_sample,
)
from run_bench import to_loaded_unit

from reweave_engine.adjudicate import AnthropicAdjudicator, build_user_message
from reweave_engine.detector import LoadedUnit
from reweave_shared import CodeUnit, Language, Span

if TYPE_CHECKING:
    from anthropic import Anthropic

ANSWER = (
    '{"verdict": "not_duplicate", "confidence": "high", "behavior_summary": "Different sums.", '
    '"consolidation_recommended": false, "exclusion": null, "rationale": "Operators differ."}'
)


class FakeMessages:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.created = 0

    def count_tokens(self, **_: Any) -> MessageTokensCount:
        return MessageTokensCount(input_tokens=2_000)

    def create(self, **_: Any) -> Message:
        if self.fail:
            raise RuntimeError("401")
        self.created += 1
        return Message.model_validate(
            {
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5",
                "content": [{"type": "text", "text": ANSWER}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 1_000,
                    "output_tokens": 1_000,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 1_000,
                    "output_tokens_details": {"thinking_tokens": 800},
                },
            }
        )


class FakeClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.messages = FakeMessages(fail=fail)


def unit(name: str, text: str) -> LoadedUnit:
    return LoadedUnit(
        unit=CodeUnit(
            path=f"src/{name}.py",
            span=Span(start_line=1, end_line=2),
            language=Language.PYTHON,
            name=name,
            content_hash=f"sha256:{name}",
        ),
        text=text,
    )


A = unit("a", "def a(x, y):\n    return x + y\n")
B = unit("b", "def b(x, y):\n    return x - y\n")


def metered(
    tmp_path: Path, *, max_usd: float = 5.0, fail: bool = False
) -> tuple[MeteredAdjudicator, FakeMessages]:
    client = FakeClient(fail=fail)
    inner = AnthropicAdjudicator(client=cast("Anthropic", client), model="claude-opus-5")
    meter = MeteredAdjudicator(inner, PRICES["claude-opus-5"], max_usd=max_usd, cache_dir=tmp_path)
    return meter, client.messages


class TestCap:
    def test_a_call_whose_worst_case_would_cross_the_cap_is_never_made(
        self, tmp_path: Path
    ) -> None:
        """Worst case: 2,000 input tokens written to cache plus all 16,000 output tokens,
        about $0.41 on claude-opus-5."""
        meter, sent = metered(tmp_path, max_usd=0.40)
        with pytest.raises(CapReached):
            meter.adjudicate(A, B)
        assert sent.created == 0

    def test_spend_is_priced_by_category(self, tmp_path: Path) -> None:
        meter, _ = metered(tmp_path)
        meter.adjudicate(A, B)
        # 1,000 input at $5, 1,000 cache reads at $0.50, 1,000 output at $25, per million.
        assert meter.spent_usd == pytest.approx(0.0305)
        [record] = meter.paid
        assert (record.thinking_tokens, record.stop_reason) == (800, "end_turn")


class TestCache:
    def test_a_repeat_is_free(self, tmp_path: Path) -> None:
        first, sent = metered(tmp_path)
        verdict = first.adjudicate(A, B)
        second, sent_again = metered(tmp_path)
        assert second.adjudicate(A, B) == verdict
        assert (sent.created, sent_again.created) == (1, 0)
        assert second.spent_usd == 0.0
        assert len(second.cached) == 1

    def test_the_key_follows_what_changes_the_answer(self, tmp_path: Path) -> None:
        meter, _ = metered(tmp_path)
        key = cache_key(meter.inner, A, B)
        assert key == cache_key(meter.inner, A, B)
        assert key != cache_key(meter.inner, B, A)
        meter.inner.effort = "low"
        assert key != cache_key(meter.inner, A, B)

    def test_the_cache_holds_no_code(self, tmp_path: Path) -> None:
        meter, _ = metered(tmp_path)
        meter.adjudicate(A, B)
        [stored] = tmp_path.glob("*.json")
        assert "return x" not in stored.read_text(encoding="utf-8")


class TestFailures:
    def test_a_failed_call_stops_the_run_instead_of_scoring_as_uncertain(
        self, tmp_path: Path
    ) -> None:
        meter, _ = metered(tmp_path, fail=True)
        with pytest.raises(CallFailed):
            meter.adjudicate(A, B)
        assert not list(tmp_path.glob("*.json"))


class TestPrompt:
    def test_no_pair_id_reaches_the_model(self) -> None:
        """Ids such as `py-neg-param-order` name the label."""
        for pair in load_corpus(Split.TRAIN):
            left = to_loaded_unit(pair.left, pair, "left")
            right = to_loaded_unit(pair.right, pair, "right")
            _, message = build_user_message(left.unit.location, "", right.unit.location, "")
            assert pair.pair_id not in message


class TestSample:
    def test_is_stable_and_spread_over_segments_and_labels(self) -> None:
        pairs = load_corpus(Split.TRAIN)
        first = stratified_sample(pairs, 6)
        assert first == stratified_sample(pairs, 6)
        kinds = {(segment_of(pair), pair.label.value) for pair in first}
        assert len(kinds) == 6


class TestProjection:
    def test_the_shared_prefix_is_written_once_and_read_after(self) -> None:
        """Two calls of 3,000 input tokens sharing a 2,000-token cached prefix, 500 output each:
        2,000 uncached at $5, one 2,000 write at $6.25, one 2,000 read at $0.50, 1,000 output
        at $25, per million."""
        cost = projected_usd(PRICES["claude-opus-5"], [3_000, 3_000], 2_000, 500)
        assert cost == pytest.approx(0.0485)

    def test_no_calls_cost_nothing(self) -> None:
        assert projected_usd(PRICES["claude-opus-5"], [], 2_000, 500) == 0.0
