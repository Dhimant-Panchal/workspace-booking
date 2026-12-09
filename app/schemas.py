from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def _ensure_timezone_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value


class BookingCreate(BaseModel):
    room_id: int = Field(gt=0)
    user_id: int = Field(gt=0)
    attendee_count: int = Field(gt=0)
    start_time: datetime
    end_time: datetime
    idempotency_key: str = Field(min_length=1)

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("idempotency_key must not be blank")
        return stripped

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_timezone_aware(cls, value: datetime) -> datetime:
        return _ensure_timezone_aware(value)

    @model_validator(mode="after")
    def validate_time_range(self) -> BookingCreate:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self


class BookingUpdate(BaseModel):
    room_id: int | None = Field(default=None, gt=0)
    attendee_count: int | None = Field(default=None, gt=0)
    start_time: datetime | None = None
    end_time: datetime | None = None

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_timezone_aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _ensure_timezone_aware(value)

    @model_validator(mode="after")
    def validate_update(self) -> BookingUpdate:
        if (
            self.room_id is None
            and self.attendee_count is None
            and self.start_time is None
            and self.end_time is None
        ):
            raise ValueError("at least one field must be provided for update")
        if (
            self.start_time is not None
            and self.end_time is not None
            and self.end_time <= self.start_time
        ):
            raise ValueError("end_time must be after start_time")
        return self


class BookingResponse(BaseModel):
    id: int
    room_id: int
    user_id: int
    idempotency_key: str
    attendee_count: int
    start_utc: datetime
    end_utc: datetime
    status: Literal["CONFIRMED", "CANCELLED"]
    created_at: datetime


class RoomResponse(BaseModel):
    id: int
    location_id: int
    location_name: str
    location_timezone: str
    name: str
    capacity: int


class UserResponse(BaseModel):
    id: int
    email: str
    full_name: str


class ResetResponse(BaseModel):
    status: Literal["reset"]
