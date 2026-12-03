import hashlib
import json
import os

import pytest

from research_workbench import runner
from research_workbench.auth import AuthConfig
from research_workbench.config import WorkbenchConfig, authentication_config
from research_workbench.engine_protocol import EngineConfig
from research_workbench.runner import load_configuration, runtime_environment


def test_explicit_network_settings_replace_ambient_proxies(monkeypatch):
    for key in ["HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "RESEARCH_API_PROXY"]:
        monkeypatch.setenv(key, "unreviewed-private-value")
    assert (
        not set(["HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "RESEARCH_API_PROXY"])
        & runtime_environment({}).keys()
    )
    explicit = {"HTTPS_PROXY": "http://127.0.0.1:7890", "NO_PROXY": "127.0.0.1,localhost,::1"}
    result = runtime_environment(explicit)
    assert all(result[key] == value for key, value in explicit.items())


def test_website_runner_allows_explicit_answer_credentials_and_rejects_unknown_keys(tmp_path):
    path = tmp_path / "private.json"
    settings = {"WORKBENCH_WEB_DIR": "/reviewed/workbench", "HTTPS_PROXY": "http://127.0.0.1:7890"}
    path.write_text(json.dumps(settings))
    path.chmod(0o600)
    assert load_configuration(path) == settings
    path.write_text(json.dumps({**settings, "OPENCODE_GO_API_KEY": "not-a-real-key"}))
    assert load_configuration(path)["OPENCODE_GO_API_KEY"] == "not-a-real-key"
    path.write_text(json.dumps({**settings, "UNKNOWN_PROVIDER_API_KEY": "not-a-real-key"}))
    with pytest.raises(ValueError):
        load_configuration(path)


def test_engine_origin_rejects_invalid_ports_without_echoing_token():
    with pytest.raises(ValueError):
        EngineConfig("http://127.0.0.1:bad", "x" * 32)


LOCAL_SETTINGS = {
    "WORKBENCH_LOCAL_REGISTER_RATE_LIMIT": "13",
    "WORKBENCH_LOCAL_LOGIN_IP_RATE_LIMIT": "23",
    "WORKBENCH_LOCAL_LOGIN_ACCOUNT_RATE_LIMIT": "11",
    "WORKBENCH_LOCAL_LOGIN_MAX_FAILURES": "7",
    "WORKBENCH_LOCAL_LOGIN_LOCKOUT_SECONDS": "1234",
    "WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER": "CF-Connecting-IP",
}


@pytest.fixture
def private_configuration(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    page = b"<!doctype html><title>Controlled workbench</title>"
    (web / "index.html").write_bytes(page)
    (web / "workbench-release.json").write_text(
        json.dumps(
            {
                "format": "research-workbench-web-v1",
                "api": "same-origin",
                "base": "/",
                "mode": "workbench",
                "sourceCommit": "a" * 40,
                "files": {"index.html": hashlib.sha256(page).hexdigest()},
            }
        )
    )
    settings = {
        "WORKBENCH_ORIGIN": "https://workbench.example.test",
        "WORKBENCH_DATA_DIR": str(tmp_path / "data"),
        "WORKBENCH_WEB_DIR": str(web),
        "WORKBENCH_GITHUB_CLIENT_ID": "controlled-client",
        "WORKBENCH_GITHUB_CLIENT_SECRET": "controlled-test-secret",
        "WORKBENCH_BOOTSTRAP_GITHUB_ID": "101",
        **LOCAL_SETTINGS,
    }
    path = tmp_path / "private.json"
    path.write_text(json.dumps(settings))
    path.chmod(0o600)
    return path, settings


@pytest.mark.parametrize("header", ["", "CF-Connecting-IP", "X-Forwarded-For"])
def test_runner_check_propagates_all_local_settings(
    private_configuration, monkeypatch, capsys, header
):
    path, settings = private_configuration
    settings["WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER"] = header
    path.write_text(json.dumps(settings))
    assert load_configuration(path) == settings
    environment = runtime_environment(load_configuration(path))
    assert all(environment[key] == settings[key] for key in LOCAL_SETTINGS)
    config = WorkbenchConfig.from_env(environment)
    auth = authentication_config(config, environment)
    for key in LOCAL_SETTINGS:
        expected = header.lower() if key.endswith("_HEADER") else int(settings[key])
        assert getattr(auth, key.removeprefix("WORKBENCH_").lower()) == expected
    # Isolate runner.main's environment replacement from the rest of pytest.
    monkeypatch.setattr(os, "environ", dict(os.environ))
    runner.main(["--config", str(path), "--check"])
    assert "Configuration validated" in capsys.readouterr().out
    assert all(os.environ[key] == settings[key] for key in LOCAL_SETTINGS)
    assert authentication_config(WorkbenchConfig.from_env()) == auth
    assert not config.data_dir.exists()


@pytest.mark.parametrize("key", list(LOCAL_SETTINGS)[:-1])
@pytest.mark.parametrize("value", ["0", "-1", "invalid", "100001"])
def test_runner_check_rejects_invalid_local_values(private_configuration, monkeypatch, key, value):
    path, settings = private_configuration
    settings[key] = value
    path.write_text(json.dumps(settings))
    environment = runtime_environment(load_configuration(path))
    with pytest.raises(ValueError):
        authentication_config(WorkbenchConfig.from_env(environment), environment)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    with pytest.raises(SystemExit) as caught:
        runner.main(["--config", str(path), "--check"])
    assert caught.value.code == 2


@pytest.mark.parametrize("value", ["forwarded", "x-real-ip", " cf-connecting-ip", "true", None, 1])
def test_invalid_trusted_proxy_header_is_rejected(private_configuration, monkeypatch, value):
    path, settings = private_configuration
    with pytest.raises(ValueError, match="trusted proxy"):
        AuthConfig(settings["WORKBENCH_ORIGIN"], trusted_proxy_client_ip_header=value)
    settings["WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER"] = value
    with pytest.raises(ValueError, match="trusted proxy"):
        authentication_config(WorkbenchConfig.from_env(settings), settings)
    path.write_text(json.dumps(settings))
    monkeypatch.setattr(os, "environ", dict(os.environ))
    with pytest.raises(SystemExit) as caught:
        runner.main(["--config", str(path), "--check"])
    assert caught.value.code == 2


def test_runner_check_still_rejects_unknown_keys(private_configuration, monkeypatch):
    path, settings = private_configuration
    settings["WORKBENCH_LOCAL_UNKNOWN_SETTING"] = "1"
    path.write_text(json.dumps(settings))
    with pytest.raises(ValueError, match="unsupported configuration"):
        load_configuration(path)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    with pytest.raises(SystemExit) as caught:
        runner.main(["--config", str(path), "--check"])
    assert caught.value.code == 2
