"""Frozen WP-1/2/3 contracts, hostile candidates, HTTP semantics and lease lifetimes."""

import asyncio
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from starlette.responses import Response

from research_workbench import app as app_module
from research_workbench import report_release as releases
from research_workbench.app import _BoundaryFastAPI, create_app
from research_workbench.auth import AuthConfig
from research_workbench.config import WorkbenchConfig
from research_workbench.report_release import (
    LiveReportsManager,
    ReleaseValidationError,
    SafeDirectory,
    strict_json_loads,
    validate_reports_dir_preflight,
    validate_snapshot,
    validate_snapshot_retention,
)
from research_workbench.security import (
    CSP,
    STATIC_CACHE_MARKER_KEY,
    CacheTier,
    RequestBoundary,
    StaticCacheMarker,
    StaticCacheToken,
)
from research_workbench.web import WorkbenchStaticFiles

ORIGIN = "https://workbench.example"
DAY = "2026-12-01"
VERSION = "a" * 64
DAILY = f"word-reports/{DAY}/{VERSION}/report.json"
COUNTS = {"upstream": 0, "ascend": 0, "papers": 0}
POSIX = pytest.mark.skipif(os.name != "posix", reason="POSIX openat/flock filesystem contract")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def write(root, name, raw):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def web_build(root, files=None, *, compressed=(), immutable=None):
    root.mkdir(parents=True, exist_ok=True)
    files = {"index.html": b"<html>workbench</html>", **(files or {})}
    encodings = {}
    for name in compressed:
        encoded = gzip.compress(files[name], mtime=0)
        gzip_path = f"encoded/{name}.gz"
        files[gzip_path] = encoded
        encodings[name] = {
            "identitySha256": digest(files[name]),
            "identitySize": len(files[name]),
            "gzipPath": gzip_path,
            "gzipSha256": digest(encoded),
            "gzipSize": len(encoded),
        }
    if compressed or immutable is not None:
        manifest = {"format": "research-workbench-encodings-v1", "files": encodings}
        if immutable is not None:
            manifest["immutableAssets"] = immutable
        files["static-encodings.json"] = json_bytes(manifest)
    for name, raw in files.items():
        write(root, name, raw)
    receipt = {
        "format": "research-workbench-web-v1",
        "api": "same-origin",
        "base": "/",
        "mode": "workbench",
        "sourceCommit": "b" * 40,
        "files": {name: digest(raw) for name, raw in files.items()},
    }
    write(root, "workbench-release.json", json_bytes(receipt))
    return files


def static_client(root, *, manager=None):
    token = StaticCacheToken()
    config = SimpleNamespace(origin=ORIGIN, host="workbench.example")
    app = _BoundaryFastAPI(boundary_config=config, static_token=token)
    app.mount("/", WorkbenchStaticFiles(root, cache_token=token, live_reports=manager))
    return TestClient(app, base_url=ORIGIN)


def snapshot_build(reports, *, payload=b"A" * 160000, mutate=None, encodings_manifest=False):
    root = reports / "building"
    root.mkdir(parents=True)
    report = {
        "schemaVersion": 1,
        "day": DAY,
        "sha256": VERSION,
        "title": "Daily",
        "intro": [],
        "counts": COUNTS,
        "warnings": [],
        "sections": [],
    }
    catalog = {
        "schemaVersion": 1,
        "days": {
            DAY: {
                "current": VERSION,
                "versions": [
                    {
                        "sha256": VERSION,
                        "path": DAILY.removeprefix("word-reports/"),
                        "counts": COUNTS,
                    }
                ],
            }
        },
    }
    flow = {
        "schemaVersion": 1,
        "entries": [
            {
                "day": DAY,
                "version": VERSION,
                "stage": "decode",
                "number": "V1",
                "workId": "github:example#1",
                "title": "Example",
            }
        ],
    }
    topics = {
        "schemaVersion": 2,
        "topics": [
            {
                "id": "example",
                "title": "Example",
                "description": "Example",
                "labels": {},
                "coverage": {"firstDay": DAY, "lastDay": DAY, "days": 1, "prs": 0},
                "counts": {"total": 0, "byRepository": {}},
                "entries": [],
            }
        ],
    }
    data = {
        DAILY: json_bytes(report),
        "word-reports/catalog.json": json_bytes(catalog),
        "word-reports/flow-index.json": json_bytes(flow),
        "word-reports/topics.json": json_bytes(topics),
        "word-reports/live.json": payload,
    }
    manifest = {
        "format": "research-workbench-reports-v1",
        "api": "same-origin",
        "base": "/",
        "mode": "workbench",
        "sourceRepository": "intellistream/auto-research-report-website",
        "sourceCommit": digest(payload)[:40],
        "createdAt": "2026-12-01T00:00:00Z",
        "files": {},
        "encodings": {},
        "retainedFrom": [],
    }
    if mutate:
        mutate(data, manifest)
    for name, raw in data.items():
        write(root, name, raw)
        manifest["files"][name] = {"sha256": digest(raw), "size": len(raw)}
    compressed = gzip.compress(data["word-reports/catalog.json"], mtime=0)
    gzip_path = "encoded/word-reports/catalog.json.gz"
    write(root, gzip_path, compressed)
    identity = manifest["files"]["word-reports/catalog.json"]
    encoding = {
        "gzipPath": gzip_path,
        "gzipSha256": digest(compressed),
        "gzipSize": len(compressed),
    }
    manifest["encodings"]["word-reports/catalog.json"] = encoding
    if encodings_manifest:
        raw = json_bytes(
            {
                "format": "research-workbench-encodings-v1",
                "files": {
                    "word-reports/catalog.json": {
                        **encoding,
                        "identitySha256": identity["sha256"],
                        "identitySize": identity["size"],
                    }
                },
            }
        )
        write(root, "static-encodings.json", raw)
        manifest["encodingsManifest"] = {
            "path": "static-encodings.json",
            "sha256": digest(raw),
            "size": len(raw),
        }
    raw = json_bytes(manifest)
    snapshot_id = digest(raw)
    write(root, "word-reports-release.json", raw)
    write(root, "LEASE", b"")
    destination = reports / "snapshots" / snapshot_id
    destination.parent.mkdir(exist_ok=True)
    root.rename(destination)
    return snapshot_id, destination


def activate(reports, snapshot_id):
    write(reports, "NEXT", (snapshot_id + "\n").encode())
    os.replace(reports / "NEXT", reports / "ACTIVE")


def security_headers(response):
    for name, value in {
        "x-content-type-options": "nosniff",
        "referrer-policy": "no-referrer",
        "x-frame-options": "SAMEORIGIN",
        "strict-transport-security": "max-age=31536000",
        "permissions-policy": "camera=(), microphone=(), geolocation=()",
    }.items():
        assert response.headers[name] == value
    assert response.headers["content-security-policy"] == CSP


