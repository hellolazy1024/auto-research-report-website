"""Unified local auth, offline administration and lossless schema migration regressions."""

import asyncio
import base64
import json
import os
import secrets
import sqlite3
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Barrier, get_ident
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request
from test_workbench_auth import ORIGIN, ControlledGitHub, admit, csrf, login

from research_workbench import local_admin
from research_workbench.admin import audit_page
from research_workbench.app import create_app
from research_workbench.archive_contract import require_archive_schema
from research_workbench.auth import (
    AuthConfig,
    AuthError,
    AuthService,
    AuthStore,
    CurrentMember,
    GitHubIdentity,
    passwords,
)
from research_workbench.auth.local_admin import manage_local_admin
from research_workbench.auth.security import fingerprint
from research_workbench.auth.service import _body, _LocalRegister
from research_workbench.config import WorkbenchConfig, authentication_config
from research_workbench.operations import file_sha256
from research_workbench.research.schema import CATALOG_SCHEMA
from research_workbench.restore import stage_restore

PASSWORD = secrets.token_urlsafe(24)
FIXTURES = Path(__file__).parent / "fixtures"


class QuietDispatcher:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def notify(self):
        pass

    def ready(self):
        return True


@pytest.fixture
def sites(tmp_path):
    with ExitStack() as stack:
        counter = 0

        def factory(**overrides):
            nonlocal counter
            counter += 1
            clock = [1800000000.0]
            config = WorkbenchConfig(ORIGIN, tmp_path / f"site-{counter}", minimum_free_bytes=0)
            auth_config = AuthConfig(
                ORIGIN,
                "controlled-client",
                secrets.token_urlsafe(24),
                bootstrap_github_id=101,
                **overrides,
            )
            github = ControlledGitHub()
            app = create_app(
                config=config,
                auth_config=auth_config,
                github=github,
                clock=lambda: clock[0],
                dispatcher_factory=QuietDispatcher,
            )
            client = stack.enter_context(TestClient(app, base_url=ORIGIN, follow_redirects=False))
            return SimpleNamespace(
                app=app,
                client=client,
                config=config,
                clock=clock,
                github=github,
                auth=app.state.workbench_auth,
                store=app.state.workbench_auth.store,
                research=app.state.research_store,
                device=lambda: TestClient(app, base_url=ORIGIN, follow_redirects=False),
            )

        yield factory


@pytest.fixture
def site(sites):
    return sites()


def register(client, username="LocalAlice", password=PASSWORD, **extra):
    return client.post(
        "/auth/local/register",
        json=dict(username=username, password=password, **extra),
        headers={"Origin": ORIGIN},
    )


def signin(client, username="LocalAlice", password=PASSWORD):
    return client.post(
        "/auth/local/login",
        json=dict(username=username, password=password),
        headers={"Origin": ORIGIN},
    )


def denied(response, status, code):
    assert response.status_code == status, response.text
    assert set(response.json()) == {"detail"}
    assert set(response.json()["detail"]) == {"code", "message"}
    assert response.json()["detail"]["code"] == code
    assert response.headers["cache-control"] == "no-store"
    assert "Cookie" in response.headers["vary"]
    assert PASSWORD not in response.text


def rows(database, table):
    with closing(sqlite3.connect(database)) as connection:
        return connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()


def credential(site):
    return rows(site.store.database_path, "wb_auth_local_credentials")[0]


def test_member_positional_compatibility_and_local_nulls():
    old = CurrentMember("id", 1, "octocat", True, "active", 5, 1)
    assert old.public()["username"] == old.public()["display_name"] == "octocat"
    local = CurrentMember("id", None, "", False, "active", 5, 1, "local", "Alice", "Alice")
    assert local.public()["github_login"] is local.public()["github_id"] is None


def test_scrypt_parameters_random_salts_and_constant_time_comparison(monkeypatch):
    original, compare = passwords.hashlib.scrypt, passwords.hmac.compare_digest
    calls, comparisons = [], []

    def derive(value, **kwargs):
        calls.append(kwargs)
        return original(value, **kwargs)

    def constant_time(left, right):
        comparisons.append((len(left), len(right)))
        return compare(left, right)

    monkeypatch.setattr(passwords.hashlib, "scrypt", derive)
    monkeypatch.setattr(passwords.hmac, "compare_digest", constant_time)
    first, second = passwords.hash_password(PASSWORD), passwords.hash_password(PASSWORD)
    assert first != second
    assert first.startswith("scrypt$16384$8$1$")
    assert len(base64.urlsafe_b64decode(first.split("$")[4] + "==")) == 16
    assert len(base64.urlsafe_b64decode(first.split("$")[5] + "=")) == 32
    assert passwords.verify_password(PASSWORD, first)
    assert not passwords.verify_password(PASSWORD + "x", first)
    assert comparisons == [(32, 32), (32, 32)]
    for parameters in calls:
        assert {k: v for k, v in parameters.items() if k != "salt"} == dict(
            n=16384, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024
        )
        assert len(parameters["salt"]) == 16


@pytest.mark.parametrize(
    "password",
    [" " * 8, "x" * 128, "😀" * 128, pytest.param("  " + PASSWORD + "  ", id="padded-random")],
)
def test_password_boundaries_and_whitespace_preservation(site, password):
    assert register(site.client, password=password).status_code == 201
    assert signin(site.device(), password=password).status_code == 200
    assert not passwords.verify_password(password.strip() + "!", credential(site)[3])


def test_registration_session_and_immediate_research_access(site):
    response = register(site.client)
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"authenticated", "member", "csrf_token", "expires_at"}
    assert body["authenticated"] is True and len(body["csrf_token"]) == 64
    assert set(body["csrf_token"]) <= set("0123456789abcdef")
    assert body["expires_at"].endswith("Z")
    assert body["member"] == dict(
        user_id=body["member"]["user_id"],
        auth_provider="local",
        auth_kind="local",
        github_id=None,
        github_login=None,
        username="LocalAlice",
        display_name="LocalAlice",
        is_admin=False,
        status="active",
        daily_generation_limit=5,
        active_job_limit=1,
    )
    cookie = next(c for c in response.headers.get_list("set-cookie") if "_session=" in c)
    for flag in (
        "__Host-workbench_session=",
        "HttpOnly",
        "SameSite=lax",
        "Path=/",
        "Secure",
        "Max-Age=604800",
    ):
        assert flag in cookie
    assert any("_oauth=" in c and "Max-Age=0" in c for c in response.headers.get_list("set-cookie"))
    assert any(
        "_notice=" in c and "Max-Age=0" in c for c in response.headers.get_list("set-cookie")
    )
    for path in ("/api/session", "/auth/me"):
        current = site.client.get(path)
        assert current.json() == body
        assert current.headers["cache-control"] == "no-store"
        assert "Cookie" in current.headers["vary"]
    assert site.client.get("/api/research/studies").status_code == 200
    denied(site.client.get("/api/admin/members"), 403, "admin_required")
    assert site.client.post("/api/research/studies", json={"name": "private"}).status_code == 403
    events = rows(site.store.database_path, "wb_auth_audit")
    assert events[-1][1:4] == (
        body["member"]["user_id"],
        "auth.local.register",
        body["member"]["user_id"],
    )
    assert events[-1][-1] == "success"


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "LocalAlice"),
        ("", "LocalAlice"),
        (" \t\n", "LocalAlice"),
        (" Alice ", "Alice"),
        ("\tAlice\t", "Alice"),
    ],
)
def test_display_name_defaults(site, value, expected):
    response = register(site.client, displayName=value)
    assert response.status_code == 201
    assert response.json()["member"]["display_name"] == expected


