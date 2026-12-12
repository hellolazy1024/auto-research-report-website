"""Actual website and website-owned engine TCP processes in independent environments."""

import contextlib
import hashlib
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from test_research import env as source_env

from research_workbench.app import create_app
from research_workbench.auth import AuthConfig, GitHubIdentity, GitHubUnavailable
from research_workbench.config import WorkbenchConfig
from research_workbench.engine_protocol import GENERATION_CONFIG, EngineConfig

STUDIES = "/api/research/studies"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Provider:
    def __init__(self):
        self.codes = {}
        self.accounts = {
            name: GitHubIdentity(identity, "controlled-" + name)
            for name, identity in [("admin", 1101), ("alice", 1201), ("bob", 1301)]
        }

    def authorization_url(self, state, challenge):
        return "https://github.com/login/oauth/authorize?state=" + state

    async def identity_from_code(self, code, verifier):
        try:
            return self.codes.pop(code)
        except KeyError:
            raise GitHubUnavailable() from None

    async def resolve_identity(self, login):
        for name, value in self.accounts.items():
            if login in {name, value.github_login}:
                return value
        raise GitHubUnavailable()


def login(client, provider, account):
    start = client.get("/auth/github/login", params={"return_to": "/#/research"})
    assert start.status_code == 302
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    code = secrets.token_urlsafe(24)
    provider.codes[code] = provider.accounts[account]
    callback = client.get("/auth/github/callback", params={"state": state, "code": code})
    assert callback.status_code == 303
    return client.get("/api/session")


def headers(client, key=None):
    session = client.get("/api/session")
    assert session.status_code == 200
    result = {
        "Origin": str(client.base_url).rstrip("/"),
        "X-CSRF-Token": session.json()["csrf_token"],
    }
    if key:
        result["Idempotency-Key"] = key
    return result


def create_study(client, name="controlled private study"):
    response = client.post(
        STUDIES, json={"name": name}, headers=headers(client, secrets.token_hex(16))
    )
    assert response.status_code in {200, 201}
    return response.json()["id"]


def submit(client, study, query="controlled private question", key=None):
    response = client.post(
        STUDIES + "/" + study + "/jobs",
        json={"query": query, "days": 30},
        headers=headers(client, key or secrets.token_hex(16)),
    )
    assert response.status_code == 202
    return response.json()["id"]


def wait_job(client, study, identity, status="complete"):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(STUDIES + "/" + study + "/jobs/" + identity)
        assert response.status_code == 200
        row = response.json()
        if row["status"] == status:
            return row
        if row["status"] == "failed" and status != "failed":
            pytest.fail("controlled job failed: " + str(row.get("errorCode")))
        time.sleep(0.05)
    pytest.fail("website did not reach expected controlled execution state")


