import uvicorn

from apps.api.main import create_app
from shared.protocols.frames import MAX_FRAME_BYTES
from shared.settings import Settings

if __name__ == "__main__":
    settings = Settings()
    # No reverse proxy is supported, so forwarded client addresses must not be trusted.
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        proxy_headers=False,
        ws_max_size=MAX_FRAME_BYTES,
        log_config=None,
    )