@pytest.mark.parametrize(
    "name,tier",
    [
        ("index.html", CacheTier.HTML_ENTRY),
        ("", CacheTier.HTML_ENTRY),
        ("assets/index-AbCd1234.js", CacheTier.IMMUTABLE),
        ("assets/index-abcdef12.css", CacheTier.IMMUTABLE),
        (DAILY, CacheTier.IMMUTABLE),
        (f"word-reports/topic-papers/example/{VERSION}/paper.pdf", CacheTier.IMMUTABLE),
        (f"word-reports/topic-reports/example/{VERSION}/report.html", CacheTier.IMMUTABLE),
        (f"group-research/versions/{VERSION}/bundle.json", CacheTier.IMMUTABLE),
        ("word-reports/catalog.json", CacheTier.INDEX_SHORT),
        ("word-reports/flow-index.json", CacheTier.INDEX_SHORT),
        ("word-reports/topics.json", CacheTier.INDEX_SHORT),
        ("group-research/index.json", CacheTier.INDEX_SHORT),
        ("theme-init.js", CacheTier.STATIC_MEDIUM),
        ("evidence/sample.json", CacheTier.STATIC_MEDIUM),
        ("data/sample.json", CacheTier.STATIC_MEDIUM),
        ("assets/app.js", CacheTier.NO_STORE),
        ("assets/logo.png", CacheTier.NO_STORE),
        ("assets/my-script.js", CacheTier.NO_STORE),
        ("assets/index-abcdefgh.js", CacheTier.NO_STORE),
        ("robots.txt", CacheTier.NO_STORE),
        ("word-reports/other.json", CacheTier.NO_STORE),
        (f"word-reports/2026-02-30/{VERSION}/x.json", CacheTier.NO_STORE),
    ],
)
def test_exact_cache_tiers(tmp_path, name, tier):
    web_build(tmp_path, {name or "index.html": b"public bytes"})
    response = static_client(tmp_path).get("/" + name)
    assert response.status_code == 200
    assert response.headers["cache-control"] == tier.value.decode()
    assert "stale-while-revalidate" not in response.headers["cache-control"]
    security_headers(response)


def test_attested_immutable_set_is_exact(tmp_path):
    web_build(
        tmp_path,
        {"assets/explicit.js": b"x", "assets/index-AbCd1234.js": b"y"},
        immutable=["assets/explicit.js"],
    )
    client = static_client(tmp_path)
    assert "immutable" in client.get("/assets/explicit.js").headers["cache-control"]
    assert client.get("/assets/index-AbCd1234.js").headers["cache-control"] == "no-store"


@pytest.mark.parametrize("prefix", ["/", "/word-reports/"])
@pytest.mark.parametrize(
    "name",
    [
        "static-encodings.json",
        "workbench-release.json",
        "word-reports-release.json",
        "LEASE",
        "ACTIVE",
        "encoded",
        "encoded/private.gz",
    ],
)
def test_internal_paths_never_public(tmp_path, prefix, name):
    declared = {"data/a.json": b"{}"}
    if name not in {
        "static-encodings.json",
        "workbench-release.json",
        "encoded",
    } and not name.startswith("encoded/"):
        declared[prefix.lstrip("/") + name] = b"internal"
    web_build(tmp_path, declared, compressed=["data/a.json"])
    response = static_client(tmp_path).get(prefix + name)
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    security_headers(response)


@pytest.mark.parametrize(
    "path",
    [
        "/word-reports/%2e%2e/index.html",
        "/%252e%252e/index.html",
        "/word-reports%5c..%5cindex.html",
        "/%00index.html",
        "/encoded/data/a.json.gz",
        "/word-reports//ACTIVE",
    ],
)
def test_path_canonicalization_never_decodes_twice(tmp_path, path):
    web_build(tmp_path, {"data/a.json": b"{}"}, compressed=["data/a.json"])
    response = static_client(tmp_path).get(path)
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"


@pytest.fixture
def encoded_web(tmp_path):
    name = "word-reports/catalog.json"
    original = json_bytes({"text": "public " * 500})
    files = web_build(tmp_path, {name: original, "image.png": b"PNG"}, compressed=[name])
    return static_client(tmp_path), name, original, files[f"encoded/{name}.gz"]


@pytest.mark.parametrize(
    "accept,encoding,status",
    [
        (None, None, 200),
        ("gzip", "gzip", 200),
        ("gzip;q=0.5", "gzip", 200),
        ("gzip;q=0", None, 200),
        ("gzip;q=invalid", None, 200),
        ("gzip;q=0.5, gzip;q=0", None, 200),
        ("identity;q=0", None, 406),
        ("gzip;q=0, identity;q=0", None, 406),
        ("*;q=0", None, 406),
        ("gzip;q=0.5, identity;q=0.8", None, 200),
        ("gzip;q=0.8, identity;q=0.5", "gzip", 200),
        ("br", None, 200),
        ("br, identity;q=0", None, 406),
        ("*;q=1", "gzip", 200),
        ("*;q=0.5", "gzip", 200),
        ("*;q=0.5, identity;q=0", "gzip", 200),
        ("*;q=0, gzip;q=1", "gzip", 200),
        ("", None, 200),
    ],
)
def test_encoding_quality(encoded_web, accept, encoding, status):
    client, name, original, compressed = encoded_web
    client.headers.pop("accept-encoding", None)
    response = client.get(
        "/" + name, headers={"Accept-Encoding": accept} if accept is not None else {}
    )
    if accept is None:
        assert "accept-encoding" not in response.request.headers
    assert response.status_code == status
    assert response.headers.get("content-encoding") == encoding
    security_headers(response)
    if status == 200:
        assert response.content == original
        assert response.headers["vary"] == "Accept-Encoding"
        selected = compressed if encoding else original
        assert response.headers["content-length"] == str(len(selected))
        assert (
            response.headers["etag"] == f'"sha256-{digest(selected)}{"-gzip" if encoding else ""}"'
        )
    else:
        assert response.headers["cache-control"] == "no-store"
        assert original not in response.content


@pytest.mark.parametrize("accept", ["identity", "gzip"])
def test_conditional_and_head_parity(encoded_web, accept):
    client, name, original, _ = encoded_web
    headers = {"Accept-Encoding": accept}
    first = client.get("/" + name, headers=headers)
    etag = first.headers["etag"]
    assert "last-modified" not in first.headers
    for method in (client.get, client.head):
        for condition in (etag, "W/" + etag, "*", '"other", W/' + etag, '"opaque,comma", ' + etag):
            response = method("/" + name, headers={**headers, "If-None-Match": condition})
            assert response.status_code == 304
            assert response.content == b""
            for key in ("content-length", "content-type", "content-encoding", "accept-ranges"):
                assert key not in response.headers
            for key in ("etag", "vary", "cache-control"):
                assert response.headers[key] == first.headers[key]
            security_headers(response)
        for condition in (
            {"If-None-Match": '"mismatch"'},
            {"If-Modified-Since": "Tue, 01 Dec 2099 00:00:00 GMT"},
            {"If-None-Match": '"mismatch"', "If-Modified-Since": "Tue, 01 Dec 2099 00:00:00 GMT"},
        ):
            response = method("/" + name, headers={**headers, **condition})
            assert response.status_code == 200
    head = client.head("/" + name, headers=headers)
    assert head.content == b""
    for key in (
        "etag",
        "content-type",
        "content-length",
        "content-encoding",
        "vary",
        "accept-ranges",
        "cache-control",
    ):
        assert head.headers.get(key) == first.headers.get(key)
    assert first.content == original