@pytest.mark.parametrize(
    "field",
    [
        "is_admin",
        "isAdmin",
        "role",
        "status",
        "daily_generation_limit",
        "active_job_limit",
        "github_id",
        "auth_provider",
    ],
)
def test_registration_mass_assignment_is_rejected(site, field):
    denied(register(site.client, **{field: 1}), 400, "invalid_input")
    assert rows(site.store.database_path, "wb_auth_local_credentials") == []


@pytest.mark.parametrize(
    "changes",
    [
        {"username": "ab"},
        {"username": "a" * 33},
        {"username": " abc"},
        {"username": "abc "},
        {"username": "abc\n"},
        {"username": "_abc"},
        {"username": "测试用户"},
        {"username": True},
        {"username": "a/b"},
        {"password": ""},
        {"password": "x" * 7},
        {"password": "x" * 129},
        {"password": "😀" * 129},
        {"password": 12345678},
        {"password": None},
        {"displayName": "x" * 65},
        {"displayName": "a\x00b"},
        {"displayName": "a\x7fb"},
        {"displayName": "a\ufeffb"},
        {"displayName": "a\u200bb"},
        {"displayName": "a\u202eb"},
        {"displayName": "a\u0085b"},
        {"displayName": 1},
    ],
)
def test_registration_invalid_inputs_are_safe(site, changes):
    body = dict(username="LocalAlice", password=PASSWORD)
    body.update(changes)
    denied(
        site.client.post("/auth/local/register", json=body, headers={"Origin": ORIGIN}),
        400,
        "invalid_input",
    )


@pytest.mark.parametrize(
    "body",
    [
        dict(username="", password=PASSWORD),
        dict(username="alice", password=""),
        dict(username="alice", password="x" * 257),
        dict(username=True, password=PASSWORD),
        dict(username="alice", password=PASSWORD, is_admin=True),
    ],
)
def test_login_strict_input_validation(site, body):
    denied(
        site.client.post("/auth/local/login", json=body, headers={"Origin": ORIGIN}),
        400,
        "invalid_input",
    )


def test_case_insensitive_duplicate_and_concurrent_registration(site):
    barrier = Barrier(8)

    def attempt(index):
        client = site.device()
        barrier.wait()
        return register(client, username="RaceUser" if index % 2 else "raceuser")

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(attempt, range(8)))
    assert sorted(r.status_code for r in responses) == [201] + [409] * 7
    for response in responses:
        if response.status_code == 409:
            denied(response, 409, "username_taken")
    assert len(rows(site.store.database_path, "wb_auth_local_credentials")) == 1
    assert (
        len(
            [
                r
                for r in rows(site.store.database_path, "wb_auth_audit")
                if r[2] == "auth.local.register"
            ]
        )
        == 1
    )


@pytest.mark.parametrize("route", ["register", "login"])
@pytest.mark.parametrize(
    "change,status,code",
    [
        ({}, 403, "origin_rejected"),
        ({"Origin": "https://evil.example"}, 403, "origin_rejected"),
        ({"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"}, 403, "origin_rejected"),
        ({"Origin": ORIGIN, "Host": "evil.example"}, 400, "invalid_host"),
    ],
)
def test_local_same_origin_and_host_boundaries(site, route, change, status, code):
    denied(
        site.client.post(
            "/auth/local/" + route,
            json=dict(username="LocalAlice", password=PASSWORD),
            headers=change,
        ),
        status,
        code,
    )


@pytest.mark.parametrize("route", ["register", "login"])
def test_local_body_media_size_json_and_duplicate_origin(site, route):
    url = "/auth/local/" + route
    denied(
        site.client.post(url, content="not-json", headers={"Origin": ORIGIN}), 415, "json_required"
    )
    headers = {"Origin": ORIGIN, "Content-Type": "application/json"}
    denied(site.client.post(url, content=b" " * 4097, headers=headers), 413, "input_too_large")
    denied(site.client.post(url, content=b"{", headers=headers), 400, "invalid_input")
    denied(
        site.client.post(
            url,
            json=dict(username="LocalAlice", password=PASSWORD),
            headers=[("Origin", ORIGIN), ("Origin", ORIGIN)],
        ),
        403,
        "origin_rejected",
    )


def test_body_read_timeout_is_bounded_and_safe(monkeypatch):
    original = asyncio.timeout
    timeouts = []

    def short_timeout(seconds):
        timeouts.append(seconds)
        return original(0.001)

    class SlowRequest:
        headers = {"content-type": "application/json"}

        async def stream(self):
            await asyncio.sleep(0.02)
            yield b"{}"

    monkeypatch.setattr(asyncio, "timeout", short_timeout)
    with pytest.raises(AuthError) as caught:
        asyncio.run(_body(SlowRequest(), _LocalRegister, local=True))
    assert timeouts == [5]
    assert caught.value.status_code == 408 and caught.value.detail["code"] == "input_timeout"


def test_registration_ip_rate_limit_and_recovery(sites):
    site = sites(local_register_rate_limit=1)
    assert register(site.client).status_code == 201
    response = register(site.device(), username="Second")
    denied(response, 429, "rate_limited")
    assert int(response.headers["retry-after"]) == 60
    site.clock[0] += 60
    assert register(site.device(), username="Second").status_code == 201


@pytest.mark.parametrize("header", ["cf-connecting-ip", "x-forwarded-for"])
@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
@pytest.mark.parametrize("route", ["register", "login"])
def test_trusted_proxy_isolates_local_ip_rate_limits(sites, header, peer, route):
    site = sites(
        trusted_proxy_client_ip_header=header,
        local_register_rate_limit=2,
        local_login_ip_rate_limit=2,
    )
    assert register(site.client, "Legitimate").status_code == 201
    client = TestClient(site.app, base_url=ORIGIN, client=(peer, 12345))

    def attempt(ip, username):
        value = ip if header == "cf-connecting-ip" else f"1.2.3.4, {ip}"
        return client.post(
            "/auth/local/" + route,
            json=dict(username=username, password=PASSWORD),
            headers={"Origin": ORIGIN, header: value},
        )

    for index in range(2):
        response = attempt("198.51.100.1", f"Attacker{index}")
        assert response.status_code == (201 if route == "register" else 401)
    denied(attempt("198.51.100.1", "Attacker2"), 429, "rate_limited")
    response = attempt("198.51.100.2", "Legitimate" if route == "login" else "NewLegitimate")
    assert response.status_code == (201 if route == "register" else 200)


@pytest.mark.parametrize(
    "header,peer",
    [
        ("", "127.0.0.1"),
        ("", "::ffff:127.0.0.1"),
        ("cf-connecting-ip", "203.0.113.50"),
        ("x-forwarded-for", "203.0.113.50"),
        ("cf-connecting-ip", "::ffff:203.0.113.50"),
    ],
)
@pytest.mark.parametrize("route", ["register", "login"])
def test_untrusted_forwarded_headers_cannot_bypass_local_limits(sites, header, peer, route):
    site = sites(
        trusted_proxy_client_ip_header=header,
        local_register_rate_limit=1,
        local_login_ip_rate_limit=1,
    )
    client = TestClient(site.app, base_url=ORIGIN, client=(peer, 12345))
    for index in range(3):
        response = client.post(
            "/auth/local/" + route,
            json=dict(username=f"User{index}", password=PASSWORD),
            headers={
                "Origin": ORIGIN,
                "CF-Connecting-IP": f"198.51.100.{index}",
                "X-Forwarded-For": f"198.51.100.{index}",
            },
        )
        if index:
            denied(response, 429, "rate_limited")
        else:
            assert response.status_code == (201 if route == "register" else 401)


