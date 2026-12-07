"""Durable, content-free callback outbox in the engine's existing private database."""

import json
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

PREFIX = "site-budget:v1:"


class BudgetJournal:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _write(db, identity, row):
        db.execute(
            "INSERT INTO engine_meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (PREFIX + identity, json.dumps(row, separators=(",", ":"))),
        )

    @staticmethod
    def _read(db, identity):
        row = db.execute(
            "SELECT value FROM engine_meta WHERE key=?", (PREFIX + identity,)
        ).fetchone()
        if row is None:
            raise ValueError("missing budget intent")
        return json.loads(row[0])

    def create(self, execution_id, *, tokens, cost_nusd):
        identity = str(uuid4())
        with self.store.connection(write=True) as db:
            task = self.store._row(db, execution_id)
            if task["status"] != "running":
                raise ValueError("budget intent requires a running execution")
            self._write(
                db,
                identity,
                dict(
                    identity=identity,
                    execution_id=execution_id,
                    phase="preparing",
                    tokens=tokens,
                    cost_nusd=cost_nusd,
                ),
            )
        return identity

    def sent(self, identity):
        with self.store.connection(write=True) as db:
            row = self._read(db, identity)
            if row["phase"] != "preparing":
                raise ValueError("budget intent is not sendable")
            row["phase"] = "sent_unknown"
            self._write(db, identity, row)

    def receipt(self, identity, *, tokens, cost_nusd, not_sent):
        actual = dict(identity=identity, tokens=tokens, cost_nusd=cost_nusd, not_sent=not_sent)
        with self.store.connection(write=True) as db:
            row = self._read(db, identity)
            if "receipt" in row and row["receipt"] != actual:
                raise ValueError("conflicting budget receipt")
            if row["phase"] == "settled":
                return
            row.update(phase="pending", receipt=actual)
            self._write(db, identity, row)

    def acknowledge(self, identity):
        with self.store.connection(write=True) as db:
            row = self._read(db, identity)
            if row["phase"] not in {"pending", "settled"}:
                raise ValueError("budget receipt is not ready")
            row["phase"] = "settled"
            self._write(db, identity, row)

    def recover_interrupted(self):
        """Only at startup under InstanceLock, after the previous worker has exited.

        Preparing means no provider request could have started. A sent_unknown
        intent remains a liability, even if the process died before socket I/O.
        """
        with self.store.connection(write=True) as db:
            rows = db.execute(
                "SELECT value FROM engine_meta WHERE key LIKE ?", (PREFIX + "%",)
            ).fetchall()
            for value in rows:
                row = json.loads(value[0])
                if row["phase"] == "preparing":
                    row.update(
                        phase="pending",
                        receipt=dict(
                            identity=row["identity"],
                            tokens=0,
                            cost_nusd=0,
                            not_sent=True,
                        ),
                    )
                    self._write(db, row["identity"], row)

    def pending(self, identity=None):
        with self.store.connection() as db:
            if identity is not None:
                rows = [self._read(db, identity)]
            else:
                rows = [
                    json.loads(row[0])
                    for row in db.execute(
                        "SELECT value FROM engine_meta WHERE key LIKE ? ORDER BY key",
                        (PREFIX + "%",),
                    )
                ]
        return [row["receipt"] for row in rows if row["phase"] == "pending"][:100]


class BudgetClient:
    def __init__(self, origin, token, *, transport=None):
        parsed = urlsplit(origin)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "::1"}
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("explicit loopback budget origin required")
        self.origin, self.token, self.exhausted = origin, token, False
        self.client = httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, timeout=10
        )

    def close(self):
        self.client.close()

    def send(self, action, **value):
        response = self.client.post(
            self.origin + "/internal/site-budget/" + action,
            headers={"Authorization": "Bearer " + self.token},
            json=value,
        )
        if response.status_code != 200:
            if response.status_code == 429:
                self.exhausted = True
            raise ValueError("site_budget_exhausted" if self.exhausted else "budget_unavailable")

    def replay(self, journal, identity=None):
        """Retry callbacks only. Never invokes a model or releases an unknown call."""
        for receipt in journal.pending(identity):
            try:
                self.send("settle", **receipt)
            except (httpx.HTTPError, ValueError):
                return
            journal.acknowledge(receipt["identity"])