def test_raw_gzip_multiple_fields_and_no_variant(encoded_web):
    client, name, original, compressed = encoded_web
    with client.stream(
        "GET",
        "/" + name,
        headers=[("Accept-Encoding", "br"), ("Accept-Encoding", "gzip, identity;q=0")],
    ) as response:
        raw = b"".join(response.iter_raw())
    assert raw == compressed
    assert gzip.decompress(raw) == original
    identity_tag = f'"sha256-{digest(original)}"'
    mismatch = client.get(
        "/" + name, headers={"Accept-Encoding": "gzip", "If-None-Match": identity_tag}
    )
    assert mismatch.status_code == 200
    assert mismatch.headers["etag"] != identity_tag
    for method in (client.get, client.head):
        identity = method("/image.png")
        assert "vary" not in identity.headers
        identity = method("/image.png", headers={"Accept-Encoding": "gzip;q=0.5"})
        assert identity.status_code == 200
        assert "content-encoding" not in identity.headers
        for accept in ("identity;q=0", "*;q=0.5, identity;q=0"):
            response = method("/image.png", headers={"Accept-Encoding": accept})
            assert response.status_code == 406
            assert response.headers["cache-control"] == "no-store"
            security_headers(response)


@pytest.mark.parametrize(
    "value,start,end", [("bytes=2-9", 2, 9), ("bytes=2-", 2, None), ("bytes=-8", -8, None)]
)
def test_identity_range_and_gzip_ignores_range(encoded_web, value, start, end):
    client, name, original, _ = encoded_web
    response = client.get("/" + name, headers={"Range": value, "Accept-Encoding": "identity"})
    assert response.status_code == 206
    assert response.content == original[start : end + 1 if end is not None else None]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-range"].endswith(f"/{len(original)}")
    assert response.headers["etag"] == f'"sha256-{digest(original)}"'
    compressed = client.get("/" + name, headers={"Range": value, "Accept-Encoding": "gzip"})
    assert compressed.status_code == 200 and compressed.content == original
    assert "accept-ranges" not in compressed.headers
    bad = client.get("/" + name, headers={"Range": "bytes=999999-", "Accept-Encoding": "identity"})
    assert bad.status_code == 416
    assert bad.headers["content-range"] == f"bytes */{len(original)}"
    assert bad.headers["cache-control"] == "no-store"
    security_headers(bad)


async def asgi_messages(
    app,
    *,
    path="/index.html",
    raw_path=None,
    method="GET",
    host=b"workbench.example",
    extra_headers=(),
):
    sent = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "method": method,
        "path": path,
        "root_path": "",
        "query_string": b"",
        "scheme": "https",
        "server": ("workbench.example", 443),
        "headers": [(b"host", host), *extra_headers],
    }
    if raw_path is not None:
        scope["raw_path"] = raw_path

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


@pytest.mark.parametrize(
    "raw_path",
    [
        b"/word-reports%2fcatalog.json",
        b"/word-reports%2Fcatalog.json",
        b"/word-reports%5ccatalog.json",
        b"/word-reports%5Ccatalog.json",
        b"/word-reports/%00catalog.json",
    ],
)
def test_boundary_rejects_encoded_path_separators(raw_path):
    async def downstream(scope, receive, send):
        pytest.fail("an encoded separator reached the downstream app")

    boundary = RequestBoundary(
        downstream, config=SimpleNamespace(origin=ORIGIN, host="workbench.example")
    )
    messages = asyncio.run(
        asgi_messages(boundary, path="/word-reports/catalog.json", raw_path=raw_path)
    )
    assert messages[0]["status"] == 404
    assert (b"cache-control", b"no-store") in messages[0]["headers"]


@pytest.mark.parametrize(
    "path",
    [
        "//api/research/jobs",
        "//api//research/jobs/123/",
        "//docs",
        "//docs//oauth2-redirect/",
        "//redoc/",
        "//openapi.json",
    ],
)
def test_boundary_denies_canonical_private_paths(path):
    async def downstream(scope, receive, send):
        pytest.fail("a denied canonical path reached the downstream app")

    boundary = RequestBoundary(
        downstream, config=SimpleNamespace(origin=ORIGIN, host="workbench.example")
    )
    messages = asyncio.run(asgi_messages(boundary, path=path))
    assert messages[0]["status"] == 404
    assert (b"cache-control", b"no-store") in messages[0]["headers"]


@pytest.mark.parametrize("path,raw_path", [("/bad%path", None), ("/docs", b"%2fdocs")])
def test_boundary_checks_host_before_invalid_path(path, raw_path):
    async def downstream(scope, receive, send):
        pytest.fail("an invalid host reached the downstream app")

    boundary = RequestBoundary(
        downstream, config=SimpleNamespace(origin=ORIGIN, host="workbench.example")
    )
    messages = asyncio.run(
        asgi_messages(boundary, path=path, raw_path=raw_path, host=b"invalid.example")
    )
    assert messages[0]["status"] == 400
    assert (b"cache-control", b"no-store") in messages[0]["headers"]


@pytest.mark.parametrize("header", [None, b"content-security-policy", b"Content-Security-Policy"])
def test_boundary_preserves_downstream_sandbox_csp(header):
    sandbox = (
        b"default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; "
        b"form-action 'none'; frame-ancestors 'self'; sandbox"
    )

    async def downstream(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(header, sandbox)] if header is not None else [],
            }
        )
        await send({"type": "http.response.body", "body": b"<html>private report</html>"})

    boundary = RequestBoundary(
        downstream, config=SimpleNamespace(origin=ORIGIN, host="workbench.example")
    )
    headers = asyncio.run(asgi_messages(boundary))[0]["headers"]
    assert [v for k, v in headers if k.lower() == b"content-security-policy"] == [
        sandbox if header is not None else CSP.encode("ascii")
    ]
    assert (b"cache-control", b"no-store") in headers