class Engine:
    def __init__(self, root, *, original_query=False, budget_origin=None):
        interpreter = os.getenv("RESEARCH_ENGINE_PYTHON")
        if not interpreter or not Path(interpreter).is_file():
            pytest.fail("RESEARCH_ENGINE_PYTHON must name the separately installed engine Python")
        self.python = interpreter
        self.repo = Path(__file__).resolve().parents[2]
        self.script = self.repo / "engine/tests/serve_internal_engine_acceptance.py"
        assert self.script.is_file()
        self.original_query = original_query
        self.budget_origin = budget_origin
        self.root = root
        self.state = root / "execution-state"
        self.token = secrets.token_urlsafe(48)
        self.token_file = root / "token.private"
        self.token_file.write_text(self.token)
        self.token_file.chmod(0o600)
        self.port = free_port()
        self.origin = "http://127.0.0.1:" + str(self.port)
        self.log = (root / "engine.log").open("ab")
        self.proc = None
        self.start()

    def start(self, resume=False, bind_retries=3):
        command = [
            self.python,
            "-B",  # Acceptance processes must not write bytecode into engine source trees.
            "-u",
            str(self.script),
            "--state-dir",
            str(self.state),
            "--token-file",
            str(self.token_file),
            "--port",
            str(self.port),
        ]
        if resume:
            command.append("--resume-isolated")
        if self.original_query:
            command.append("--original-query")
        if self.budget_origin:
            command.extend(["--budget-origin", self.budget_origin])
        self.proc = subprocess.Popen(
            command,
            cwd=self.repo,
            env={
                k: v
                for k, v in os.environ.items()
                if k in {"PATH", "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"}
            },
            stdout=self.log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        with httpx.Client(base_url=self.origin, timeout=0.2, trust_env=False) as client:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    # A released ephemeral port can be claimed before the child binds.
                    # Retry only initial startup, before any caller stores the origin.
                    log = (self.root / "engine.log").read_bytes()[-8192:].lower()
                    if not resume and bind_retries and b"address already in use" in log:
                        self.port = free_port()
                        self.origin = "http://127.0.0.1:" + str(self.port)
                        return self.start(bind_retries=bind_retries - 1)
                    self.close()
                    raise AssertionError("controlled engine exited during startup")
                try:
                    if client.get("/healthz").status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
        self.close()
        raise AssertionError("controlled engine did not start within 15 seconds")

    def release(self):
        (self.state / "release-worker").touch()

    def get(self, identity):
        with httpx.Client(base_url=self.origin, timeout=1, trust_env=False) as client:
            return client.get(
                "/internal/v1/executions/" + identity,
                headers={"Authorization": "Bearer " + self.token},
            ).json()

    def crash_restart(self):
        assert self.proc.poll() is None
        self.proc.kill()
        self.proc.wait(timeout=5)
        self.start(True)

    def close(self):
        if self.state.exists():
            self.release()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.log.close()


@pytest.mark.parametrize("original_query", [False, True])
def test_engine_initial_bind_collision_retries_before_origin_is_used(
    tmp_path, monkeypatch, original_query
):
    interpreter = tmp_path / "installed-engine-python"
    interpreter.touch()
    monkeypatch.setenv("RESEARCH_ENGINE_PYTHON", str(interpreter))
    monkeypatch.setenv("PYTHONPATH", "/website-only-packages")
    ports = iter([12345, 23456])
    commands, options, probes = [], [], []

    class Process:
        def __init__(self, returncode):
            self.returncode = returncode

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, timeout):
            assert self.returncode is not None
            return self.returncode

    def popen(command, **kwargs):
        commands.append(command)
        options.append(kwargs)
        if len(commands) == 1:
            kwargs["stdout"].write(b"Address already in use\n")
            kwargs["stdout"].flush()
            return Process(1)
        return Process(None)

    class Client:
        def __init__(self, *, base_url, **kwargs):
            self.origin = base_url

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, path):
            probes.append((self.origin, path))
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(sys.modules[__name__], "free_port", lambda: next(ports))
    engine = Engine(tmp_path, original_query=original_query)
    try:
        assert len(commands) == 2
        assert [command[command.index("--port") + 1] for command in commands] == ["12345", "23456"]
        for command, kwargs in zip(commands, options, strict=True):
            assert command[0] == str(interpreter)
            assert ("--original-query" in command) is original_query
            assert "--resume-isolated" not in command
            assert kwargs["cwd"] == engine.repo
            assert kwargs["env"] == {
                k: v
                for k, v in os.environ.items()
                if k in {"PATH", "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"}
            }
        assert engine.origin == "http://127.0.0.1:23456"
        assert probes == [(engine.origin, "/healthz")]
    finally:
        engine.close()
    assert engine.proc.poll() == 0
    assert engine.log.closed


