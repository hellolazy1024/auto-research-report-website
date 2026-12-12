"""Cookie/CSRF-authenticated file API. Upload bodies are streamed, never multipart-spooled publicly."""

import asyncio
import hashlib
import json
import os
import re
import stat
import threading
import weakref
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from ..agent_runtime.api import strict_body
from ..agent_runtime.sse import AgentRuntimeError
from .errors import fail
from .page_transport import extract_page, page_unavailable
from .service import LocalFileService


class FileStreamingResponse(StreamingResponse):
    """Close owned files even if sending headers fails before iteration starts."""

    def __init__(self, *args, close, **kwargs):
        super().__init__(*args, **kwargs)
        self._close_file = weakref.finalize(self, close)

    def close(self):
        self._close_file()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.close()


class FileRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def protected(request):
            try:
                config = getattr(request.app.state, "workbench_config", None)
                if request.method not in {"GET", "HEAD"} and config is not None:
                    from ..archive_backup import RECOVERY_GENERATION_BLOCK

                    if config.maintenance or (config.data_dir / RECOVERY_GENERATION_BLOCK).exists():
                        raise fail("storage_unavailable")
                response = await handler(request)
            except (HTTPException, AgentRuntimeError) as error:
                response = JSONResponse(
                    dict(detail=error.detail), status_code=error.status_code, headers=error.headers
                )
            except Exception:
                error = fail("storage_unavailable")
                response = JSONResponse(dict(detail=error.detail), status_code=error.status_code)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Vary"] = "Cookie"
            return response

        return protected


def parameters(request, allowed):
    params = dict(request.query_params)
    if set(params) - set(allowed) or any(len(request.query_params.getlist(k)) != 1 for k in params):
        raise fail("invalid_request")
    return params


def pagination(params):
    def number(key, default, minimum, maximum):
        raw = params.get(key, str(default))
        if (
            not raw.isascii()
            or not raw.isdigit()
            or len(raw) > 8
            or not minimum <= int(raw) <= maximum
        ):
            raise fail("invalid_request")
        return int(raw)

    return dict(limit=number("limit", 50, 1, 100), offset=number("offset", 0, 0, 100000))


def read_context(params):
    if set(params) & {"sessionId"} and params.get("manage") == "true":
        raise fail("invalid_request")
    if "manage" in params and params["manage"] not in {"true", "false"}:
        raise fail("invalid_request")
    return dict(session_id=params.get("sessionId"), manage=params.get("manage") == "true")


