import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="User query sent from frontend widget",
    )
    session_id: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Client-generated session identifier for conversation continuity. "
        "If omitted, the server generates one and returns it.",
    )

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message must not be empty")
        if "\x00" in value:
            raise ValueError("message contains unsupported control characters")
        return value

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        if not SESSION_ID_PATTERN.fullmatch(value):
            raise ValueError(
                "session_id must be 1-64 characters using letters, numbers, underscores or hyphens"
            )
        return value


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(..., max_length=64)

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        value = value.strip()
        if not SESSION_ID_PATTERN.fullmatch(value):
            raise ValueError(
                "session_id must be 1-64 characters using letters, numbers, underscores or hyphens"
            )
        return value


class ChatResponse(BaseModel):
    answer: str = Field(..., description="Generated answer or fallback response")
    sources_found: bool = Field(..., description="Flag indicating if relevant context was matched")
    session_id: str = Field(..., description="Session identifier — echo this back on the next request")