@pytest.mark.parametrize(
    "case",
    [
        "wrong_token",
        "wrong_path",
        "wrong_tier",
        "header",
        "cookie",
        "vary_cookie",
        "post",
        "status",
        "api",
        "auth",
        "healthz",
        "readyz",
        "research",
        "mixed_case",
    ],
)
def test_boundary_rejects_forgery_and_private_responses(case, caplog):
    token = StaticCacheToken()
    path = {
        "api": "/api/private",
        "auth": "/auth/private",
        "healthz": "/healthz",
        "readyz": "/readyz/child",
        "research": "/research",
        "mixed_case": "/API//private",
    }.get(case, "/index.html")
    marker = StaticCacheMarker(token, path, CacheTier.IMMUTABLE)
    if case == "wrong_token":
        marker = StaticCacheMarker(StaticCacheToken(), path, CacheTier.IMMUTABLE)
    elif case == "wrong_path":
        marker = StaticCacheMarker(token, "/another", CacheTier.IMMUTABLE)
    elif case == "wrong_tier":
        marker = StaticCacheMarker(token, path, "IMMUTABLE")
    elif case == "header":
        marker = None
    headers = [
        (b"X-Static", b"true"),
        (b"Cache-Control", b"public"),
        (b"Expires", b"tomorrow"),
        (b"CDN-Cache-Control", b"public"),
        (b"Cloudflare-CDN-Cache-Control", b"public"),
        (b"Surrogate-Control", b"public"),
        (b"Pragma", b"cache"),
    ]
    if case == "cookie":
        headers += [(b"Set-Cookie", b"first=1"), (b"set-cookie", b"second=2")]
    if case == "vary_cookie":
        headers += [(b"Vary", b"Accept-Encoding"), (b"vary", b"cookie")]

    async def downstream(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 206 if case == "status" else 200,
                "headers": headers,
                STATIC_CACHE_MARKER_KEY: marker,
            }
        )
        await send({"type": "http.response.body", "body": b"ok", STATIC_CACHE_MARKER_KEY: marker})

    boundary = RequestBoundary(
        downstream,
        config=SimpleNamespace(origin=ORIGIN, host="workbench.example"),
        static_token=token,
    )
    messages = asyncio.run(
        asgi_messages(
            boundary,
            path=path,
            method="POST" if case == "post" else "GET",
            extra_headers=[(b"origin", ORIGIN.encode())],
        )
    )
    start = messages[0]
    assert all(STATIC_CACHE_MARKER_KEY not in message for message in messages)
    assert [(k, v) for k, v in start["headers"] if k.lower() == b"cache-control"] == [
        (b"cache-control", b"no-store")
    ]
    assert not any(
        k.lower()
        in {
            b"expires",
            b"cdn-cache-control",
            b"cloudflare-cdn-cache-control",
            b"surrogate-control",
            b"pragma",
        }
        for k, v in start["headers"]
    )
    if case == "cookie":
        assert [v for k, v in start["headers"] if k.lower() == b"set-cookie"] == [
            b"first=1",
            b"second=2",
        ]
        assert "unexpectedly contained Set-Cookie" in caplog.text
    if case == "vary_cookie":
        assert "unexpectedly contained Vary: Cookie" in caplog.text


@pytest.mark.parametrize("star", [False, True])
def test_boundary_preserves_multi_value_headers(star):
    async def downstream(scope, receive, send):
        headers = [
            (b"Set-Cookie", b"one=1"),
            (b"set-cookie", b"two=2"),
            (b"Link", b"one"),
            (b"Link", b"two"),
            (b"Vary", b"Accept-Encoding, Cookie"),
            (b"vary", b"accept-encoding, Origin"),
            (b"X-Frame-Options", b"unsafe"),
        ]
        if star:
            headers.append((b"vary", b"*"))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    boundary = RequestBoundary(
        downstream, config=SimpleNamespace(origin=ORIGIN, host="workbench.example")
    )
    headers = asyncio.run(asgi_messages(boundary))[0]["headers"]
    assert [v for k, v in headers if k.lower() == b"set-cookie"] == [b"one=1", b"two=2"]
    assert [v for k, v in headers if k.lower() == b"link"] == [b"one", b"two"]
    assert [v for k, v in headers if k.lower() == b"vary"] == [
        b"*" if star else b"Accept-Encoding, Cookie, Origin"
    ]


def test_actual_server_error_middleware_and_private_routes(tmp_path, caplog):
    app = create_app(
        config=WorkbenchConfig(ORIGIN, tmp_path / "private"),
        auth_config=AuthConfig(ORIGIN, "client", "secret", bootstrap_github_id=1),
    )

    @app.get("/boom")
    async def boom():
        raise RuntimeError("SECRET DO NOT LOG")

    @app.get("/api/forged")
    async def forged():
        return Response("private", headers={"Cache-Control": "public", "X-Static": "true"})

    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    for path, status in [
        ("/healthz", 200),
        ("/readyz", 503),
        ("/research", 303),
        ("/missing", 404),
        ("/auth/missing", 404),
        ("/api/forged", 200),
        ("/boom", 500),
    ]:
        response = client.get(path)
        assert response.status_code == status
        assert response.headers["cache-control"] == "no-store"
        security_headers(response)
    assert "SECRET" not in caplog.text
    assert "RuntimeError" in caplog.text
    response = client.post("/healthz", headers={"Origin": ORIGIN})
    assert response.status_code == 405 and response.headers["cache-control"] == "no-store"


def test_boundary_unstarted_error_is_safe_503(caplog):
    async def broken(scope, receive, send):
        raise OSError("PRIVATE FILE PATH")

    app = RequestBoundary(broken, config=SimpleNamespace(origin=ORIGIN, host="workbench.example"))
    messages = asyncio.run(asgi_messages(app))
    assert messages[0]["status"] == 503
    assert (b"cache-control", b"no-store") in messages[0]["headers"]
    assert b"PRIVATE FILE PATH" not in messages[1]["body"]
    assert "PRIVATE FILE PATH" not in caplog.text


@pytest.mark.parametrize(
    "kind",
    ["manifest", "directory", "extra", "missing_coverage", "identity", "gzip_hash", "gzip_content"],
)
def test_web_rejects_unsealed_sidecars(tmp_path, kind):
    if kind in {"manifest", "directory"}:
        web_build(tmp_path)
        if kind == "manifest":
            write(tmp_path, "static-encodings.json", b"{}")
        else:
            (tmp_path / "encoded").mkdir()
    else:
        web_build(tmp_path, {"data/a.json": b"{}"}, compressed=["data/a.json"])
        if kind == "extra":
            write(tmp_path, "encoded/extra.gz", b"extra")
        else:
            path = tmp_path / "static-encodings.json"
            manifest = json.loads(path.read_bytes())
            entry = manifest["files"]["data/a.json"]
            if kind == "missing_coverage":
                manifest["files"] = {}
            elif kind == "identity":
                entry["identitySize"] += 1
            elif kind == "gzip_hash":
                entry["gzipSha256"] = "0" * 64
            else:
                raw = gzip.compress(b"not the original", mtime=0)
                write(tmp_path, entry["gzipPath"], raw)
                entry["gzipSha256"], entry["gzipSize"] = digest(raw), len(raw)
            path.write_bytes(json_bytes(manifest))
            receipt = json.loads((tmp_path / "workbench-release.json").read_bytes())
            for name in receipt["files"]:
                receipt["files"][name] = digest((tmp_path / name).read_bytes())
            write(tmp_path, "workbench-release.json", json_bytes(receipt))
    with pytest.raises(ValueError):
        WorkbenchStaticFiles(tmp_path)


