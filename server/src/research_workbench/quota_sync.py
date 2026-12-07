"""Offline, idempotent quota sync. Never changes blocked/deleting policies."""

import argparse
import json
from pathlib import Path

from .agent_storage import ControlPlaneStore, seed_default_agent_quotas
from .config import WorkbenchConfig, authentication_config
from .runner import load_configuration


def sync_quotas(
    store, defaults, *, daily_limit, active_limit, reset_existing=False, reset_concurrency=False
):
    with store.transaction() as db:
        result = seed_default_agent_quotas(db, defaults, clock=store.clock)
        if reset_existing:
            db.execute(
                "UPDATE wb_auth_members SET daily_generation_limit=? WHERE status='active'",
                (daily_limit,),
            )
            db.execute(
                "UPDATE wb_agent_meta SET daily_turn_limit=?,daily_token_limit=?,daily_cost_nusd_limit=? WHERE state='ready' AND owner_user_id IN (SELECT user_id FROM wb_auth_members WHERE status='active')",
                (
                    defaults.daily_turn_limit,
                    defaults.daily_token_limit,
                    defaults.daily_cost_nusd_limit,
                ),
            )
        if reset_concurrency:
            db.execute(
                "UPDATE wb_auth_members SET active_job_limit=? WHERE status='active'",
                (active_limit,),
            )
            db.execute(
                "UPDATE wb_agent_meta SET execution_limit=?,stream_limit=?,burst_60s_limit=? WHERE state='ready' AND owner_user_id IN (SELECT user_id FROM wb_auth_members WHERE status='active')",
                (defaults.execution_limit, defaults.stream_limit, defaults.burst_60s_limit),
            )
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument(
        "--reset-existing", action="store_true", help="Reset active members' consumption limits"
    )
    parser.add_argument(
        "--reset-concurrency",
        action="store_true",
        help="Also explicitly reset concurrency/burst limits",
    )
    args = parser.parse_args()
    env = load_configuration(args.config)
    config = WorkbenchConfig.from_env(env)
    auth = authentication_config(config, env)
    store = ControlPlaneStore(config.database, revocation_dir=config.revocation_dir)
    result = sync_quotas(
        store,
        config.agent.quota_defaults(),
        daily_limit=auth.default_daily_generation_limit,
        active_limit=auth.default_active_job_limit,
        reset_existing=args.reset_existing,
        reset_concurrency=args.reset_concurrency,
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
