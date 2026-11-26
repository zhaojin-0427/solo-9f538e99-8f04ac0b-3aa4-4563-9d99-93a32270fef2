"""Pydantic request / response schemas for meal-box handover."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

MealResultValue = Literal["received", "returned"]


# ---------- create ----------
class BoxCreate(BaseModel):
    box_code: str = Field(min_length=1, max_length=64)
    product_batch_no: str = Field(min_length=1, max_length=128)
    box_no_start: int = Field(ge=1)
    box_no_end: int = Field(ge=1)

    @field_validator("box_code", "product_batch_no")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v

    @model_validator(mode="after")
    def _range(self) -> "BoxCreate":
        if self.box_no_end < self.box_no_start:
            raise ValueError("box_no_end must be >= box_no_start")
        return self

    @property
    def meal_count(self) -> int:
        return self.box_no_end - self.box_no_start + 1


class HandoverCreate(BaseModel):
    handover_no: str = Field(min_length=1, max_length=64)
    boxes: list[BoxCreate] = Field(min_length=1)

    @field_validator("handover_no")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v

    @model_validator(mode="after")
    def _unique_codes(self) -> "HandoverCreate":
        codes = [b.box_code for b in self.boxes]
        if len(codes) != len(set(codes)):
            raise ValueError("box_code must be unique within a handover")
        return self


class MealResultIn(BaseModel):
    result: MealResultValue


# ---------- counts ----------
class OrderCountsOut(BaseModel):
    handover_no: str
    signed: bool
    meal_total: int
    received: int
    returned: int
    unmarked: int
    explicit_received: int
    explicit_returned: int


class BoxCountsOut(BaseModel):
    handover_no: str
    box_code: str
    product_batch_no: str
    box_no_start: int
    box_no_end: int
    meal_count: int
    signed: bool
    order_signed: bool
    received: int
    returned: int
    unmarked: int
    explicit_received: int
    explicit_returned: int


class MealOut(BaseModel):
    handover_no: str
    box_code: str
    box_no: int
    explicit: bool
    recorded_result: MealResultValue | None
    effective: Literal["received", "returned", "unmarked"]


class HandoverOut(BaseModel):
    handover_no: str
    created_at: datetime
    signed: bool
    counts: OrderCountsOut
    boxes: list[BoxCountsOut]


class HandoverSummaryOut(BaseModel):
    handover_no: str
    created_at: datetime
    signed: bool
    meal_total: int
    received: int
    returned: int
    unmarked: int


class ActionOut(BaseModel):
    handover_no: str
    level: Literal["order", "box", "meal"]
    box_code: str | None = None
    box_no: int | None = None
    changed: bool
    order: OrderCountsOut
    box: BoxCountsOut | None = None
