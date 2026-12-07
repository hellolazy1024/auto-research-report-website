"""Narrow loopback engine callback; no browser sessions or user content accepted."""

import asyncio
import hmac
import json

from starlette.responses import JSONResponse

from .archive_backup import RECOVERY_GENERATION_BLOCK
from .site_budget import MESSAGE, SiteBudgetError


class SiteBudgetBoundary:
    def __init__(self, app, *, owner, config):
        self.app, self.owner, self.config = app, owner, config

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/internal/site-budget/"):
            return await self.app(scope, receive, send)
        headers = scope.get("headers", [])
        credentials = [v for k, v in headers if k == b"authorization"]
        engine = self.config.engine
        code, status, result = "server_auth_required", 401, None
        if (
            engine is not None
            and scope.get("client", (None,))[0] in {"127.0.0.1", "::1"}
            and len(credentials) == 1
            and hmac.compare_digest(credentials[0], b"Bearer " + engine.token.encode("ascii"))
            and not any(k in {b"cookie", b"origin"} for k, _ in headers)
        ):
            try:
                if (
                    self.config.maintenance
                    or (self.config.data_dir / RECOVERY_GENERATION_BLOCK).exists()
                ):
                    raise SiteBudgetError("storage_unavailable")
                if scope["method"] != "POST":
                    raise ValueError
                body = bytearray()
                async with asyncio.timeout(10):
                    while True:
                        part = await receive()
                        if part["type"] == "http.disconnect":
                            return
                        body.extend(part.get("body", b""))
                        if len(body) > 2048:
                            raise ValueError
                        if not part.get("more_body", False):
                            break
                value = json.loads(body)
                if not isinstance(value, dict):
                    raise ValueError
                wallet = self.owner.state.site_budget
                action = path.removeprefix("/internal/site-budget/")
                fields = {
                    "reserve": {"identity", "tokens", "cost_nusd"},
                    "sent": {"identity"},
                    "settle": {"identity", "tokens", "cost_nusd", "not_sent"},
                }
                if action not in fields or set(value) != fields[action]:
                    raise ValueError
                value["track"] = "research"
                result = await asyncio.to_thread(getattr(wallet, action), **value)
                status = 200
            except SiteBudgetError as exc:
                code = exc.code
                status = 429 if code == "site_budget_exhausted" else 503
            except (ValueError, TypeError, TimeoutError):
                code, status = "invalid_request", 400
            except Exception:
                code, status = "storage_unavailable", 503
        response = JSONResponse(
            {"result": result}
            if status == 200
            else {"detail": {"code": code, "message": MESSAGE if status == 429 else code}},
            status_code=status,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
        await response(scope, receive, send)