@pytest.mark.parametrize(
    "header,values,expected",
    [
        ("cf-connecting-ip", [], "127.0.0.1"),
        ("cf-connecting-ip", ["bad"], "127.0.0.1"),
        ("cf-connecting-ip", ["198.51.100.1:1234"], "127.0.0.1"),
        ("cf-connecting-ip", ["198.51.100.1, 198.51.100.2"], "127.0.0.1"),
        ("cf-connecting-ip", ["198.51.100.1", "198.51.100.2"], "127.0.0.1"),
        ("cf-connecting-ip", ["198.51.100.1", "198.51.100.1"], "127.0.0.1"),
        ("cf-connecting-ip", ["::ffff:198.51.100.2"], "198.51.100.2"),
        ("cf-connecting-ip", ["2001:0db8:0:0::1"], "2001:db8::1"),
        ("x-forwarded-for", [], "127.0.0.1"),
        ("x-forwarded-for", [""], "127.0.0.1"),
        ("x-forwarded-for", ["1.2.3.4, bad"], "127.0.0.1"),
        ("x-forwarded-for", ["1.2.3.4,"], "127.0.0.1"),
        ("x-forwarded-for", ["1.2.3.4", ""], "127.0.0.1"),
        ("x-forwarded-for", ["1.2.3.4, 198.51.100.2"], "198.51.100.2"),
        ("x-forwarded-for", ["1.2.3.4", "5.6.7.8, ::ffff:198.51.100.2"], "198.51.100.2"),
        ("x-forwarded-for", ["bad, 2001:0db8:0:0::1"], "2001:db8::1"),
    ],
)
def test_proxy_header_validation_and_rightmost_hop(header, values, expected):
    service = AuthService(
        AuthConfig(ORIGIN, trusted_proxy_client_ip_header=header),
        SimpleNamespace(clock=lambda: 1800000000.0),
        ControlledGitHub(),
    )
    request = Request(
        {
            "type": "http",
            "client": ("::ffff:127.0.0.1", 12345),
            "headers": [(header.encode(), value.encode()) for value in values],
        }
    )
    assert service._client_key(request) == expected


@pytest.mark.parametrize("peer,expected", [(None, "unknown"), (("testclient", 1), "testclient")])
def test_unknown_proxy_peer_never_trusts_headers(peer, expected):
    service = AuthService(
        AuthConfig(ORIGIN, trusted_proxy_client_ip_header="cf-connecting-ip"),
        SimpleNamespace(clock=lambda: 1800000000.0),
        ControlledGitHub(),
    )
    request = Request(
        {"type": "http", "client": peer, "headers": [(b"cf-connecting-ip", b"198.51.100.1")]}
    )
    assert service._client_key(request) == expected


@pytest.mark.parametrize("header", ["cf-connecting-ip", "x-forwarded-for"])
def test_proxy_clients_still_share_global_limit(sites, header):
    site = sites(trusted_proxy_client_ip_header=header, local_register_rate_limit=1)
    client = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 12345))
    for index in range(11):
        response = client.post(
            "/auth/local/register",
            json=dict(username=f"User{index}", password=PASSWORD),
            headers={"Origin": ORIGIN, header: f"198.51.100.{index}"},
        )
        if index == 10:
            denied(response, 429, "rate_limited")
        else:
            assert response.status_code == 201


@pytest.mark.parametrize("layer", ["rate_limit", "lockout"])
def test_proxy_client_changes_do_not_bypass_account_protection(sites, layer):
    site = sites(
        trusted_proxy_client_ip_header="cf-connecting-ip",
        local_login_account_rate_limit=1 if layer == "rate_limit" else 10,
        local_login_max_failures=1,
    )
    register(site.client)
    client = TestClient(site.app, base_url=ORIGIN, client=("127.0.0.1", 12345))
    for index in range(2):
        response = client.post(
            "/auth/local/login",
            json=dict(username="LocalAlice", password=PASSWORD + "!"),
            headers={"Origin": ORIGIN, "cf-connecting-ip": f"198.51.100.{index}"},
        )
        if index:
            denied(response, 429, "rate_limited" if layer == "rate_limit" else "account_locked")
        else:
            denied(response, 401, "invalid_credentials")


def test_login_case_insensitive_replaces_old_session(site):
    assert register(site.client).status_code == 201
    previous = site.client.cookies.get(site.auth._name("session"))
    response = signin(site.client, username="localALICE")
    assert response.status_code == 200 and response.json()["member"]["username"] == "LocalAlice"
    assert site.client.cookies.get(site.auth._name("session")) != previous
    with site.store.connection() as connection:
        assert connection.execute(
            "SELECT revoke_reason FROM wb_auth_sessions WHERE token_hash=?",
            (fingerprint(previous),),
        ).fetchone() == ("session_replaced",)
    assert credential(site)[8:] == (0, None)
    assert rows(site.store.database_path, "wb_auth_audit")[-1][2] == "auth.local.login"


def test_register_replaces_existing_cookie(site):
    register(site.client)
    previous = site.client.cookies.get(site.auth._name("session"))
    assert register(site.client, username="OtherUser").status_code == 201
    with pytest.raises(AuthError) as caught:
        site.store.authenticate(previous, 86400)
    assert caught.value.detail["code"] == "session_revoked"


def test_unknown_and_wrong_password_do_same_off_thread_verification(site, monkeypatch):
    from research_workbench.auth import service

    register(site.client)
    calls = []
    original = passwords.verify_password
    loop_threads = []
    original_body = service._body

    async def body(*args, **kwargs):
        loop_threads.append(get_ident())
        return await original_body(*args, **kwargs)

    def verify(password, encoded):
        calls.append((encoded, get_ident()))
        return original(password, encoded)

    monkeypatch.setattr(passwords, "verify_password", verify)
    monkeypatch.setattr(service, "_body", body)
    known = signin(site.device(), password=PASSWORD + "wrong")
    unknown = signin(site.device(), username="UnknownName")
    denied(known, 401, "invalid_credentials")
    denied(unknown, 401, "invalid_credentials")
    assert known.json() == unknown.json()
    assert calls[0][0] == credential(site)[3]
    assert calls[1][0] == passwords.DUMMY_PASSWORD_HASH
    assert all(call[1] != loop for call, loop in zip(calls, loop_threads, strict=True))
    assert rows(site.store.database_path, "wb_auth_audit")[-1][1:4] == (
        None,
        "auth.local.login",
        None,
    )


def test_github_only_identity_cannot_login_with_local_password(site):
    denied(signin(site.client, username="admin"), 401, "invalid_credentials")
    assert rows(site.store.database_path, "wb_auth_local_credentials") == []


def test_lockout_failure_counter_and_recovery(sites):
    site = sites(local_login_max_failures=3, local_login_lockout_seconds=90)
    register(site.client)
    for _ in range(3):
        denied(signin(site.device(), password=PASSWORD + "!"), 401, "invalid_credentials")
    response = signin(site.device())
    denied(response, 429, "account_locked")
    assert response.headers["retry-after"] == "90"
    assert credential(site)[8:] == (3, site.clock[0] + 90)
    site.clock[0] += 90
    assert signin(site.device()).status_code == 200
    assert credential(site)[8:] == (0, None)


def test_expired_lockout_restarts_failure_budget(sites):
    site = sites(local_login_max_failures=1, local_login_lockout_seconds=60)
    register(site.client)
    denied(signin(site.device(), password="incorrect"), 401, "invalid_credentials")
    site.clock[0] += 60
    denied(signin(site.device(), password="incorrect"), 401, "invalid_credentials")
    assert credential(site)[8] == 1


