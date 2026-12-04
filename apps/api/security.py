import secrets
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.requests import HTTPConnection
from pydantic import BaseModel, StringConstraints
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from shared.settings import Settings, is_loopback

COOKIE = "vinxa_session"

router = APIRouter()


class Login(BaseModel):
    token: Annotated[str, StringConstraints(max_length=512)]


def token_matches(settings: Settings, candidate: str | None) -> bool:
    if settings.access_token is None or candidate is None:
        return False
    expected = settings.access_token.get_secret_value()
    return secrets.compare_digest(candidate.encode(), expected.encode())


def access_denied(connection: HTTPConnection) -> HTTPException | None:
    """Without a configured token only this machine is allowed, however the server was started."""
    settings: Settings = connection.app.state.settings
    if settings.access_token is None:
        if connection.client and is_loopback(connection.client.host):
            return None
        return HTTPException(status.HTTP_403_FORBIDDEN, "Network access requires an access token.")
    scheme, _, bearer = connection.headers.get("authorization", "").partition(" ")
    candidate = bearer if scheme.lower() == "bearer" else connection.cookies.get(COOKIE)
    if token_matches(settings, candidate):
        return None
    return HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in required.")


def require_access(connection: HTTPConnection) -> None:
    if error := access_denied(connection):
        raise error


@router.post("/api/session", status_code=status.HTTP_204_NO_CONTENT)
async def sign_in(login: Login, request: Request, response: Response) -> None:
    if not token_matches(request.app.state.settings, login.token):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid access token.")
    response.set_cookie(
        COOKIE,
        login.token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )


class OriginMiddleware:
    """Reject browser requests from other sites.

    CORS alone does not stop a foreign page from sending simple POSTs or opening WebSockets to a
    local server. Non-browser clients send no Origin and are unaffected.
    """

    def __init__(self, app: ASGIApp, allowed_origins: list[str]) -> None:
        self._app = app
        self._allowed = set(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or self._is_allowed(HTTPConnection(scope)):
            await self._app(scope, receive, send)
        elif scope["type"] == "websocket":
            await WebSocketClose(code=status.WS_1008_POLICY_VIOLATION)(scope, receive, send)
        else:
            response = JSONResponse({"detail": "Origin not allowed."}, status.HTTP_403_FORBIDDEN)
            await response(scope, receive, send)

    def _is_allowed(self, connection: HTTPConnection) -> bool:
        origin = connection.headers.get("origin")
        if origin is None or origin in self._allowed:
            return True
        return urlsplit(origin).netloc == connection.headers.get("host")