def build_local_files_router(
    *, runtime_router, member_dependency, control_store, kb_store, clock, tree_cache=None
):
    router = APIRouter(route_class=FileRoute)
    service = LocalFileService(control_store, kb_store, clock=clock, tree_cache=tree_cache)
    router.service = service
    auth = runtime_router.authenticate

    def authenticate(request, member):
        return auth(request, member, write=request.method not in {"GET", "HEAD"})[0]

    def administrator(request, member):
        owner = authenticate(request, member)
        with control_store.connection() as db:
            role = db.execute(
                "SELECT role,status FROM wb_auth_members WHERE user_id=?", (owner,)
            ).fetchone()
        if role is None or role["status"] != "active" or role["role"] != "admin":
            raise fail("forbidden")
        return owner

    @router.get("/api/agent/local-files/limits")
    async def limits(request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        parameters(request, set())
        return service.usage(owner)

    @router.get("/api/admin/local-files/limits")
    async def admin_limits(request: Request, member=Depends(member_dependency)):
        administrator(request, member)
        parameters(request, set())
        return dict(limits=service.limits())

    @router.put("/api/admin/local-files/limits")
    async def update_limits(request: Request, member=Depends(member_dependency)):
        administrator(request, member)
        parameters(request, set())
        body = await strict_body(
            request,
            {"singleFileBytes", "accountBytes", "accountFiles"},
            {"singleFileBytes", "accountBytes", "accountFiles"},
        )
        administrator(request, member)
        return service.set_limits(body)

    @router.post("/api/agent/local-files", status_code=202)
    async def upload(request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        params = parameters(request, {"filename", "sessionId", "studyId"})
        if ("sessionId" in params) == ("studyId" in params) or "filename" not in params:
            raise fail("invalid_request")
        keys = request.headers.getlist("idempotency-key")
        lengths = request.headers.getlist("content-length")
        types = request.headers.getlist("content-type")
        if (
            len(keys) != 1
            or len(types) > 1
            or len(lengths) > 1
            or (lengths and (not lengths[0].isdigit() or len(lengths[0]) > 12))
        ):
            raise fail("invalid_request")
        length = int(lengths[0]) if lengths else None
        target = (
            dict(scope="session", sessionId=params["sessionId"])
            if "sessionId" in params
            else dict(scope="study", studyId=params["studyId"])
        )
        admission = await run_in_threadpool(
            service.begin,
            owner,
            params["filename"],
            types[0] if types else "",
            keys[0],
            target,
            length,
        )
        size = 0
        digest = hashlib.sha256()
        descriptor = None
        first = bytearray()
        try:
            with service.directory(owner) as directory:
                descriptor = os.open(
                    admission["uploadId"] + ".part",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory,
                )
            async with asyncio.timeout(120):
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > admission["limits"]["singleFileBytes"][admission["format"]]:
                        raise fail("file_too_large")
                    digest.update(chunk)
                    if len(first) < 8192:
                        first.extend(chunk[: 8192 - len(first)])
                    view = memoryview(chunk)
                    while view:
                        count = os.write(descriptor, view)
                        view = view[count:]
            if length is not None and size != length:
                raise fail("invalid_content")
            if admission["format"] == "pdf" and not bytes(first).lstrip().startswith(b"%PDF-"):
                raise fail("invalid_content")
            if admission["format"] != "pdf":
                # Full strict validation is performed by the child; reject obvious
                # binary/mismatched input at admission without decoding a split codepoint.
                if (
                    bytes(first).startswith((b"%PDF-", b"PK\x03\x04", b"\x89PNG"))
                    or b"\x00" in first
                    and not bytes(first).startswith((b"\xff\xfe", b"\xfe\xff"))
                ):
                    raise fail("invalid_content")
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = None
            authenticate(request, member)
            service.target(owner, target)
            return await run_in_threadpool(
                service.finish, owner, admission, digest.hexdigest(), size
            )
        finally:
            if descriptor is not None:
                os.close(descriptor)
            await run_in_threadpool(service.abort, owner, admission)

    @router.get("/api/agent/local-files")
    async def listing(request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        params = parameters(request, {"sessionId", "studyId", "limit", "offset"})
        if "sessionId" in params and "studyId" in params:
            raise fail("invalid_request")
        return service.list(
            owner,
            session_id=params.get("sessionId"),
            study_id=params.get("studyId"),
            **pagination(params),
        )

    @router.get("/api/agent/local-files/{file_id}")
    async def detail(file_id: str, request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        params = parameters(request, {"sessionId", "studyId"})
        if "sessionId" in params and "studyId" in params:
            raise fail("invalid_request")
        return service.detail(
            owner, file_id, session_id=params.get("sessionId"), study_id=params.get("studyId")
        )

    @router.get("/api/agent/local-files/{file_id}/reader")
    async def reader(file_id: str, request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        params = parameters(request, {"sessionId", "studyId"})
        if "sessionId" in params and "studyId" in params:
            raise fail("invalid_request")
        return service.reader(
            owner, file_id, session_id=params.get("sessionId"), study_id=params.get("studyId")
        )

    @router.post("/api/agent/local-files/{file_id}/bindings")
    async def bind(file_id: str, request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        parameters(request, set())
        body = await strict_body(request, {"scope", "sessionId", "studyId"}, {"scope"})
        authenticate(request, member)
        return service.bind(owner, file_id, body)

    @router.delete("/api/agent/local-files/{file_id}/bindings/{binding_id}")
    async def unbind(
        file_id: str, binding_id: str, request: Request, member=Depends(member_dependency)
    ):
        owner = authenticate(request, member)
        parameters(request, set())
        return service.unbind(owner, file_id, binding_id)

    @router.post("/api/agent/local-files/{file_id}/retry")
    async def retry(file_id: str, request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        parameters(request, set())
        body = await strict_body(request, {"retryMissing"}, optional=True)
        if "retryMissing" in body and type(body["retryMissing"]) is not bool:
            raise fail("invalid_request")
        authenticate(request, member)
        return service.retry(owner, file_id, retry_missing=body.get("retryMissing", False))

    @router.delete("/api/agent/local-files/{file_id}")
    async def delete(file_id: str, request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        parameters(request, set())
        return await run_in_threadpool(service.delete, owner, file_id)

    @router.get("/api/agent/local-files/{file_id}/content")
    async def content(file_id: str, request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        params = parameters(request, {"sessionId", "manage", "parseVersion", "limit", "offset"})
        return service.content(
            owner,
            file_id,
            **read_context(params),
            version=params.get("parseVersion"),
            **pagination(params),
        )

    @router.get("/api/agent/local-files/{file_id}/locations/{location_id}")
    async def location(
        file_id: str, location_id: str, request: Request, member=Depends(member_dependency)
    ):
        owner = authenticate(request, member)
        params = parameters(request, {"sessionId", "manage"})
        return service.location(owner, file_id, location_id, **read_context(params))

    def authorized_original(owner, file_id, context, version):
        with kb_store.connection(owner) as db:
            file = service.authorize(owner, db, file_id, **context)
            if (
                version
                and not db.execute(
                    "SELECT 1 FROM local_file_locations WHERE file_id=? AND parse_version=? LIMIT 1",
                    (file_id, version),
                ).fetchone()
            ):
                raise fail("location_unavailable")
            return file

    def original_descriptor(owner, file_id, file):
        descriptor = None
        try:
            with service.directory(owner) as directory:
                try:
                    descriptor = os.open(
                        file_id + ".raw", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory
                    )
                except FileNotFoundError:
                    raise fail("not_found") from None
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != file["byte_length"]
            ):
                raise fail("storage_unavailable")
            return descriptor, info
        except BaseException:
            if descriptor is not None:
                os.close(descriptor)
            raise

    @router.api_route("/api/agent/local-files/{file_id}/pages/{page}", methods=["GET", "HEAD"])
    async def page_original(
        file_id: str, page: str, request: Request, member=Depends(member_dependency)
    ):
        owner = authenticate(request, member)
        params = parameters(request, {"sessionId", "manage", "parseVersion"})
        context = read_context(params)
        version = params.get("parseVersion")
        if (
            not version
            or not page.isascii()
            or not page.isdigit()
            or len(page) > 8
            or int(page) < 1
        ):
            raise fail("invalid_request")
        page_no = int(page)
        file = authorized_original(owner, file_id, context, version)
        if file["format"] != "pdf":
            raise page_unavailable("unsupported_format")
        # Published coverage is the cheap physical page-count check. Old versions
        # without that metadata are probed in the same bounded child, not parsed
        # in the API process. Do not infer total pages from indexed text alone.
        with kb_store.connection(owner) as db:
            coverage = db.execute(
                "SELECT coverage_json FROM local_file_versions WHERE file_id=? AND parse_version=?",
                (file_id, version),
            ).fetchone()
        metadata = (
            json.loads(coverage[0])
            if coverage
            else (json.loads(file["coverage_json"]) if file["parse_version"] == version else {})
        )
        total_pages = metadata.get("totalPages")
        known_count = type(total_pages) is int and total_pages > 0
        if known_count and page_no > total_pages:
            raise fail("not_found")
        descriptor, info = original_descriptor(owner, file_id, file)
        output = None

        def close():
            nonlocal descriptor, output
            original_fd, artifact = descriptor, output
            descriptor = output = None
            try:
                if artifact is not None:
                    artifact.close()
            finally:
                if original_fd is not None:
                    os.close(original_fd)

        async def produce(*, probe=False):
            # A cancelled HTTP task may stop awaiting its thread. Give that
            # thread an independently owned duplicate, so closing the request's
            # FD cannot make a delayed child inherit an unrelated reused FD.
            original = os.fdopen(os.dup(descriptor), "rb")

            def work():
                try:
                    return extract_page(original.fileno(), page_no, probe=probe)
                finally:
                    original.close()

            # If abandoned, PageOutput's finalizer also closes its anonymous
            # output and releases the slot when the worker's result is dropped.
            return await run_in_threadpool(work)

        def revalidate():
            authenticate(request, member)
            authorized_original(owner, file_id, context, version)
            current = os.fstat(descriptor)
            if (
                current.st_nlink != 1
                or current.st_size != info.st_size
                or current.st_mtime_ns != info.st_mtime_ns
                or current.st_ctime_ns != info.st_ctime_ns
            ):
                raise fail("storage_unavailable")

        try:
            if request.method == "HEAD":
                if not known_count:
                    await produce(probe=True)
                revalidate()
                response = Response(media_type="application/pdf")
                del response.headers["Content-Length"]
                close()
                return response
            output = await produce()
            # A delete, revoked binding, expired login or retired version during
            # extraction must be rejected before any PDF response is returned.
            revalidate()
            size = os.fstat(output.descriptor).st_size

            async def stream():
                try:
                    offset = 0
                    while offset < size:
                        revalidate()
                        chunk = os.pread(output.descriptor, min(65536, size - offset), offset)
                        if not chunk:
                            raise fail("storage_unavailable")
                        offset += len(chunk)
                        yield chunk
                finally:
                    close()

            return FileStreamingResponse(
                stream(),
                close=close,
                media_type="application/pdf",
                headers={
                    "Content-Length": str(size),
                    "Content-Disposition": "inline; filename*=UTF-8''"
                    + quote(f"{file['filename']}-page-{page_no}.pdf", safe=""),
                },
                background=BackgroundTask(close),
            )
        except BaseException:
            close()
            raise

    @router.get("/api/agent/local-files/{file_id}/original")
    async def original(file_id: str, request: Request, member=Depends(member_dependency)):
        owner = authenticate(request, member)
        params = parameters(request, {"sessionId", "manage", "parseVersion"})
        context = read_context(params)
        file = authorized_original(owner, file_id, context, params.get("parseVersion"))
        descriptor, info = original_descriptor(owner, file_id, file)
        close_lock = threading.Lock()

        def close():
            nonlocal descriptor
            with close_lock:
                owned, descriptor = descriptor, None
            if owned is not None:
                os.close(owned)

        try:
            start, end = 0, info.st_size - 1
            status = 200
            if "range" in request.headers:
                ranges = request.headers.getlist("range")
                match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", ranges[0])
                if (
                    len(ranges) != 1
                    or not match
                    or not any(match.groups())
                    or any(len(value) > 20 for value in match.groups())
                ):
                    raise HTTPException(416, headers={"Content-Range": f"bytes */{info.st_size}"})
                left, right = match.groups()
                if left:
                    start = int(left)
                    end = min(int(right), end) if right else end
                else:
                    start = max(0, info.st_size - int(right))
                if not 0 <= start <= end < info.st_size:
                    raise HTTPException(416, headers={"Content-Range": f"bytes */{info.st_size}"})
                status = 206

            async def stream():
                offset = start
                try:
                    while offset <= end:
                        authenticate(request, member)
                        with kb_store.connection(owner) as db:
                            service.authorize(owner, db, file_id, **context)
                        chunk = os.pread(descriptor, min(65536, end - offset + 1), offset)
                        if not chunk:
                            break
                        offset += len(chunk)
                        yield chunk
                finally:
                    close()

            headers = {
                "Accept-Ranges": "bytes",
                "Content-Length": str(end - start + 1),
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(file["filename"], safe=""),
            }
            if status == 206:
                headers["Content-Range"] = f"bytes {start}-{end}/{info.st_size}"
            return FileStreamingResponse(
                stream(),
                close=close,
                status_code=status,
                headers=headers,
                media_type="application/pdf"
                if file["format"] == "pdf"
                else "application/octet-stream",
                background=BackgroundTask(close),
            )
        except BaseException:
            close()
            raise

    return router
