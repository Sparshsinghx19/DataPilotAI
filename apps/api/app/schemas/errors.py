"""Standard error envelope returned by every failing API request."""

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    """A single field-level problem, e.g. one failed validation rule."""

    field: str | None = Field(
        default=None, description="Dotted location of the problem, e.g. 'query.limit'."
    )
    message: str
    type: str | None = Field(default=None, description="Machine-readable error type.")


class ErrorBody(BaseModel):
    code: str = Field(description="Stable machine-readable error code, e.g. 'not_found'.")
    message: str = Field(description="Human-readable summary safe to show to users.")
    request_id: str | None = Field(
        default=None, description="Correlates with server logs and the X-Request-ID header."
    )
    details: list[ErrorDetail] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    error: ErrorBody
