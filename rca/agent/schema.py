"""Report and action schemas. Evidence is a structured predicate, not prose."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from rca.config import CATEGORIES

Category = Literal[CATEGORIES]  # type: ignore[valid-type]
Op = Literal["gt", "lt", "eq", "contains", "ratio_gt"]


class Predicate(BaseModel):
    call_id: str
    field: str = Field(description="dotted path inside the tool result, e.g. summary.max or lines.0.message")
    op: Op
    value: float | str
    ref_call_id: str | None = None   # only for ratio_gt
    ref_field: str | None = None     # only for ratio_gt

    @model_validator(mode="after")
    def _ratio_needs_ref(self):
        if self.op == "ratio_gt" and not (self.ref_call_id and self.ref_field):
            raise ValueError("ratio_gt needs ref_call_id and ref_field")
        return self


class Report(BaseModel):
    root_cause_category: Category
    component: str = Field(max_length=80)
    evidence: list[Predicate] = Field(min_length=1, max_length=8)
    confidence: float = Field(ge=0, le=1)
    suggested_action: str = Field(max_length=300)


class Action(BaseModel):
    action: Literal["call_tool", "final"]
    thought: str = ""
    tool: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    report: Report | None = None

    @model_validator(mode="after")
    def _shape(self):
        if self.action == "call_tool" and not self.tool:
            raise ValueError("call_tool needs 'tool'")
        if self.action == "final" and self.report is None:
            raise ValueError("final needs 'report'")
        return self
