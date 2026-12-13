"""Request and response bodies for the duplicate-check, create and merge endpoints."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Stage = Literal["discovery", "site_visit", "proposal", "negotiation", "won", "lost"]

# The widest value each stored column can hold. Bounding here turns an out-of-range
# number into the same 422 envelope as every other refusal instead of a 500 from
# PostgreSQL ("integer out of range" / "bigint out of range").
INT4_MAX = 2_147_483_647
INT8_MAX = 9_223_372_036_854_775_807


def _blank_to_none(value: Any) -> Any:
    """A blank space type is "not filled in", never a space type of its own."""
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return value


class DuplicateCheckRequest(BaseModel):
    company_id: uuid.UUID
    space_type: str | None = Field(default=None, max_length=32)

    @field_validator("space_type", mode="before")
    @classmethod
    def _normalise_space_type(cls, value: Any) -> Any:
        return _blank_to_none(value)


class ConflictOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    stage: str
    owner_user_id: str | None
    updated_at: datetime


class DuplicateCheckOut(BaseModel):
    company_id: uuid.UUID
    space_type: str | None
    conflicts: list[ConflictOut]
    count: int


class OpportunityCreate(BaseModel):
    company_id: uuid.UUID
    name: str = Field(min_length=1, max_length=255)
    stage: Stage = "discovery"
    space_type: str | None = Field(default=None, max_length=32)
    owner_user_id: str | None = Field(default=None, max_length=128)
    win_probability: int | None = Field(default=None, ge=0, le=100)
    expected_first_year_amount_fen: int = Field(default=0, ge=0, le=INT8_MAX)
    membership_tier: str | None = Field(default=None, max_length=32)
    seats_needed: int | None = Field(default=None, ge=0, le=INT4_MAX)
    area_sqm: int | None = Field(default=None, ge=0, le=INT4_MAX)
    expected_move_in_date: date | None = None
    expected_close_date: date | None = None
    force: bool = False
    force_reason: str | None = None  # 5-200 characters, checked by the service (code + details)

    @field_validator("space_type", mode="before")
    @classmethod
    def _normalise_space_type(cls, value: Any) -> Any:
        return _blank_to_none(value)

    @field_validator("membership_tier", "owner_user_id", mode="before")
    @classmethod
    def _normalise_optional_text(cls, value: Any) -> Any:
        return _blank_to_none(value)

    @field_validator("name")
    @classmethod
    def _name_must_not_be_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned


class OpportunityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    company_id: uuid.UUID
    name: str
    stage: str
    space_type: str | None
    owner_user_id: str | None
    win_probability: int
    expected_first_year_amount_fen: int
    membership_tier: str | None
    seats_needed: int | None
    area_sqm: int | None
    expected_move_in_date: date | None
    expected_close_date: date | None
    lost_reason: str | None
    closed_at: datetime | None
    force_reason: str | None
    merged_into_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class MergeRequest(BaseModel):
    master_id: uuid.UUID
    duplicate_ids: list[uuid.UUID] = Field(default_factory=list)
    field_choices: dict[str, Any] | None = None
    confirm: bool = False


class RepointedOut(BaseModel):
    interactions: int
    leads: int


class MergeOut(BaseModel):
    master: OpportunityOut
    merged_ids: list[uuid.UUID]
    stage: str
    win_probability: int
    operation_id: uuid.UUID
    repointed: RepointedOut
