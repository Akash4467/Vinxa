"""CRM connector: send a meeting's decisions and action items to a HubSpot record on request."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from apps.api.security import require_access
from services.integrations.hubspot import CrmError
from services.meetings.crm import CrmClient, CrmExports
from services.meetings.summaries import SummaryNotFoundError
from shared.schemas.crm import CrmNoteOut, CrmObjectType, CrmRecordOut, CrmSendIn, CrmStatus

router = APIRouter(prefix="/api", dependencies=[Depends(require_access)])


def configured_client(request: Request) -> CrmClient:
    client: CrmClient | None = request.app.state.crm
    if client is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "HubSpot is not set up. Add VINXA_HUBSPOT_TOKEN to .env and restart.",
        )
    return client


Client = Annotated[CrmClient, Depends(configured_client)]


@router.get("/crm")
async def crm_status(request: Request) -> CrmStatus:
    return CrmStatus(configured=request.app.state.crm is not None)


@router.get("/crm/records")
async def find_records(
    client: Client,
    object_type: Annotated[CrmObjectType, Query(alias="type")],
    q: Annotated[str, Query(min_length=1, max_length=100)],
) -> list[CrmRecordOut]:
    try:
        found = await client.search(object_type, q.strip())
    except CrmError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
    return [CrmRecordOut(id=r.id, label=r.label, detail=r.detail) for r in found]


@router.get("/meetings/{meeting_id}/crm")
async def sent_notes(meeting_id: UUID, request: Request) -> list[CrmNoteOut]:
    async with request.app.state.sessions() as session:
        return await CrmExports(session, request.app.state.crm).sent(meeting_id)


@router.post("/meetings/{meeting_id}/crm", status_code=status.HTTP_201_CREATED)
async def send_notes(
    meeting_id: UUID, target: CrmSendIn, client: Client, request: Request, response: Response
) -> CrmNoteOut:
    """201 with the new note; 200 with the earlier one if this record already has it."""
    async with request.app.state.sessions() as session:
        try:
            note, created = await CrmExports(session, client).send(meeting_id, target)
        except SummaryNotFoundError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This meeting has no notes yet to send."
            ) from error
        except CrmError as error:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
    if not created:
        response.status_code = status.HTTP_200_OK
    return note
