"""Actual sessions enforce acceptance policy across admin and feature routes."""

import json
from dataclasses import replace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from research_workbench.auth import AuthConfig, AuthService, AuthStore, require_admin
from research_workbench.auth.local_admin import manage_local_admin
from research_workbench.config import WorkbenchConfig, authentication_config

ORIGIN = "http://127.0.0.1:8791"


@pytest.fixture
def acceptance(tmp_path):
    receipt = manage_local_admin(
        tmp_path / "site", "acceptance-reader", password_out=tmp_path / "password"
    )
    config = AuthConfig(
        ORIGIN,
        development_http=True,
        local_only=True,
        read_only_user_ids=frozenset({receipt["userId"]}),
    )
    service = AuthService(config, AuthStore(tmp_path / "site/workbench.sqlite3"))
    app = FastAPI()
    service.install(app)
    calls = []

    @app.get("/api/admin-read")
    def read(member=Depends(require_admin)):
        return {"userId": member.user_id}

    @app.api_route("/api/independent-integration", methods=["POST", "PUT", "PATCH", "DELETE"])
    def write():
        calls.append("write")
        return {"changed": True}

    client = TestClient(app, base_url=ORIGIN)
    response = client.post(
        "/auth/local/login",
        headers={"Origin": ORIGIN},
        json={
            "username": "acceptance-reader",
            "password": (tmp_path / "password").read_text().strip(),
        },
    )
    assert response.status_code == 200
    return client, response.json(), calls, service


def test_real_login_admin_read_logout(acceptance):
    client, session, _, _ = acceptance
    assert session["member"]["is_admin"] is True
    assert session["member"]["read_only"] is True
    assert client.get("/api/admin-read").status_code == 200
    assert client.get("/auth/session").json()["member"]["read_only"] is True
    assert client.get("/auth/github/login").status_code == 403
    assert (
        client.post(
            "/api/session/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"]}
        ).status_code
        == 204
    )
    assert client.get("/api/admin-read").status_code == 401


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "path",
    [
        "/api/independent-integration",
        "/api/feedback/v1/items",
        "/api/agent/notes",
        "/api/admin/members/test",
    ],
)
def test_all_write_routers_blocked_even_with_valid_csrf(acceptance, method, path):
    client, session, calls, _ = acceptance
    response = client.request(
        method, path, headers={"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"]}, json={}
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "read_only_account"
    assert calls == []


def test_readonly_cannot_register_or_modify_self(acceptance):
    client, session, _, _ = acceptance
    response = client.post("/auth/local/register", headers={"Origin": ORIGIN}, json={})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "read_only_account"


def test_normal_admin_unaffected_and_logout_requires_csrf(acceptance):
    client, session, calls, service = acceptance
    assert client.post("/api/session/logout").status_code == 403
    service.config = replace(service.config, read_only_user_ids=frozenset())
    assert client.post("/api/independent-integration").status_code == 200
    assert calls == ["write"]


def test_local_only_is_explicit_loopback_and_policy_survives_config_omission(tmp_path):
    with pytest.raises(ValueError):
        AuthConfig("https://example.test", local_only=True)
    config = WorkbenchConfig(origin=ORIGIN, data_dir=tmp_path, allow_loopback_http=True)
    policy = tmp_path / "read-only-users.json"
    policy.write_text(json.dumps(["stable-user-id"]))
    policy.chmod(0o600)
    auth = authentication_config(config, {"WORKBENCH_LOCAL_ONLY": "1"})
    assert auth.read_only_user_ids == frozenset({"stable-user-id"})
    policy.write_text("invalid")
    with pytest.raises(ValueError):
        authentication_config(config, {"WORKBENCH_LOCAL_ONLY": "1"})


def test_provision_real_empty_environment_and_restart(tmp_path):
    import asyncio
    import hashlib
    import sqlite3

    from research_workbench.app import create_app
    from research_workbench.readonly_preview import provision
    from research_workbench.runner import load_configuration

    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>test build</html>")
    (web / "workbench-release.json").write_text(
        json.dumps(
            {
                "format": "research-workbench-web-v1",
                "api": "same-origin",
                "base": "/",
                "mode": "workbench",
                "sourceCommit": "a" * 40,
                "files": {
                    "index.html": hashlib.sha256((web / "index.html").read_bytes()).hexdigest()
                },
            }
        )
    )
    directory = tmp_path / "acceptance"
    receipt = asyncio.run(provision(directory, web))
    settings = load_configuration(directory / "site.private.json")
    config = WorkbenchConfig.from_env(settings)
    auth = authentication_config(config, settings)
    assert receipt["readOnly"] is True
    with TestClient(create_app(config=config, auth_config=auth), base_url=ORIGIN) as client:
        result = client.post(
            "/auth/local/login",
            headers={"Origin": ORIGIN},
            json={
                "username": receipt["username"],
                "password": (directory / "password.private").read_text().strip(),
            },
        )
        assert result.status_code == 200
        assert result.json()["member"]["read_only"] is True
        assert client.get("/api/admin/members").status_code == 200
        response = client.get("/api/feedback/v1/review/batches")
        assert response.status_code == 200
        assert client.post("/api/feedback/v1/items", json={}).status_code == 403
    with sqlite3.connect(config.database) as connection:
        assert connection.execute("SELECT count(*) FROM wb_auth_members").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM wb_research_jobs").fetchone()[0] == 0
    with pytest.raises(FileExistsError):
        asyncio.run(provision(directory, web))