class WireFaults:
    """Local test-only proxy: real HTTP forwards, no logs, no credential persistence."""

    def __init__(self, engine):
        self.engine = engine
        self.drop_put = False
        self.offline = False
        self.corrupt = False
        self.gate_put = False
        self.gate_ack = False
        self.ack_received = threading.Event()
        self.release_ack = threading.Event()
        self.received = threading.Event()
        self.release = threading.Event()
        self.calls = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def forward(self):
                content = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                owner.calls.append((self.command, self.path))
                if owner.offline:
                    self.send_response(503)
                    self.end_headers()
                    return
                if self.command == "PUT" and owner.gate_put:
                    owner.gate_put = False
                    owner.received.set()
                    owner.release.wait(5)
                if self.command == "POST" and self.path.endswith("/ack") and owner.gate_ack:
                    owner.ack_received.set()
                    owner.release_ack.wait(15)
                with httpx.Client(base_url=engine.origin, trust_env=False, timeout=2) as client:
                    response = client.request(
                        self.command,
                        self.path,
                        content=content,
                        headers={
                            key: value
                            for key, value in self.headers.items()
                            if key.lower() not in {"host", "connection", "content-length"}
                        },
                    )
                if self.command == "PUT" and owner.drop_put:
                    owner.drop_put = False
                    self.close_connection = True
                    with contextlib.suppress(OSError):
                        self.connection.shutdown(socket.SHUT_RDWR)
                    return
                data = response.content
                if owner.corrupt and "/artifacts/" in self.path and data:
                    data = bytes([data[0] ^ 1]) + data[1:]
                try:
                    self.send_response(response.status_code)
                    for key, value in response.headers.items():
                        if key.lower() not in {"connection", "transfer-encoding", "content-length"}:
                            self.send_header(key, value)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = forward
            do_PUT = forward
            do_POST = forward

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def close(self):
        self.release.set()
        self.release_ack.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


@pytest.fixture
def pair(tmp_path, request):
    assert importlib.util.find_spec("sage_vllm_daily") is None
    website_port = free_port()
    origin = "http://127.0.0.1:" + str(website_port)
    engine = Engine(tmp_path, budget_origin=origin, **getattr(request, "param", {}))
    wire = WireFaults(engine)
    provider = Provider()
    offset = [0]
    config = WorkbenchConfig(
        origin,
        tmp_path / "website-state",
        web_dir=Path(os.environ["RESEARCH_WORKBENCH_WEB_DIR"])
        if os.getenv("RESEARCH_WORKBENCH_WEB_DIR")
        else None,
        allow_loopback_http=True,
        minimum_free_bytes=0,
        engine=EngineConfig(wire.origin, engine.token, timeout_seconds=0.4),
    )
    auth = AuthConfig(
        origin,
        "controlled-client",
        "controlled-secret",
        bootstrap_github_id=1101,
        development_http=True,
        default_daily_generation_limit=100,
        default_active_job_limit=5,
    )
    env = {
        "engine": engine,
        "wire": wire,
        "provider": provider,
        "config": config,
        "auth": auth,
        "clockOffset": offset,
    }
    context = [None]

    def start(cookies=None):
        app = create_app(
            config=config, auth_config=auth, github=provider, clock=lambda: time.time() + offset[0]
        )
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", website_port))
        listener.listen(128)
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
        context[0] = (server, thread, listener)
        thread.start()
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        admin = httpx.Client(base_url=origin, follow_redirects=False, trust_env=False)
        alice = httpx.Client(base_url=origin, follow_redirects=False, trust_env=False)
        bob = httpx.Client(base_url=origin, follow_redirects=False, trust_env=False)
        env.update(app=app, admin=admin, alice=alice, bob=bob)
        if cookies:
            for name in ["admin", "alice", "bob"]:
                env[name].cookies.update(cookies[name])
            return
        assert login(admin, provider, "admin").status_code == 200
        members = {}
        for account in ["alice", "bob"]:
            resolved = admin.post(
                "/api/admin/members/resolve", json={"github_login": account}, headers=headers(admin)
            )
            admitted = admin.post(
                "/api/admin/members",
                json={"confirmation_token": resolved.json()["confirmation_token"]},
                headers=headers(admin),
            )
            assert admitted.status_code == 200
            members[account] = admitted.json()["member"]
        env["members"] = members
        assert login(alice, provider, "alice").status_code == 200
        assert login(bob, provider, "bob").status_code == 200

    def stop():
        for name in ["admin", "alice", "bob"]:
            if name in env:
                env[name].close()
        if context[0] is not None:
            server, thread, listener = context[0]
            server.should_exit = True
            thread.join(5)
            listener.close()
            assert not thread.is_alive()
            context[0] = None

    def restart():
        cookies = {name: dict(env[name].cookies) for name in ["admin", "alice", "bob"]}
        stop()
        start(cookies)

    env["restartWebsite"] = restart
    try:
        start()
        yield env
    finally:
        wire.release.set()
        wire.offline = False
        wire.corrupt = False
        engine.release()
        try:
            stop()
        finally:
            wire.close()
            engine.close()


