"""Adjudicator interface and implementations (D5 stage 3, D11).

The API-calling surface here is deliberately thin. Everything that decides product behavior —
validating the response, applying the precision law, mapping to a `Finding` — is pure and tested
offline, so the untestable part is a few lines of transport rather than the logic that determines
whether we open a pull request.
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal, Protocol, cast, get_args

from pydantic import ValidationError

from reweave_engine.adjudicate.prompt import SYSTEM_PROMPT, build_user_message
from reweave_engine.adjudicate.schema import AdjudicatedVerdict, Adjudication, json_schema
from reweave_engine.detector import LoadedUnit
from reweave_shared import (
    ConsolidationAdvice,
    Finding,
    PairMetrics,
    Verdict,
)

if TYPE_CHECKING:
    from anthropic import Anthropic
    from anthropic.types import MessageParam, OutputConfigParam, TextBlockParam, Usage

#: Model IDs live in config, never in code (D11). This is the default, not a constant.
DEFAULT_MODEL: Final = "claude-opus-5"

#: Per-scan ceiling. A runaway scan that adjudicates ten thousand pairs is a billing incident,
#: so the budget is enforced here rather than trusted to a threshold upstream.
DEFAULT_TOKEN_BUDGET: Final = 2_000_000

#: Output ceiling per call. Current models think before answering, and thinking is billed as
#: output and counts against this. At 2,048 a long think ended mid-answer, and the truncated
#: JSON was discarded as uncertain after being paid for.
DEFAULT_MAX_TOKENS: Final = 16_000

Effort = Literal["low", "medium", "high", "xhigh", "max"]


def effort_from_env() -> Effort | None:
    """`ANTHROPIC_EFFORT`, or None to leave the model's own default. A typo fails loudly: a
    silently ignored effort setting is a cost setting nobody is applying."""
    raw = os.environ.get("ANTHROPIC_EFFORT", "").strip()
    if not raw:
        return None
    if raw not in get_args(Effort):
        msg = f"ANTHROPIC_EFFORT={raw!r} is not one of {get_args(Effort)}"
        raise ValueError(msg)
    return cast(Effort, raw)


class BudgetExhausted(RuntimeError):
    """The scan's token budget ran out. Not an error condition — a stop condition. The caller
    reports partial coverage rather than silently returning fewer findings."""


@dataclass
class TokenBudget:
    """Tracks spend across a scan so cost is a measured quantity, not a surprise.

    Every billed category is kept apart, because each has its own price: uncached input, input
    written to the prompt cache, input read from it, and output (of which thinking is a part).
    """

    limit: int = DEFAULT_TOKEN_BUDGET
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    thinking_tokens: int = 0
    stop_reasons: Counter[str] = field(default_factory=Counter[str])

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.cache_write_tokens
            + self.cache_read_tokens
            + self.output_tokens
        )

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.total)

    def check(self) -> None:
        if self.remaining <= 0:
            msg = f"token budget of {self.limit} exhausted after {self.calls} adjudications"
            raise BudgetExhausted(msg)

    def record(
        self,
        input_tokens: int,
        output_tokens: int,
        *,
        cache_write_tokens: int = 0,
        cache_read_tokens: int = 0,
        thinking_tokens: int = 0,
    ) -> None:
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cache_write_tokens += cache_write_tokens
        self.cache_read_tokens += cache_read_tokens
        self.thinking_tokens += thinking_tokens
        self.calls += 1

    def record_usage(self, usage: Usage) -> None:
        details = usage.output_tokens_details
        self.record(
            usage.input_tokens,
            usage.output_tokens,
            cache_write_tokens=usage.cache_creation_input_tokens or 0,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
            thinking_tokens=details.thinking_tokens if details is not None else 0,
        )


def discard_reason(error: ValidationError) -> str:
    """Why an answer failed validation, in words that carry nothing the model wrote.

    A rule from `Adjudication._coherent` is reported by its own message, which is ours. Anything
    else is reported as the error's type and the field it was on. The error's ``input`` and the
    model's text are never read: the answer can quote the code it judged, and no code content
    goes in a log (law 3).
    """
    reasons: list[str] = []
    for detail in error.errors(include_url=False, include_input=False):
        context = detail.get("ctx") or {}
        if detail["type"] == "value_error" and not detail["loc"] and "error" in context:
            reasons.append(str(context["error"]))
        else:
            where = ".".join(str(part) for part in detail["loc"]) or "answer"
            reasons.append(f"{detail['type']} at {where}")
    return "; ".join(dict.fromkeys(reasons))


class Adjudicator(Protocol):
    """Judges one candidate pair. Implementations must never raise for ordinary input."""

    def adjudicate(self, left: LoadedUnit, right: LoadedUnit) -> Adjudication | None:
        """Return a validated adjudication, or ``None`` when no usable answer was obtained.

        ``None`` covers every failure: a refusal, a malformed response, a transport error. The
        caller turns it into `UNCERTAIN`, which is discarded (D6). There is deliberately no way
        to distinguish "the model said something we could not parse" from "the model declined" at
        this boundary, because both must produce the same conservative outcome.
        """
        ...


def to_finding(
    left: LoadedUnit,
    right: LoadedUnit,
    metrics: PairMetrics,
    adjudication: Adjudication | None,
) -> Finding:
    """Map an adjudication onto a `Finding`, applying D6 and D16.

    This is where the precision law is actually enforced for stage 3: anything short of a
    confident `duplicate` becomes `UNCERTAIN`, and `UNCERTAIN` is not surfaceable.
    """
    if adjudication is None:
        return Finding(
            left=left.unit,
            right=right.unit,
            metrics=metrics,
            verdict=Verdict.UNCERTAIN,
            rationale="adjudication unavailable; discarded under the precision law (D6)",
        )

    if not adjudication.is_confident:
        return Finding(
            left=left.unit,
            right=right.unit,
            metrics=metrics,
            verdict=Verdict.UNCERTAIN,
            rationale=f"low confidence; discarded (D6). {adjudication.rationale}",
        )

    match adjudication.verdict:
        case AdjudicatedVerdict.DUPLICATE:
            verdict = Verdict.DUPLICATE
        case AdjudicatedVerdict.NOT_DUPLICATE:
            verdict = Verdict.NOT_DUPLICATE
        case AdjudicatedVerdict.UNCERTAIN:
            verdict = Verdict.UNCERTAIN

    advice: ConsolidationAdvice | None = None
    if verdict is Verdict.DUPLICATE:
        advice = ConsolidationAdvice(
            recommended=adjudication.consolidation_recommended,
            exclusion=adjudication.exclusion,
            rationale=adjudication.rationale,
        )

    return Finding(
        left=left.unit,
        right=right.unit,
        metrics=metrics,
        verdict=verdict,
        advice=advice,
        rationale=adjudication.behavior_summary,
    )


@dataclass
class AnthropicAdjudicator:
    """Adjudicates via the Anthropic API with schema-validated structured output (D11).

    Every failure path collapses to ``None``. That is not laziness about error handling — it is
    the precision law: when in doubt, we discard the pair and say nothing to the customer. A
    refusal is discarded the same way rather than retried on another model, so a measured
    precision belongs to the model named.

    Usage is recorded before the answer is validated. A truncated or invalid answer is still a
    billed call; `messages.parse` raised on those before returning the usage, so they used to
    vanish from the budget.

    The system prompt is marked for prompt caching: it is the same on every call, so each call
    after the first in a five-minute window reads it at a fraction of the input price (a tenth on
    claude-opus-5).

    Every discard is counted in `discards` by reason, so "the model broke a D16 rule" and "the
    answer was cut off" can be told apart afterwards. The outcome is the same either way; the
    count is telemetry, not a way back in.
    """

    client: Anthropic
    model: str = field(default_factory=lambda: os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL))
    effort: Effort | None = field(default_factory=effort_from_env)
    budget: TokenBudget = field(default_factory=TokenBudget)
    max_tokens: int = DEFAULT_MAX_TOKENS
    discards: Counter[str] = field(default_factory=Counter[str])

    @property
    def name(self) -> str:
        suffix = f"@{self.effort}" if self.effort else ""
        return f"anthropic_adjudicator_v1:{self.model}{suffix}"

    def _system(self) -> list[TextBlockParam]:
        return [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}]

    def _messages(self, left: LoadedUnit, right: LoadedUnit) -> list[MessageParam]:
        _nonce, message = build_user_message(
            left.unit.location, left.text, right.unit.location, right.text
        )
        return [{"role": "user", "content": message}]

    def count_input_tokens(self, left: LoadedUnit, right: LoadedUnit) -> int:
        """The input tokens `adjudicate` would send for this pair, from the free counting
        endpoint. An estimate that can differ by a few tokens: the nonce is drawn afresh."""
        return self.client.messages.count_tokens(
            model=self.model,
            system=self._system(),
            output_config={"format": {"type": "json_schema", "schema": json_schema()}},
            messages=self._messages(left, right),
        ).input_tokens

    def adjudicate(self, left: LoadedUnit, right: LoadedUnit) -> Adjudication | None:
        self.budget.check()
        output_config: OutputConfigParam = {
            "format": {"type": "json_schema", "schema": json_schema()}
        }
        if self.effort is not None:
            output_config["effort"] = self.effort

        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=self._system(),
                output_config=output_config,
                messages=self._messages(left, right),
            )
        except Exception:
            self.discards["transport error"] += 1
            return None

        self.budget.record_usage(response.usage)
        self.budget.stop_reasons[str(response.stop_reason)] += 1

        # A refusal is a legitimate outcome, not an exception; `max_tokens` means the answer was
        # cut off. Either way there is no verdict to trust. Discard and move on.
        if response.stop_reason != "end_turn":
            self.discards[f"stopped: {response.stop_reason}"] += 1
            return None

        text = next((block.text for block in response.content if block.type == "text"), None)
        if text is None:
            self.discards["no text in the answer"] += 1
            return None
        try:
            return Adjudication.model_validate_json(text)
        except ValidationError as error:
            self.discards[discard_reason(error)] += 1
            return None
