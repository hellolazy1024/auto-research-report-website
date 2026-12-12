"""Bounded weekly feedback collection, reusing reviewed batches and source checks.

This operator freezes material only. It never calls a model, changes a review,
or publishes a report. A local operator may invoke it repeatedly from a scheduler.
"""

import argparse
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .feedback_store import FeedbackStore
from .public_content_source import PublicSourceResolver
from .web import WorkbenchStaticFiles


def utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class FeedbackSchedule:
    name: str
    first_due: datetime
    interval_days: int = 7

    def __post_init__(self):
        if not isinstance(self.name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", self.name):
            raise ValueError("Invalid feedback schedule name")
        if type(self.interval_days) is not int or self.interval_days not in (7, 14):
            raise ValueError("Feedback cycles must be weekly or fortnightly")
        object.__setattr__(self, "first_due", utc(self.first_due))

    def cutoff(self, now):
        now = utc(now)
        if now < self.first_due:
            return None
        interval = timedelta(days=self.interval_days)
        return self.first_due + ((now - self.first_due) // interval) * interval

    @property
    def identity(self):
        return f"{self.name}:{self.first_due.isoformat()}:{self.interval_days}"


def collect_due(store, resolver, schedule, *, now, max_batches=10):
    """Drain at most 50*max_batches previously accepted decisions before the cutoff.

    Repeated calls continue unconsumed material. A missed period does not discard
    backlog. Existing batch membership is the durable checkpoint, so recovery
    needs no second database or unsafe offset cursor.
    """
    if type(max_batches) is not int or not 1 <= max_batches <= 20:
        raise ValueError("max_batches must be between 1 and 20")
    cutoff = schedule.cutoff(now)
    if cutoff is None:
        return {"status": "not_due", "batchIds": [], "cutoff": None}
    before = cutoff.isoformat(timespec="microseconds")
    batch_ids = []
    for _ in range(max_batches):
        receipt = store.freeze_cycle_batch(schedule.identity, before, resolver)
        if receipt is None:
            return {"status": "drained", "batchIds": batch_ids, "cutoff": before}
        if receipt["id"] not in batch_ids:
            batch_ids.append(receipt["id"])
    # A bounded tick is never advertised as a complete scan.
    return {"status": "more_possible", "batchIds": batch_ids, "cutoff": before}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    config = json.loads(args.config.read_text(encoding="utf-8"))
    required = {"data_dir", "web_dir", "schedule", "first_due", "interval_days"}
    if (
        not isinstance(config, dict)
        or not required <= config.keys()
        or set(config) - (required | {"revocation_dir", "max_batches"})
    ):
        raise ValueError("Invalid feedback cycle configuration")
    # Do not silently initialize a new business database after a path typo.
    data_dir = Path(config["data_dir"])
    web_dir = Path(config["web_dir"])
    if not data_dir.is_absolute() or not web_dir.is_absolute():
        raise ValueError("Use absolute data and sealed web paths")
    if not (data_dir / ".quality-feedback-initialized").is_file():
        raise ValueError("An initialized feedback database is required")
    schedule = FeedbackSchedule(
        config["schedule"], datetime.fromisoformat(config["first_due"]), config["interval_days"]
    )
    # Validate the entire sealed website before opening the feedback store.
    resolver = PublicSourceResolver(WorkbenchStaticFiles(web_dir))
    store = FeedbackStore(data_dir, config.get("revocation_dir"))
    receipt = collect_due(
        store,
        resolver,
        schedule,
        now=datetime.now(timezone.utc),
        max_batches=config.get("max_batches", 10),
    )
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