def test_actual_engine_owned_multi_report_and_all_format_boundaries(pair):
    a, b, m = pair["alice"], pair["bob"], pair["admin"]
    first = create_study(a)
    second = create_study(a, "second controlled study")
    other = create_study(b)
    one = submit(a, first)
    row = wait_job(a, first, one)
    before = {fmt: a.get(path).content for fmt, path in row["report"].items()}
    two = submit(a, first, "second controlled report")
    wait_job(a, first, two)
    three = submit(b, other)
    wait_job(b, other, three)
    assert len({one, two, three}) == 3
    for fmt, path in row["report"].items():
        response = a.get(path)
        assert response.status_code == 200 and response.content == before[fmt]
        assert b.get(path).status_code == 404 and m.get(path).status_code == 404
        assert a.get(path.replace(first, second)).status_code == 404
    queue = m.get("/api/admin/research/queue").json()
    assert "controlled private" not in json.dumps(queue)
    assert a.get("/api/research/usage").json()["charged"] == 2
    assert b.get("/api/research/usage").json()["charged"] == 1
    assert pair["engine"].get(one)["started"] is True


def test_lost_internal_receipt_does_not_duplicate_execution_or_charge(pair):
    a = pair["alice"]
    study = create_study(a)
    pair["wire"].drop_put = True
    identity = submit(a, study, key="controlled-stable-request")
    row = wait_job(a, study, identity)
    assert row["status"] == "complete"
    assert submit(a, study, key="controlled-stable-request") == identity
    assert a.get("/api/research/usage").json()["charged"] == 1
    deliveries = [
        path for method, path in pair["wire"].calls if method == "PUT" and identity in path
    ]
    assert deliveries and all(path.endswith(identity) for path in deliveries)


def test_disable_during_unknown_delivery_cancels_before_late_accept_and_refunds_once(pair):
    a, m = pair["alice"], pair["admin"]
    # Keep the cancelled state observable before the valid terminal ACK clears it.
    # This gate affects only the controlled wire; production cleanup stays unchanged.
    pair["wire"].gate_ack = True
    study = create_study(a)
    pair["wire"].gate_put = True
    identity = submit(a, study)
    assert pair["wire"].received.wait(3)
    target = pair["members"]["alice"]["user_id"]
    disabled = m.patch(
        "/api/admin/members/" + target, json={"status": "disabled"}, headers=headers(m)
    )
    assert disabled.status_code == 200
    assert a.get(STUDIES).status_code in {401, 403}
    deadline = time.monotonic() + 8
    cancelled = None
    while time.monotonic() < deadline:
        cancelled = pair["engine"].get(identity)
        if cancelled.get("status") == "cancelled":
            break
        time.sleep(0.05)
    assert cancelled["status"] == "cancelled" and cancelled["started"] is False
    pair["wire"].release.set()
    time.sleep(0.6)
    assert pair["engine"].get(identity)["started"] is False
    assert pair["wire"].ack_received.wait(3)
    pair["wire"].release_ack.set()
    enabled = m.patch("/api/admin/members/" + target, json={"status": "active"}, headers=headers(m))
    assert enabled.status_code == 200 and a.get(STUDIES).status_code in {401, 403}
    assert login(a, pair["provider"], "alice").status_code == 200
    wait_job(a, study, identity, "failed")
    usage = a.get("/api/research/usage").json()
    assert usage["accepted"] == 1 and usage["charged"] == 0 and usage["refunded"] == 1
    time.sleep(0.4)
    assert a.get("/api/research/usage").json()["refunded"] == 1


