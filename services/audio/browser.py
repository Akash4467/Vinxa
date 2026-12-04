from collections.abc import AsyncIterator, Awaitable, Callable

from services.audio.source import AudioChunk
from shared.protocols.frames import AudioFrame, FrameFlags


class BrowserAudioSource:
    """Audio frames from a WebSocket. Text messages on the same socket go to `on_command`.

    Takes a receive function instead of a socket, so it depends on no web framework. `receive`
    returns None when the client has left.
    """

    def __init__(
        self,
        receive: Callable[[], Awaitable[bytes | str | None]],
        on_command: Callable[[str], Awaitable[None]],
    ) -> None:
        self._receive = receive
        self._on_command = on_command

    async def chunks(self) -> AsyncIterator[AudioChunk]:
        while (message := await self._receive()) is not None:
            if isinstance(message, str):
                await self._on_command(message)
            else:
                frame = AudioFrame.unpack(message)
                yield AudioChunk(frame.sample_offset, frame.pcm, skip_kind(frame.flags))


def skip_kind(flags: FrameFlags) -> str | None:
    if flags & FrameFlags.USER_PAUSE:
        return "user_pause"
    return "device_skip" if flags & FrameFlags.DEVICE_SKIP else None
