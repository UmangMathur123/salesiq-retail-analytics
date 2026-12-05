"""Pydantic request and response schemas for /api/v1 endpoints."""

import datetime as dt

from app.db.models import AlertStatus, UserRole
from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    user_id: str
    workspace_id: str
    email: str
    role: UserRole
    active: bool
    created_at: dt.datetime


class LoginResponse(BaseModel):
    access_token: str
    csrf_token: str
    expires_at: dt.datetime
    user: UserOut


class UserCreateRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: UserRole = UserRole.VIEWER


class UserUpdateRequest(BaseModel):
    role: UserRole | None = None
    active: bool | None = None


class PriceScenarioRequest(BaseModel):
    store_id: str = "CA_1"
    item_id: str
    planned_price: float = Field(gt=0)


class InventoryInputRequest(BaseModel):
    scenario_id: str = "default"
    store_id: str = "CA_1"
    item_id: str
    on_hand: float = Field(ge=0)
    on_order: float = Field(ge=0, default=0.0)
    lead_time_days: int = Field(ge=1, le=30, default=3)
    service_level: float = Field(ge=0.5, le=0.995, default=0.95)
    ordering_cost: float = Field(ge=0, default=25.0)
    holding_cost_per_unit_day: float = Field(ge=0, default=0.05)
    stockout_cost_per_unit: float = Field(ge=0, default=4.0)


class InventorySimulationRequest(BaseModel):
    store_id: str = "CA_1"
    item_id: str
    starting_stock: float = Field(ge=0, default=50.0)
    lead_time_days: int = Field(ge=1, le=30, default=3)
    service_level: float = Field(ge=0.5, le=0.995, default=0.95)
    ordering_cost: float = Field(ge=0, default=25.0)
    holding_cost_per_unit_day: float = Field(ge=0, default=0.05)
    stockout_cost_per_unit: float = Field(ge=0, default=4.0)


class AlertPatchRequest(BaseModel):
    status: AlertStatus


class PipelineRunRequest(BaseModel):
    type: str = Field(default="ingest_and_score", pattern="^(ingest|train|score|ingest_and_score|replay)$")
    retrain: bool = False
    max_day_num: int | None = Field(default=None, ge=60)


class AssistantQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