def test_disabled_status_only_after_valid_password_revokes_previous_session(site):
    response = register(site.client)
    target = response.json()["member"]["user_id"]
    with site.store.transaction() as connection:
        connection.execute(
            "UPDATE wb_auth_members SET status='disabled' WHERE user_id=?", (target,)
        )
    denied(signin(site.device(), password="incorrect"), 401, "invalid_credentials")
    assert register(site.client, username="OtherMember").status_code == 201
    old = site.client.cookies.get(site.auth._name("session"))
    denied(signin(site.client), 403, "member_disabled")
    assert site.client.cookies.get(site.auth._name("session")) is None
    with site.store.connection() as connection:
        assert connection.execute(
            "SELECT revoke_reason FROM wb_auth_sessions WHERE token_hash=?", (fingerprint(old),)
        ).fetchone() == ("local_account_rejected",)


@pytest.mark.parametrize("dimension", ["ip", "account"])
def test_login_dual_rate_limits(sites, dimension):
    settings = {"local_login_" + ("ip" if dimension == "ip" else "account") + "_rate_limit": 1}
    site = sites(**settings)
    assert register(site.client).status_code == 201
    assert signin(site.device()).status_code == 200
    client = (
        site.device()
        if dimension == "ip"
        else TestClient(site.app, base_url=ORIGIN, client=("other-ip", 40000))
    )
    response = signin(client, username="Another" if dimension == "ip" else " LOCALALICE ")
    denied(response, 429, "rate_limited")
    assert int(response.headers["retry-after"]) > 0


@pytest.mark.parametrize("all_sessions", [False, True])
def test_local_logout_revokes_correct_sessions_and_requires_csrf(site, all_sessions):
    register(site.client)
    other = site.device()
    signin(other)
    route = "/api/session/logout-all" if all_sessions else "/api/session/logout"
    assert site.client.post(route).status_code == 403
    assert site.client.post(route, headers=csrf(site.client)).status_code == 204
    assert site.client.get("/auth/me").status_code == 401
    assert other.get("/auth/me").status_code == (401 if all_sessions else 200)


def test_me_is_read_only_and_does_not_consume_notice(site):
    register(site.client)
    token = site.auth.store.notice("oauth_failed", None, 120)
    site.client.cookies.set(site.auth._name("notice"), token)
    before = rows(site.store.database_path, "wb_auth_sessions")
    site.clock[0] += 121
    # Use a fresh notice after passing the session touch interval.
    token = site.auth.store.notice("oauth_failed", None, 120)
    site.client.cookies.set(site.auth._name("notice"), token)
    notices = rows(site.store.database_path, "wb_auth_notices")
    assert site.client.get("/auth/me").status_code == 200
    assert rows(site.store.database_path, "wb_auth_sessions") == before
    assert rows(site.store.database_path, "wb_auth_notices") == notices
    denied(site.client.get("/api/session"), 401, "oauth_failed")
    assert site.client.get("/api/session").status_code == 200


@pytest.mark.parametrize(
    "params,expected",
    [
        ({"next": "/research"}, "/#/research"),
        ({"next": "/#/research"}, "/#/research"),
        ({"next": "//evil.example"}, "/research"),
        ({"next": "https://evil.example"}, "/research"),
        ({"next": "/x#y"}, "/research"),
        ({"next": "/%2f/evil.example"}, "/#/%2f/evil.example"),
        ({"next": "/x\\y"}, "/research"),
        ({"return_to": "/old#path", "next": "/new"}, "/old#path"),
        ({"return_to": "", "next": "/new"}, "/research"),
    ],
)
def test_oauth_next_and_return_to_compatibility(site, params, expected):
    response = site.client.get("/auth/github/login", params=params)
    assert response.status_code == 302
    state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
    with site.store.connection() as connection:
        assert connection.execute(
            "SELECT return_to FROM wb_auth_oauth WHERE state_hash=?", (fingerprint(state),)
        ).fetchone() == (expected,)


def test_admin_member_updates_mixed_last_admin_and_audit_filters(site):
    member = register(site.client).json()["member"]
    admin = site.device()
    login(admin, site.github, "admin")
    listed = admin.get("/api/admin/members").json()["members"]
    item = next(m for m in listed if m["user_id"] == member["user_id"])
    assert item == {
        **member,
        "created_at": site.clock[0],
        "last_login_at": site.clock[0],
        "local_file_bytes_limit": 200 * 1048576,
        "local_file_count_limit": 100,
    }
    path = "/api/admin/members/" + member["user_id"]
    assert (
        admin.patch(
            path, json=dict(daily_generation_limit=7, active_job_limit=2), headers=csrf(admin)
        ).json()["member"]["active_job_limit"]
        == 2
    )
    assert admin.patch(path, json=dict(status="disabled"), headers=csrf(admin)).status_code == 200
    assert site.client.get("/auth/me").status_code == 403
    assert admin.patch(path, json=dict(status="active"), headers=csrf(admin)).status_code == 200
    assert site.client.get("/auth/me").status_code == 401
    assert signin(site.client).status_code == 200
    # Controlled setup of a second local admin; public APIs cannot promote roles.
    with site.store.transaction() as connection:
        connection.execute(
            "UPDATE wb_auth_members SET is_admin=1 WHERE user_id=?", (member["user_id"],)
        )
    github_id = admin.get("/auth/me").json()["member"]["user_id"]
    assert (
        site.client.patch(
            "/api/admin/members/" + github_id,
            json=dict(status="disabled"),
            headers=csrf(site.client),
        ).status_code
        == 200
    )
    denied(
        site.client.patch(path, json=dict(status="disabled"), headers=csrf(site.client)),
        409,
        "last_admin",
    )
    denied(signin(site.device(), password="incorrect"), 401, "invalid_credentials")
    audit = site.client.get(
        "/api/admin/audit", params=dict(actor="@localalice", target="LOCALALICE", result="denied")
    ).json()
    assert audit["total"] == 1
    assert audit["events"][0]["actorGithubLogin"] is None
    assert audit["events"][0]["targetGithubLogin"] is None
    assert (
        audit["events"][0]["actorUsername"] == audit["events"][0]["targetUsername"] == "LocalAlice"
    )


def test_login_rechecks_concurrent_lock_and_password_rotation(site):
    register(site.client)
    snapshot = site.store.local_credential("LocalAlice")
    with site.store.transaction() as connection:
        connection.execute(
            "UPDATE wb_auth_local_credentials SET locked_until=?", (site.clock[0] + 60,)
        )
    with pytest.raises(AuthError) as caught:
        site.store.finish_local_login(snapshot, True, site.auth.config)
    assert caught.value.detail["code"] == "account_locked"
    with site.store.transaction() as connection:
        connection.execute(
            "UPDATE wb_auth_local_credentials SET locked_until=NULL,password_hash=?",
            (passwords.hash_password(secrets.token_urlsafe(24)),),
        )
    with pytest.raises(AuthError) as caught:
        site.store.finish_local_login(snapshot, True, site.auth.config)
    assert caught.value.detail["code"] == "invalid_credentials"


def test_concurrent_failed_attempts_are_atomic(sites):
    site = sites(local_login_max_failures=5)
    register(site.client)
    barrier = Barrier(5)

    def fail(_):
        barrier.wait()
        return signin(site.device(), password="incorrect").status_code

    with ThreadPoolExecutor(max_workers=5) as pool:
        assert list(pool.map(fail, range(5))) == [401] * 5
    assert credential(site)[8] == 5
    assert credential(site)[9] == site.clock[0] + site.auth.config.local_login_lockout_seconds


