"""Exercise private configuration through the actual runner, not from_env alone."""

# ruff: noqa: F811
import json
import os

import pytest
from test_website_runner import private_configuration  # noqa: F401

from research_workbench import runner
from research_workbench.config import WorkbenchConfig


@pytest.mark.parametrize("days", ["7", "14"])
def test_private_cycle_settings_survive_runner_check(
    private_configuration, monkeypatch, capsys, days
):
    path, settings = private_configuration
    settings.update(
        {
            "WORKBENCH_FEEDBACK_REVIEWER_IDS": "reviewer",
            "WORKBENCH_FEEDBACK_CYCLE_ENABLED": "1",
            "WORKBENCH_FEEDBACK_CYCLE_REVIEWER_ID": "reviewer",
            "WORKBENCH_FEEDBACK_CYCLE_FIRST_DUE": "2099-01-01T03:00:00+08:00",
            "WORKBENCH_FEEDBACK_CYCLE_NAME": "quality-review",
            "WORKBENCH_FEEDBACK_CYCLE_INTERVAL_DAYS": days,
            "WORKBENCH_FEEDBACK_CYCLE_POLL_SECONDS": "60",
            "WORKBENCH_FEEDBACK_CYCLE_MAX_JOBS": "2",
            "WORKBENCH_FEEDBACK_CYCLE_COLLECT_LIMIT": "10",
        }
    )
    path.write_text(json.dumps(settings))
    assert runner.load_configuration(path) == settings
    monkeypatch.setattr(os, "environ", dict(os.environ))
    runner.main(["--config", str(path), "--check"])
    assert "Configuration validated" in capsys.readouterr().out
    config = WorkbenchConfig.from_env()
    cycle = config.feedback_cycle
    assert cycle.enabled and cycle.reviewer_id == "reviewer"
    assert cycle.name == "quality-review" and cycle.interval_days == int(days)
    assert cycle.poll_seconds == 60 and cycle.max_jobs == 2 and cycle.collect_limit == 10
    assert not config.data_dir.exists()


def test_cycle_settings_cannot_leak_from_ambient_environment(private_configuration, monkeypatch):
    path, _ = private_configuration
    monkeypatch.setenv("WORKBENCH_FEEDBACK_CYCLE_ENABLED", "1")
    monkeypatch.setenv("WORKBENCH_FEEDBACK_CYCLE_REVIEWER_ID", "ambient-user")
    config = WorkbenchConfig.from_env(runner.runtime_environment(runner.load_configuration(path)))
    assert not config.feedback_cycle.enabled and config.feedback_cycle.reviewer_id == ""


def test_unknown_cycle_flag_is_still_rejected(private_configuration):
    path, settings = private_configuration
    settings["WORKBENCH_FEEDBACK_CYCLE_AUTO_PUBLISH"] = "1"
    path.write_text(json.dumps(settings))
    with pytest.raises(ValueError, match="unsupported configuration"):
        runner.load_configuration(path)
