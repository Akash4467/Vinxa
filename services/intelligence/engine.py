from typing import Protocol

from pydantic import BaseModel


class TextGenerator(Protocol):
    """A local language model that answers with JSON matching `schema`."""

    name: str
    """Model name, stored with what it produced."""

    def generate[T: BaseModel](self, system: str, prompt: str, schema: type[T]) -> T: ...