def test_overlay_fallback_activation_exclusive_and_last_good(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(releases, "time", SimpleNamespace(monotonic=lambda: now[0]))
    web, reports = tmp_path / "web", tmp_path / "reports"
    reports.mkdir()
    web_build(web, {"word-reports/live.json": b"fallback", "word-reports/old-only.json": b"old"})
    manager = LiveReportsManager(reports)
    client = static_client(web, manager=manager)
    try:
        manager.reload_if_changed()
        summary = manager.summary()
        assert summary["mode"] == "fallback"
        assert summary["activeSnapshotId"] is None
        assert summary["degraded"] is False
        assert summary["lastReloadError"] is None
        assert summary["reloadFailureCounts"] == {}
        assert manager.needs_reload() is False
        now[0] += 31
        assert manager.needs_reload() is False
        manager.reload_if_changed()
        assert manager.summary() == summary
        assert client.get("/word-reports/live.json").content == b"fallback"
        snapshot_id, _ = snapshot_build(reports)
        activate(reports, snapshot_id)
        assert manager.needs_reload() is True
        manager.reload_if_changed()
        assert manager.summary()["mode"] == "overlay"
        assert manager.summary()["degraded"] is False
        assert client.get("/word-reports/live.json").content == b"A" * 160000
        assert client.get("/word-reports/old-only.json").status_code == 404
        (reports / "ACTIVE").unlink()
        manager.reload_if_changed()
        summary = manager.summary()
        assert summary["mode"] == "overlay"
        assert summary["activeSnapshotId"] == snapshot_id
        assert summary["degraded"] is True
        assert summary["lastReloadError"] == "missing"
        assert summary["reloadFailureCounts"] == {"missing": 1}
        assert client.get("/word-reports/old-only.json").status_code == 404
        assert client.get("/word-reports/live.json").content.startswith(b"A")
    finally:
        manager.close()


@pytest.mark.parametrize(
    "kind",
    [
        "active",
        "manifest_hash",
        "file_hash",
        "extra",
        "index",
        "duplicate",
        "nan",
        "reference",
        "html",
        "extension",
        "gzip",
        "lease",
        "unknown_schema",
    ],
)
def test_bad_candidates_preserve_last_good_and_throttle(tmp_path, monkeypatch, kind):
    first, _ = snapshot_build(tmp_path)
    activate(tmp_path, first)
    manager = LiveReportsManager(tmp_path)
    manager.reload_if_changed()

    def mutate(data, manifest):
        if kind == "duplicate":
            data["word-reports/topics.json"] = b'{"schemaVersion":2,"schemaVersion":2,"topics":[]}'
        elif kind == "nan":
            data["word-reports/topics.json"] = b'{"schemaVersion":2,"topics":NaN}'
        elif kind == "reference":
            flow = json.loads(data["word-reports/flow-index.json"])
            flow["entries"][0]["version"] = "e" * 64
            data["word-reports/flow-index.json"] = json_bytes(flow)
        elif kind == "html":
            data[f"word-reports/{DAY}/{VERSION}/unsafe.html"] = b"<SCRIPT>alert(1)</SCRIPT>"
        elif kind == "extension":
            data["word-reports/unsafe.js"] = b"alert(1)"
        elif kind == "unknown_schema":
            topics = json.loads(data["word-reports/topics.json"])
            topics["schemaVersion"] = 99
            data["word-reports/topics.json"] = json_bytes(topics)

    candidate, root = snapshot_build(tmp_path, payload=b"B", mutate=mutate)
    changes = {
        "manifest_hash": ("word-reports-release.json", b"{}"),
        "file_hash": ("word-reports/live.json", b"X"),
        "extra": ("secret.json", b"{}"),
        "gzip": ("encoded/word-reports/catalog.json.gz", b"invalid"),
        "lease": ("LEASE", b"not empty"),
    }
    if kind in changes:
        write(root, *changes[kind])
    if kind == "index":
        (root / "word-reports/topics.json").unlink()
    activate(tmp_path, candidate)
    if kind == "active":
        write(tmp_path, "ACTIVE", b"../bad\n")
    calls = []
    original = releases.validate_snapshot

    def tracked(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(releases, "validate_snapshot", tracked)
    try:
        manager.reload_if_changed()
        summary = manager.summary()
        assert summary["activeSnapshotId"] == first and summary["degraded"]
        assert summary["lastReloadError"]
        failures = dict(summary["reloadFailureCounts"])
        attempts = len(calls)
        manager.reload_if_changed()
        assert len(calls) == attempts
        assert manager.summary()["reloadFailureCounts"] == failures
        good, _ = snapshot_build(tmp_path, payload=b"C")
        activate(tmp_path, good)
        manager.reload_if_changed()
        assert manager.summary()["activeSnapshotId"] == good
        assert not manager.summary()["degraded"]
    finally:
        manager.close()


def test_active_advances_during_slow_validation(tmp_path, monkeypatch):
    first, _ = snapshot_build(tmp_path)
    latest, _ = snapshot_build(tmp_path, payload=b"C")
    activate(tmp_path, first)
    entered, resume = threading.Event(), threading.Event()
    validate = releases.validate_snapshot

    def slow(root, snapshot_id=None):
        if snapshot_id == first:
            entered.set()
            assert resume.wait(5)
        return validate(root, snapshot_id)

    monkeypatch.setattr(releases, "validate_snapshot", slow)
    manager = LiveReportsManager(tmp_path)
    worker = threading.Thread(target=manager.reload_if_changed)
    worker.start()
    try:
        assert entered.wait(5)
        activate(tmp_path, latest)
        resume.set()
        worker.join(5)
        assert not worker.is_alive()
        assert manager.summary()["activeSnapshotId"] == latest
    finally:
        resume.set()
        worker.join(5)
        manager.close()


def exclusive_available(root):
    import fcntl

    with (root / "LEASE").open("rb") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


@pytest.mark.parametrize("cancel", [False, True])
def test_stream_holds_snapshot_during_reload_and_releases(tmp_path, cancel):
    reports, web = tmp_path / "reports", tmp_path / "web"
    first, old_root = snapshot_build(reports)
    second, new_root = snapshot_build(reports, payload=b"B" * 160000)
    web_build(web)
    manager = LiveReportsManager(reports)
    activate(reports, first)
    manager.reload_if_changed()
    static = WorkbenchStaticFiles(web, live_reports=manager)

    async def run():
        paused, resume = asyncio.Event(), asyncio.Event()
        body = bytearray()
        scope = {
            "type": "http",
            "asgi": {"spec_version": "2.4"},
            "method": "GET",
            "path": "/word-reports/live.json",
            "headers": [(b"accept-encoding", b"identity")],
        }

        async def send(message):
            if message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
                if not paused.is_set():
                    paused.set()
                    await resume.wait()

        async def receive():
            await asyncio.Event().wait()

        task = asyncio.create_task(static(scope, receive, send))
        await asyncio.wait_for(paused.wait(), 5)
        if os.name == "posix":
            assert not exclusive_available(old_root)
        activate(reports, second)
        await asyncio.to_thread(manager.reload_if_changed)
        assert manager.summary()["activeSnapshotId"] == second
        if os.name == "posix":
            assert not exclusive_available(old_root)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            resume.set()
            await asyncio.wait_for(task, 5)
            assert body == b"A" * 160000
        if os.name == "posix":
            assert exclusive_available(old_root)
            assert not exclusive_available(new_root)
        client = static_client(web, manager=manager)
        assert client.get("/word-reports/live.json").content == b"B" * 160000

    try:
        asyncio.run(run())
    finally:
        manager.close()
    if os.name == "posix":
        assert exclusive_available(new_root)


@POSIX
@pytest.mark.parametrize("kind", ["parent_link", "final_link", "fifo", "root_link"])
def test_snapshot_rejects_unsafe_files(tmp_path, kind):
    snapshot_id, root = snapshot_build(tmp_path)
    if kind == "parent_link":
        (root / "word-reports").rename(root / "actual")
        (root / "word-reports").symlink_to(root / "actual", target_is_directory=True)
    elif kind == "final_link":
        (root / "word-reports/live.json").unlink()
        (root / "word-reports/live.json").symlink_to(root / "word-reports/catalog.json")
    elif kind == "fifo":
        (root / "word-reports/live.json").unlink()
        os.mkfifo(root / "word-reports/live.json")
    else:
        link = tmp_path / "linked"
        link.symlink_to(root, target_is_directory=True)
        root = link
    with pytest.raises((OSError, ValueError)):
        validate_snapshot(root, snapshot_id)


@POSIX
def test_gc_exclusive_lease_blocks_activation(tmp_path):
    import fcntl

    snapshot_id, root = snapshot_build(tmp_path)
    activate(tmp_path, snapshot_id)
    manager = LiveReportsManager(tmp_path, retry_interval=0)
    with (root / "LEASE").open("rb") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manager.reload_if_changed()
        assert manager.summary()["activeSnapshotId"] is None
    manager.reload_if_changed()
    assert manager.summary()["activeSnapshotId"] == snapshot_id
    manager.close()
    assert exclusive_available(root)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a":1,"a":2}',
        b'{"a":NaN}',
        b'{"a":Infinity}',
        b'{"a":-Infinity}',
        b'{"a":1e9999}',
        b"[" * 66 + b"0" + b"]" * 66,
    ],
)
def test_strict_json(raw):
    with pytest.raises(ValueError):
        strict_json_loads(raw)