def v1_database(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript((FIXTURES / "auth/legacy-auth-v1.sql").read_text())
        connection.executescript((FIXTURES / "archive_v2.sql").read_text())
        connection.executescript(CATALOG_SCHEMA)
        connection.execute("PRAGMA user_version=42")
        for old, identity in ((101, 215941469), (201, 5267690), (301, 276146974)):
            connection.execute(
                "UPDATE wb_auth_members SET github_id=?,is_admin=1 WHERE github_id=?",
                (identity, old),
            )
        owner = connection.execute("SELECT user_id FROM wb_auth_members LIMIT 1").fetchone()[0]
        connection.execute(
            """INSERT INTO wb_research_reports
            (report_id,job_id,owner_user_id,study_id,job_number,study_name_snapshot,query_snapshot,days,
             generation_config_identity,report_version,finished_at,user_readable_until,visibility_days,
             policy_version,archive_state,content_state,quality_summary_json,created_at,updated_at)
            VALUES ('preserved','preserved',?,'study',1,'title','query',30,'v1','v1',1,2592001,30,'v1','online','unavailable','{}',1,1)""",
            (owner,),
        )
        connection.commit()


def snapshot(database):
    with closing(sqlite3.connect(database)) as connection:
        tables = [
            r[0]
            for r in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        return {
            name: connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
            for name in tables
        }


def test_production_v1_migration_preserves_all_facts_and_coexists_with_cli(tmp_path):
    database = tmp_path / "workbench.sqlite3"
    v1_database(database)
    before = snapshot(database)
    store = AuthStore(database, clock=lambda: 1800000000)
    store.initialize()
    after = snapshot(database)
    for table in before:
        if table not in {"wb_auth_members", "wb_auth_schema"}:
            assert after[table] == before[table], table
    with store.connection() as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (42,)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert connection.execute("SELECT version FROM wb_auth_schema").fetchall() == [(3,)]
        assert (
            connection.execute(
                "SELECT user_id,github_id,github_login,is_admin,status,daily_generation_limit,active_job_limit,created_at,last_login_at FROM wb_auth_members ORDER BY rowid"
            ).fetchall()
            == before["wb_auth_members"]
        )
        assert connection.execute(
            "SELECT auth_provider,username,display_name FROM wb_auth_members ORDER BY rowid"
        ).fetchall() == [("github", r[2], r[2]) for r in before["wb_auth_members"]]
    store.initialize()
    assert snapshot(database) == after
    cfg = AuthConfig(ORIGIN, "controlled", secrets.token_urlsafe(24), bootstrap_github_id=215941469)
    app = FastAPI()
    auth = AuthService(cfg, store, ControlledGitHub())
    auth.install(app)
    with TestClient(app, base_url=ORIGIN) as client:
        assert register(client).status_code == 201
    result = local_admin.bootstrap(database=database, password_file=tmp_path / "admin.secret")
    assert result["status"] == "created"
    store.bootstrap_admin(cfg)
    assert {r[1] for r in before["wb_auth_members"] if r[3]} == {215941469, 5267690, 276146974}
    for table in before:
        if table.startswith("wb_research_") or table == "migration_unrelated_private_sentinel":
            assert rows(database, table) == before[table]


@pytest.mark.parametrize("versions", [[], [0], [4], [1, 2]])
def test_unsupported_auth_versions_leave_database_unchanged(tmp_path, versions):
    database = tmp_path / "invalid.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE wb_auth_schema(version INTEGER PRIMARY KEY)")
        connection.executemany("INSERT INTO wb_auth_schema VALUES (?)", [(v,) for v in versions])
        connection.commit()
    before = database.read_bytes()
    with pytest.raises(ValueError, match="unsupported auth schema version"):
        AuthStore(database).initialize()
    assert database.read_bytes() == before


def test_migration_failure_rolls_back_original_schema(tmp_path):
    database = tmp_path / "bad-reference.sqlite3"
    v1_database(database)
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("UPDATE wb_auth_sessions SET user_id='missing'")
        connection.commit()
    before = snapshot(database)
    with pytest.raises(ValueError, match="foreign key"):
        AuthStore(database).initialize()
    assert snapshot(database) == before
    with AuthStore(database).connection() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='wb_auth_members_v3'"
            ).fetchone()
            is None
        )


def test_parallel_migration_initializers_are_idempotent(tmp_path):
    database = tmp_path / "parallel.sqlite3"
    v1_database(database)
    # Establish WAL before racing migration, as on the existing production database.
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: AuthStore(database).initialize(), range(4)))
    assert rows(database, "wb_auth_schema") == [(3,)]
    assert rows(database, "wb_auth_local_credentials") == []


def cli(database, password_file, *extra, environment=None):
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if environment:
        env.update(environment)
    args = [
        sys.executable,
        "-B",
        "-m",
        "research_workbench.local_admin",
        "bootstrap",
        "--username",
        "IntelliStream",
        "--password-file",
        str(password_file),
    ]
    if database is not None:
        args.extend(["--database", str(database)])
    return subprocess.run([*args, *extra], env=env, capture_output=True, text=True, check=False)


def standalone(database):
    cfg = AuthConfig(ORIGIN, "controlled", secrets.token_urlsafe(24), bootstrap_github_id=101)
    auth = AuthService(cfg, AuthStore(database), ControlledGitHub())
    app = FastAPI()
    auth.install(app)
    return auth, TestClient(app, base_url=ORIGIN)


def test_local_admin_rejects_invisible_display_name(tmp_path):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "password.private"
    with pytest.raises(ValueError, match="^invalid display name$"):
        local_admin.bootstrap(database=database, password_file=target, display="\ufeff")
    assert not list(tmp_path.iterdir())


def test_cli_create_login_admin_default_env_and_no_plaintext_output(tmp_path):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "password.private"
    result = cli(None, target, environment={"WORKBENCH_DATA_DIR": str(tmp_path)})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "created"
    password = target.read_text().removesuffix("\n")
    assert len(password) == 32 and password.isascii() and not any(c.isspace() for c in password)
    assert any(c.isupper() for c in password) and any(c.islower() for c in password)
    assert any(c.isdigit() for c in password) and any(not c.isalnum() for c in password)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(database.stat().st_mode) == 0o600
    assert password not in result.stdout + result.stderr
    assert password not in str(snapshot(database))
    auth, client = standalone(database)
    response = signin(client, "IntelliStream", password)
    assert response.status_code == 200 and response.json()["member"]["is_admin"] is True
    assert client.get("/api/admin/members").status_code == 200
    auth.store.bootstrap_admin(auth.config)
    assert len(rows(database, "wb_auth_members")) == 2


def test_cli_noop_and_rotation_revoke_all_sessions(tmp_path):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "password.private"
    assert cli(database, target).returncode == 0
    old_password = target.read_text().strip()
    auth, client = standalone(database)
    assert signin(client, "intellistream", old_password).status_code == 200
    other = TestClient(client.app, base_url=ORIGIN)
    assert signin(other, "IntelliStream", old_password).status_code == 200
    before = snapshot(database)
    file_before = target.stat().st_mtime_ns
    result = cli(database, target)
    assert json.loads(result.stdout)["status"] == "exists"
    assert json.loads(result.stdout)["rotated"] is False
    assert target.stat().st_mtime_ns == file_before and target.read_text().strip() == old_password
    assert snapshot(database) == before
    result = cli(database, target, "--rotate")
    summary = json.loads(result.stdout)
    assert result.returncode == 0 and summary["status"] == "rotated" and summary["rotated"] is True
    assert summary["revoked_sessions"] == 2
    new_password = target.read_text().strip()
    assert new_password != old_password and stat.S_IMODE(target.stat().st_mode) == 0o600
    assert new_password not in result.stdout + result.stderr
    assert client.get("/auth/me").status_code == other.get("/auth/me").status_code == 401
    denied(signin(client, "IntelliStream", old_password), 401, "invalid_credentials")
    assert signin(client, "IntelliStream", new_password).status_code == 200
    assert all(r[-1] == "password_rotated" for r in rows(database, "wb_auth_sessions")[:2])
    assert rows(database, "wb_auth_local_credentials")[0][8:] == (0, None)
    with auth.store.connection() as connection:
        connection.execute(
            "CREATE TABLE wb_research_audit(sequence INTEGER,actor_user_id TEXT,action TEXT,study_id TEXT,job_id TEXT,at REAL,result TEXT)"
        )
    events = audit_page(database, limit=100, offset=0, actor="系统")["events"]
    assert {e["action"] for e in events} == {
        "administrator.bootstrap",
        "local_admin.bootstrap",
        "local_admin.rotate_password",
    }
    assert all(e["actorUserId"] is None for e in events)


