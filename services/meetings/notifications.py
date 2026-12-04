import asyncio
import logging
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import asyncpg
from sqlalchemy import make_url

logger = logging.getLogger(__name__)

CHANNEL = "meeting_changed"
RETRY_SECONDS = 2


class MeetingChanges:
    """Wakes subscribers when a meeting changes in any process, via PostgreSQL LISTEN/NOTIFY.

    A wake-up carries no data: subscribers read everything after the revision they have, so a missed
    or repeated wake-up is harmless.
    """

    def __init__(self, database_url: str) -> None:
        url = make_url(database_url).set(drivername="postgresql")
        self._dsn = url.render_as_string(hide_password=False)
        self._subscribers: dict[UUID, set[asyncio.Event]] = defaultdict(set)

    @contextmanager
    def subscribe(self, meeting_id: UUID) -> Iterator[asyncio.Event]:
        changed = asyncio.Event()
        self._subscribers[meeting_id].add(changed)
        try:
            yield changed
        finally:
            self._subscribers[meeting_id].discard(changed)
            if not self._subscribers[meeting_id]:
                del self._subscribers[meeting_id]

    def wake(self, meeting_id: UUID) -> None:
        for changed in self._subscribers.get(meeting_id, ()):
            changed.set()

    async def listen(self) -> None:
        """Run until cancelled, reconnecting after failures."""
        while True:
            try:
                await self._listen_once()
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as error:
                logger.warning("change listener unavailable", extra={"error": str(error)})
            await asyncio.sleep(RETRY_SECONDS)

    async def _listen_once(self) -> None:
        connection = await asyncpg.connect(self._dsn)
        lost = asyncio.Event()
        connection.add_termination_listener(lambda _: lost.set())
        try:
            await connection.add_listener(CHANNEL, self._received)
            # Changes may have been missed while disconnected.
            for meeting_id in list(self._subscribers):
                self.wake(meeting_id)
            await lost.wait()
        finally:
            await connection.close()

    def _received(self, connection: object, pid: int, channel: str, payload: object) -> None:
        self.wake(UUID(str(payload)))
