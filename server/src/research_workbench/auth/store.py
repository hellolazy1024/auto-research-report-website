"""Auth-owned SQLite tables; no global user_version or private research queries."""

import os
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from math import ceil
from pathlib import Path
from time import time
from uuid import uuid4

from .models import AuthError, CurrentMember
from .security import fingerprint

Pathish = str | os.PathLike[str]

AUTH_SCHEMA_VERSION = 3
LOCAL_FILE_LIMIT_FIELDS = ("local_file_bytes_limit", "local_file_count_limit")

MEMBER_COLUMNS = (
    "user_id, github_id, github_login, is_admin, status, daily_generation_limit, active_job_limit, "
    "auth_provider, username, display_name"
)


def _has_member_authz(connection):
    columns = {row[1] for row in connection.execute("PRAGMA table_info(wb_auth_members)")}
    authz = columns & {"role", "authz_version"}
    if authz and authz != {"role", "authz_version"}:
        raise ValueError("incomplete member authorization schema")
    return bool(authz)


def _has_session_authz(connection):
    members = _has_member_authz(connection)
    sessions = "authz_version" in {
        row[1] for row in connection.execute("PRAGMA table_info(wb_auth_sessions)")
    }
    if members != sessions:
        raise ValueError("incomplete session authorization schema")
    return members


def _member_columns(connection):
    return MEMBER_COLUMNS + (", role, authz_version" if _has_member_authz(connection) else "")


def _member(row):
    v4 = len(row) == 12
    return CurrentMember(
        row[0],
        row[1],
        row[2] if row[7] == "github" else None,
        bool(row[3]),
        *row[4:10],
        role=row[10] if v4 else ("admin" if row[3] else "researcher"),
        authz_version=row[11] if v4 else 1,
        _authz_fields=v4,
    )


def _managed_member_columns(connection):
    columns = {row[1] for row in connection.execute("PRAGMA table_info(wb_auth_members)")}
    # Auth-only legacy apps have no file feature/configuration. Keep their exact
    # storage schema while exposing the original initial quotas in member management.
    limits = ",".join(
        name if name in columns else str(default)
        for name, default in zip(LOCAL_FILE_LIMIT_FIELDS, (200 * 1048576, 100))
    )
    return _member_columns(connection) + "," + limits


def _managed_member(row):
    return replace(_member(row[:-2]), **dict(zip(LOCAL_FILE_LIMIT_FIELDS, row[-2:])))


