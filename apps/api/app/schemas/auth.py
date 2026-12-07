"""Authentication and account API contract."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

WorkspaceRole = Literal["owner", "admin", "member", "viewer"]


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    display_name: str | None = Field(default=None, max_length=120)
    captcha_token: str | None = Field(default=None, max_length=2048)


class EmailActionRequest(BaseModel):
    """Resend verification / request a password reset (always answered with 202)."""

    email: str = Field(min_length=1, max_length=320)
    captcha_token: str | None = Field(default=None, max_length=2048)


class TokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=256)


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=128)


class AuthOptionsResponse(BaseModel):
    """Public sign-up and recovery capabilities of this deployment."""

    registration_enabled: bool
    email_verification_required: bool
    password_reset_available: bool
    turnstile_site_key: str | None


class AcceptedResponse(BaseModel):
    status: Literal["accepted"] = "accepted"
    message: str


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class UpdateProfileRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class UserResponse(BaseModel):
    id: UUID
    email: str
    display_name: str | None
    created_at: datetime


class WorkspaceResponse(BaseModel):
    id: UUID
    name: str
    slug: str
    role: WorkspaceRole
    is_personal: bool


class RegisterResponse(BaseModel):
    """``verification_required``: no session yet; a confirmation link was emailed."""

    verification_required: bool
    session: "SessionResponse | None" = None
    message: str | None = None


class SessionResponse(BaseModel):
    user: UserResponse
    workspaces: list[WorkspaceResponse]
    default_workspace_id: UUID | None = Field(
        description="Workspace used when a request sends no X-Workspace-Id header."
    )


RegisterResponse.model_rebuild()
