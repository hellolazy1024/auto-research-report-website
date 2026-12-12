"""Provision a fresh, real loopback acceptance environment without business fixtures."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from .app import create_app
from .auth.local_admin import _password_file, manage_local_admin
from .config import WorkbenchConfig, absolute_path, authentication_config
from .runner import runtime_environment
from .web import WorkbenchStaticFiles


async def provision(directory, web_dir, *, port=8791, username="acceptance-reader"):
    if not 1024 <= port <= 65535:
        raise ValueError("invalid port")
    directory = absolute_path(directory, "preview directory")
    web_dir = absolute_path(web_dir, "web artifact")
    if directory.is_relative_to(web_dir) or web_dir.is_relative_to(directory):
        raise ValueError("private preview directory must be outside the web artifact")
    WorkbenchStaticFiles(web_dir)
    # Never reuse, overwrite, or seed an existing database. Failures leave a
    # dedicated directory for inspection; retry with a fresh path.
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    directory.chmod(0o700)
    settings = {
        "WORKBENCH_ORIGIN": f"http://127.0.0.1:{port}",
        "WORKBENCH_DATA_DIR": str(directory / "data"),
        "WORKBENCH_WEB_DIR": str(web_dir),
        "WORKBENCH_ALLOW_LOOPBACK_HTTP": "1",
        "WORKBENCH_LOCAL_ONLY": "1",
        "WORKBENCH_DEFAULT_DAILY_LIMIT": "0",
        "WORKBENCH_NOTES_PULL_ENABLED": "0",
        "WORKBENCH_COLD_RETENTION_ENABLED": "0",
        "WORKBENCH_SYSTEMONE_ENABLED": "0",
    }
    config = WorkbenchConfig.from_env(settings)
    app = create_app(config=config, auth_config=authentication_config(config, settings))
    async with app.router.lifespan_context(app):
        pass
    receipt = manage_local_admin(
        config.data_dir, username, password_out=directory / "password.private", daily_limit=0
    )
    from .migration import migrate_v4

    migrate_v4(
        config.data_dir,
        dry_run=False,
        seed_default_quotas=True,
        revocation_dir=config.revocation_dir,
        artifact_root=config.artifact_root,
    )
    with _password_file(config.data_dir / "read-only-users.json", json.dumps([receipt["userId"]])):
        pass
    settings["WORKBENCH_READ_ONLY_USER_IDS"] = receipt["userId"]
    settings["WORKBENCH_FEEDBACK_REVIEWER_IDS"] = receipt["userId"]
    with _password_file(directory / "site.private.json", json.dumps(settings, indent=2)):
        pass
    return {
        "username": username,
        "origin": settings["WORKBENCH_ORIGIN"],
        "config": str(directory / "site.private.json"),
        "passwordFile": str(directory / "password.private"),
        "readOnly": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--web-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--username", default="acceptance-reader")
    args = parser.parse_args()
    os.umask(0o077)
    # Do not inherit model keys, Engine targets, or developer settings.
    environment = runtime_environment({})
    os.environ.clear()
    os.environ.update(environment)
    try:
        print(
            json.dumps(
                asyncio.run(
                    provision(args.directory, args.web_dir, port=args.port, username=args.username)
                )
            )
        )
    except Exception:
        parser.exit(
            2,
            "Preview provisioning failed; verify fresh private paths and reviewed web artifact.\n",
        )


if __name__ == "__main__":
    main()
