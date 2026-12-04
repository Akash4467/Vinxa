"""HubSpot CRM: find a contact, company or deal and add a meeting note to its timeline.

Only called when the user presses "Send to HubSpot". Uses a private app token (VINXA_HUBSPOT_TOKEN)
and the CRM v3 objects API; the note is linked with the v4 "default" association, which needs no
association type ids. Errors carry a message that is safe to show.
"""

import asyncio
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

from shared.schemas.crm import CrmObjectType
from shared.settings import is_loopback

SEARCH_LIMIT = 10
NOTE_LIMIT = 65_536  # characters HubSpot accepts in a note body
_PROPERTIES: dict[str, list[str]] = {
    "contacts": ["firstname", "lastname", "email"],
    "companies": ["name", "domain"],
    "deals": ["dealname", "dealstage"],
}


class CrmError(Exception):
    """The CRM refused or could not be reached; the message is safe to show to users."""


@dataclass(frozen=True, slots=True)
class CrmRecord:
    id: str
    label: str
    detail: str | None


def _record(object_type: str, found: dict[str, Any]) -> CrmRecord:
    properties = found.get("properties") or {}
    if object_type == "contacts":
        name = " ".join(filter(None, (properties.get("firstname"), properties.get("lastname"))))
        label, detail = name or properties.get("email") or "", properties.get("email")
    elif object_type == "companies":
        label, detail = properties.get("name") or "", properties.get("domain")
    else:
        label, detail = properties.get("dealname") or "", properties.get("dealstage")
    record_id = str(found["id"])
    return CrmRecord(record_id, label or f"#{record_id}", detail if detail != label else None)


class HubSpotClient:
    name = "hubspot"

    def __init__(self, token: str, base_url: str = "https://api.hubapi.com", timeout: float = 15):
        parts = urlsplit(base_url)
        if parts.scheme != "https" and not (
            parts.scheme == "http" and is_loopback(parts.hostname or "")
        ):
            raise ValueError("The HubSpot address must use https.")  # the token travels with it
        self._token = token
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    async def search(self, object_type: CrmObjectType, query: str) -> list[CrmRecord]:
        body = {"query": query, "limit": SEARCH_LIMIT, "properties": _PROPERTIES[object_type]}
        reply = await self._call("POST", f"/crm/v3/objects/{object_type}/search", body)
        return [_record(object_type, found) for found in reply.get("results", [])]

    async def add_note(
        self, object_type: CrmObjectType, object_id: str, body: str, when: datetime
    ) -> str:
        """Create a note on the record's timeline and return its id."""
        properties = {
            "hs_note_body": body[:NOTE_LIMIT],
            "hs_timestamp": str(int(when.timestamp() * 1000)),
        }
        note = await self._call("POST", "/crm/v3/objects/notes", {"properties": properties})
        note_id = str(note["id"])
        link = (
            f"/crm/v4/objects/notes/{note_id}/associations/default/{object_type}/{quote(object_id)}"
        )
        try:
            await self._call("PUT", link, None)
        except CrmError:
            await self._remove_note(note_id)  # no note left behind on nobody's timeline
            raise
        return note_id

    async def _remove_note(self, note_id: str) -> None:
        try:
            await self._call("DELETE", f"/crm/v3/objects/notes/{note_id}", None)
        except CrmError:
            pass  # the link error is the one worth reporting

    async def _call(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        return await asyncio.to_thread(self._call_sync, method, path, body)

    def _call_sync(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 (scheme checked in __init__)
            self._base + path,
            json.dumps(body).encode() if body is not None else None,
            {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                text = response.read()
        except urllib.error.HTTPError as error:
            raise CrmError(_explain(error.code)) from error
        except (urllib.error.URLError, TimeoutError) as error:
            raise CrmError(
                "HubSpot could not be reached. Check the internet connection."
            ) from error
        if not text:
            return {}
        try:
            reply: dict[str, Any] = json.loads(text)
        except ValueError as error:
            raise CrmError("HubSpot sent an unreadable answer.") from error
        return reply


def _explain(code: int) -> str:
    if code in (401, 403):
        return "HubSpot refused the token. Check VINXA_HUBSPOT_TOKEN and its scopes."
    if code == 404:
        return "HubSpot could not find that record."
    if code == 429:
        return "HubSpot is limiting requests. Try again in a minute."
    return f"HubSpot answered with HTTP {code}."