class AuthStore:
    def __init__(
        self,
        database_path,
        *,
        clock=time,
        touch_interval_seconds=120,
        agent_quota_defaults=None,
        revocation_dir: Pathish | None = None,
    ):
        if type(touch_interval_seconds) is not int or touch_interval_seconds < 0:
            raise ValueError("invalid session touch interval")
        self.touch_interval_seconds = touch_interval_seconds
        self.database_path = Path(database_path)
        self.clock = clock
        self.agent_quota_defaults = agent_quota_defaults
        self.revocation_dir = revocation_dir

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=10000")
            self._replay_revocations(connection)
            yield connection
        finally:
            connection.close()

    def _replay_revocations(self, connection):
        from ..agent_storage.revocation_log import ensure_control_revocations_replayed

        ensure_control_revocations_replayed(
            self.database_path.parent, connection=connection, revocation_dir=self.revocation_dir
        )

    @contextmanager
    def transaction(self):
        from ..agent_storage.writer_metrics import writer_transaction

        with self.connection() as connection, writer_transaction(connection):
            yield connection

    def initialize(self):
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as connection:

            def version():
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wb_auth_schema'"
                ).fetchone()
                versions = (
                    connection.execute(
                        "SELECT version FROM wb_auth_schema ORDER BY version"
                    ).fetchall()
                    if exists
                    else None
                )
                if versions not in (None, [(1,)], [(2,)], [(3,)]):
                    raise ValueError("unsupported auth schema version")
                return versions

            if version() == [(3,)]:
                return  # An initialized v3 database is a persistent no-op.
            if connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                connection.execute("PRAGMA journal_mode=WAL")
            # SQLite requires this outside the transaction. Never rename the old parent:
            # child FK definitions must keep referring to wb_auth_members throughout.
            connection.execute("PRAGMA foreign_keys=OFF")
            from ..agent_storage.writer_metrics import writer_attempt

            with writer_attempt(connection):
                try:
                    previous = version()  # Re-check after acquiring the writer lock.
                    if previous == [(3,)]:
                        connection.rollback()
                        return
                    if previous in ([(1,)], [(2,)]):
                        connection.execute("""CREATE TABLE wb_auth_members_v3 (
                        user_id TEXT PRIMARY KEY,
                        auth_provider TEXT NOT NULL DEFAULT 'github' CHECK(auth_provider IN ('github','local')),
                        github_id INTEGER CHECK(github_id IS NULL OR github_id > 0),
                        github_login TEXT NOT NULL DEFAULT '',
                        username TEXT NOT NULL DEFAULT '',
                        display_name TEXT NOT NULL DEFAULT '',
                        is_admin INTEGER NOT NULL CHECK(is_admin IN (0,1)),
                        status TEXT NOT NULL CHECK(status IN ('active','disabled')),
                        daily_generation_limit INTEGER NOT NULL CHECK(daily_generation_limit BETWEEN 0 AND 100000),
                        active_job_limit INTEGER NOT NULL CHECK(active_job_limit BETWEEN 1 AND 100),
                        created_at REAL NOT NULL,
                        last_login_at REAL,
                        CHECK((auth_provider='github' AND github_id IS NOT NULL AND github_id > 0) OR
                              (auth_provider='local' AND github_id IS NULL))
                    )""")
                        if previous == [(1,)]:
                            projection = (
                                "user_id,'github',github_id,github_login,github_login,github_login"
                            )
                        else:
                            local_name = "COALESCE((SELECT c.username FROM wb_auth_local_credentials c WHERE c.user_id=m.user_id),m.github_login)"
                            name = f"CASE WHEN auth_kind='local' THEN {local_name} ELSE github_login END"
                            projection = (
                                "user_id,auth_kind,CASE WHEN auth_kind='local' THEN NULL ELSE github_id END,"
                                "CASE WHEN auth_kind='local' THEN '' ELSE github_login END,"
                                f"{name},{name}"
                            )
                        connection.execute(
                            "INSERT INTO wb_auth_members_v3 "
                            "(user_id,auth_provider,github_id,github_login,username,display_name,"
                            "is_admin,status,daily_generation_limit,active_job_limit,created_at,last_login_at) "
                            f"SELECT {projection},is_admin,status,daily_generation_limit,active_job_limit,"
                            "created_at,last_login_at FROM wb_auth_members m"
                        )
                        if previous == [(2,)]:
                            connection.execute(
                                "ALTER TABLE wb_auth_local_credentials ADD COLUMN failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK(failed_attempts >= 0)"
                            )
                            connection.execute(
                                "ALTER TABLE wb_auth_local_credentials ADD COLUMN locked_until REAL"
                            )
                        connection.execute("DROP TABLE wb_auth_members")
                        connection.execute(
                            "ALTER TABLE wb_auth_members_v3 RENAME TO wb_auth_members"
                        )
                        connection.execute("UPDATE wb_auth_schema SET version=3")
                    schema = """

                    CREATE TABLE IF NOT EXISTS wb_auth_schema (version INTEGER PRIMARY KEY);
                    INSERT OR IGNORE INTO wb_auth_schema VALUES (3);
                    CREATE TABLE IF NOT EXISTS wb_auth_members (
                        user_id TEXT PRIMARY KEY,
                        auth_provider TEXT NOT NULL DEFAULT 'github' CHECK(auth_provider IN ('github','local')),
                        github_id INTEGER CHECK(github_id IS NULL OR github_id > 0),
                        github_login TEXT NOT NULL DEFAULT '',
                        username TEXT NOT NULL DEFAULT '',
                        display_name TEXT NOT NULL DEFAULT '',
                        is_admin INTEGER NOT NULL CHECK(is_admin IN (0,1)),
                        status TEXT NOT NULL CHECK(status IN ('active','disabled')),
                        daily_generation_limit INTEGER NOT NULL CHECK(daily_generation_limit BETWEEN 0 AND 100000),
                        active_job_limit INTEGER NOT NULL CHECK(active_job_limit BETWEEN 1 AND 100),
                        created_at REAL NOT NULL,
                        last_login_at REAL,
                        CHECK((auth_provider='github' AND github_id IS NOT NULL AND github_id > 0) OR
                              (auth_provider='local' AND github_id IS NULL))
                    );
                    CREATE TABLE IF NOT EXISTS wb_auth_sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL REFERENCES wb_auth_members(user_id),
                        created_at REAL NOT NULL,
                        last_seen_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        revoked_at REAL,
                        revoke_reason TEXT
                    );
                    CREATE INDEX IF NOT EXISTS wb_auth_session_user ON wb_auth_sessions(user_id);
                    CREATE TABLE IF NOT EXISTS wb_auth_oauth (
                        state_hash TEXT PRIMARY KEY,
                        binding_hash TEXT NOT NULL,
                        verifier TEXT NOT NULL,
                        return_to TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS wb_auth_invitations (
                        token_hash TEXT PRIMARY KEY,
                        actor_user_id TEXT NOT NULL REFERENCES wb_auth_members(user_id),
                        github_id INTEGER NOT NULL,
                        github_login TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS wb_auth_notices (
                        token_hash TEXT PRIMARY KEY,
                        code TEXT NOT NULL,
                        github_login TEXT,
                        expires_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS wb_auth_audit (
                        event_id TEXT PRIMARY KEY,
                        actor_user_id TEXT,
                        action TEXT NOT NULL,
                        target_user_id TEXT,
                        created_at REAL NOT NULL,
                        result TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS wb_auth_members_created_user ON wb_auth_members(created_at, user_id);
                    CREATE INDEX IF NOT EXISTS wb_auth_members_login_nocase ON wb_auth_members(github_login COLLATE NOCASE);
                    CREATE INDEX IF NOT EXISTS wb_auth_audit_created_event ON wb_auth_audit(created_at DESC, event_id);
                    CREATE INDEX IF NOT EXISTS wb_auth_audit_action_created ON wb_auth_audit(action, created_at DESC, event_id);


                    CREATE UNIQUE INDEX IF NOT EXISTS wb_auth_members_github_id_unique ON wb_auth_members(github_id) WHERE github_id IS NOT NULL;
                    CREATE INDEX IF NOT EXISTS wb_auth_members_username_nocase ON wb_auth_members(username COLLATE NOCASE);
                    CREATE TABLE IF NOT EXISTS wb_auth_local_credentials (
                        user_id TEXT PRIMARY KEY REFERENCES wb_auth_members(user_id) ON DELETE CASCADE,
                        username TEXT NOT NULL,
                        username_norm TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        password_rotated_at REAL NOT NULL,
                        disabled_at REAL,
                        failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK(failed_attempts >= 0),
                        locked_until REAL
                    );
                    """
                    # executescript would implicitly commit the migration before its FK check.
                    for statement in schema.split(";"):
                        if statement.strip():
                            connection.execute(statement)
                    if connection.execute("PRAGMA foreign_key_check").fetchall():
                        raise ValueError("auth migration foreign key check failed")
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    connection.execute("PRAGMA foreign_keys=ON")

    def _audit(self, connection, actor, action, target=None, result="success"):
        connection.execute(
            "INSERT INTO wb_auth_audit VALUES (?,?,?,?,?,?)",
            (str(uuid4()), actor, action, target, self.clock(), result),
        )

    def bootstrap_admin(self, config):
        """Explicit stable ID only, once; never re-enable or repeat a prior bootstrap."""
        if not config.configured:
            raise AuthError(503, "auth_unavailable", "登录服务尚未配置完成，请联系管理员。")
        conflict = None
        with self.transaction() as connection:
            admins = connection.execute(
                "SELECT github_id FROM wb_auth_members WHERE is_admin=1 AND github_id IS NOT NULL"
            ).fetchall()
            member = connection.execute(
                "SELECT user_id FROM wb_auth_members WHERE github_id=?",
                (config.bootstrap_github_id,),
            ).fetchone()
            if admins and (config.bootstrap_github_id,) not in admins and member is None:
                raise ValueError("bootstrap GitHub ID does not match the initialized administrator")
            v4 = _has_member_authz(connection)
            marker = legacy = None
            # Auth-only v3 initialization has a strict table/row preservation
            # contract and already refuses to promote any existing member.
            # Backfill its permanent identity when v4 is first bootstrapped.
            if v4:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT)"
                )
                marker = connection.execute(
                    "SELECT value FROM wb_runtime_meta WHERE key='bootstrap_github_id'"
                ).fetchone()
                legacy = connection.execute(
                    "SELECT 1 FROM wb_auth_audit WHERE action='administrator.bootstrap' LIMIT 1"
                ).fetchone()
                if marker and marker[0] != str(config.bootstrap_github_id):
                    raise ValueError(
                        "bootstrap GitHub ID does not match the initialized administrator"
                    )
                if member or legacy:
                    connection.execute(
                        "INSERT OR IGNORE INTO wb_runtime_meta VALUES('bootstrap_github_id',?)",
                        (str(config.bootstrap_github_id),),
                    )
            if (config.bootstrap_github_id,) in admins:
                return
            if member or legacy or marker:
                conflict = "bootstrap administrator conflicts with an existing member"
            else:
                user_id = str(uuid4())
                connection.execute(
                    "INSERT INTO wb_auth_members (user_id,github_id,github_login,is_admin,status,daily_generation_limit,active_job_limit,created_at,last_login_at"
                    + (",role,authz_version" if v4 else "")
                    + ") VALUES (?,?,?,1,'active',?,?,?,NULL"
                    + (",'admin',1" if v4 else "")
                    + ")",
                    (
                        user_id,
                        config.bootstrap_github_id,
                        "",
                        config.default_daily_generation_limit,
                        config.default_active_job_limit,
                        self.clock(),
                    ),
                )
                self._seed_agent(connection, user_id)
                self._audit(connection, None, "administrator.bootstrap", user_id)
                if v4:
                    connection.execute(
                        "INSERT INTO wb_runtime_meta VALUES('bootstrap_github_id',?)",
                        (str(config.bootstrap_github_id),),
                    )
        if conflict:
            # Refuse promotion after committing the permanent legacy marker.
            raise ValueError(conflict)

    def require_active_member(self, user_id, *, connection=None):
        """Use the caller's write transaction for qualification AND current quota."""
        if connection is None:
            with self.connection() as owned:
                return self.require_active_member(user_id, connection=owned)
        row = connection.execute(
            f"SELECT {_member_columns(connection)} FROM wb_auth_members WHERE user_id=?", (user_id,)
        ).fetchone()
        if row is None:
            raise AuthError(401, "authentication_required", "请使用 GitHub 登录。")
        member = _member(row)
        if member.status != "active":
            raise AuthError(403, "member_disabled", "账号已停用，请联系管理员。")
        return member

    def _admin(self, connection, user_id, actor_authz_version=None):
        if actor_authz_version is not None and _has_member_authz(connection):
            row = connection.execute(
                "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (user_id,)
            ).fetchone()
            if row and row[0] != actor_authz_version:
                raise AuthError(401, "authz_stale", "账号权限状态已变更，请重新登录。")
        member = self.require_active_member(user_id, connection=connection)
        if not member.is_admin or member.role != "admin":
            raise AuthError(403, "admin_required", "此操作需要管理员权限。")
        return member

    def begin_oauth(self, state, binding, verifier, return_to, seconds):
        with self.transaction() as connection:
            connection.execute("DELETE FROM wb_auth_oauth WHERE expires_at<=?", (self.clock(),))
            connection.execute(
                "INSERT INTO wb_auth_oauth VALUES (?,?,?,?,?)",
                (
                    fingerprint(state),
                    fingerprint(binding),
                    verifier,
                    return_to,
                    self.clock() + seconds,
                ),
            )

    def consume_oauth(self, state, binding):
        import hmac

        with self.transaction() as connection:
            row = connection.execute(
                "SELECT binding_hash,verifier,return_to,expires_at FROM wb_auth_oauth WHERE state_hash=?",
                (fingerprint(state),),
            ).fetchone()
            if (
                row is None
                or not hmac.compare_digest(row[0], fingerprint(binding))
                or row[3] <= self.clock()
            ):
                raise AuthError(400, "oauth_failed", "本次登录未完成，请重新登录。")
            connection.execute(
                "DELETE FROM wb_auth_oauth WHERE state_hash=?", (fingerprint(state),)
            )
            return row[1], row[2]

    def create_session(self, identity, absolute_seconds, *, previous_token=None):
        now = self.clock()
        with self.transaction() as connection:
            row = connection.execute(
                f"SELECT {_member_columns(connection)} FROM wb_auth_members WHERE github_id=?",
                (identity.github_id,),
            ).fetchone()
            if row is None:
                self._audit(connection, None, "login", result="member_not_allowed")
                # Commit the safe rejection audit before returning the error.
                error = AuthError(
                    403,
                    "member_not_allowed",
                    "尚未开通研究权限，请联系管理员。",
                    github_login=identity.github_login,
                )
            elif row[4] != "active":
                self._audit(connection, row[0], "login", result="member_disabled")
                error = AuthError(
                    403,
                    "member_disabled",
                    "账号已停用，请联系管理员。",
                    github_login=identity.github_login,
                )
            else:
                connection.execute(
                    "UPDATE wb_auth_members SET github_login=?,username=?,display_name=?,last_login_at=? WHERE user_id=?",
                    (
                        identity.github_login,
                        identity.github_login,
                        identity.github_login,
                        now,
                        row[0],
                    ),
                )
                token = self._insert_session(connection, row[0], absolute_seconds)
                self._audit(connection, row[0], "login", row[0])
                error = None
            if previous_token:
                connection.execute(
                    "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason=? "
                    "WHERE token_hash=? AND revoked_at IS NULL",
                    (
                        now,
                        "oauth_account_rejected" if error else "session_replaced",
                        fingerprint(previous_token),
                    ),
                )
        if error is not None:
            raise error
        return token

    def _insert_session(self, connection, user_id, absolute_seconds, previous_token=None):
        token, now = secrets.token_urlsafe(32), self.clock()
        connection.execute("DELETE FROM wb_auth_sessions WHERE expires_at<=?", (now,))
        v4 = _has_session_authz(connection)
        epoch = (
            (self.require_active_member(user_id, connection=connection).authz_version,)
            if v4
            else ()
        )
        connection.execute(
            "INSERT INTO wb_auth_sessions(token_hash,user_id,created_at,last_seen_at,expires_at,revoked_at,revoke_reason"
            + (",authz_version" if v4 else "")
            + ") VALUES (?,?,?,?,?,NULL,NULL"
            + (",?" if v4 else "")
            + ")",
            (fingerprint(token), user_id, now, now, now + absolute_seconds, *epoch),
        )
        if previous_token:
            self._replace_session(connection, previous_token, "session_replaced")
        return token

    def create_session_for_user(self, user_id, absolute_seconds):
        """Internal offline permission probe; never an HTTP credential bypass."""
        with self.transaction() as connection:
            self.require_active_member(user_id, connection=connection)
            connection.execute(
                "UPDATE wb_auth_members SET last_login_at=? WHERE user_id=?",
                (self.clock(), user_id),
            )
            return self._insert_session(connection, user_id, absolute_seconds)

    @staticmethod
    def _local_credential(connection, username_norm):
        columns = ",".join("m." + name.strip() for name in MEMBER_COLUMNS.split(","))
        return connection.execute(
            f"SELECT {columns},c.password_hash,c.disabled_at FROM wb_auth_local_credentials c "
            "JOIN wb_auth_members m USING(user_id) WHERE c.username_norm=?",
            (username_norm,),
        ).fetchone()

    def _replace_session(self, connection, token, reason):
        connection.execute(
            "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason=? "
            "WHERE token_hash=? AND revoked_at IS NULL",
            (self.clock(), reason, fingerprint(token)),
        )

    def _seed_agent(self, connection, user_id):
        if _has_member_authz(connection):
            from ..agent_storage.control_schema import DEFAULT_AGENT_QUOTAS

            defaults = self.agent_quota_defaults or DEFAULT_AGENT_QUOTAS
            values = tuple(getattr(defaults, key) for key in defaults.__dataclass_fields__)
            connection.execute(
                "INSERT INTO wb_agent_meta(owner_user_id,daily_turn_limit,daily_token_limit,daily_cost_nusd_limit,execution_limit,stream_limit,burst_60s_limit,state,updated_at) VALUES(?,?,?,?,?,?,?,'ready',?) ON CONFLICT(owner_user_id) DO NOTHING",
                (user_id, *values, self.clock()),
            )

    def register_local(self, username, password_hash, display_name, config, *, previous_token=None):
        try:
            with self.transaction() as connection:
                if connection.execute(
                    "SELECT 1 FROM wb_auth_local_credentials WHERE username_norm=?",
                    (username.strip().casefold(),),
                ).fetchone():
                    raise AuthError(409, "username_taken", "该用户名已被注册，请更换其他用户名。")
                user_id, now = str(uuid4()), self.clock()
                v4 = _has_member_authz(connection)
                connection.execute(
                    "INSERT INTO wb_auth_members "
                    "(user_id,auth_provider,github_id,github_login,username,display_name,is_admin,status,"
                    "daily_generation_limit,active_job_limit,created_at,last_login_at"
                    + (",role,authz_version" if v4 else "")
                    + ") VALUES (?,'local',NULL,'',?,?,0,'active',?,?,?,?"
                    + (",'researcher',1" if v4 else "")
                    + ")",
                    (
                        user_id,
                        username,
                        display_name,
                        config.default_daily_generation_limit,
                        config.default_active_job_limit,
                        now,
                        now,
                    ),
                )
                connection.execute(
                    "INSERT INTO wb_auth_local_credentials VALUES (?,?,?,?,?,?,?,NULL,0,NULL)",
                    (user_id, username, username.strip().casefold(), password_hash, now, now, now),
                )
                token = self._insert_session(
                    connection, user_id, config.session_absolute_seconds, previous_token
                )
                self._seed_agent(connection, user_id)
                self._audit(connection, user_id, "auth.local.register", user_id)
        except sqlite3.IntegrityError as error:
            if "wb_auth_local_credentials.username_norm" not in str(error):
                raise
            raise AuthError(409, "username_taken", "该用户名已被注册，请更换其他用户名。") from None
        return token

    def audit_local_rate_limit(self, action="auth.local.login"):
        with self.transaction() as connection:
            self._audit(connection, None, action, result="rate_limited")

    def local_credential(self, username):
        with self.connection() as connection:
            row = connection.execute(
                "SELECT c.user_id,c.password_hash,c.failed_attempts,c.locked_until "
                "FROM wb_auth_local_credentials c JOIN wb_auth_members m USING(user_id) "
                "WHERE c.username_norm=? AND m.auth_provider='local'",
                (username.strip().casefold(),),
            ).fetchone()
            return row

    def finish_local_login(self, credential, valid, config, *, previous_token=None):
        # Hashing happens outside the write lock. Re-read all mutable facts after it.
        with self.transaction() as connection:
            now = self.clock()
            row = (
                connection.execute(
                    "SELECT c.password_hash,c.failed_attempts,c.locked_until,m.status,c.disabled_at "
                    "FROM wb_auth_local_credentials c JOIN wb_auth_members m USING(user_id) "
                    "WHERE c.user_id=? AND m.auth_provider='local'",
                    (credential[0],),
                ).fetchone()
                if credential
                else None
            )
            user_id = credential[0] if row else None
            if row and row[2] is not None and row[2] > now:
                self._audit(connection, user_id, "auth.local.login", user_id, "account_locked")
                error = AuthError(
                    429,
                    "account_locked",
                    "登录失败次数过多，请稍后再试。",
                    headers={"Retry-After": str(max(1, ceil(row[2] - now)))},
                )
            elif not row or not valid or row[0] != credential[1]:
                if row:
                    # A completed lockout starts a fresh attempt budget.
                    attempts = (0 if row[2] is not None and row[2] <= now else row[1]) + 1
                    locked_until = (
                        now + config.local_login_lockout_seconds
                        if attempts >= config.local_login_max_failures
                        else None
                    )
                    connection.execute(
                        "UPDATE wb_auth_local_credentials SET failed_attempts=?,locked_until=? WHERE user_id=?",
                        (attempts, locked_until, user_id),
                    )
                self._audit(connection, user_id, "auth.local.login", user_id, "invalid_credentials")
                error = AuthError(401, "invalid_credentials", "用户名或密码错误。")
            elif row[3] != "active" or row[4] is not None:
                self._audit(connection, user_id, "auth.local.login", user_id, "member_disabled")
                if previous_token:
                    self._replace_session(connection, previous_token, "local_account_rejected")
                error = AuthError(403, "member_disabled", "账号已停用，请联系管理员。")
            else:
                connection.execute(
                    "UPDATE wb_auth_local_credentials SET failed_attempts=0,locked_until=NULL WHERE user_id=?",
                    (user_id,),
                )
                connection.execute(
                    "UPDATE wb_auth_members SET last_login_at=? WHERE user_id=?", (now, user_id)
                )
                token = self._insert_session(
                    connection, user_id, config.session_absolute_seconds, previous_token
                )
                self._audit(connection, user_id, "auth.local.login", user_id)
                error = None
        # Denials are raised after commit so attempts, revocations and audit survive.
        if error is not None:
            raise error
        return token

    def authenticate(self, token, idle_seconds, *, touch=True, touch_interval_seconds=None):
        interval = (
            self.touch_interval_seconds
            if touch_interval_seconds is None
            else touch_interval_seconds
        )
        if type(interval) is not int or interval < 0:
            raise ValueError("invalid session touch interval")
        effective_interval = min(interval, idle_seconds / 2) if interval > 0 else 0
        token_hash = fingerprint(token)

        def read_session(connection, now):
            v4 = _has_session_authz(connection)
            session = connection.execute(
                "SELECT user_id,last_seen_at,expires_at,revoked_at"
                + (",authz_version" if v4 else "")
                + " FROM wb_auth_sessions WHERE token_hash=?",
                (token_hash,),
            ).fetchone()
            if session is None:
                raise AuthError(401, "session_expired", "登录已过期，请重新登录。")
            if v4:
                epoch = connection.execute(
                    "SELECT authz_version FROM wb_auth_members WHERE user_id=?", (session[0],)
                ).fetchone()
                # A disable may also revoke the row. Epoch invalidation takes precedence
                # over that revocation, disabled status, expiry, and downstream CSRF.
                if session[4] <= 0 or (epoch is not None and session[4] != epoch[0]):
                    raise AuthError(401, "authz_stale", "账号权限状态已变更，请重新登录。")
            member = self.require_active_member(session[0], connection=connection)
            if session[3] is not None:
                raise AuthError(401, "session_revoked", "已退出登录，请重新登录。")
            if session[2] <= now or session[1] + idle_seconds <= now:
                raise AuthError(401, "session_expired", "登录已过期，请重新登录。")
            return member, session

        with self.connection() as connection:
            # A read snapshot keeps member and session checks consistent without a writer lock.
            connection.execute("BEGIN")
            now = self.clock()
            member, session = read_session(connection, now)
            if not touch or (effective_interval > 0 and now - session[1] < effective_interval):
                return member, min(session[2], session[1] + idle_seconds)

        with self.transaction() as connection:
            # Recheck after acquiring the lock: revocation/expiry can race the initial read.
            now = self.clock()
            member, session = read_session(connection, now)
            connection.execute(
                "UPDATE wb_auth_sessions SET last_seen_at=MAX(last_seen_at, ?) "
                "WHERE token_hash=? AND revoked_at IS NULL AND expires_at>? "
                "AND last_seen_at+?>?",
                (now, token_hash, now, idle_seconds, now),
            )
            return member, min(session[2], max(session[1], now) + idle_seconds)

    def revoke(self, token, *, all_sessions=False):
        now = self.clock()
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT user_id FROM wb_auth_sessions WHERE token_hash=?", (fingerprint(token),)
            ).fetchone()
            if not row:
                return
            if all_sessions:
                if _has_member_authz(connection):
                    connection.execute(
                        "UPDATE wb_auth_members SET authz_version=authz_version+1 WHERE user_id=?",
                        (row[0],),
                    )
                connection.execute(
                    "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason='logout_all' WHERE user_id=? AND revoked_at IS NULL",
                    (now, row[0]),
                )
            else:
                connection.execute(
                    "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason='logout' WHERE token_hash=? AND revoked_at IS NULL",
                    (now, fingerprint(token)),
                )
            self._audit(connection, row[0], "logout_all" if all_sessions else "logout", row[0])
            if all_sessions and _has_member_authz(connection):
                self._record_authz(connection, row[0])

    def _record_authz(self, connection, owner):
        from ..agent_storage.revocation_log import record_member_authz

        record_member_authz(
            connection, self.database_path.parent, owner, revocation_dir=self.revocation_dir
        )

    def invitation(self, actor, identity, seconds, *, actor_authz_version=None):
        token = secrets.token_urlsafe(32)
        with self.transaction() as connection:
            self._admin(connection, actor, actor_authz_version)
            connection.execute(
                "DELETE FROM wb_auth_invitations WHERE expires_at<=?", (self.clock(),)
            )
            connection.execute(
                "INSERT INTO wb_auth_invitations VALUES (?,?,?,?,?)",
                (
                    fingerprint(token),
                    actor,
                    identity.github_id,
                    identity.github_login,
                    self.clock() + seconds,
                ),
            )
        return token

    def admit(self, actor, token, config, *, actor_authz_version=None):
        with self.transaction() as connection:
            self._admin(connection, actor, actor_authz_version)
            invitation = connection.execute(
                "SELECT github_id,github_login FROM wb_auth_invitations WHERE token_hash=? AND actor_user_id=? AND expires_at>?",
                (fingerprint(token), actor, self.clock()),
            ).fetchone()
            if not invitation:
                raise AuthError(
                    409, "invitation_expired", "成员确认已失效，请重新查询并核对 GitHub 身份。"
                )
            connection.execute(
                "DELETE FROM wb_auth_invitations WHERE token_hash=?", (fingerprint(token),)
            )
            row = connection.execute(
                f"SELECT {_member_columns(connection)} FROM wb_auth_members WHERE github_id=?",
                (invitation[0],),
            ).fetchone()
            if row:
                return _member(row)
            user_id = str(uuid4())
            v4 = _has_member_authz(connection)
            connection.execute(
                "INSERT INTO wb_auth_members (user_id,github_id,github_login,username,display_name,is_admin,status,daily_generation_limit,active_job_limit,created_at,last_login_at"
                + (",role,authz_version" if v4 else "")
                + ") VALUES (?,?,?,?,?,0,'active',?,?,?,NULL"
                + (",'researcher',1" if v4 else "")
                + ")",
                (
                    user_id,
                    *invitation,
                    invitation[1],
                    invitation[1],
                    config.default_daily_generation_limit,
                    config.default_active_job_limit,
                    self.clock(),
                ),
            )
            self._seed_agent(connection, user_id)
            self._audit(connection, actor, "member.admit", user_id)
            return self.require_active_member(user_id, connection=connection)

    def list_members(self, actor, *, limit=100, offset=0):
        with self.connection() as connection:
            self._admin(connection, actor)
            rows = connection.execute(
                f"SELECT {_managed_member_columns(connection)},created_at,last_login_at FROM wb_auth_members ORDER BY created_at,user_id LIMIT ? OFFSET ?",
                (limit + 1, offset),
            ).fetchall()
            return {
                "members": [
                    {
                        **_managed_member(row[:-2]).public(include_local_file_limits=True),
                        "created_at": row[-2],
                        "last_login_at": row[-1],
                    }
                    for row in rows[:limit]
                ],
                "next_offset": offset + limit if len(rows) > limit else None,
            }

    def update_member(self, actor, user_id, changes, *, actor_authz_version=None):
        with self.transaction() as connection:
            self._admin(connection, actor, actor_authz_version)
            row = connection.execute(
                f"SELECT {_managed_member_columns(connection)} FROM wb_auth_members WHERE user_id=?",
                (user_id,),
            ).fetchone()
            if not row:
                raise AuthError(404, "member_not_found", "成员不存在。")
            v4 = _has_member_authz(connection)
            previous = _managed_member(row)
            allowed = {"status", "daily_generation_limit", "active_job_limit"}
            columns = {item[1] for item in connection.execute("PRAGMA table_info(wb_auth_members)")}
            allowed |= set(LOCAL_FILE_LIMIT_FIELDS) & columns
            if v4:
                allowed |= {"role", "is_admin"}
            elif changes.keys() & {"role", "is_admin"}:
                # Preserve the pre-v4 HTTP rejection for unsupported role edits.
                raise AuthError(422, "input_invalid", "提交内容无效，请核对后重试。")
            if not changes or changes.keys() - allowed:
                raise AuthError(422, "invalid_input", "成员资格修改无效。")
            changes = dict(changes)
            if (
                (
                    "role" in changes
                    and (
                        not isinstance(changes["role"], str)
                        or changes["role"] not in {"viewer", "researcher", "maintainer", "admin"}
                    )
                )
                or ("is_admin" in changes and type(changes["is_admin"]) is not bool)
                or (
                    "status" in changes
                    and (
                        not isinstance(changes["status"], str)
                        or changes["status"] not in {"active", "disabled"}
                    )
                )
                or any(
                    name in changes
                    and (type(changes[name]) is not int or not low <= changes[name] <= high)
                    for name, low, high in (
                        ("daily_generation_limit", 0, 100000),
                        ("active_job_limit", 1, 100),
                    )
                )
                or any(
                    name in changes
                    and (type(changes[name]) is not int or not 1 <= changes[name] < 2**63)
                    for name in LOCAL_FILE_LIMIT_FIELDS
                )
            ):
                raise AuthError(422, "invalid_input", "成员资格修改无效。")
            if "role" in changes:
                if "is_admin" in changes and (changes["role"] == "admin") != changes["is_admin"]:
                    raise AuthError(422, "invalid_input", "角色与管理员资格不一致。")
                changes["is_admin"] = changes["role"] == "admin"
            elif "is_admin" in changes:
                if changes["is_admin"]:
                    changes["role"] = "admin"
                elif previous.role == "admin":
                    changes["role"] = "researcher"
            if (
                previous.is_admin
                and (not v4 or previous.status == "active")
                and (changes.get("status") == "disabled" or not changes.get("is_admin", True))
                and connection.execute(
                    "SELECT count(*) FROM wb_auth_members WHERE is_admin=1 AND status='active'"
                ).fetchone()[0]
                <= 1
            ):
                raise AuthError(
                    409,
                    "last_admin",
                    "不能停用或降级最后一位可用管理员。" if v4 else "不能停用最后一位可用管理员。",
                )
            authz_changed = any(
                name in changes and changes[name] != getattr(previous, name)
                for name in ("role", "is_admin", "status")
            )
            # One statement satisfies role/is_admin invariants. The SQL increment and
            # all prior reads share the BEGIN IMMEDIATE lock, including concurrent edits.
            assignments = [f"{name}=?" for name in changes]
            if v4 and authz_changed:
                assignments.append("authz_version=authz_version+1")
            connection.execute(
                "UPDATE wb_auth_members SET " + ",".join(assignments) + " WHERE user_id=?",
                (*changes.values(), user_id),
            )
            if changes.get("status") == "disabled" or (v4 and authz_changed):
                connection.execute(
                    "UPDATE wb_auth_sessions SET revoked_at=?,revoke_reason=? WHERE user_id=? AND revoked_at IS NULL",
                    (
                        self.clock(),
                        "disabled" if changes.get("status") == "disabled" else "authz_changed",
                        user_id,
                    ),
                )
            events = []
            if any(
                name in changes and changes[name] != getattr(previous, name)
                for name in ("role", "is_admin")
            ):
                events.append("member.role")
            if changes.get("status", previous.status) != previous.status:
                events.append(
                    "member.disable" if changes["status"] == "disabled" else "member.enable"
                )
            if any(
                name in changes and changes[name] != getattr(previous, name)
                for name in ("daily_generation_limit", "active_job_limit", *LOCAL_FILE_LIMIT_FIELDS)
            ):
                events.append("member.limits.update")
            for action in events:
                self._audit(connection, actor, action, user_id)
            if not events:
                self._audit(connection, actor, "member.update", user_id, result="unchanged")
            if v4 and authz_changed:
                self._record_authz(connection, user_id)
            return _managed_member(
                connection.execute(
                    f"SELECT {_managed_member_columns(connection)} FROM wb_auth_members WHERE user_id=?",
                    (user_id,),
                ).fetchone()
            )

    def notice(self, code, login, seconds):
        if code not in {
            "oauth_failed",
            "member_not_allowed",
            "member_disabled",
            "github_unavailable",
        }:
            code, login = "oauth_failed", None
        token = secrets.token_urlsafe(32)
        with self.transaction() as connection:
            connection.execute("DELETE FROM wb_auth_notices WHERE expires_at<=?", (self.clock(),))
            self._audit(connection, None, "oauth.callback", result=code)
            connection.execute(
                "INSERT INTO wb_auth_notices VALUES (?,?,?,?)",
                (fingerprint(token), code, login, self.clock() + seconds),
            )
        return token

    def consume_notice(self, token):
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT code,github_login FROM wb_auth_notices WHERE token_hash=? AND expires_at>?",
                (fingerprint(token), self.clock()),
            ).fetchone()
            connection.execute(
                "DELETE FROM wb_auth_notices WHERE token_hash=?", (fingerprint(token),)
            )
            return row


class _RecoveryAuthStore(AuthStore):
    """Internal to offline restore; never returned to application callers."""

    def _replay_revocations(self, connection):
        from ..agent_storage.revocation_log import _replay_control

        _replay_control(
            self.database_path.parent, connection=connection, revocation_dir=self.revocation_dir
        )
