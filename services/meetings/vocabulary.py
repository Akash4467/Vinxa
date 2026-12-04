from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from services.meetings.models import VocabularyTerm
from services.transcription.glossary import Glossary, GlossaryTerm
from shared.schemas.vocabulary import VocabularyTermIn, VocabularyTermOut


class TermExistsError(Exception):
    pass


class VocabularyService:
    """The glossary. Changes apply to recordings processed afterwards."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def all(self) -> list[VocabularyTermOut]:
        rows = await self._session.scalars(
            select(VocabularyTerm).order_by(func.lower(VocabularyTerm.term))
        )
        return [VocabularyTermOut.model_validate(row) for row in rows]

    async def create(self, data: VocabularyTermIn) -> VocabularyTermOut:
        term = VocabularyTerm(**data.model_dump())
        self._session.add(term)
        try:
            await self._session.flush()
        except IntegrityError as error:
            await self._session.rollback()
            raise TermExistsError from error
        result = VocabularyTermOut.model_validate(term)
        await self._session.commit()
        return result

    async def delete(self, term_id: UUID) -> bool:
        deleted = await self._session.scalar(
            delete(VocabularyTerm).where(VocabularyTerm.id == term_id).returning(VocabularyTerm.id)
        )
        await self._session.commit()
        return deleted is not None

    async def glossary(self) -> Glossary:
        return Glossary([GlossaryTerm(term.term, term.variants) for term in await self.all()])
