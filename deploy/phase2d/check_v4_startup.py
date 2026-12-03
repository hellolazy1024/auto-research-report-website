"""Install as /root/workbench/scripts/check_v4_startup.py; run with release Python."""

import json
import sys
from pathlib import Path


def main():
    try:
        from research_workbench.agent_storage.control_schema import (
            verify_control_plane_v4,
        )

        root = Path("/root/workbench/data")
        for item in (root, root / "private-agents", root / "workbench.sqlite3"):
            if any(p.is_symlink() for p in (item, *item.parents)):
                raise ValueError
        if (root / "private-agents").stat().st_mode & 0o777 != 0o700:
            raise ValueError
        status = verify_control_plane_v4(root / "workbench.sqlite3")
        if len(status.tables) != 36:
            raise ValueError
        print(json.dumps({"ok": True, "table_count": 36, "schema_version": 4}))
        return 0
    except Exception:
        print('{"ok":false,"error":"v4_startup_check"}', file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
