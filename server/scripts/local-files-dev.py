"""Explicit #174 isolated development server, using the real app and local login.

Never accepts production data/config. No live GitHub, answer or visual provider is configured.
Credentials are generated once and written only into the private dev directory.
"""

import argparse
import json
import os
from pathlib import Path
from time import time

from research_workbench.agent_storage import migrate_control_plane_to_v4
from research_workbench.app import _prepare_directory, _services, create_app
from research_workbench.auth.models import AuthConfig
from research_workbench.config import WorkbenchConfig
from research_workbench.local_admin import bootstrap
from research_workbench.local_files.config import LocalFilesConfig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8769)
    parser.add_argument("--origin", default="http://127.0.0.1:5173")
    parser.add_argument(
        "--data-dir", type=Path, help="Existing marked #174 isolated development data directory"
    )
    parser.add_argument("--init-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    data = args.data_dir.resolve() if args.data_dir else root / ".local-files-dev"
    data.mkdir(mode=0o700, exist_ok=True)
    os.chmod(data, 0o700)
    marker = data / "174-isolated-dev.json"
    if marker.exists():
        if json.loads(marker.read_text()) != {"origin": args.origin}:
            raise SystemExit("Dev origin differs from initialized isolated directory.")
    elif any(data.iterdir()):
        raise SystemExit("Refusing to adopt an existing nonempty data directory.")
    else:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(dict(origin=args.origin), stream)
    config = WorkbenchConfig(
        origin=args.origin,
        data_dir=data,
        allow_loopback_http=True,
        minimum_free_bytes=0,
        local_files=LocalFilesConfig.from_env(os.environ),
    )
    # These inert OAuth values satisfy the existing app configuration contract.
    # Local login uses actual password hashes, sessions and CSRF; no fake-user mode.
    auth_config = AuthConfig(
        args.origin,
        github_client_id="unused-isolated-dev",
        github_client_secret="unused-isolated-dev",
        bootstrap_github_id=99999174,
        development_http=True,
    )
    if not config.database.exists():
        _prepare_directory(config)
        _services(config, auth_config, None, None, None, time)
        migrate_control_plane_to_v4(config.database)
        bootstrap(
            database=config.database,
            password_file=data / "admin-password.txt",
            username="LocalFilesAdmin",
            daily_limit=100,
            active_limit=2,
        )
    print("Isolated #174 backend: http://127.0.0.1:" + str(args.port), flush=True)
    print("Browser origin: " + args.origin, flush=True)
    print(
        "Local username: LocalFilesAdmin; password file: " + str(data / "admin-password.txt"),
        flush=True,
    )
    if not args.init_only:
        import uvicorn

        uvicorn.run(
            create_app(config=config, auth_config=auth_config),
            host="127.0.0.1",
            port=args.port,
            access_log=False,
        )


if __name__ == "__main__":
    main()