def test_actual_engine_crash_keeps_started_charge_and_explicit_retry_creates_new_attempt(pair):
    a = pair["alice"]
    study = create_study(a)
    identity = submit(a, study, "HOLD controlled interruption")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if pair["engine"].get(identity).get("status") == "running":
            break
        time.sleep(0.05)
    assert pair["engine"].get(identity)["started"]
    pair["engine"].crash_restart()
    failed = wait_job(a, study, identity, "failed")
    assert failed["status"] == "failed" and a.get("/api/research/usage").json()["charged"] == 1
    pair["engine"].release()
    retried = a.post(
        STUDIES + "/" + study + "/jobs/" + identity + "/retry",
        json={},
        headers=headers(a, secrets.token_hex(16)),
    )
    assert retried.status_code == 202
    new = retried.json()["id"]
    assert new != identity
    wait_job(a, study, new)
    assert a.get("/api/research/usage").json()["charged"] == 2


def test_website_restart_and_engine_disconnect_keep_history_and_same_mapping(pair):
    a = pair["alice"]
    study = create_study(a)
    original = submit(a, study)
    row = wait_job(a, study, original)
    path = row["report"]["html"]
    original_bytes = a.get(path).content
    waiting = submit(a, study, "HOLD controlled across website restart")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if pair["engine"].get(waiting).get("status") == "running":
            break
        time.sleep(0.05)
    assert pair["engine"].get(waiting)["started"]
    pair["wire"].offline = True
    pair["restartWebsite"]()
    a = pair["alice"]
    assert a.get("/api/session").status_code == 200
    assert a.get(path).status_code == 200 and a.get(path).content == original_bytes
    assert a.get("/api/research/usage").json()["charged"] == 2
    pair["engine"].release()
    time.sleep(0.4)
    assert pair["engine"].get(waiting)["status"] == "complete"
    assert a.get("/api/research/usage").json()["refunded"] == 0
    pair["wire"].offline = False
    wait_job(a, study, waiting)
    listing = a.get(STUDIES + "/" + study + "/jobs").json()
    assert listing["total"] == 2 and {item["id"] for item in listing["jobs"]} == {original, waiting}
    assert a.get(path).content == original_bytes
    assert a.get("/api/research/usage").json()["charged"] == 2


def test_tampered_artifact_is_never_archived_as_a_complete_report(pair):
    a = pair["alice"]
    study = create_study(a)
    pair["wire"].corrupt = True
    identity = submit(a, study)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        current = a.get(STUDIES + "/" + study + "/jobs/" + identity).json()
        if current["status"] == "failed":
            break
        time.sleep(0.05)
    current = a.get(STUDIES + "/" + study + "/jobs/" + identity).json()
    assert current["status"] != "complete"
    for fmt in ["html", "json", "pdf"]:
        assert (
            a.get(STUDIES + "/" + study + "/jobs/" + identity + "/report." + fmt).status_code != 200
        )
    assert a.get("/api/research/usage").json()["charged"] == 1


def test_late_completed_report_does_not_extend_expired_retention(pair):
    a = pair["alice"]
    study = create_study(a)
    identity = submit(a, study, "HOLD controlled expired delivery")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if pair["engine"].get(identity).get("started"):
            break
        time.sleep(0.05)
    pair["wire"].offline = True
    pair["engine"].release()
    time.sleep(0.4)
    assert pair["engine"].get(identity)["status"] == "complete"
    pair["clockOffset"][0] = 91 * 86400
    assert login(a, pair["provider"], "alice").status_code == 200
    pair["wire"].offline = False
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        current = a.get(STUDIES + "/" + study + "/jobs/" + identity).json()
        if current.get("status") in {"complete", "failed"}:
            break
        time.sleep(0.05)
    assert current.get("status") in {"complete", "failed"}
    for fmt in ["html", "json", "pdf"]:
        assert (
            a.get(STUDIES + "/" + study + "/jobs/" + identity + "/report." + fmt).status_code != 200
        )
    # The receipt remains charged on its original acceptance day; current day is separate.
    assert a.get(STUDIES + "/" + study + "/jobs/" + identity).status_code == 200