def test_encodings_manifest_and_retention(tmp_path):
    snapshot_id, root = snapshot_build(tmp_path, encodings_manifest=True)
    snapshot = validate_snapshot(root, snapshot_id)
    try:
        files = dict(snapshot.files)
        validate_snapshot_retention(files, files)
        with pytest.raises(ValueError):
            validate_snapshot_retention(files, {k: v for k, v in files.items() if k != DAILY})
        with pytest.raises(ValueError):
            validate_snapshot_retention(files, {**files, DAILY: {"sha256": "0" * 64, "size": 0}})
    finally:
        snapshot.release()


def test_real_repository_dataset(tmp_path):
    source = Path(__file__).resolve().parents[2] / "public/word-reports"
    root = tmp_path / "snapshot"
    shutil.copytree(source, root / "word-reports")
    files = {}
    for path in (root / "word-reports").rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            files[path.relative_to(root).as_posix()] = {"sha256": digest(raw), "size": len(raw)}
    manifest = {
        "format": "research-workbench-reports-v1",
        "api": "same-origin",
        "base": "/",
        "mode": "workbench",
        "sourceRepository": "intellistream/auto-research-report-website",
        "sourceCommit": "a" * 40,
        "createdAt": "2026-12-01T00:00:00+00:00",
        "files": files,
        "encodings": {},
        "retainedFrom": [],
    }
    raw = json_bytes(manifest)
    write(root, "word-reports-release.json", raw)
    write(root, "LEASE", b"")
    snapshot = validate_snapshot(root, digest(raw))
    assert len(snapshot.files) == len(files)
    snapshot.release()


@pytest.mark.parametrize("field", ["data_dir", "revocation_dir", "artifact_root", "web_dir"])
@pytest.mark.parametrize("relation", ["same", "inside", "outside"])
def test_reports_config_disjoint(tmp_path, field, relation):
    paths = {
        name: tmp_path / name / "child"
        for name in ("data_dir", "revocation_dir", "artifact_root", "web_dir")
    }
    other = paths[field]
    reports = {"same": other, "inside": other / "reports", "outside": other.parent}[relation]
    with pytest.raises(ValueError):
        WorkbenchConfig(ORIGIN, **paths, reports_dir=reports)


def test_reports_env_and_invalid_paths(tmp_path):
    env = {
        "WORKBENCH_ORIGIN": ORIGIN,
        "WORKBENCH_DATA_DIR": str(tmp_path / "data"),
        "WORKBENCH_REPORTS_DIR": str(tmp_path / "reports"),
    }
    assert WorkbenchConfig.from_env(env).reports_dir == (tmp_path / "reports").resolve()
    env["WORKBENCH_REPORTS_DIR"] = ""
    assert WorkbenchConfig.from_env(env).reports_dir is None
    for path in ("relative", tmp_path / ".." / "unsafe", Path(tmp_path.anchor), Path.home()):
        with pytest.raises(ValueError):
            WorkbenchConfig(ORIGIN, tmp_path / "data", reports_dir=path)


