from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from shared.schemas.meetings import FromRow

CrmObjectType = Literal["contacts", "companies", "deals"]
RecordId = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,20}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class CrmStatus(BaseModel):
    provider: Literal["hubspot"] = "hubspot"
    configured: bool


class CrmRecordOut(BaseModel):
    id: str
    label: str
    detail: str | None = None


class CrmSendIn(BaseModel):
    object_type: CrmObjectType
    object_id: RecordId
    label: Label
    """What the user picked, shown later as "sent to ..."; HubSpot is not asked again for it."""


class CrmNoteOut(FromRow):
    id: UUID
    provider: str
    object_type: str
    object_id: str
    label: str
    note_id: str
    created_at: datetime