@pytest.mark.parametrize("pair", [{"original_query": True}], indirect=True)
def test_installed_runner_uses_unmodified_query_html_pdf_and_website_archive(pair):
    a, b, m = pair["alice"], pair["bob"], pair["admin"]
    with httpx.Client(base_url=pair["engine"].origin, trust_env=False) as direct:
        assert direct.get("/readyz").status_code == 401
        assert (
            direct.get(
                "/readyz",
                headers={
                    "Authorization": "Bearer " + pair["engine"].token,
                    "Origin": str(a.base_url).rstrip("/"),
                },
            ).status_code
            == 401
        )
    study = create_study(a)
    identity = submit(a, study, "KV cache", key="controlled-original-query")
    row = wait_job(a, study, identity)
    assert set(row["report"]) == {"html", "json", "pdf"}
    report = a.get(row["report"]["json"]).json()
    assert report["generation"]["evidenceVersion"] == "topic-query-research-rendering-v8"
    assert report["quality"]["status"] == "sufficient"
    assert report["synthesisStatus"] == "generated"
    assert report["prCoverage"]["direct"] == 1
    assert {paper["id"] for paper in report["papers"]} == {"arxiv-2611.00001", "arxiv-1706.00001"}
    assert report["title"] == "Decode reuses KV cache" and len(report["title"]) <= 32
    assert report["pullRequests"][0]["workId"] == "github:vllm-project/vllm#701"
    for fmt, path in row["report"].items():
        response = a.get(path)
        assert response.status_code == 200
        assert b.get(path).status_code == 404 and m.get(path).status_code == 404
        if fmt == "pdf":
            assert response.content.startswith(b"%PDF-") and b"%%EOF" in response.content
            assert len(response.content) > 1000
        if fmt == "html":
            assert b"701" in response.content and b"2611.00001" in response.content
            assert report["abstract"] in response.text
    assert a.get("/api/research/usage").json()["charged"] == 1
    assert submit(a, study, "KV cache", key="controlled-original-query") == identity
    # The actual producer recorded both source retrieval and model HTTP calls.
    events = [
        json.loads(line)
        for line in (pair["engine"].state / "controlled-provider-events.jsonl")
        .read_text()
        .splitlines()
    ]
    assert {event["provider"] for event in events} == {"arxiv", "github", "model"}
    assert all(event["testOnly"] for event in events)
    assert len([event for event in events if event["provider"] == "arxiv"]) >= 2
    paid_calls = len([event for event in events if event["provider"] == "model"])
    assert paid_calls == report["researchProcess"]["model_attempts"] == 6
    budget = m.get("/api/admin/site-budget").json()
    assert budget["used"] == {"tokens": paid_calls * 30, "cost_nusd": paid_calls * 10000}
    assert budget["reserved"] == {"tokens": 0, "cost_nusd": 0}
    assert a.get("/api/admin/site-budget").status_code == 403
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and pair["engine"].get(identity)["status"] != "cleared":
        time.sleep(0.05)
    assert pair["engine"].get(identity)["status"] == "cleared"
    pair["engine"].crash_restart()
    assert pair["engine"].get(identity)["status"] == "cleared"
    assert pair["engine"].get(identity)["started"] is True
    assert a.get(row["report"]["pdf"]).content.startswith(b"%PDF-")
    if pair["config"].web_dir:
        receipt = json.loads((pair["config"].web_dir / "workbench-release.json").read_text())
        for path, expected in receipt["files"].items():
            response = a.get("/" + path)
            assert response.status_code == 200
            assert hashlib.sha256(response.content).hexdigest() == expected


