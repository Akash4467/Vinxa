from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status

from apps.api.security import require_access
from services.meetings.vocabulary import TermExistsError, VocabularyService
from shared.schemas.vocabulary import VocabularyTermIn, VocabularyTermOut

router = APIRouter(prefix="/api/vocabulary", dependencies=[Depends(require_access)])


async def vocabulary_service(request: Request) -> AsyncIterator[VocabularyService]:
    async with request.app.state.sessions() as session:
        yield VocabularyService(session)


Service = Annotated[VocabularyService, Depends(vocabulary_service)]


@router.get("")
async def list_terms(service: Service) -> list[VocabularyTermOut]:
    return await service.all()


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_term(data: VocabularyTermIn, service: Service) -> VocabularyTermOut:
    try:
        return await service.create(data)
    except TermExistsError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, "This term already exists.") from error


@router.delete("/{term_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_term(term_id: UUID, service: Service) -> None:
    if not await service.delete(term_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
