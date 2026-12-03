"""Private environment/file credentials with fail-closed file rotation."""

import hmac
import os
import stat
import threading
import unicodedata
from collections.abc import Mapping
from pathlib import Path

from .validation import parse_strict_json_bytes

_MAX_FILE_BYTES = 262_144


class SecretNotFoundError(KeyError):
    def __init__(self):
        super().__init__("integration secret unavailable")

    def __str__(self):
        return "integration secret unavailable"


def valid_identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 200
        and not any(char.isspace() or unicodedata.category(char).startswith("C") for char in value)
    )


class EnvOrFileIntegrationSecretResolver:
    def __init__(
        self,
        *,
        secrets_file: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        env_json_var: str = "WORKBENCH_NOTES_SECRETS_JSON",
        env_prefix: str = "WORKBENCH_NOTES_SECRET_",
        min_secret_bytes: int = 16,
    ):
        if type(min_secret_bytes) is not int or min_secret_bytes < 1:
            raise ValueError("invalid secret minimum length")
        self._minimum = min_secret_bytes
        self._path = (
            None if isinstance(secrets_file, str) and not secrets_file.strip() else secrets_file
        )
        self._lock = threading.Lock()
        self._cache_stamp = None
        self._cache_ctime = None
        self._file_entries = {}
        try:
            env = os.environ if env is None else env
            raw = env.get(env_json_var, "")
            self._env_entries = self._parse(raw.encode("utf-8")) if raw.strip() else {}
            for name, value in env.items():
                if not name.startswith(env_prefix) or "__" not in name[len(env_prefix) :]:
                    continue
                integration, key = name[len(env_prefix) :].rsplit("__", 1)
                if not valid_identifier(integration) or not valid_identifier(key):
                    raise SecretNotFoundError()
                entry = self._env_entries.setdefault(integration, {"keys": {}})
                if key == "ACTIVE_KEY_ID":
                    if not valid_identifier(value):
                        raise SecretNotFoundError()
                    entry["active_key_id"] = value
                else:
                    entry["keys"][key] = self._secret(value)
            self._loaded()
        except Exception:
            raise SecretNotFoundError() from None

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        secrets_file: str | Path | None = None,
        min_secret_bytes: int = 16,
    ) -> "EnvOrFileIntegrationSecretResolver":
        env = os.environ if environ is None else environ
        return cls(
            secrets_file=env.get("WORKBENCH_NOTES_SECRETS_FILE")
            if secrets_file is None
            else secrets_file,
            env=env,
            min_secret_bytes=min_secret_bytes,
        )

    def _secret(self, value):
        if not isinstance(value, str) or len(value.encode("utf-8")) < self._minimum:
            raise SecretNotFoundError()
        return value.encode("utf-8")

    def _parse(self, raw):
        document = parse_strict_json_bytes(raw)
        if not isinstance(document, dict):
            raise SecretNotFoundError()
        if "integrations" in document:
            if set(document) != {"integrations"}:
                raise SecretNotFoundError()
            document = document["integrations"]
        if not isinstance(document, dict):
            raise SecretNotFoundError()
        result = {}
        for integration, entry in document.items():
            if not valid_identifier(integration) or not isinstance(entry, dict) or not entry:
                raise SecretNotFoundError()
            structured = "keys" in entry
            if structured and (
                not entry.keys() <= {"keys", "active_key_id"} or not isinstance(entry["keys"], dict)
            ):
                raise SecretNotFoundError()
            source_keys = entry["keys"] if structured else entry
            keys = {}
            for key, secret in source_keys.items():
                if not valid_identifier(key):
                    raise SecretNotFoundError()
                keys[key] = self._secret(secret)
            result[integration] = {"keys": keys}
            if structured and "active_key_id" in entry:
                if not valid_identifier(entry["active_key_id"]):
                    raise SecretNotFoundError()
                result[integration]["active_key_id"] = entry["active_key_id"]
        return result

    @staticmethod
    def _stamp(metadata):
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) & 0o077
            or metadata.st_size > _MAX_FILE_BYTES
        ):
            raise SecretNotFoundError()
        return metadata.st_dev, metadata.st_ino, metadata.st_mtime_ns, metadata.st_size

    def _read_file(self):
        if self._path is None:
            return {}
        fd = self._open_file()
        try:
            before = os.fstat(fd)
            stamp = self._stamp(before)
            if stamp == self._cache_stamp and before.st_ctime_ns == self._cache_ctime:
                return self._file_entries
            chunks = bytearray()
            while len(chunks) <= _MAX_FILE_BYTES:
                chunk = os.read(fd, min(65536, _MAX_FILE_BYTES + 1 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
            after = os.fstat(fd)
            if (
                len(chunks) > _MAX_FILE_BYTES
                or self._stamp(after) != stamp
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                raise SecretNotFoundError()
            entries = self._parse(chunks)
            self._file_entries, self._cache_stamp, self._cache_ctime = (
                entries,
                stamp,
                after.st_ctime_ns,
            )
            return entries
        finally:
            os.close(fd)

    def _open_file(self):
        # Pin every directory: O_NOFOLLOW on the final file alone permits
        # a parent symlink to redirect hot reload to an older credential set.
        path = os.fspath(self._path)
        parts = path.split("/")
        if ".." in parts or not parts[-1] or parts[-1] == ".":
            raise SecretNotFoundError()
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
        dir_flags = (
            getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
        directory = os.open("/" if path.startswith("/") else ".", dir_flags)
        try:
            for part in parts[:-1]:
                if part in {"", "."}:
                    continue
                child = os.open(part, dir_flags, dir_fd=directory)
                os.close(directory)
                directory = child
            return os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)

    def _loaded(self):
        with self._lock:
            try:
                result = {
                    name: {**entry, "keys": dict(entry["keys"])}
                    for name, entry in self._env_entries.items()
                }
                for name, entry in self._read_file().items():
                    merged = result.setdefault(name, {"keys": {}})
                    merged["keys"].update(entry["keys"])
                    if "active_key_id" in entry:
                        merged["active_key_id"] = entry["active_key_id"]
                return result
            except Exception:
                # Never return a previously cached file after any failed check.
                self._cache_stamp = self._cache_ctime = None
                self._file_entries = {}
                raise SecretNotFoundError() from None

    @staticmethod
    def _resolve(entries, integration_id, key_id):
        keys = entries.get(integration_id, {}).get("keys", {})
        result = None
        for candidate, secret in keys.items():
            if hmac.compare_digest(candidate.encode("utf-8"), key_id.encode("utf-8")):
                result = secret
        if not keys:
            hmac.compare_digest(b"unavailable", key_id.encode("utf-8"))
        if result is None:
            raise SecretNotFoundError()
        return result

    def resolve(self, integration_id: str, key_id: str) -> bytes:
        if not valid_identifier(integration_id) or not valid_identifier(key_id):
            raise SecretNotFoundError()
        return self._resolve(self._loaded(), integration_id, key_id)

    def __call__(self, integration_id: str, key_id: str) -> bytes:
        return self.resolve(integration_id, key_id)

    def resolve_active(self, integration_id: str) -> tuple[str, bytes]:
        if not valid_identifier(integration_id):
            raise SecretNotFoundError()
        entries = self._loaded()
        entry = entries.get(integration_id, {})
        key = entry.get("active_key_id")
        if key is None:
            keys = entry.get("keys", {})
            if len(keys) != 1:
                raise SecretNotFoundError()
            key = next(iter(keys))
        return key, self._resolve(entries, integration_id, key)

    def configured_integrations(self) -> tuple[str, ...]:
        return tuple(sorted(self._loaded()))

    def __repr__(self):
        return "EnvOrFileIntegrationSecretResolver(<redacted>)"

    __str__ = __repr__
