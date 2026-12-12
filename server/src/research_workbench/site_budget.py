"""Content-free, durable site wallet. All mutations share SQLite's writer lock.

Namespaced runtime metadata keeps the existing v4 schema/backup contract intact.
An uncertain sent call never expires. Definitive usage or an explicit audited
administrative write-off is required to release it.
"""

import json
import re
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from time import time

PREFIX = "site_budget:v1:"
MESSAGE = "全站试用额度暂不可用，请稍后重试或联系管理员"
MAX_VALUE = 10**15


class SiteBudgetError(ValueError):
    def __init__(self, code="site_budget_exhausted"):
        self.code = code
        super().__init__(code)


def amount(value):
    if type(value) is not int or not 0 <= value <= MAX_VALUE:
        raise ValueError("invalid budget amount")
    return value


def usd_to_nusd(value):
    try:
        result = Decimal(str(value)) * 1_000_000_000
        if not result.is_finite() or result != result.to_integral_value():
            raise ValueError
        return amount(int(result))
    except (InvalidOperation, ValueError):
        raise ValueError("invalid USD limit") from None


@dataclass(frozen=True)
class SiteBudgetConfig:
    daily_usd_limit: str = "30"
    daily_token_limit: int = 10_000_000

    def __post_init__(self):
        usd_to_nusd(self.daily_usd_limit)
        value = self.daily_token_limit
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            value = int(value)
        object.__setattr__(self, "daily_token_limit", amount(value))


def day_at(now):
    return datetime.fromtimestamp(now, timezone(timedelta(hours=8))).date().isoformat()


