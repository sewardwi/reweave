"""LLM adjudication: strict rubric, JSON schemas, injection-safe wrapping.

Phase 1. Implements D5 stage 3 under the D11 injection law.
"""

from reweave_engine.adjudicate.adjudicator import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODEL,
    DEFAULT_TOKEN_BUDGET,
    Adjudicator,
    AnthropicAdjudicator,
    BudgetExhausted,
    Effort,
    TokenBudget,
    effort_from_env,
    to_finding,
)
from reweave_engine.adjudicate.prompt import (
    MAX_UNIT_CHARS,
    SYSTEM_PROMPT,
    build_user_message,
)
from reweave_engine.adjudicate.schema import (
    AdjudicatedVerdict,
    Adjudication,
    Confidence,
    json_schema,
)
from reweave_engine.adjudicate.staged import (
    DEFAULT_EMBEDDING_FLOOR,
    DEFAULT_FLOOR,
    StagedDetector,
    embedding_similarity,
)

__all__ = [
    "DEFAULT_EMBEDDING_FLOOR",
    "DEFAULT_FLOOR",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_MODEL",
    "DEFAULT_TOKEN_BUDGET",
    "MAX_UNIT_CHARS",
    "SYSTEM_PROMPT",
    "AdjudicatedVerdict",
    "Adjudication",
    "Adjudicator",
    "AnthropicAdjudicator",
    "BudgetExhausted",
    "Confidence",
    "Effort",
    "StagedDetector",
    "TokenBudget",
    "build_user_message",
    "effort_from_env",
    "embedding_similarity",
    "json_schema",
    "to_finding",
]