@pytest.fixture
def deadline_env(tmp_path):
    yield from source_env.__wrapped__(tmp_path)


@pytest.mark.parametrize("engine_clock_offset", [0, -2, -300])
def test_default_deadline_accepts_clock_skew_and_keeps_real_expiry(
    deadline_env, tmp_path, engine_clock_offset
):
    env = deadline_env
    env.clock[0] += 0.25
    job = env.job(env.study())
    delivery = env.store.claim_delivery()
    row, payload, action = env.store.prepare_delivery(job["id"], delivery["lease_token"])
    assert action == "reconcile"
    python = os.environ["RESEARCH_ENGINE_PYTHON"]
    # This is the separately installed real EngineStore, not the website's HTTP peer fixture.
    probe = """
import json,sys
from pathlib import Path
from uuid import uuid4
from research_execution.storage import EngineError,EngineStore
value=json.loads(sys.stdin.read())
clock=[value['websiteNow']+value['offset']]
store=EngineStore(Path(sys.argv[1]),generation_config=value['payload']['generationConfig'],clock=lambda:clock[0])
identity=value['executionId']
payload=value['payload']
first,new=store.accept(identity,payload)
assert new and first['status']=='queued' and not first['started']
second,new=store.accept(identity,payload)
assert not new and second==first
for delta in [0,1]:
    clock[0]=payload['expiresAt']+delta
    try:
        store.accept(str(uuid4()),payload)
    except EngineError as exc:
        assert (exc.code,exc.status)==('execution_expired',422)
    else:
        raise AssertionError('truly expired request was accepted')
assert store.claim_next() is None
final=store.get(identity)
assert final['status']=='failed' and final['errorCode']=='execution_expired' and not final['started']
reopened=EngineStore(Path(sys.argv[1]),generation_config=payload['generationConfig'],clock=lambda:clock[0])
retained,new=reopened.accept(identity,payload)
assert not new and retained==final
with reopened.connection() as conn:
    count=conn.execute('SELECT COUNT(*) FROM executions').fetchone()[0]
assert count==1
print(json.dumps({'accepted':True,'expiredNewIdsRejected':2,'executionCount':count,'retained':retained['status'],'started':retained['started']}))
"""
    output = subprocess.check_output(
        [python, "-I", "-B", "-c", probe, str(tmp_path / "real-engine-clock-state")],
        input=json.dumps(
            {
                "websiteNow": env.clock[0],
                "offset": engine_clock_offset,
                "executionId": row["execution_id"],
                "payload": payload,
            }
        ),
        text=True,
        timeout=10,
        env={k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "LANG", "LC_ALL"}},
    )
    result = json.loads(output)
    assert result == {
        "accepted": True,
        "expiredNewIdsRejected": 2,
        "executionCount": 1,
        "retained": "failed",
        "started": False,
    }
    assert env.store.usage("A")["accepted"] == env.store.usage("A")["charged"] == 1


def test_site_and_installed_engine_share_new_default_configuration_identity():
    config = EngineConfig.from_env(
        {"WORKBENCH_ENGINE_ORIGIN": "http://127.0.0.1:8768", "WORKBENCH_ENGINE_TOKEN": "x" * 32}
    )
    assert config.generation_config == GENERATION_CONFIG == "research-v1-bounded-82f280ce"
    proof = subprocess.check_output(
        [
            os.environ["RESEARCH_ENGINE_PYTHON"],
            "-I",
            "-c",
            "from research_execution.protocol import GENERATION_CONFIG; print(GENERATION_CONFIG)",
        ],
        text=True,
        timeout=10,
    ).strip()
    assert proof == config.generation_config
    assert (
        EngineConfig("http://127.0.0.1:8768", "x" * 32, "legacy-preserved").generation_config
        == "legacy-preserved"
    )
