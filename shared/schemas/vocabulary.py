from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from shared.schemas.meetings import FromRow

Phrase = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]


class VocabularyCategory(StrEnum):
    COMPANY = "company"
    PRODUCT = "product"
    TECHNICAL = "technical"
    ACRONYM = "acronym"
    DOMAIN = "domain"


class VocabularyTermIn(BaseModel):
    term: Phrase
    category: VocabularyCategory
    variants: list[Phrase] = Field(default=[], max_length=20)
    """Misrecognitions to replace with `term` in the normalized transcript."""

    @model_validator(mode="after")
    def distinct_variants(self) -> Self:
        seen = {self.term.casefold()}
        for variant in self.variants:
            if variant.casefold() in seen:
                raise ValueError(f"'{variant}' repeats the term or another variant")
            seen.add(variant.casefold())
        return self


class VocabularyTermOut(FromRow):
    id: UUID
    term: str
    category: str
    variants: list[str]
    created_at: datetime
