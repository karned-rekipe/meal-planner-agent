from datetime import date

from pydantic import BaseModel, Field, model_validator


class ConversationTurnSchema(BaseModel):
    conversation_id: str = Field(..., min_length=1, max_length=120)
    message: str = Field(..., min_length=1, max_length=4000)
    plan_uuid: str | None = None
    date_start: date | None = None
    date_end: date | None = None

    @model_validator(mode="after")
    def validate_period(self) -> "ConversationTurnSchema":
        if self.date_start and self.date_end:
            if self.date_end < self.date_start:
                raise ValueError("date_end must be greater than or equal to date_start")
            if (self.date_end - self.date_start).days + 1 > 31:
                raise ValueError("period cannot exceed 31 days")
        return self


class ConfirmProposalSchema(BaseModel):
    conversation_id: str = Field(..., min_length=1, max_length=120)
    proposal_id: str = Field(..., min_length=1, max_length=120)
    expected_version: int | None = Field(default=None, ge=1)


class CancelProposalSchema(BaseModel):
    conversation_id: str = Field(..., min_length=1, max_length=120)
    proposal_id: str = Field(..., min_length=1, max_length=120)
