"""LLM output schema for project digests and period summaries (spec §6.6)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Status = Literal["done", "in_progress", "planned"]


class _Lenient(BaseModel):
    """Treat ``null`` like a missing field so defaults apply (LLMs often emit null)."""

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None}
        return data


class Feature(_Lenient):
    name: str
    status: Status
    description: str = ""
    sessions: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)

    @field_validator("status", mode="before")
    @classmethod
    def _norm_status(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().lower().replace(" ", "_").replace("-", "_")
        return v


class Bugfix(_Lenient):
    title: str
    cause: str = ""
    fix: str = ""
    evidence: list[str] = Field(default_factory=list)


class Technique(_Lenient):
    name: str
    where: str = ""
    purpose: str = ""


class Research(_Lenient):
    topic: str
    summary: str = ""
    why: str = ""
    applied_to: str = ""
    evidence: list[str] = Field(default_factory=list)


class ProjectDigest(_Lenient):
    project: str
    domain: str = ""
    scope: str = ""
    features: list[Feature] = Field(default_factory=list)
    bugfixes: list[Bugfix] = Field(default_factory=list)
    growth: list[str] = Field(default_factory=list)
    techniques: list[Technique] = Field(default_factory=list)
    research: list[Research] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)


class PeriodSummary(_Lenient):
    executive_summary: str
    next_period_plan: list[str] = Field(default_factory=list)


PROJECT_DIGEST_JSON_SCHEMA: dict[str, Any] = ProjectDigest.model_json_schema()
PERIOD_SUMMARY_JSON_SCHEMA: dict[str, Any] = PeriodSummary.model_json_schema()