def test_cli_never_escalates_existing_ordinary_local_or_github_member(tmp_path):
    for provider in ("local", "github"):
        database = tmp_path / (provider + ".sqlite3")
        auth, client = standalone(database)
        if provider == "local":
            assert register(client, "IntelliStream").status_code == 201
        else:
            with auth.store.transaction() as connection:
                connection.execute(
                    "UPDATE wb_auth_members SET username='IntelliStream',github_login='IntelliStream'"
                )
        before = snapshot(database)
        result = cli(database, tmp_path / (provider + ".secret"), "--rotate")
        assert result.returncode != 0 and not (tmp_path / (provider + ".secret")).exists()
        assert snapshot(database) == before


@pytest.mark.parametrize("github_login", ["IntelliStream", "intellistream"])
def test_local_admin_rotation_survives_later_same_named_github_member(tmp_path, github_login):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "password.private"
    created = local_admin.bootstrap(database=database, password_file=target)
    old_password = target.read_text().strip()
    auth, client = standalone(database)
    assert signin(client, "IntelliStream", old_password).status_code == 200
    auth.github.accounts[github_login] = GitHubIdentity(201, github_login)
    github_member = admit(client, github_login)
    github_client = TestClient(client.app, base_url=ORIGIN, follow_redirects=False)
    assert login(github_client, auth.github, github_login).status_code == 200
    before = snapshot(database)
    target_before = target.stat()
    exists = local_admin.bootstrap(database=database, password_file=target)
    assert exists["status"] == "exists" and exists["user_id"] == created["user_id"]
    assert snapshot(database) == before
    assert target.stat() == target_before
    result = cli(database, target, "--rotate")
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "rotated" and summary["revoked_sessions"] == 1
    assert summary["user_id"] == created["user_id"]
    after = snapshot(database)
    assert after["wb_auth_members"] == before["wb_auth_members"]

    def github_sessions(data):
        return [row for row in data["wb_auth_sessions"] if row[1] == github_member["user_id"]]

    assert github_sessions(after) == github_sessions(before)
    assert client.get("/auth/me").status_code == 401
    assert github_client.get("/auth/me").status_code == 200
    denied(signin(client, "IntelliStream", old_password), 401, "invalid_credentials")
    new_password = target.read_text().strip()
    assert new_password != old_password
    assert signin(client, "IntelliStream", new_password).status_code == 200


@pytest.mark.parametrize(
    "kind",
    [
        "password",
        "password-parent",
        "database",
        "database-parent",
        "relative",
        "empty",
        "same-file",
    ],
)
def test_cli_rejects_unsafe_paths(tmp_path, kind):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "secret"
    original = tmp_path / "original"
    original.write_text("controlled-preserved")
    if kind == "password":
        target.symlink_to(original)
    elif kind == "password-parent":
        (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)
        target = tmp_path / "link/secret"
    elif kind == "database":
        database.symlink_to(original)
    elif kind == "database-parent":
        (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)
        database = tmp_path / "link/workbench.sqlite3"
    elif kind == "relative":
        target = "relative-secret"
    elif kind == "empty":
        target = ""
    else:
        target = database
    result = cli(database, target)
    assert result.returncode != 0
    assert original.read_text() == "controlled-preserved"
    assert not list(tmp_path.glob(".local-admin-*.tmp"))


def test_cli_transaction_failure_does_not_publish_password(tmp_path, monkeypatch):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "secret"
    target.write_text("previous-file")

    def fail(*args, **kwargs):
        raise sqlite3.IntegrityError("controlled rollback")

    monkeypatch.setattr(AuthStore, "_audit", fail)
    with pytest.raises(sqlite3.IntegrityError):
        local_admin.bootstrap(database=database, password_file=target)
    assert target.read_text() == "previous-file"
    assert rows(database, "wb_auth_members") == rows(database, "wb_auth_local_credentials") == []
    assert not list(tmp_path.glob(".local-admin-*.tmp"))


@pytest.mark.parametrize("which", ["database", "password"])
@pytest.mark.parametrize("mode,ancestor", [(0o777, False), (0o1777, False), (0o777, True)])
def test_local_admin_rejects_unsafe_parent_permissions(tmp_path, which, mode, ancestor):
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir()
    unsafe.chmod(mode)
    parent = unsafe
    if ancestor:
        parent = unsafe / "private"
        parent.mkdir(mode=0o700)
    database = (parent if which == "database" else tmp_path) / "workbench.sqlite3"
    target = (parent if which == "password" else tmp_path) / "secret"
    target.write_text("previous-file")
    with pytest.raises(ValueError, match="world-writable"):
        local_admin.bootstrap(database=database, password_file=target)
    assert not database.exists()
    assert target.read_text() == "previous-file"
    assert not list(tmp_path.rglob(".local-admin-*.tmp"))
    assert not list(tmp_path.rglob(".instance.lock"))


@pytest.mark.parametrize("which", ["database", "password"])
@pytest.mark.parametrize("ancestor", [False, True])
def test_local_admin_rejects_symlink_parent_chain(tmp_path, which, ancestor):
    real = tmp_path / "real"
    real.mkdir()
    (real / "child").mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    parent = link / "child" if ancestor else link
    database = (parent if which == "database" else tmp_path) / "workbench.sqlite3"
    target = (parent if which == "password" else tmp_path) / "secret"
    target.write_text("previous-file")
    with pytest.raises((ValueError, OSError)):
        local_admin.bootstrap(database=database, password_file=target)
    assert not database.exists()
    assert target.read_text() == "previous-file"
    assert not list(tmp_path.rglob(".local-admin-*.tmp"))


