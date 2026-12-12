"""Relay workbench chat to a fixed Unix socket using a separate request budget."""

import asyncio
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from .auth.service import require_role
from .security import MAX_CHAT_BODY_BYTES, error_response

_MEDIA_TYPE = "application/x-ndjson"
_UNAVAILABLE = "提问服务暂不可用，请稍后重试。"
_ERRORS = {
    400: "请检查提问内容后重试。",
    413: "提问内容过长。",
    415: "请使用 JSON 提交。",
    422: "请检查问题和对话内容后重试。",
    429: "提问服务繁忙或已达使用上限，请稍后重试。",
}


class _ChatStream(StreamingResponse):
    def __init__(self, upstream: httpx.Response, client: httpx.AsyncClient):
        self.client = client
        super().__init__(
            self._read(upstream),
            media_type=_MEDIA_TYPE,
            headers={"X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await asyncio.shield(self.client.aclose())

    @staticmethod
    async def _read(upstream):
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        except httpx.HTTPError:
            # An incomplete stream is reported by the widget if it never receives a done event.
            return


def chat_router(socket_path: Path) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_role("researcher", "maintainer", "admin"))])

    @router.post("/api/chat", include_in_schema=False)
    async def chat(request: Request):
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return error_response(415, "json_required", _ERRORS[415])
        body = await request.body()
        if len(body) > MAX_CHAT_BODY_BYTES:
            return error_response(413, "request_too_large", _ERRORS[413])

        transport = httpx.AsyncHTTPTransport(uds=str(socket_path), trust_env=False)
        client = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(55, connect=5))
        stream = None
        try:
            # Keep Workbench cookies, CSRF tokens, Origin and proxy headers on this side.
            upstream = await client.send(
                client.build_request(
                    "POST",
                    "http://research-chat/api/chat",
                    headers={
                        "Content-Type": "application/json",
                        "Accept": _MEDIA_TYPE,
                        "Connection": "close",
                    },
                    content=body,
                ),
                stream=True,
            )
            if upstream.status_code in _ERRORS:
                response = error_response(
                    upstream.status_code, "chat_rejected", _ERRORS[upstream.status_code]
                )
                retry_after = upstream.headers.get("retry-after", "")
                if upstream.status_code == 429 and retry_after.isascii() and retry_after.isdigit():
                    response.headers["Retry-After"] = retry_after
                return response
            if (
                upstream.status_code == 200
                and upstream.headers.get("content-type", "").split(";", 1)[0] == _MEDIA_TYPE
            ):
                stream = _ChatStream(upstream, client)
                return stream
        except httpx.HTTPError:
            pass
        finally:
            if stream is None:
                await asyncio.shield(client.aclose())
        return error_response(502, "chat_unavailable", _UNAVAILABLE)

    return router
