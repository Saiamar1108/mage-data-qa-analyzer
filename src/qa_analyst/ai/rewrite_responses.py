"""Strict JSON response contract for rewriting existing QA case fields."""

from pydantic import BaseModel, ConfigDict, Field

from src.qa_analyst.ai.responses import AIReference
from src.qa_analyst.models.rewrite import RewriteField


class AIFieldRewrite(BaseModel):
    """One proposed rewrite tied to one requested source field."""

    model_config = ConfigDict(extra="forbid", strict=True)

    source_reference: AIReference
    field: RewriteField
    rewritten_value: str = Field(min_length=1)
    evidence_quotes: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class AIRewriteResponse(BaseModel):
    """Structured screen-batch response; it cannot represent new case content."""

    model_config = ConfigDict(extra="forbid", strict=True)

    rewrites: list[AIFieldRewrite]