@pytest.mark.parametrize("entrypoint", ["bootstrap", "operations"])
@pytest.mark.parametrize("stage", ["initialize", "sqlite_open", "before_commit", "after_commit"])
def test_local_admin_detects_database_inode_swap(tmp_path, monkeypatch, stage, entrypoint):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "secret"

    def run(rotate=False):
        if entrypoint == "operations":
            return manage_local_admin(tmp_path, "IntelliStream", password_out=target, rotate=rotate)
        return local_admin.bootstrap(database=database, password_file=target, rotate=rotate)

    run()
    before = snapshot(database)
    old_password = target.read_bytes()
    saved = tmp_path / "original.sqlite3"
    replacement = tmp_path / "replacement.sqlite3"
    AuthStore(replacement).initialize()
    replacement_before = replacement.read_bytes()
    expected_inode = (database.stat().st_dev, database.stat().st_ino)
    original_open = os.open
    held = []

    def track_open(path, *args, **kwargs):
        descriptor = original_open(path, *args, **kwargs)
        if path == database.name and "dir_fd" in kwargs:
            held.append(descriptor)
        return descriptor

    def swap():
        assert len(held) == 1
        metadata = os.fstat(held[0])
        assert (metadata.st_dev, metadata.st_ino) == expected_inode
        database.rename(saved)
        replacement.rename(database)

    monkeypatch.setattr(os, "open", track_open)
    if stage == "initialize":
        initialize = AuthStore.initialize

        def swapped_initialize(self):
            swap()
            return initialize(self)

        monkeypatch.setattr(AuthStore, "initialize", swapped_initialize)
    elif stage == "sqlite_open":
        connect = sqlite3.connect

        def swapped_connect(path, *args, **kwargs):
            if held:
                swap()
            return connect(path, *args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", swapped_connect)
    elif stage == "before_commit":
        audit = AuthStore._audit

        def swapped_audit(*args, **kwargs):
            audit(*args, **kwargs)
            assert list(tmp_path.glob(".local-admin-*.tmp"))
            swap()

        monkeypatch.setattr(AuthStore, "_audit", swapped_audit)
    else:
        transaction = AuthStore.transaction

        @contextmanager
        def swapped_transaction(self):
            with transaction(self) as connection:
                yield connection
            swap()

        monkeypatch.setattr(AuthStore, "transaction", swapped_transaction)
    with pytest.raises(ValueError, match="database inode changed"):
        run(rotate=True)
    assert target.read_bytes() == old_password
    assert database.read_bytes() == replacement_before
    assert not list(tmp_path.glob(".local-admin-*.tmp"))
    with pytest.raises(OSError):
        os.fstat(held[0])
    monkeypatch.undo()
    if stage != "after_commit":
        assert snapshot(saved) == before  # In-flight credential/session/audit writes rolled back.
    else:
        # A completed SQLite commit cannot be rolled back; publication still fails closed.
        assert snapshot(saved)["wb_auth_local_credentials"] != before["wb_auth_local_credentials"]


def test_local_admin_checks_sqlite_database_path(tmp_path):
    database = tmp_path / "workbench.sqlite3"
    AuthStore(database).initialize()
    directory = local_admin._parent_fd(database)
    metadata = database.stat()
    try:
        store = local_admin._AdminStore(database, directory, (metadata.st_dev, metadata.st_ino))
        with closing(sqlite3.connect(tmp_path / "other.sqlite3")) as connection:
            with pytest.raises(ValueError, match="SQLite database path changed"):
                store.check_database(connection)
    finally:
        os.close(directory)


def test_config_local_limits_are_validated_and_mapped(site):
    for name in (
        "local_register_rate_limit",
        "local_login_ip_rate_limit",
        "local_login_account_rate_limit",
        "local_login_max_failures",
        "local_login_lockout_seconds",
    ):
        for value in (0, -1, True, 1.5):
            with pytest.raises(ValueError):
                replace(site.auth.config, **{name: value})
    cfg = authentication_config(
        site.config,
        {
            "WORKBENCH_GITHUB_CLIENT_ID": "controlled",
            "WORKBENCH_GITHUB_CLIENT_SECRET": secrets.token_urlsafe(24),
            "WORKBENCH_BOOTSTRAP_GITHUB_ID": "101",
            "WORKBENCH_LOCAL_LOGIN_MAX_FAILURES": "7",
        },
    )
    assert cfg.local_login_max_failures == 7


def test_local_owned_research_all_admin_projections_and_owner_isolation(site, tmp_path):
    from engine_fixture import CONFIG, TOKEN, EngineRig

    from research_workbench.engine_protocol import EngineConfig
    from research_workbench.research import RemoteDispatcher
    from research_workbench.research.artifact_client import EngineClient

    owner = register(site.client).json()["member"]["user_id"]
    admin = site.device()
    login(admin, site.github, "admin")
    study = site.research.create_study(owner, "local private study", idempotency_key="study-local")[
        0
    ]
    site.research.configure_execution(CONFIG, 7 * 86400 - 300)
    job = site.research.enqueue(
        owner, study["id"], "local private question", idempotency_key="job-local"
    )[0]
    engine = EngineRig(tmp_path / "local-engine.sqlite3", lambda: site.clock[0]).start()
    engine_client = EngineClient(EngineConfig(engine.origin, TOKEN, CONFIG))
    dispatcher = RemoteDispatcher(site.research, engine_client, clock=lambda: site.clock[0])
    try:
        for _ in range(30):
            site.clock[0] += 3
            dispatcher.run_once()
            if engine.row(job["id"]):
                break
        assert engine.row(job["id"])
        engine.complete(job["id"])
        for _ in range(30):
            site.clock[0] += 3
            dispatcher.run_once()
            if site.research.get_job(owner, study["id"], job["id"])["status"] == "complete":
                break
        assert site.research.get_job(owner, study["id"], job["id"])["status"] == "complete"
        site.research.enqueue(
            owner, study["id"], "second private question", idempotency_key="job-local-two"
        )
        for endpoint, key in (
            ("queue", "jobs"),
            ("usage", "usage"),
            ("records", "jobs"),
            ("reports", "reports"),
        ):
            response = admin.get("/api/admin/research/" + endpoint)
            assert response.status_code == 200
            items = response.json()[key]
            matching = [item for item in items if item["userId"] == owner]
            assert matching and all(
                item["githubLogin"] is None and item["username"] == "LocalAlice"
                for item in matching
            )
        private = f"/api/research/studies/{study['id']}/jobs/{job['id']}/report.html"
        assert site.client.get(private).status_code == 200
        assert admin.get(private).status_code == 404
        stranger = site.device()
        register(stranger, username="Stranger")
        assert stranger.get(private).status_code == 404
        assert admin.get(f"/api/admin/research/reports/{job['id']}/report.html").status_code == 200
        from research_workbench.archive_validation import permission_probe

        before = snapshot(site.store.database_path)
        proof = permission_probe(
            site.store.database_path,
            site.config.artifact_root,
            site.config.revocation_dir / "research-deletions.jsonl",
            ORIGIN,
            clock=lambda: site.clock[0],
        )
        assert proof["sampleReports"] == 1 and proof["engineOrOAuthCalls"] == 0
        assert snapshot(site.store.database_path) == before
    finally:
        dispatcher.stop()
        engine_client.close()
        engine.stop()


def test_restore_multiple_local_null_identities_preserves_latest_credentials(tmp_path):
    from research_workbench.research import ResearchStore

    current = tmp_path / "current"
    current.mkdir(mode=0o700)
    database = current / "workbench.sqlite3"
    auth, client = standalone(database)
    first = register(client, username="FirstLocal").json()["member"]
    second = register(client, username="SecondLocal").json()["member"]
    ResearchStore(database, member_resolver=auth.store.require_active_member)
    with auth.store.transaction() as connection:
        connection.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)")
        connection.executemany(
            "INSERT INTO wb_runtime_meta VALUES (?,?)",
            [("origin", ORIGIN), ("audience", "private-workbench")],
        )
    journal = current / "journal.jsonl"
    journal.write_text("")
    journal.chmod(0o600)
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir(mode=0o700)
    backup = backup_dir / "workbench.sqlite3"
    with auth.store.connection() as source, closing(sqlite3.connect(backup)) as destination:
        source.backup(destination)
    receipt = backup_dir / "receipt.json"
    receipt.write_text(
        json.dumps(
            dict(
                format="workbench-backup-v1",
                role="workbench",
                integrity="ok",
                database=backup.name,
                sha256=file_sha256(backup),
            )
        )
    )
    changed_hash = passwords.hash_password(secrets.token_urlsafe(24))
    with auth.store.transaction() as connection:
        connection.execute(
            "UPDATE wb_auth_local_credentials SET password_hash=?,failed_attempts=3,locked_until=2000000000 WHERE user_id=?",
            (changed_hash, first["user_id"]),
        )
        connection.execute(
            "UPDATE wb_auth_members SET display_name='Changed',daily_generation_limit=17 WHERE user_id=?",
            (second["user_id"],),
        )
    third = register(client, username="ThirdLocal").json()["member"]
    before = snapshot(database)
    target = tmp_path / "restored"
    result = stage_restore(receipt, database, journal, target, execute=True)
    assert result["allSessionsRevoked"]
    restored = target / "workbench.sqlite3"
    assert rows(restored, "wb_auth_members") == before["wb_auth_members"]
    assert sorted(rows(restored, "wb_auth_local_credentials")) == sorted(
        before["wb_auth_local_credentials"]
    )
    assert rows(restored, "wb_auth_sessions") == []
    assert snapshot(database) == before
    store = AuthStore(restored)
    for member in (first, second, third):
        assert store.require_active_member(member["user_id"]).github_id is None
    with store.connection() as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_archive_startup_gate_accepts_v1_then_migrates_in_place(tmp_path):
    from research_workbench.research import ResearchStore

    root = tmp_path / "startup"
    root.mkdir(mode=0o700)
    database = root / "workbench.sqlite3"
    auth, _ = standalone(database)
    ResearchStore(database, member_resolver=auth.store.require_active_member)
    with auth.store.connection() as connection:
        connection.execute("CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)")
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.executescript("""
            BEGIN IMMEDIATE;
            DROP TABLE wb_auth_local_credentials;
            CREATE TABLE legacy_members (
                user_id TEXT PRIMARY KEY,github_id INTEGER NOT NULL UNIQUE CHECK(github_id>0),
                github_login TEXT NOT NULL,is_admin INTEGER NOT NULL,status TEXT NOT NULL,
                daily_generation_limit INTEGER NOT NULL,active_job_limit INTEGER NOT NULL,
                created_at REAL NOT NULL,last_login_at REAL);
            INSERT INTO legacy_members SELECT user_id,github_id,github_login,is_admin,status,
                daily_generation_limit,active_job_limit,created_at,last_login_at FROM wb_auth_members;
            DROP TABLE wb_auth_members;
            ALTER TABLE legacy_members RENAME TO wb_auth_members;
            UPDATE wb_auth_schema SET version=1;
            COMMIT;
        """)
    assert require_archive_schema(database, website=True) == 3
    config = WorkbenchConfig(ORIGIN, root, minimum_free_bytes=0)
    app = create_app(
        config=config,
        auth_config=auth.config,
        github=ControlledGitHub(),
        dispatcher_factory=QuietDispatcher,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert register(client).status_code == 201
        assert rows(database, "wb_auth_schema") == [(3,)]
        assert require_archive_schema(database, website=True) == 3


@pytest.mark.parametrize(
    "path,auth_or_api",
    [
        ("/auth", True),
        ("/auth/", True),
        ("/auth/me", True),
        ("//auth//local/login/", True),
        ("/api", True),
        ("/api/", True),
        ("/api/session", True),
        ("/assets/app.js", False),
        ("/authentic.css", False),
        ("/api-docs.js", False),
    ],
)
def test_boundary_merges_auth_vary_without_affecting_static_cache(path, auth_or_api, caplog):
    from research_workbench.security import (
        CANONICAL_PATH_KEY,
        STATIC_CACHE_MARKER_KEY,
        CacheTier,
        RequestBoundary,
        StaticCacheMarker,
        StaticCacheToken,
    )

    token = StaticCacheToken()
    config = SimpleNamespace(origin=ORIGIN, host=urlsplit(ORIGIN).netloc)
    messages = []

    async def app(scope, receive, send):
        start = {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"Vary", b"Accept-Encoding"), (b"vary", b"accept-encoding, Origin")],
        }
        if not auth_or_api:
            start[STATIC_CACHE_MARKER_KEY] = StaticCacheMarker(
                token, scope[CANONICAL_PATH_KEY], CacheTier.IMMUTABLE
            )
        await send(start)
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": [(b"host", config.host.encode())],
    }
    boundary = RequestBoundary(app, config=config, static_token=token)
    asyncio.run(boundary(scope, receive, send))
    assert messages[0]["status"] == 200
    headers = messages[0]["headers"]
    assert [v for k, v in headers if k.lower() == b"vary"] == [
        b"Accept-Encoding, Origin, Cookie" if auth_or_api else b"Accept-Encoding, Origin"
    ]
    assert [v for k, v in headers if k.lower() == b"cache-control"] == [
        b"no-store" if auth_or_api else CacheTier.IMMUTABLE.value
    ]
    assert not caplog.records