class SiteBudget:
    def __init__(self, store, config=None, *, clock=time):
        self.store = store
        self.config = config or SiteBudgetConfig()
        self.clock = clock

    @staticmethod
    def _read(db, key, default=None):
        row = db.execute(
            "SELECT value FROM wb_runtime_meta WHERE key=?", (PREFIX + key,)
        ).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def _write(db, key, value):
        db.execute(
            "INSERT INTO wb_runtime_meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (PREFIX + key, json.dumps(value, separators=(",", ":"))),
        )

    def _summary(self, db):
        day = day_at(self.clock())
        used = self._read(db, "day:" + day, {"tokens": 0, "cost_nusd": 0})
        # Carry uncertain liabilities over midnight. Never free money on a timer.
        held = self._read(db, "held", {"tokens": 0, "cost_nusd": 0})
        return dict(
            day=day,
            timezone="Asia/Shanghai",
            used=used,
            reserved=held,
            limits=dict(
                tokens=self.config.daily_token_limit,
                cost_nusd=usd_to_nusd(self.config.daily_usd_limit),
            ),
            blocked=bool(self._read(db, "breach", False)),
        )

    def summary(self):
        with self.store.connection() as db:
            return self._summary(db)

    def ensure_available(self, db):
        """Admission check after idempotency replay, inside the caller's transaction."""
        summary = self._summary(db)
        if summary["blocked"] or any(
            summary["used"][key] + summary["reserved"][key] >= summary["limits"][key]
            for key in summary["limits"]
        ):
            raise SiteBudgetError()

    def reserve(self, identity, *, tokens, cost_nusd, track, db=None):
        if (
            not isinstance(identity, str)
            or not re.fullmatch(r"[a-zA-Z0-9:_-]{1,128}", identity)
            or track not in {"research", "agent"}
        ):
            raise ValueError("invalid reservation identity")
        amount(tokens)
        amount(cost_nusd)
        with self.store.transaction() if db is None else nullcontext(db) as db:
            old = self._read(db, "call:" + identity)
            if old:
                if (old["tokens"], old["cost_nusd"], old["track"]) != (tokens, cost_nusd, track):
                    raise SiteBudgetError("idempotency_conflict")
                return old
            summary = self._summary(db)
            values = dict(tokens=tokens, cost_nusd=cost_nusd)
            if summary["blocked"] or any(
                summary["used"][key] + summary["reserved"][key] + values[key]
                > summary["limits"][key]
                or summary["used"][key] + summary["reserved"][key] >= summary["limits"][key]
                for key in values
            ):
                raise SiteBudgetError()
            row = dict(day=summary["day"], track=track, state="reserved", **values)
            self._write(db, "call:" + identity, row)
            self._write(db, "held", {key: summary["reserved"][key] + values[key] for key in values})
            return row

    def sent(self, identity, *, track=None, db=None):
        with self.store.transaction() if db is None else nullcontext(db) as db:
            row = self._read(db, "call:" + identity)
            if (
                not row
                or row["state"] not in {"reserved", "sent"}
                or track is not None
                and row["track"] != track
            ):
                raise SiteBudgetError("idempotency_conflict")
            row["state"] = "sent"
            self._write(db, "call:" + identity, row)

    def settle(self, identity, *, tokens, cost_nusd, not_sent=False, track=None, db=None):
        amount(tokens)
        amount(cost_nusd)
        if type(not_sent) is not bool or not_sent and (tokens or cost_nusd):
            raise ValueError("invalid unsent usage")
        with self.store.transaction() if db is None else nullcontext(db) as db:
            row = self._read(db, "call:" + identity)
            actual = dict(tokens=tokens, cost_nusd=cost_nusd)
            if row is None and not_sent and track == "research":
                # Fence a lost reserve response, including a request still in flight.
                if not isinstance(identity, str) or not re.fullmatch(
                    r"[a-zA-Z0-9:_-]{1,128}", identity
                ):
                    raise ValueError("invalid reservation identity")
                self._write(
                    db,
                    "call:" + identity,
                    dict(
                        day=day_at(self.clock()),
                        track=track,
                        state="settled",
                        tokens=0,
                        cost_nusd=0,
                        actual=actual,
                    ),
                )
                return
            if not row or track is not None and row["track"] != track:
                raise SiteBudgetError("idempotency_conflict")
            if row.get("settlement_kind") == "unverifiable_write_off":
                raise SiteBudgetError("idempotency_conflict")
            if row["state"] not in {"reserved", "sent", "settled"}:
                raise SiteBudgetError("idempotency_conflict")
            if row["state"] == "settled":
                if row["actual"] != actual:
                    raise SiteBudgetError("idempotency_conflict")
                return
            held = self._read(db, "held")
            used = self._read(db, "day:" + row["day"], dict(tokens=0, cost_nusd=0))
            # A provider violating the reviewed bound is recorded, never hidden;
            # freeze all new calls until an operator investigates the price contract.
            if any(actual[key] > row[key] for key in actual):
                self._write(db, "breach", True)
            self._write(db, "held", {key: held[key] - row[key] for key in actual})
            self._write(db, "day:" + row["day"], {key: used[key] + actual[key] for key in actual})
            row.update(state="settled", actual=actual)
            self._write(db, "call:" + identity, row)

    def write_off_unverifiable(self, identity, *, approval_ref, reason, db):
        """Release held liability, preserving its bound and unverified usage basis.

        The ledger owns eligibility and the audit receipt in this same transaction.
        No provider cost or token split is manufactured, and no breach is cleared.
        """
        row = self._read(db, "call:" + identity)
        if not row or row["track"] != "agent" or row["state"] != "sent":
            raise SiteBudgetError("idempotency_conflict")
        held = self._read(db, "held")
        if not held or any(amount(held[k]) < amount(row[k]) for k in ("tokens", "cost_nusd")):
            raise SiteBudgetError("idempotency_conflict")
        self._write(db, "held", {key: held[key] - row[key] for key in ("tokens", "cost_nusd")})
        row.update(
            state="settled",
            settlement_kind="unverifiable_write_off",
            actual=dict(tokens=0, cost_nusd=0),
            usage_verified=False,
            write_off=dict(approval_ref=approval_ref, reason=reason),
        )
        self._write(db, "call:" + identity, row)