@POSIX
def test_reports_config_rejects_symlink_ancestor(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    with pytest.raises(ValueError):
        WorkbenchConfig(ORIGIN, tmp_path / "data", reports_dir=tmp_path / "link" / "reports")


@pytest.mark.parametrize("state", ["empty", "valid", "invalid"])
def test_runner_check_reports_preflight(tmp_path, monkeypatch, capsys, state):
    from research_workbench import runner

    reports, web = tmp_path / "reports", tmp_path / "web"
    reports.mkdir()
    web_build(web)
    if state == "valid":
        snapshot_id, _ = snapshot_build(reports)
        activate(reports, snapshot_id)
    elif state == "invalid":
        write(reports, "ACTIVE", b"invalid")
    settings = {
        "WORKBENCH_ORIGIN": ORIGIN,
        "WORKBENCH_DATA_DIR": str(tmp_path / "data"),
        "WORKBENCH_WEB_DIR": str(web),
        "WORKBENCH_REPORTS_DIR": str(reports),
        "WORKBENCH_GITHUB_CLIENT_ID": "client",
        "WORKBENCH_GITHUB_CLIENT_SECRET": "secret",
        "WORKBENCH_BOOTSTRAP_GITHUB_ID": "1",
    }
    config = tmp_path / "config.json"
    config.write_bytes(json_bytes(settings))
    config.chmod(0o600)
    home = Path.home()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(sys, "argv", ["runner", "--config", str(config), "--check"])
    assert "WORKBENCH_REPORTS_DIR" in runner.CONFIG_KEYS
    if state == "invalid":
        with pytest.raises(SystemExit) as exc:
            runner.main()
        assert exc.value.code == 2
    else:
        runner.main()
        assert "database unchanged" in capsys.readouterr().out
    assert not (tmp_path / "data").exists()


def test_preflight_releases_lease_and_rejects_missing_dir(tmp_path):
    with pytest.raises((OSError, ValueError)):
        validate_reports_dir_preflight(tmp_path / "missing")
    snapshot_id, root = snapshot_build(tmp_path)
    activate(tmp_path, snapshot_id)
    validate_reports_dir_preflight(tmp_path)
    if os.name == "posix":
        assert exclusive_available(root)


@pytest.mark.parametrize(
    "raw", [b"", b"A" * 64, b"a" * 64 + b"\r\n", b"a" * 64 + b"\n\n", b"a" * 66]
)
def test_active_pointer_is_strict(tmp_path, raw):
    write(tmp_path, "ACTIVE", raw)
    with pytest.raises((ValueError, OSError)):
        validate_reports_dir_preflight(tmp_path)


@pytest.mark.parametrize(
    "vector",
    [
        "<iframe src='x'>",
        "<object>",
        "<embed>",
        "<base href='/'>",
        "<img onerror = 'x'>",
        "JAVASCRIPT:alert(1)",
        "data:text/html,x",
    ],
)
def test_html_active_vectors(tmp_path, vector):
    def mutate(data, manifest):
        data[f"word-reports/{DAY}/{VERSION}/report.html"] = vector.encode()

    snapshot_id, root = snapshot_build(tmp_path, mutate=mutate)
    with pytest.raises(ValueError, match="html_active_content"):
        validate_snapshot(root, snapshot_id)


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "../private.json",
        "file:private.json",
        "javascript:alert(1)",
        f"topic-papers/other/{VERSION}/paper.pdf",
        f"topic-papers/example/{VERSION}/missing.pdf",
    ],
)
def test_topic_local_reference_is_safe_and_present(tmp_path, path):
    def mutate(data, manifest):
        topics = json.loads(data["word-reports/topics.json"])
        topics["topics"][0]["academicPaper"] = {"manifestPath": path}
        data["word-reports/topics.json"] = json_bytes(topics)

    snapshot_id, root = snapshot_build(tmp_path, mutate=mutate)
    with pytest.raises(ValueError):
        validate_snapshot(root, snapshot_id)


@pytest.mark.parametrize(
    "kind",
    [
        "asset_hash",
        "asset_bytes",
        "figure",
        "current",
        "counts",
        "bool_count",
        "self_id",
        "timestamp",
    ],
)
def test_schema_and_cross_reference_rejections(tmp_path, kind):
    def mutate(data, manifest):
        if kind in {"asset_hash", "asset_bytes"}:
            name = f"topic-papers/example/{VERSION}/paper.pdf"
            data["word-reports/" + name] = b"PDF"
            topics = json.loads(data["word-reports/topics.json"])
            topics["topics"][0]["academicPaper"] = {
                "assets": {
                    "pdf": {
                        "path": name,
                        "sha256": "0" * 64 if kind == "asset_hash" else digest(b"PDF"),
                        "bytes": 4 if kind == "asset_bytes" else 3,
                    }
                }
            }
            data["word-reports/topics.json"] = json_bytes(topics)
        elif kind == "current":
            catalog = json.loads(data["word-reports/catalog.json"])
            catalog["days"][DAY]["current"] = "f" * 64
            data["word-reports/catalog.json"] = json_bytes(catalog)
        elif kind in {"figure", "counts", "bool_count"}:
            report = json.loads(data[DAILY])
            if kind == "figure":
                report["sections"] = [
                    {"key": "flow", "title": "Flow", "blocks": [], "figure": "../private.png"}
                ]
            else:
                report["counts"]["upstream"] = True if kind == "bool_count" else 1
            data[DAILY] = json_bytes(report)
        elif kind == "self_id":
            manifest["snapshotId"] = "f" * 64
        else:
            manifest["createdAt"] = "2026-12-01T01:00:00+01:00"

    snapshot_id, root = snapshot_build(tmp_path, mutate=mutate)
    with pytest.raises(ValueError):
        validate_snapshot(root, snapshot_id)


def test_bounded_gzip_read_and_invalid_deflate(tmp_path, monkeypatch):
    snapshot_id, root = snapshot_build(tmp_path)
    manifest = json.loads((root / "word-reports-release.json").read_bytes())
    key = "word-reports/catalog.json"
    limit = manifest["files"][key]["size"] + 1
    reads = []
    read = gzip.GzipFile.read

    def bounded(self, size=-1):
        reads.append(size)
        assert size == limit
        return read(self, size)

    monkeypatch.setattr(gzip.GzipFile, "read", bounded)
    for raw in (
        gzip.compress(b"bomb" * 100000, mtime=0),
        b"\x1f\x8b\x08\x00" + b"\x00" * 6 + b"\xff" * 20,
    ):
        encoding = manifest["encodings"][key]
        write(root, encoding["gzipPath"], raw)
        encoding.update(gzipSha256=digest(raw), gzipSize=len(raw))
        serialized = json_bytes(manifest)
        write(root, "word-reports-release.json", serialized)
        with pytest.raises(ValueError):
            validate_snapshot(root, digest(serialized))
    assert reads == [limit, limit]


@pytest.mark.parametrize(
    "limit,value", [("MAX_TOTAL_BYTES", 1), ("MAX_FILES", 2), ("MAX_JSON_BYTES", 10)]
)
def test_snapshot_resource_limits(tmp_path, monkeypatch, limit, value):
    snapshot_id, root = snapshot_build(tmp_path)
    monkeypatch.setattr(releases, limit, value)
    with pytest.raises(ValueError):
        validate_snapshot(root, snapshot_id)