def test_local_composed_boundary_enforces_large_body_code_and_timeout(site, monkeypatch):
    from research_workbench.security import RequestBoundary

    denied(
        site.client.post(
            "/auth/local/register",
            content=b" " * 20000,
            headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        ),
        413,
        "input_too_large",
    )
    original = asyncio.timeout
    seen, messages = [], []

    def timeout(seconds):
        seen.append(seconds)
        return original(0.001)

    async def receive():
        await asyncio.sleep(0.02)
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        messages.append(message)

    async def app(*args):
        pytest.fail("timed-out body must not reach routes")

    monkeypatch.setattr(asyncio, "timeout", timeout)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/auth/local/login",
        "headers": [(b"host", b"workbench.example.test"), (b"origin", ORIGIN.encode())],
    }
    asyncio.run(RequestBoundary(app, config=site.config)(scope, receive, send))
    assert seen == [5]
    assert messages[0]["status"] == 408
    assert json.loads(messages[1]["body"])["detail"]["code"] == "input_timeout"


def test_registration_hashing_runs_off_the_event_loop(site, monkeypatch):
    from research_workbench.auth import service

    threads = {}
    original_body, original_hash = service._body, passwords.hash_user_password

    async def body(*args, **kwargs):
        threads["loop"] = get_ident()
        return await original_body(*args, **kwargs)

    def hashed(password):
        threads["hash"] = get_ident()
        return original_hash(password)

    monkeypatch.setattr(service, "_body", body)
    monkeypatch.setattr(passwords, "hash_user_password", hashed)
    assert register(site.client).status_code == 201
    assert threads["loop"] != threads["hash"]


def test_cli_password_is_published_only_after_database_commit(tmp_path, monkeypatch):
    database, target = tmp_path / "workbench.sqlite3", tmp_path / "secret"
    original = local_admin.os.replace
    published = []

    def replace_file(source, destination, **kwargs):
        credentials = rows(database, "wb_auth_local_credentials")
        assert len(credentials) == 1
        metadata = os.stat(source, dir_fd=kwargs["src_dir_fd"], follow_symlinks=False)
        assert stat.S_IMODE(metadata.st_mode) == 0o600
        published.append(True)
        return original(source, destination, **kwargs)

    monkeypatch.setattr(local_admin.os, "replace", replace_file)
    assert local_admin.bootstrap(database=database, password_file=target)["status"] == "created"
    assert published == [True]


@pytest.mark.parametrize("username", ["ab", "IntelliStream ", " bad", "bad/name", "你好用户"])
def test_cli_username_validation_is_fail_closed(tmp_path, username):
    with pytest.raises(ValueError, match="invalid username"):
        local_admin.bootstrap(
            database=tmp_path / "db.sqlite3", password_file=tmp_path / "secret", username=username
        )
    assert not (tmp_path / "db.sqlite3").exists()
    assert not (tmp_path / "secret").exists()