def test_snapshot_undeclared_encoding_manifest(tmp_path):
    snapshot_id, root = snapshot_build(tmp_path)
    write(root, "static-encodings.json", b"{}")
    with pytest.raises(ValueError, match="undeclared_file"):
        validate_snapshot(root, snapshot_id)


@pytest.mark.parametrize("directory", ["rogue-dir", "word-reports/rogue-dir", "encoded"])
def test_snapshot_rejects_empty_directories(tmp_path, directory):
    _, root = snapshot_build(tmp_path)
    if directory == "encoded":
        manifest = json.loads((root / "word-reports-release.json").read_bytes())
        encoding = manifest["encodings"].pop("word-reports/catalog.json")
        (root / encoding["gzipPath"]).unlink()
        (root / "encoded/word-reports").rmdir()
        write(root, "word-reports-release.json", json_bytes(manifest))
    else:
        (root / directory).mkdir()
    with pytest.raises(ReleaseValidationError, match="^undeclared_file$"):
        validate_snapshot(root)


@POSIX
@pytest.mark.parametrize("kind", ["parent", "final", "fifo"])
def test_static_reopens_safely_after_sealing(tmp_path, kind):
    web_build(tmp_path, {"assets/a.js": b"original"})
    client = static_client(tmp_path)
    target = tmp_path / "assets/a.js"
    if kind == "parent":
        (tmp_path / "assets").rename(tmp_path / "renamed")
        (tmp_path / "assets").symlink_to(tmp_path / "renamed", target_is_directory=True)
    else:
        target.unlink()
        if kind == "final":
            target.symlink_to(tmp_path / "index.html")
        else:
            os.mkfifo(target)
    response = client.get("/assets/a.js")
    assert response.status_code == 404 and response.headers["cache-control"] == "no-store"


@POSIX
def test_open_fd_survives_path_replacement(tmp_path):
    write(tmp_path, "a.json", b"original")
    with SafeDirectory(tmp_path) as root:
        descriptor = root.open("a.json", size=8)
        try:
            write(tmp_path, "next.json", b"replaced")
            os.replace(tmp_path / "next.json", tmp_path / "a.json")
            assert os.read(descriptor, 8) == b"original"
        finally:
            os.close(descriptor)


def test_reload_retries_after_backoff(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(releases.time, "monotonic", lambda: now[0])
    write(tmp_path, "ACTIVE", b"bad")
    manager = LiveReportsManager(tmp_path)
    try:
        manager.reload_if_changed()
        assert not manager.needs_reload()
        now[0] += 31
        assert manager.needs_reload()
        manager.reload_if_changed()
        assert sum(manager.summary()["reloadFailureCounts"].values()) == 2
    finally:
        manager.close()


def test_disconnect_releases_stream_reference(tmp_path):
    reports, web = tmp_path / "reports", tmp_path / "web"
    snapshot_id, root = snapshot_build(reports)
    activate(reports, snapshot_id)
    web_build(web)
    manager = LiveReportsManager(reports)
    manager.reload_if_changed()
    static = WorkbenchStaticFiles(web, live_reports=manager)

    async def run():
        first_chunk = asyncio.Event()
        scope = {
            "type": "http",
            "asgi": {"spec_version": "2.0"},
            "method": "GET",
            "path": "/word-reports/live.json",
            "headers": [],
        }

        async def receive():
            await first_chunk.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                first_chunk.set()
                await asyncio.Event().wait()

        await asyncio.wait_for(static(scope, receive, send), 5)

    asyncio.run(run())
    manager.close()
    if os.name == "posix":
        assert exclusive_available(root)


def test_app_lifespan_poll_health_and_shutdown(tmp_path, monkeypatch):
    # Isolate worker/database setup; exercise the actual create_app lifespan and full ASGI stack.
    reports, web, data = tmp_path / "reports", tmp_path / "web", tmp_path / "data"
    reports.mkdir()
    data.mkdir()
    web_build(web, {"word-reports/live.json": b"fallback"})
    config = WorkbenchConfig(ORIGIN, data, web_dir=web, reports_dir=reports, minimum_free_bytes=0)
    with sqlite3.connect(config.database) as connection:
        connection.execute("CREATE TABLE wb_runtime_meta(key TEXT, value TEXT)")
        connection.execute("INSERT INTO wb_runtime_meta VALUES('audience','private-workbench')")
    worker = SimpleNamespace(start=lambda: None, stop=lambda: None, ready=lambda: True)
    service = SimpleNamespace(router=APIRouter())
    monkeypatch.setattr(app_module, "InstanceLock", lambda _: nullcontext())
    monkeypatch.setattr(app_module, "_prepare_directory", lambda _: None)
    research = SimpleNamespace(site_budget=object())
    monkeypatch.setattr(app_module, "_services", lambda *a: (service, research, worker, service))
    monkeypatch.setattr(app_module, "_maintenance", lambda *a: None)
    monkeypatch.setattr(app_module, "_generation_storage_ready", lambda _: True)
    manager = LiveReportsManager(reports)
    monkeypatch.setattr(app_module, "LiveReportsManager", lambda _: manager)
    app = create_app(
        config=config,
        auth_config=AuthConfig(ORIGIN, "client", "secret", bootstrap_github_id=1),
        live_reports_poll_interval=0.01,
    )

    def wait_for(client, predicate):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            summary = client.get("/healthz").json()["liveReports"]
            if predicate(summary):
                return summary
            time.sleep(0.01)
        pytest.fail("polling did not converge")

    with TestClient(app, base_url=ORIGIN) as client:
        summary = client.get("/healthz").json()["liveReports"]
        assert summary["mode"] == "fallback"
        assert summary["activeSnapshotId"] is None
        assert summary["degraded"] is False
        assert summary["lastReloadError"] is None
        assert summary["reloadFailureCounts"] == {}
        assert manager.needs_reload() is False
        assert client.get("/word-reports/live.json").content == b"fallback"
        snapshot_id, root = snapshot_build(reports)
        activate(reports, snapshot_id)
        summary = wait_for(client, lambda s: s["activeSnapshotId"] == snapshot_id)
        assert summary["mode"] == "overlay"
        assert summary["degraded"] is False
        assert (
            client.get("/word-reports/catalog.json").headers["cache-control"]
            == CacheTier.INDEX_SHORT.value.decode()
        )
        write(reports, "ACTIVE", b"bad")
        wait_for(client, lambda s: s["degraded"])
        (reports / "ACTIVE").unlink()
        summary = wait_for(client, lambda s: s["lastReloadError"] == "missing")
        assert summary["mode"] == "overlay"
        assert summary["activeSnapshotId"] == snapshot_id
        assert summary["degraded"] is True
        assert client.get("/word-reports/live.json").content == b"A" * 160000
        for path in ("/healthz", "/readyz"):
            response = client.get(path)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert not any(isinstance(v, StaticCacheToken) for v in app.state._state.values())
    if os.name == "posix":
        assert exclusive_available(root)
