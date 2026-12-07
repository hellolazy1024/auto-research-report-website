"""Owner-only agent orchestration, read-only skills, and source reauthorization.

Injected answer generators are trusted server adapters, called as
``generator(context=SkillContext, query=str, evidence=SkillOutput)``. They return
text or {text, citations, memory_proposals}; async iterables of those values are
also supported. Paid adapters must use context.runtime.metered_client (or the
ledger call lifecycle), never perform unmetered provider I/O.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import ipaddress
import json
import math
import re
import secrets
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from time import time
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from ..agent_storage.cold_retention import load_cold_session
from ..agent_storage.user_kb_store import _summary_chars, build_safe_fts_query
from ..retrieval.decision_rag import (
    CircuitBreaker,
    ConversationalNotepad,
    DecisionRAGEngine,
    NotepadPage,
    SourceAccessPolicy,
)
from ..retrieval.decision_rag import LocalFTS5Index as LocalFTS5Index
from ..retrieval.systemone_client import (
    ALLOWED_SYSTEMONE_ENDPOINTS,
    SystemOneError,
    validate_model,
)
from ..retrieval.tree_builder import (
    KBTree,
    KBTreeNode,
    build_search_text,
    build_session_tree,
    estimate_tokens,
)
from ..retrieval.tree_cache import KBTreeCache, TreeCacheCapacityError, estimate_tree_entry_bytes
from .answer_llm import deterministic_answer
from .conversation_history import message_sources
from .ledger import AgentLedgerManager, integer
from .reference_contract import ReferenceResolver, clean_string
from .session_service import SessionService, closing_cold_records, session_payload
from .sse import (
    CONTENT_EVENTS,
    DEFAULT_SETTINGS,
    TERMINAL_STATES,
    AgentRuntimeError,
    EventJournal,
    StreamCoordinator,
    TurnRuntimeState,
    fail,
    json_line,
    safe_error_payload,
    split_message_delta_chunks,
    utc_iso,
)

_FORBIDDEN_ARGUMENTS = frozenset(
    {
        "owner",
        "owner_user_id",
        "userId",
        "role",
        "authz_version",
        "scope",
        "privilege",
        "auto_confirm",
        "autoConfirm",
        "confirmed",
        "confirmation",
        "bypass",
        "system_prompt",
        "project_settings",
        "projectSettings",
        "study_id",
        "ownerUserId",
    }
)


class SkillNotAllowedError(AgentRuntimeError):
    def __init__(self):
        super().__init__(403, "forbidden")


@dataclass(frozen=True)
class SkillSpec:
    name: str
    handler: object
    allowed_arg_keys: frozenset[str] = frozenset()


@dataclass
class SkillOutput:
    data: dict = field(default_factory=dict)
    source_refs: tuple[str, ...] = ()
    citations: tuple[dict, ...] = ()
    source_archived: bool = False
    retained_source_ids: tuple[str, ...] = ()

    @property
    def excerpt_source_ids(self):
        return tuple(sorted(set(self.source_refs) - set(self.retained_source_ids)))


@dataclass
class SkillContext:
    runtime: SkillRuntime
    state: TurnRuntimeState
    call_id: str = ""

    @property
    def owner_user_id(self):
        return self.state.owner_user_id

    @property
    def session_id(self):
        return self.state.session_id

    @property
    def turn_id(self):
        return self.state.turn_id

    @property
    def cancel_event(self):
        return self.state.cancel_event

    @property
    def thread_cancel_event(self):
        return self.state.thread_cancel_event

    async def checkpoint(self):
        await self.runtime.service.wait_connected(self.state)
        self.runtime.service.authorize_state(self.state, write=True)


class SkillRegistry:
    """Registration is a server operation. Request text never extends this allowlist."""

    def __init__(self, specs=()):
        self._specs = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec):
        if (
            not isinstance(spec, SkillSpec)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", spec.name)
            or spec.name in self._specs
            or not callable(spec.handler)
            or set(spec.allowed_arg_keys) & _FORBIDDEN_ARGUMENTS
        ):
            raise SkillNotAllowedError()
        self._specs[spec.name] = spec

    def resolve(self, name, arguments):
        if name == "research_query_draft":
            name = "research_query"
        if not isinstance(name, str) or name not in self._specs or type(arguments) is not dict:
            raise SkillNotAllowedError()
        spec = self._specs[name]
        if set(arguments) - set(spec.allowed_arg_keys) or set(arguments) & _FORBIDDEN_ARGUMENTS:
            raise SkillNotAllowedError()

        # Nested objects cannot smuggle privilege overrides either.
        def check(value):
            if isinstance(value, dict):
                if set(value) & _FORBIDDEN_ARGUMENTS:
                    raise SkillNotAllowedError()
                for item in value.values():
                    check(item)
            elif isinstance(value, list):
                for item in value:
                    check(item)

        check(arguments)
        json_line(arguments)
        return spec

    @property
    def names(self):
        return frozenset(self._specs)


def public_url(value):
    if not isinstance(value, str) or len(value) > 4096:
        raise fail("invalid_request")
    decoded = unquote(value)
    if any(ord(c) < 33 or ord(c) == 127 for c in decoded) or "\\" in decoded:
        raise fail("invalid_request")
    try:
        url = urlsplit(value)
        host = (url.hostname or "").rstrip(".").lower()
        if (
            url.scheme not in {"http", "https"}
            or not host
            or url.username is not None
            or url.password is not None
        ):
            raise ValueError
        if url.port is not None and not 1 <= url.port <= 65535:
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if (
                host in {"localhost", "localhost.localdomain"}
                or "." not in host
                or host.endswith((".localhost", ".local", ".internal", ".home", ".lan"))
                or not re.fullmatch(r"[a-z0-9.-]+", host)
                or all(part.isdigit() or part.startswith("0x") for part in host.split("."))
            ):
                raise ValueError from None
        else:
            if not address.is_global:
                raise ValueError
    except (ValueError, TypeError):
        raise fail("invalid_request") from None
    return value


class MeteredSystemOneClient:
    """No retry after send intent; every provider invocation has one ledger identity."""

    def __init__(self, context, client):
        self.context, self.client = context, client
        self.model = client.model

    async def noul(self, *args, **kwargs):
        return await self._call("noul", *args, **kwargs)

    async def choice(self, *args, **kwargs):
        return await self._call("choice", *args, **kwargs)

    async def _call(self, method, *args, **kwargs):
        context, service = self.context, self.context.runtime.service
        state = context.state
        await context.checkpoint()
        spec = validate_model(self.client.model)
        if kwargs.get("model", self.model) != self.model:
            raise SystemOneError("zdr_policy_violation")
        config = getattr(self.client, "config", None)
        if config is not None and (
            not config.strict_zdr
            or config.allow_non_zdr_models
            or config.endpoint not in ALLOWED_SYSTEMONE_ENDPOINTS
        ):
            raise SystemOneError("zdr_policy_violation")
        service.verify_sources(state, state.source_ids)
        # Reserve an upper bound before each request. SystemOne decisions have
        # bounded input and no generated output tokens in the frozen model.
        async with state.lock:
            service.check_side_effects(state)
            turn = service.ledger.turn(state.turn_id)
            with service.control_store.connection() as db:
                unresolved = {
                    row[0]
                    for row in db.execute(
                        "SELECT call_id FROM wb_agent_calls WHERE turn_id=? AND state IN ('prepared','sent_unknown')",
                        (state.turn_id,),
                    )
                }
            if unresolved - state.inflight_calls:
                raise SystemOneError("usage_unreconciled")
            state.call_index += 1
            token_bound = spec.input_limit
            cost_bound = spec.estimate_cost_nusd(token_bound)
            # Extend for every call; the initial turn reservation remains an
            # additional safety margin and is released at definitive settlement.
            service.ledger.extend_turn_reservation(
                state.turn_id, additional_tokens=token_bound, additional_cost_nusd=cost_bound
            )
            call = service.ledger.prepare_call(
                state.turn_id,
                state.call_index,
                site_tokens=token_bound,
                site_cost_nusd=cost_bound,
                model_id=spec.model_id,
                canonical_id=spec.canonical_id,
                price_version=turn["price_version"],
            )
            if not call["created"]:
                raise SystemOneError("usage_unreconciled")
            try:
                service.check_side_effects(state)
                validate_model(self.client.model)
                service.verify_sources(state, state.source_ids)
            except BaseException:
                service.ledger.mark_call_not_started(call["call_id"])
                raise
            service.ledger.mark_call_sent_unknown(call["call_id"])
            state.inflight_calls.add(call["call_id"])
        received = False
        try:
            result = await getattr(self.client, method)(
                *args, **kwargs, cancel_event=state.cancel_event
            )
            received = True
            usage = result.usage
            input_tokens, output_tokens = integer(usage.input_tokens), integer(usage.output_tokens)
            cost = integer(usage.estimated_cost_nusd)
            # The published integer list price is authoritative, never allowance.
            if cost != spec.estimate_cost_nusd(input_tokens, output_tokens):
                raise SystemOneError("invalid_usage")
            completed = service.ledger.complete_call(
                call["call_id"],
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=integer(getattr(usage, "cached_tokens", 0)),
                cost_nusd=cost,
            )
        except asyncio.CancelledError:
            raise
        except SystemOneError as exc:
            if not received and exc.delivery_state == "not_sent":
                service.ledger.mark_call_provably_unsent(call["call_id"])
            raise
        except Exception:
            raise SystemOneError("provider_unavailable") from None
        finally:
            state.inflight_calls.discard(call["call_id"])
        # Usage may finish during the grace period. Record accounting immediately,
        # but do not start another side effect or emit content until reconnected.
        if state.terminal:
            service.finalize_completed_turn(state.owner_user_id, state.turn_id)
        else:
            await service.emit(
                state,
                "usage.recorded",
                dict(
                    usageId=completed["usage_identity"],
                    inputTokens=input_tokens,
                    outputTokens=output_tokens,
                    cachedTokens=completed["cached_tokens"],
                    tokens=input_tokens + output_tokens,
                    costNusd=cost,
                    currency="USD",
                    priceVersion=completed["price_version"],
                    state="settled",
                ),
            )
        return result


class SkillRuntime:
    def __init__(self, service, registry=None):
        self.service = service
        self.registry = registry or SkillRegistry(
            [
                SkillSpec("kb_decision_search", self.kb_decision_search, frozenset({"query"})),
                SkillSpec(
                    "report_section_reader",
                    self.report_section_reader,
                    frozenset({"resourceId", "sectionId", "jsonPointer", "offset", "limit"}),
                ),
                SkillSpec(
                    "decompose_report",
                    self.decompose_report,
                    frozenset(
                        {
                            "reportId",
                            "resourceId",
                            "reportVersion",
                            "jsonPointer",
                            "offset",
                            "limit",
                        }
                    ),
                ),
                SkillSpec(
                    "compare_reports",
                    self.compare_reports,
                    frozenset({"reportIds", "resourceIds", "focus", "offset", "limit"}),
                ),
                SkillSpec("note_lookup", self.note_lookup, frozenset({"query", "noteId"})),
                SkillSpec("public_daily_search", self.public_daily_search, frozenset({"query"})),
                SkillSpec(
                    "research_query",
                    self.research_query_draft,
                    frozenset({"studyId", "projectId", "query", "days"}),
                ),
            ]
        )

    def metered_client(self, context):
        client = self.service.systemone_client
        return MeteredSystemOneClient(context, client) if client is not None else None

    async def call(self, state, name, arguments):
        spec = self.registry.resolve(name, arguments)
        name = spec.name
        await self.service.wait_connected(state)
        self.service.check_side_effects(state)
        context = SkillContext(self, state, str(uuid4()))
        owner = state.owner_user_id
        draft = name == "research_query"
        if not draft:
            with self.service.kb_store.transaction(owner) as db:
                self.service.check_side_effects(state)
                db.execute(
                    "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,input_json,created_at) VALUES(?,?,?,?,?)",
                    (
                        context.call_id,
                        state.turn_id,
                        name,
                        json_line(arguments),
                        self.service.clock(),
                    ),
                )
            await self.service.emit(
                state, "tool.called", dict(callId=context.call_id, tool=name, status="started")
            )
        try:
            output = spec.handler(context, **arguments)
            if inspect.isawaitable(output):
                output = await output
            if not isinstance(output, SkillOutput):
                raise fail("tool_failed")
        except (AgentRuntimeError, asyncio.CancelledError):
            raise
        except Exception:
            raise fail("tool_failed") from None
        await context.checkpoint()
        if len(json_line(output.data).encode()) > 32_000:
            raise fail("tool_failed")
        with self.service.kb_store.transaction(owner) as db:
            self.service.check_side_effects(state)
            refs, archived = self.service.journal.persist_refs(
                owner,
                db,
                output.source_refs,
                "tool",
                context.call_id,
                session_id=state.session_id,
                retained_source_ids=output.retained_source_ids,
            )
            if not draft:
                db.execute(
                    "UPDATE agent_tool_calls SET output_json=?,source_refs_json=? WHERE call_id=?",
                    (json_line(output.data), json_line(sorted(refs)), context.call_id),
                )
        self.service.track_sources(state, refs, output.retained_source_ids)
        project_required = draft and output.data.get("status") == "project_required"
        if project_required:
            await self.service.emit(
                state, "tool.called", dict(callId=context.call_id, tool=name, status="started")
            )
        elif draft:
            await self.service.emit(
                state,
                "tool.called",
                dict(
                    callId=context.call_id,
                    tool=name,
                    status="pending_confirmation",
                    **{
                        key: output.data[key]
                        for key in (
                            "confirmationHash",
                            "argumentsDigest",
                            "projectId",
                            "query",
                            "days",
                            "confirmationExpiresAt",
                        )
                    },
                ),
            )
        await self.service.emit(
            state,
            "tool.result",
            dict(
                callId=context.call_id,
                status="pending_confirmation" if draft and not project_required else "completed",
                result=output.data,
                sourceArchived=archived or output.source_archived,
            ),
            source_ids=refs,
            retained_source_ids=output.retained_source_ids,
        )
        return output

    def settings(self, context):
        session = self.service.live_session(context.owner_user_id, context.session_id)
        study = session["study_id"]
        if study:
            return self.service.project_settings(context.owner_user_id, study)
        return DEFAULT_SETTINGS.copy()

    def authorize_node(self, context, db, row):
        """One policy for every reader and citation, including linked identities."""
        if db.execute(
            "SELECT 1 FROM kb_tombstones WHERE source_id IN (?,?) AND permanently_blocked=1",
            (row["node_id"], "node:" + row["node_id"]),
        ).fetchone():
            raise fail("stream_resume_unavailable")
        refs = {row["source_id"]} | {
            r[0]
            for r in db.execute(
                "SELECT source_id FROM agent_source_refs WHERE target_type='node' AND target_id=?",
                (row["node_id"],),
            )
        }
        for kind, kinds in (
            ("memory", {"memory"}),
            ("note", {"note", "highlight", "highlight_note"}),
        ):
            identity = row[f"{kind}_id"]
            if not identity and row["node_id"].startswith(kind + ":"):
                identity = row["node_id"].split(":")[1]
            if row["kind"] in kinds and not identity:
                raise fail("stream_resume_unavailable")
            if identity:
                refs.add(f"{kind}:{identity}")
        retention = row["retention_class"]
        if retention not in {"source_excerpt", "user_summary", "user_note", "metadata"}:
            raise fail("stream_resume_unavailable")
        if retention == "user_summary" and len(row["body"]) + len(row["title"]) > 1200:
            raise fail("stream_resume_unavailable")
        if retention == "metadata" and row["body"]:
            raise fail("stream_resume_unavailable")
        refs, archived = self.service.journal.verify_sources(
            context.owner_user_id,
            refs,
            excerpt=retention == "source_excerpt",
            session_id=context.session_id,
            db=db,
        )
        if set(refs) & getattr(context.state, "memory_replacements", set()):
            raise fail("stream_resume_unavailable")
        if retention == "user_summary":
            for ref in refs:
                source = db.execute(
                    "SELECT source_type FROM kb_sources WHERE source_key=?", (ref,)
                ).fetchone()
                if source and source[0] == "report" and _summary_chars(db, ref) > 1200:
                    raise fail("stream_resume_unavailable")
        return tuple(sorted(refs)), archived

    @staticmethod
    def bounded_items(key, items, *, offset=0, limit=50, **extra):
        """Bound the encoded JSON envelope, including escaping and pagination."""
        total, accepted = len(items), []

        def result():
            end = offset + len(accepted)
            return dict(
                **extra,
                **{key: accepted},
                truncated=end < total,
                returnedSections=len(accepted),
                totalSections=total,
                nextOffset=end if end < total else None,
                omittedSections=max(0, total - end),
            )

        for item in items[offset : offset + limit]:
            accepted.append(dict(item))
            if len(json_line(result()).encode()) > 31_000:
                accepted.pop()
                # A single enormous valid section must still make progress.
                if not accepted:
                    clipped = dict(item)
                    text_keys = [
                        k
                        for k in ("text", "excerpt", "note_markdown", "highlight_text")
                        if k in clipped
                    ]
                    originals = {k: clipped[k] for k in text_keys}
                    low, high = 0, max((len(v) for v in originals.values()), default=0)
                    accepted.append(clipped)
                    clipped["textTruncated"] = True
                    while low < high:
                        mid = (low + high + 1) // 2
                        clipped.update({k: v[:mid] for k, v in originals.items()})
                        if len(json_line(result()).encode()) <= 31_000:
                            low = mid
                        else:
                            high = mid - 1
                    clipped.update({k: v[:low] for k, v in originals.items()})
                    if len(json_line(result()).encode()) > 31_000:
                        accepted.clear()
                break
        value = result()
        value["truncated"] |= any(item.get("textTruncated", False) for item in accepted)
        return value

    @staticmethod
    def _tree_bytes(db):
        # SQL returns only scalar sizes. No node bodies cross into Python before
        # this exact snapshot's construction budget has been reserved.
        total = 256 * 1024
        for table in (
            "kb_sources",
            "kb_nodes",
            "kb_tombstones",
            "agent_source_refs",
            "agent_memories",
            "highlight_notes",
        ):
            columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            sizes = "+".join(f'COALESCE(length(CAST("{column}" AS BLOB)),0)' for column in columns)
            count, size = db.execute(
                f"SELECT COUNT(*),COALESCE(SUM({sizes}),0) FROM {table}"
            ).fetchone()
            total += count * 16384 + 64 * size
        count, titles = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(length(CAST(title AS BLOB))),0) FROM kb_nodes"
        ).fetchone()
        return total + 8 * count * titles

    def _tree(self, context, *, db=None, reserved_bytes=None):
        if db is None:
            # Keep direct internal callers on the same bounded snapshot path.
            with self.service.kb_store.connection(context.owner_user_id) as connection:
                connection.execute("BEGIN DEFERRED")
                try:
                    bound = self._tree_bytes(connection)
                    with self.service.tree_cache.reserve(bound):
                        return self._tree(context, db=connection, reserved_bytes=bound)
                finally:
                    connection.rollback()
        if not db.in_transaction or not 0 < reserved_bytes <= self.service.tree_cache.max_bytes:
            raise TreeCacheCapacityError()
        used = 1024
        nodes, eligible, authorized_rows, paths = [], [], {}, {}

        def charge(amount):
            nonlocal used
            used += amount
            if used > reserved_bytes:
                # Drop retained partial work before the cache releases its charge.
                nodes.clear()
                eligible.clear()
                authorized_rows.clear()
                paths.clear()
                raise TreeCacheCapacityError()

        def rows(query, parameters=()):
            cursor = db.execute(query, parameters)
            try:
                for row in cursor:
                    # Charge row scratch plus conversion/tokenization overhead
                    # before retaining it or constructing any nodes from it.
                    charge(4096 + 8 * sum(sys.getsizeof(value) for value in row))
                    yield row
            finally:
                cursor.close()

        owner = context.owner_user_id
        root = KBTreeNode(
            "root",
            None,
            0,
            "space",
            owner,
            "1",
            "root",
            "",
            None,
            "space",
            "metadata",
            "",
            "",
            "",
            "",
            (),
            "",
            0,
        )
        nodes, authorized = [root], set()
        for source in rows("SELECT * FROM kb_sources ORDER BY source_key"):
            key = source["source_key"]
            eligible = []
            for row in rows("SELECT * FROM kb_nodes WHERE source_id=? ORDER BY id", (key,)):
                try:
                    refs, archived = self.authorize_node(context, db, row)
                except AgentRuntimeError:
                    continue
                if row["body"]:
                    eligible.append((row, refs, archived))
            if not eligible:
                continue
            authorized.add(key)

            paths = {}
            authorized_rows = {row["id"]: row for row, _, _ in eligible}
            for row in rows("SELECT * FROM kb_nodes WHERE source_id=? ORDER BY level,id", (key,)):
                try:
                    self.authorize_node(context, db, row)
                except AgentRuntimeError:
                    continue
                authorized_rows[row["id"]] = row
            for row, _, _ in eligible:
                titles, ancestor, seen = [], row, set()
                while ancestor is not None and ancestor["id"] not in seen:
                    seen.add(ancestor["id"])
                    if ancestor["level"] > 0 and ancestor["title"]:
                        titles.append(ancestor["title"])
                    ancestor = authorized_rows.get(ancestor["parent_id"])
                path = " > ".join(reversed(titles)) or key
                charge(sys.getsizeof(path))
                paths[row["node_id"]] = path

            def node(
                identity,
                parent,
                level,
                body,
                title="",
                refs=(),
                retention="metadata",
                archived=False,
            ):
                result = KBTreeNode(
                    identity,
                    parent,
                    level,
                    source["source_type"],
                    source["source_id"],
                    source["source_version"],
                    key,
                    "",
                    source["study_id"],
                    "chunk",
                    retention,
                    title,
                    title,
                    body,
                    build_search_text(title + " " + body),
                    tuple(refs),
                    "",
                    estimate_tokens(body),
                    metadata={
                        "sourceArchived": archived,
                        "sourcePath": paths.get(identity, key),
                        **(
                            {"reportId": source["source_id"]}
                            if source["source_type"] == "report"
                            else {}
                        ),
                    },
                )

                charge(estimate_tree_entry_bytes(result, include_fts_estimate=False))
                return result

            route, page = f"route:{key}", f"page:{key}"
            # Routing labels contain no report text; evidence lives only on authorized leaves.
            nodes.extend([node(route, "root", 1, ""), node(page, route, 2, "")])
            nodes.extend(
                node(
                    row["node_id"],
                    page,
                    3,
                    row["body"],
                    row["title"],
                    refs,
                    row["retention_class"],
                    archived,
                )
                for row, refs, archived in eligible
            )
        return KBTree("root", tuple(nodes)), SourceAccessPolicy(
            authorized_source_keys=frozenset(authorized), clock=self.service.clock
        )

    @contextmanager
    def _tree_lease(self, context):
        cache = self.service.tree_cache
        with ExitStack() as lease:
            with self.service.kb_store.connection(context.owner_user_id) as db:
                version = db.execute("PRAGMA data_version").fetchone()[0]
                db.execute("BEGIN DEFERRED")
                try:
                    builder_bytes = self._tree_bytes(db)
                    # Fingerprinting is also a streamed, budgeted read. Its
                    # scratch is dropped before cache lookup/build admission.
                    with cache.reserve(builder_bytes):
                        generation = db.execute(
                            "SELECT kb_generation FROM agent_kb_meta"
                        ).fetchone()[0]
                        digest = hashlib.sha256()
                        for table in (
                            "kb_sources",
                            "kb_nodes",
                            "kb_tombstones",
                            "agent_source_refs",
                            "agent_memories",
                            "highlight_notes",
                        ):
                            where = (
                                " WHERE target_type IN ('source','node','memory','note')"
                                if table == "agent_source_refs"
                                else ""
                            )
                            for row in db.execute(f"SELECT * FROM {table}{where} ORDER BY rowid"):
                                digest.update(repr(tuple(row)).encode())
                        session = self.service.live_session(
                            context.owner_user_id, context.session_id
                        )
                        digest.update(
                            json_line(
                                (
                                    session["study_id"],
                                    self.settings(context),
                                    sorted(getattr(context.state, "memory_replacements", set())),
                                )
                            ).encode()
                        )
                        for row in db.execute(
                            "SELECT readable_until FROM kb_sources WHERE readable_until IS NOT NULL"
                        ):
                            digest.update(
                                str(
                                    type(row[0]) not in (int, float)
                                    or self.service.clock() >= row[0]
                                ).encode()
                            )
                        with self.service.control_store.connection() as control_db:
                            for table in ("wb_research_reports", "wb_research_tombstones"):
                                for row in control_db.execute(
                                    f"SELECT * FROM {table} WHERE owner_user_id=? ORDER BY rowid",
                                    (context.owner_user_id,),
                                ):
                                    digest.update(repr(tuple(row)).encode())
                                    if "user_readable_until" in row.keys():
                                        cutoff = row["user_readable_until"]
                                        digest.update(
                                            str(
                                                type(cutoff) not in (int, float)
                                                or self.service.clock() >= cutoff
                                            ).encode()
                                        )
                        row = session = None
                    entry = lease.enter_context(
                        cache.acquire(
                            context.owner_user_id,
                            generation,
                            digest.hexdigest(),
                            lambda: self._tree(context, db=db, reserved_bytes=builder_bytes)[0],
                            builder_bytes=builder_bytes,
                            wait=False,
                        )
                    )
                finally:
                    db.rollback()
                # A concurrent commit cannot expand the pinned snapshot. Use
                # fresh bounded owner FTS if it changed while we built the tree.
                if db.execute("PRAGMA data_version").fetchone()[0] != version:
                    raise TreeCacheCapacityError()
            yield entry

    async def kb_decision_search(self, context, query):
        if not isinstance(query, str) or not query.strip():
            raise fail("invalid_request")
        await context.checkpoint()
        reports = [
            chip for chip in context.state.references if chip["kind"] in {"report", "section"}
        ]
        if reports:
            hits, refs, seen = [], set(), set()
            for chip in reports:
                resolved = self._reference_report(context, chip)
                sections, own_refs = self._report_sections(context, resolved, selected=True)
                refs.update(own_refs)
                for item in sections:
                    if not item["excerpt"] or item["nodeId"] in seen:
                        continue
                    seen.add(item["nodeId"])
                    hits.append(
                        dict(
                            resourceId=item["nodeId"],
                            text=item["excerpt"],
                            sourceId=resolved["source"]["source_key"],
                            sourceArchived=False,
                            score=None,
                            scoreKind="retrieval_relevance",
                            modelId=None,
                            sourcePath=item["jsonPointer"],
                            title=item["title"],
                            level=item["level"],
                            reportId=item["reportId"],
                            jsonPointer=item["jsonPointer"],
                        )
                    )
            data = self.bounded_items("hits", hits, mode="reference")
            return SkillOutput(
                data,
                tuple(sorted(refs)),
                tuple(dict(resourceId=item["resourceId"]) for item in data["hits"]),
            )
        try:
            with self._tree_lease(context) as entry:
                # Reauthorize actual rows on every query; cache keys are never an ACL.
                authorized = set()
                with self.service.kb_store.connection(context.owner_user_id) as db:
                    for node in entry.tree.at_level(3):
                        row = db.execute(
                            "SELECT n.*,s.source_version FROM kb_nodes n JOIN kb_sources s ON s.source_key=n.source_id WHERE n.node_id=? AND n.body=? AND n.title=? AND s.source_version=?",
                            (node.node_id, node.body, node.title, node.source_version),
                        ).fetchone()
                        if row is None:
                            raise TreeCacheCapacityError()
                        self.authorize_node(context, db, row)
                        authorized.add(node.source_key)
                policy = SourceAccessPolicy(
                    authorized_source_keys=frozenset(authorized), clock=self.service.clock
                )
                return await self._search_tree(context, query, entry.tree, policy, entry.index)
        except TreeCacheCapacityError:
            pass
        return await self._search_owner_fts(context, query)

    async def _search_owner_fts(self, context, query):
        """Bounded lexical fallback using the owner's already maintained index.

        No tree, transient in-memory index, or new SQLite connection is created.
        Stream candidates and reauthorize before the result limit, exactly as on
        the tree path. Existing owner-store connection memory belongs to that
        store's budget, not an uncharged allocation owned by KBTreeCache.
        """
        hits, lineage = [], {}
        expression = build_safe_fts_query(query)
        self.service.tree_cache.record_owner_disk_fallback()
        with self.service.kb_store.connection(context.owner_user_id) as db:
            settings = {
                name: db.execute(f"PRAGMA {name}").fetchone()[0]
                for name in ("cache_size", "temp_store", "mmap_size")
            }
            cursor = None
            try:
                db.execute("PRAGMA cache_size=-128")
                db.execute("PRAGMA temp_store=FILE")
                db.execute("PRAGMA mmap_size=0")
                cursor = (
                    db.execute(
                        "SELECT n.*,s.source_type,s.source_id AS original_source_id "
                        "FROM kb_nodes_fts JOIN kb_nodes n ON n.id=kb_nodes_fts.rowid "
                        "JOIN kb_sources s ON s.source_key=n.source_id "
                        "WHERE kb_nodes_fts MATCH ? ORDER BY rank,n.node_id",
                        (expression,),
                    )
                    if expression
                    else None
                )
                try:
                    for row in cursor or ():
                        try:
                            refs, archived = self.authorize_node(context, db, row)
                        except AgentRuntimeError:
                            continue
                        if not row["body"]:
                            continue
                        retained = refs if row["retention_class"] != "source_excerpt" else ()
                        lineage[row["node_id"]] = (refs, retained)
                        hits.append(
                            dict(
                                resourceId=row["node_id"],
                                text=row["body"][:31000],
                                textTruncated=len(row["body"]) > 31000,
                                sourceId=row["source_id"],
                                sourceArchived=archived,
                                score=None,
                                scoreKind="retrieval_relevance",
                                modelId="fts5_local",
                                sourcePath=row["title"] or row["source_id"],
                                title=row["title"],
                                level=3,
                                **(
                                    {"reportId": row["original_source_id"]}
                                    if row["source_type"] == "report"
                                    else {}
                                ),
                            )
                        )
                        if len(hits) == 20:
                            break
                finally:
                    if cursor is not None:
                        cursor.close()
            finally:
                for name, value in settings.items():
                    db.execute(f"PRAGMA {name}={int(value)}")
        data = self.bounded_items("hits", hits, mode="fts5_fallback", capacityFallback=True)
        refs, retained = set(), set()
        for hit in data["hits"]:
            own, keep = lineage[hit["resourceId"]]
            refs.update(own)
            retained.update(keep)
        self.service.track_sources(context.state, refs, retained)
        await context.checkpoint()
        self.service.verify_sources(context.state, refs)
        data["sourceArchived"] = any(hit["sourceArchived"] for hit in data["hits"])
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            tuple(dict(resourceId=hit["resourceId"]) for hit in data["hits"]),
            data["sourceArchived"],
            tuple(sorted(retained)),
        )

    async def _search_tree(self, context, query, tree, policy, index):
        state = context.state
        notepad = ConversationalNotepad(clock=self.service.clock)
        session = self.service.live_session(context.owner_user_id, context.session_id)
        try:
            pages = json.loads(session["notepad_json"]).get("pages", [])
            notepad._pages = [NotepadPage(**page) for page in pages[: notepad.max_size]]
        except (ValueError, TypeError, KeyError):
            notepad._pages = []
        notepad.reauthorize(tree, policy)
        # Any content sent to the decision provider carries full source lineage.
        refs = {ref for node in tree.nodes if node.level for ref in node.source_ids}
        excerpts = {
            ref
            for node in tree.nodes
            if node.retention_class == "source_excerpt"
            for ref in node.source_ids
        }
        retained = refs - excerpts
        self.service.track_sources(state, refs, retained)
        self.service.verify_sources(state, refs)
        engine = DecisionRAGEngine(
            tree,
            self.metered_client(context),
            index=index,
            policy=policy,
            notepad=notepad,
            circuit_breaker=self.service.circuit_breaker,
        )
        async with engine:
            result = await engine.retrieve(query, cancel_event=context.cancel_event)
        await context.checkpoint()
        self.service.verify_sources(state, refs)
        notepad.reauthorize(tree, policy)
        safe_pages = [page for page in notepad.pages if page.source_key not in retained]
        self.service.kb_store.update_session_notepad(
            context.owner_user_id,
            context.session_id,
            {"pages": [asdict(page) for page in safe_pages]},
            source_ids=tuple(page.source_key for page in safe_pages),
            now=self.service.clock(),
        )
        hits = [self._retrieval_hit(hit, tree, result.mode) for hit in result.hits]
        data = self.bounded_items("hits", hits, mode=result.mode)
        selected = {hit["resourceId"] for hit in data["hits"]}
        hit_nodes = [hit.node for hit in result.hits if hit.node_id in selected]
        hit_refs = {ref for node in hit_nodes for ref in node.source_ids}
        hit_excerpts = {
            ref
            for node in hit_nodes
            if node.retention_class == "source_excerpt"
            for ref in node.source_ids
        }
        archived = any(node.metadata.get("sourceArchived") for node in hit_nodes)
        data["sourceArchived"] = archived
        return SkillOutput(
            data,
            tuple(sorted(hit_refs)),
            tuple(dict(resourceId=node.node_id) for node in hit_nodes),
            archived,
            tuple(sorted(hit_refs - hit_excerpts)),
        )

    @staticmethod
    def reference_arguments(tool, arguments, references):
        arguments = dict(arguments)
        reports = [chip for chip in references if chip["kind"] in {"report", "section"}]
        if (
            tool in {"decompose_report", "report_section_reader"}
            and reports
            and not any(key in arguments for key in ("reportId", "resourceId"))
        ):
            chip = reports[0]
            if tool == "report_section_reader":
                arguments.update(resourceId=chip["reportId"])
                arguments.update(
                    {"jsonPointer": chip["jsonPointer"]}
                    if "jsonPointer" in chip
                    else {"sectionId": chip["nodeId"]}
                )
            else:
                arguments.update(
                    resourceId=chip["reportId"] if "jsonPointer" in chip else chip["nodeId"],
                    reportVersion=chip["reportVersion"],
                )
                if "jsonPointer" in chip:
                    arguments["jsonPointer"] = chip["jsonPointer"]
        elif tool == "compare_reports" and not any(
            key in arguments for key in ("reportIds", "resourceIds")
        ):
            arguments["reportIds"] = list(dict.fromkeys(chip["reportId"] for chip in reports))
        elif tool == "note_lookup" and "noteId" not in arguments:
            notes = [chip for chip in references if chip["kind"] == "note"]
            if notes:
                arguments["noteId"] = notes[0]["noteId"]
        return arguments

    def _reference_report(self, context, chip):
        return self.service.references.report(
            context.owner_user_id,
            report_id=chip["reportId"],
            version=chip["reportVersion"],
            json_pointer=chip.get("jsonPointer"),
            node_id=chip["nodeId"] if "jsonPointer" not in chip else None,
            context=context,
        )

    @staticmethod
    def _page_arguments(offset, limit):
        if (
            type(offset) is not int
            or not 0 <= offset <= 1_000_000
            or type(limit) is not int
            or not 1 <= limit <= 50
        ):
            raise fail("invalid_request")

    def _report_sections(self, context, resolved, *, selected=False):
        rows = resolved["nodes"]
        if selected:
            wanted = {row["id"] for row in resolved["selected"]}
            for row in rows:
                if row["parent_id"] in wanted:
                    wanted.add(row["id"])
            rows = [row for row in rows if row["id"] in wanted]
        sections, refs = [], set()
        with self.service.kb_store.connection(context.owner_user_id) as db:
            for row in rows:
                row = db.execute(
                    "SELECT * FROM kb_nodes WHERE node_id=? AND source_id=?",
                    (row["node_id"], resolved["source"]["source_key"]),
                ).fetchone()
                if row is None:
                    continue
                try:
                    own_refs, _ = self.authorize_node(context, db, row)
                except AgentRuntimeError:
                    continue
                refs.update(own_refs)
                node = resolved["metadata"].get(row["node_id"])
                sections.append(
                    dict(
                        nodeId=row["node_id"],
                        level=row["level"],
                        kind=row["kind"],
                        title=row["title"][:500],
                        jsonPointer=node.source_path if node else None,
                        excerpt=row["body"],
                        reportId=resolved["report"]["report_id"],
                    )
                )
        self.service.track_sources(context.state, refs)
        self.service.verify_sources(context.state, refs)
        return sections, refs

    async def decompose_report(
        self,
        context,
        reportId=None,
        resourceId=None,
        reportVersion=None,
        jsonPointer=None,
        offset=0,
        limit=50,
    ):
        if not self.settings(context)["use_reports"]:
            raise SkillNotAllowedError()
        self._page_arguments(offset, limit)
        await context.checkpoint()
        resolved = self.service.references.report(
            context.owner_user_id,
            report_id=reportId,
            resource_id=resourceId,
            version=reportVersion,
            json_pointer=jsonPointer,
            context=context,
        )
        sections, refs = self._report_sections(context, resolved, selected=True)
        data = self.bounded_items(
            "sections",
            sections,
            offset=offset,
            limit=limit,
            reportId=resolved["report"]["report_id"],
            title=resolved["nodes"][0]["title"][:500],
        )
        data["hasMore"] = data["nextOffset"] is not None
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            tuple(dict(resourceId=item["nodeId"]) for item in data["sections"]),
        )

    async def compare_reports(
        self, context, reportIds=None, resourceIds=None, focus="", offset=0, limit=50
    ):
        if not self.settings(context)["use_reports"]:
            raise SkillNotAllowedError()
        self._page_arguments(offset, limit)
        clean_string(focus, 2000, empty=True)
        if reportIds is not None and resourceIds is not None:
            raise fail("invalid_request")
        identities = reportIds if reportIds is not None else resourceIds
        if (
            type(identities) is not list
            or not 2 <= len(identities) <= 5
            or any(not isinstance(x, str) for x in identities)
            or len(set(identities)) != len(identities)
        ):
            raise fail("invalid_request")
        await context.checkpoint()
        reports, comparisons, refs, themes = [], [], set(), []
        for identity in identities:
            resolved = self.service.references.report(
                context.owner_user_id,
                context=context,
                **({"report_id": identity} if reportIds is not None else {"resource_id": identity}),
            )
            report_id = resolved["report"]["report_id"]
            if any(item["reportId"] == report_id for item in reports):
                raise fail("invalid_request")
            chips = [chip for chip in context.state.references if chip.get("reportId") == report_id]
            if chips:
                sections, own_refs, seen = [], set(), set()
                for chip in chips:
                    selected, selected_refs = self._report_sections(
                        context, self._reference_report(context, chip), selected=True
                    )
                    own_refs.update(selected_refs)
                    for item in selected:
                        if item["nodeId"] not in seen:
                            sections.append(item)
                            seen.add(item["nodeId"])
            else:
                sections, own_refs = self._report_sections(context, resolved)
            refs.update(own_refs)
            reports.append(
                dict(
                    reportId=report_id,
                    title=resolved["nodes"][0]["title"][:500],
                    reportVersion=resolved["report"]["report_version"],
                )
            )
            comparisons.extend(sections)
            themes.append(
                {item["title"][:80] for item in sections if item["level"] == 2 and item["title"]}
            )
        shared = set.intersection(*themes)
        data = self.bounded_items(
            "comparisons",
            comparisons,
            offset=offset,
            limit=limit,
            reports=reports,
            focus=focus,
            sharedThemes=sorted(shared)[:5],
            uniqueThemes=[
                dict(
                    reportId=report["reportId"],
                    themes=sorted(
                        own
                        - set.union(*(other for index, other in enumerate(themes) if index != i))
                    )[:5],
                )
                for i, (report, own) in enumerate(zip(reports, themes, strict=True))
            ],
        )
        data["hasMore"] = data["nextOffset"] is not None
        self.service.verify_sources(context.state, refs)
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            tuple(dict(resourceId=item["nodeId"]) for item in data["comparisons"]),
        )

    def _retrieval_hit(self, hit, tree, mode):
        score = next(
            (
                value
                for value in (hit.choice_probability, hit.binary_score, hit.bm25_score)
                if value is not None
            ),
            None,
        )
        try:
            score = float(score) if score is not None and math.isfinite(float(score)) else None
            if score is not None and hit.choice_probability is None and hit.binary_score is None:
                score = round(score, 6)
        except (ValueError, TypeError, OverflowError):
            score = None
        model = "fts5_local" if mode == "fts5_fallback" else None
        if mode == "decision_rag":
            client = self.service.systemone_client
            for obj in (client, getattr(client, "config", None)):
                for key in ("model", "noul_model", "choice_model"):
                    candidate = getattr(obj, key, None)
                    if isinstance(candidate, str) and 0 < len(candidate) <= 200:
                        model = candidate
                        break
                if model:
                    break
        titles, node, seen = [], hit.node, set()
        while node is not None and node.level > 0 and node.node_id not in seen:
            seen.add(node.node_id)
            if node.title:
                titles.append(node.title)
            node = tree.by_id.get(node.parent_id)
        return dict(
            resourceId=hit.node_id,
            text=hit.node.body,
            sourceId=hit.source_key,
            sourceArchived=bool(hit.node.metadata.get("sourceArchived")),
            score=score,
            scoreKind="retrieval_relevance",
            modelId=model,
            sourcePath=hit.node.metadata.get("sourcePath")
            or " > ".join(reversed(titles))
            or hit.source_key,
            title=hit.node.title,
            level=hit.node.level,
            **{
                key: hit.node.metadata[key]
                for key in ("reportId", "sectionId", "jsonPointer")
                if key in hit.node.metadata
            },
        )

    async def report_section_reader(
        self, context, resourceId, sectionId=None, jsonPointer=None, offset=0, limit=50
    ):
        if not self.settings(context)["use_reports"]:
            raise SkillNotAllowedError()
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
            raise fail("invalid_request")
        kb, owner = self.service.kb_store, context.owner_user_id
        sections, provenance = [], {}
        selected = None
        if jsonPointer is not None:
            resolved = self.service.references.report(
                owner,
                resource_id=resourceId,
                json_pointer=jsonPointer,
                node_id=sectionId,
                context=context,
            )
            selected = {row["id"] for row in resolved["selected"]}
            for row in resolved["nodes"]:
                if row["parent_id"] in selected:
                    selected.add(row["id"])
        with kb.connection(owner) as db:
            source = db.execute(
                "SELECT * FROM kb_sources WHERE source_type='report' AND (source_key=? OR source_id=?)",
                (resourceId, resourceId),
            ).fetchone()
            if source is None:
                raise fail("not_found")
            _, source_archived = self.service.journal.verify_sources(
                owner, (source["source_key"],), excerpt=False, session_id=context.session_id, db=db
            )
            # Section chips resolve to routing nodes; their paragraphs live below
            # them. Restrict recursion to this report and authorize every row.
            for row in db.execute(
                "WITH RECURSIVE section_nodes(id) AS ("
                "SELECT id FROM kb_nodes WHERE source_id=? AND (? IS NULL OR node_id=?) "
                "UNION SELECT n.id FROM kb_nodes n JOIN section_nodes p ON n.parent_id=p.id WHERE n.source_id=?"
                ") SELECT n.* FROM kb_nodes n JOIN section_nodes s ON n.id=s.id ORDER BY n.id",
                (source["source_key"], sectionId, sectionId, source["source_key"]),
            ):
                if selected is not None and row["id"] not in selected:
                    continue
                if not row["body"]:
                    continue
                try:
                    refs, archived = self.authorize_node(context, db, row)
                except AgentRuntimeError:
                    continue
                sections.append(
                    dict(
                        resourceId=row["node_id"],
                        text=row["body"],
                        retentionClass=row["retention_class"],
                        sourceArchived=archived,
                    )
                )
                provenance[row["node_id"]] = refs
        data = self.bounded_items(
            "sections", sections, offset=offset, limit=limit, sourceArchived=source_archived
        )
        refs, excerpts = set(), set()
        for section in data["sections"]:
            own = provenance[section["resourceId"]]
            refs.update(own)
            if section["retentionClass"] == "source_excerpt":
                excerpts.update(own)
        archived = source_archived or any(section["sourceArchived"] for section in data["sections"])
        data["sourceArchived"] = archived
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            source_archived=archived,
            retained_source_ids=tuple(sorted(refs - excerpts)),
        )

    async def note_lookup(self, context, query="", noteId=None):
        if not self.settings(context)["use_notes"] or not isinstance(query, str):
            raise SkillNotAllowedError()
        notes, provenance = [], {}
        with self.service.kb_store.connection(context.owner_user_id) as db:
            for note in db.execute(
                "SELECT * FROM highlight_notes WHERE deleted_at IS NULL AND (? IS NULL OR note_id=?) ORDER BY updated_at DESC",
                (noteId, noteId),
            ).fetchall():
                text, highlight, refs, excerpts, archived = "", "", set(), set(), False
                for row in db.execute(
                    "SELECT * FROM kb_nodes WHERE (note_id=? OR node_id IN (?,?)) AND kind!='notes_wire_metadata'",
                    (
                        note["note_id"],
                        f"note:{note['note_id']}:note",
                        f"note:{note['note_id']}:highlight",
                    ),
                ):
                    try:
                        own, old = self.authorize_node(context, db, row)
                    except AgentRuntimeError:
                        continue
                    if row["retention_class"] == "user_note":
                        text = row["body"]
                    elif row["retention_class"] == "source_excerpt":
                        highlight = row["body"]
                        excerpts.update(own)
                    refs.update(own)
                    archived |= old
                if not refs or query.casefold() not in (text + highlight).casefold():
                    continue
                notes.append(
                    dict(
                        noteId=note["note_id"],
                        note_markdown=text,
                        highlight_text=highlight,
                        sourceArchived=archived,
                    )
                )
                provenance[note["note_id"]] = refs, excerpts
        data = self.bounded_items("notes", notes)
        refs, excerpts = set(), set()
        for note in data["notes"]:
            own, raw = provenance[note["noteId"]]
            refs.update(own)
            excerpts.update(raw)
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            source_archived=any(note["sourceArchived"] for note in data["notes"]),
            retained_source_ids=tuple(sorted(refs - excerpts)),
        )

    async def public_daily_search(self, context, query):
        if not self.settings(context)["use_public_daily"] or not isinstance(query, str):
            raise SkillNotAllowedError()
        provider = self.service.public_daily_provider
        results, provenance = [], []
        if provider is not None:
            rows = provider(query)
            if inspect.isawaitable(rows):
                rows = await rows
            for row in rows[:20]:
                refs, archived = self.service.journal.verify_sources(
                    context.owner_user_id, row.get("source_ids", ()), session_id=context.session_id
                )
                results.append(dict(text=str(row.get("text", "")), url=public_url(row["url"])))
                provenance.append((refs, set(refs), archived))
        else:
            with self.service.kb_store.connection(context.owner_user_id) as db:
                rows = db.execute(
                    "SELECT n.* FROM kb_nodes n JOIN kb_sources s ON n.source_id=s.source_key WHERE s.source_type='public_daily' AND n.body LIKE ? LIMIT 20",
                    ("%" + query + "%",),
                ).fetchall()
                for row in rows:
                    try:
                        refs, archived = self.authorize_node(context, db, row)
                    except AgentRuntimeError:
                        continue
                    source = db.execute(
                        "SELECT title FROM kb_sources WHERE source_key=?", (row["source_id"],)
                    ).fetchone()
                    results.append(dict(text=row["body"], url=public_url(source[0])))
                    provenance.append(
                        (
                            set(refs),
                            set(refs) if row["retention_class"] == "source_excerpt" else set(),
                            archived,
                        )
                    )
        data = self.bounded_items("results", results)
        refs, excerpts = set(), set()
        archived = False
        for own, raw, old in provenance[: len(data["results"])]:
            refs.update(own)
            excerpts.update(raw)
            archived |= old
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            tuple(dict(url=row["url"]) for row in data["results"]),
            archived,
            tuple(sorted(refs - excerpts)),
        )

    async def research_query_draft(self, context, query, days, studyId=None, projectId=None):
        if studyId is not None and projectId is not None and studyId != projectId:
            raise fail("invalid_request")
        project = projectId if projectId is not None else studyId
        if project is None:
            project = self.service.live_session(context.owner_user_id, context.session_id)[
                "study_id"
            ]
        if project is None:
            return SkillOutput(
                dict(
                    status="project_required",
                    code="project_required",
                    requiresProjectSelection=True,
                    message="独立会话发起 @研究查询 时必须显式选择目标项目，不会静默归属到任意项目。",
                    query=query.strip() if isinstance(query, str) else "",
                    days=days if type(days) is int and days in {7, 30, 90, 180, 365} else 30,
                )
            )
        if not isinstance(project, str):
            raise fail("invalid_request")
        self.service.project_settings(context.owner_user_id, project)
        if (
            not isinstance(query, str)
            or not 2 <= len(query.strip()) <= 120
            or type(days) is not int
            or days not in {7, 30, 90, 180, 365}
        ):
            raise fail("invalid_request")
        arguments = dict(projectId=project, query=query.strip(), days=days)
        creator = self.service.research_draft_creator
        if creator is not None:
            kwargs = dict(
                user={
                    "user_id": context.owner_user_id,
                    "authz_version": context.state.authz_version,
                },
                session_id=context.session_id,
                project_id=project,
                query=query.strip(),
                days=days,
                turn_id=context.turn_id,
            )
            parameters = inspect.signature(creator).parameters
            if "call_id" in parameters or any(p.kind == p.VAR_KEYWORD for p in parameters.values()):
                kwargs["call_id"] = context.call_id
            card = creator(**kwargs)
            if inspect.isawaitable(card):
                card = await card
            context.call_id = card["callId"]
        else:
            # Track 2 canonical JSON intentionally does not escape U+2028/U+2029.
            def canonical(value):
                return json.dumps(
                    value,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )

            result = dict(
                status="pending_confirmation",
                draftVersion=1,
                authzVersion=context.state.authz_version,
                argumentsDigest=hashlib.sha256(canonical(arguments).encode()).hexdigest(),
                confirmationNonce=secrets.token_hex(16),
                confirmationExpiresAt=self.service.clock() + 900,
                researchIdempotencyKey=f"agent-research:{context.call_id}:v1",
            )
            signed = dict(
                callId=context.call_id,
                ownerUserId=context.owner_user_id,
                sessionId=context.session_id,
                **arguments,
                **{
                    key: result[key]
                    for key in (
                        "argumentsDigest",
                        "draftVersion",
                        "authzVersion",
                        "confirmationNonce",
                        "confirmationExpiresAt",
                    )
                },
            )
            result["confirmationHash"] = hashlib.sha256(canonical(signed).encode()).hexdigest()
            with self.service.kb_store.transaction(context.owner_user_id) as db:
                self.service.check_side_effects(context.state)
                db.execute(
                    "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,input_json,output_json,created_at) VALUES(?,?,'research_query',?,?,?)",
                    (
                        context.call_id,
                        context.turn_id,
                        canonical(arguments),
                        canonical(result),
                        self.service.clock(),
                    ),
                )
                db.execute(
                    "UPDATE agent_sessions SET last_active_at=? WHERE session_id=?",
                    (self.service.clock(), context.session_id),
                )
                self.service.kb_store._bump(db)
            card = dict(callId=context.call_id, **arguments, **result)
        with self.service.kb_store.connection(context.owner_user_id) as db:
            if not db.execute(
                "SELECT 1 FROM agent_tool_calls WHERE call_id=? AND turn_id=? AND tool_name='research_query'",
                (context.call_id, context.turn_id),
            ).fetchone():
                raise fail("tool_failed")
        return SkillOutput(
            {
                key: card[key]
                for key in (
                    "callId",
                    "projectId",
                    "query",
                    "days",
                    "argumentsDigest",
                    "confirmationHash",
                    "confirmationExpiresAt",
                    "researchIdempotencyKey",
                    "status",
                )
            }
        )


class AgentRuntimeService:
    max_terminal_states = 128

    def __init__(
        self,
        *,
        control_store,
        kb_store,
        research_store=None,
        systemone_client=None,
        answer_generator=None,
        memory_config=None,
        memory_client=None,
        legacy_memory_proposals=False,
        skill_registry=None,
        auth_config=None,
        clock=time,
        heartbeat_seconds=15.0,
        disconnect_grace_seconds=15.0,
        research_draft_creator=None,
        tree_cache=None,
        revocation_recorder=None,
    ):
        self.control_store, self.kb_store, self.research_store = (
            control_store,
            kb_store,
            research_store,
        )
        self.systemone_client, self.answer_generator, self.auth_config = (
            systemone_client,
            answer_generator,
            auth_config,
        )
        self.research_draft_creator = research_draft_creator
        from .memory_extraction import MemoryExtractionConfig

        self.memory_config = memory_config or MemoryExtractionConfig()
        self.memory_client = memory_client
        self.legacy_memory_proposals = legacy_memory_proposals
        self.clock, self.states = clock, {}
        self.public_daily_provider = None
        self.circuit_breaker = CircuitBreaker(clock=clock)
        self.ledger = AgentLedgerManager(control_store, kb_store, clock=clock)
        self.journal = EventJournal(kb_store, clock=clock, control_store=control_store)
        self.streams = StreamCoordinator(
            self,
            heartbeat_seconds=heartbeat_seconds,
            disconnect_grace_seconds=disconnect_grace_seconds,
        )
        self.references = ReferenceResolver(self)
        self.tree_cache = tree_cache if tree_cache is not None else KBTreeCache()
        self.sessions = SessionService(self, revocation_recorder=revocation_recorder)
        self.skills = SkillRuntime(self, skill_registry)
        self._closed = False

    def session(self, owner, session_id, *, allow_pending_cleanup=True):
        # The router uses this owner lookup before DELETE. An unfinished deletion
        # must pass that preflight; every content/execution consumer uses live_session.
        with self.kb_store.connection(owner) as db:
            row = db.execute(
                "SELECT * FROM agent_sessions WHERE session_id=? AND (deleted_at IS NULL OR (? AND EXISTS (SELECT 1 FROM note_sync_cursors WHERE source_app=?)))",
                (session_id, allow_pending_cleanup, "@session-v1:delete:" + session_id),
            ).fetchone()
        if row is None:
            raise fail("not_found")
        return dict(row)

    def live_session(self, owner, session_id):
        return self.session(owner, session_id, allow_pending_cleanup=False)

    def project_settings(self, owner, study_id):
        with self.control_store.connection() as db:
            if not db.execute(
                "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                (study_id, owner),
            ).fetchone():
                raise fail("not_found")
        settings = self.control_store.get_project_settings(owner, study_id)
        return {
            key: bool(settings[key]) if settings else value
            for key, value in DEFAULT_SETTINGS.items()
        }

    def authorize_state(self, state, *, auth_session_hash=None, write=True):
        return self.ledger.authorize(
            state.owner_user_id,
            state.authz_version,
            write=write,
            auth_session_hash=auth_session_hash or state.auth_session_hash,
        )

    def check_side_effects(self, state):
        self.authorize_state(state, write=True)
        with self.kb_store.connection(state.owner_user_id) as db:
            private = db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
            ).fetchone()
            meta = self.journal.metadata(db, state.turn_id)
        state.cancelled |= bool(meta.get("cancelRequested"))
        if private is None or private[0] in TERMINAL_STATES:
            state.terminal = True
            state.cancelled = private is None or private[0] == "cancelled"
            state.allow_new_side_effects = False
        if state.terminal or state.cancelled or state.cancel_event.is_set():
            raise asyncio.CancelledError
        self.streams.refresh_execution_connection(state)
        if not state.allow_new_side_effects:
            raise fail("stream_conflict")

    async def wait_connected(self, state):
        # Storage/replay checks below are synchronous, as are many local skills.
        # Let the SSE task renew its fenced lease before the next checked step.
        # Yield before authorization, never across a private/control transaction.
        await asyncio.sleep(0)
        self.streams.refresh_execution_connection(state)
        while not state.allow_new_side_effects:
            if state.terminal or state.cancelled or state.cancel_event.is_set():
                raise asyncio.CancelledError
            self.authorize_state(state, write=True)
            await self.reconcile_disconnect_deadline(state.turn_id)
            self.streams.refresh_execution_connection(state)
            try:
                await asyncio.wait_for(state.connected.wait(), timeout=self.streams.tick)
            except TimeoutError:
                pass
        self.check_side_effects(state)

    @staticmethod
    def track_sources(state, source_ids, retained_source_ids=()):
        state.source_ids.update(source_ids)
        state.excerpt_source_ids.update(set(source_ids) - set(retained_source_ids))
        state.retained_source_ids.update(retained_source_ids)
        state.retained_source_ids.difference_update(state.excerpt_source_ids)

    def verify_sources(self, state, source_ids, *, excerpt=True, retained_source_ids=None, db=None):
        self.authorize_state(state, write=True)
        self.live_session(state.owner_user_id, state.session_id)
        return self.journal.verify_sources(
            state.owner_user_id,
            source_ids,
            excerpt=excerpt,
            retained_source_ids=state.retained_source_ids
            if retained_source_ids is None
            else retained_source_ids,
            session_id=state.session_id,
            db=db,
        )

    def finalize_completed_turn(self, owner, turn_id):
        with self.kb_store.connection(owner) as db:
            meta = self.journal.metadata(db, turn_id)
            private = db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (turn_id,)
            ).fetchone()
        if private is None or private[0] not in TERMINAL_STATES:
            raise fail("idempotency_conflict")
        settlement = self.ledger.settle_turn_if_reconciled(
            turn_id,
            error_code=meta.get("errorCode"),
            finalize_optional=True,
            provably_unsent=getattr(self.states.get(turn_id), "memory_unsent_calls", ()),
        )
        if meta.get("completionPending"):
            with self.kb_store.transaction(owner) as db:
                # A competing recovery may already have appended the terminal.
                current = self.journal.metadata(db, turn_id)
                if current.get("completionPending"):
                    self.journal.append(
                        owner,
                        turn_id,
                        "turn.completed",
                        dict(status=private[0], settlementState=settlement["settlement_state"]),
                    )
        return settlement

    def state(self, owner, turn_id):
        ledger = self.ledger.turn(turn_id, owner_user_id=owner)
        session = self.live_session(owner, ledger["session_id"])
        if session["archived_at"] is not None:
            raise fail("stream_resume_unavailable")
        with self.kb_store.connection(owner) as db:
            turn = db.execute("SELECT * FROM agent_turns WHERE turn_id=?", (turn_id,)).fetchone()
            meta = self.journal.metadata(db, turn_id)
        if turn is None:
            raise fail("not_found")
        if ledger["state"] == "released" and turn["state"] not in TERMINAL_STATES:
            self.journal.append(
                owner,
                turn_id,
                "turn.completed",
                dict(status="cancelled", settlementState="settled"),
            )
            with self.kb_store.connection(owner) as db:
                turn = db.execute(
                    "SELECT * FROM agent_turns WHERE turn_id=?", (turn_id,)
                ).fetchone()
        if turn["state"] in TERMINAL_STATES and (
            ledger["state"] in {"reserved", "running"} or meta.get("completionPending")
        ):
            self.finalize_completed_turn(owner, turn_id)
        state = self.states.get(turn_id)
        if state is None:
            state = TurnRuntimeState(turn_id, owner, ledger["session_id"], ledger["authz_version"])
            state.terminal = turn["state"] in TERMINAL_STATES
            state.cancelled = turn["state"] == "cancelled" or bool(meta.get("cancelRequested"))
            state.fence = meta.get("fence", 0)
            state.disconnect_deadline = meta.get("disconnectDeadline")
            self.states[turn_id] = state
            if meta.get("answerPersisted") and not state.terminal:
                with self.kb_store.connection(owner) as db:
                    message = db.execute(
                        "SELECT source_refs_json FROM agent_messages WHERE message_id=?",
                        (f"{turn_id}:assistant",),
                    ).fetchone()
                    state.source_ids.update(json.loads(message[0]))
                self._complete_answer(state)
        elif turn["state"] in TERMINAL_STATES:
            state.terminal = True
            state.cancelled = turn["state"] == "cancelled"
            state.allow_new_side_effects = False
        self.prune_states()
        return state

    def prune_states(self):
        # Active executions and responses keep their exact state objects. Idle
        # terminal turns can always be reconstructed from their durable journal.
        terminal = [
            identity
            for identity, state in self.states.items()
            if state.terminal
            and state.connection_id is None
            and (state.task is None or state.task.done())
        ]
        for identity in terminal[: -self.max_terminal_states]:
            self.states.pop(identity, None)

    async def turn_status(self, owner, turn_id):
        row = self.ledger.turn(turn_id, owner_user_id=owner)
        self.live_session(owner, row["session_id"])
        with self.kb_store.connection(owner) as db:
            private = db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (turn_id,)
            ).fetchone()
        if private is not None:
            self.state(owner, turn_id)
            await self.reconcile_disconnect_deadline(turn_id)
            with self.kb_store.connection(owner) as db:
                private = db.execute(
                    "SELECT state FROM agent_turns WHERE turn_id=?", (turn_id,)
                ).fetchone()
        row = self.ledger.turn(turn_id, owner_user_id=owner)
        status = (
            private[0]
            if private is not None
            else ("cancelled" if row["state"] == "released" else row["state"])
        )
        return dict(
            turnId=turn_id,
            sessionId=row["session_id"],
            state=status,
            settlementState="settled" if row["state"] in {"settled", "released"} else "pending",
        )

    def start_turn(self, state):
        if self._closed:
            raise fail("internal_error")
        with self.kb_store.connection(state.owner_user_id) as db:
            private = db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
            ).fetchone()
        ledger = self.ledger.turn(state.turn_id)
        if private[0] != "prepared" or ledger["state"] != "reserved" or ledger["started"]:
            return  # Another worker owns execution. This connection only tails SQLite.
        if state.task is None and not state.terminal:
            state.task = asyncio.create_task(self._execute(state))

    async def _monitor(self, state):
        while not state.terminal:
            try:
                self.authorize_state(state, write=True)
            except AgentRuntimeError:
                state.revoked_event.set()
                await self.cancel_turn(state.turn_id)
                return
            with self.kb_store.connection(state.owner_user_id) as db:
                private = db.execute(
                    "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
                ).fetchone()
                meta = self.journal.metadata(db, state.turn_id)
            if (
                meta.get("cancelRequested")
                and private is not None
                and private[0] not in TERMINAL_STATES
            ):
                await self.cancel_turn(state.turn_id)
                return
            if private is None or private[0] in TERMINAL_STATES:
                state.terminal = True
                state.cancelled = (
                    private is None
                    or private[0] == "cancelled"
                    or bool(meta.get("cancelRequested"))
                )
                state.allow_new_side_effects = False
                state.cancel_event.set()
                state.thread_cancel_event.set()
                if state.task is not None and not state.task.done():
                    state.task.cancel()
                return
            self.streams.refresh_execution_connection(state)
            await self.reconcile_disconnect_deadline(state.turn_id)
            await asyncio.sleep(self.streams.tick)

    async def emit(self, state, event_type, payload, *, source_ids=(), retained_source_ids=None):
        await self.wait_connected(state)
        async with state.lock:
            self.check_side_effects(state)
            retained = (
                state.retained_source_ids if retained_source_ids is None else retained_source_ids
            )
            # Revalidate all evidence even when emitting a non-content progress event.
            self.verify_sources(state, state.source_ids)
            refs, archived = self.verify_sources(state, source_ids, retained_source_ids=retained)
            if event_type in CONTENT_EVENTS and refs:
                payload = dict(payload, sourceArchived=archived)
            self.journal.append(
                state.owner_user_id,
                state.turn_id,
                event_type,
                payload,
                source_ids=refs,
                retained_source_ids=set(retained) & refs,
            )
            state.changed.set()

    async def _execute(self, state):
        try:
            if self.memory_config.enabled and not self.legacy_memory_proposals:
                from ..agent_storage.memory_records import migrate_proposals

                migrate_proposals(self.kb_store, state.owner_user_id, now=self.clock())
            await self.wait_connected(state)
            self.check_side_effects(state)
            # The control writer lock serializes claim/cancel across service instances.
            with self.control_store.transaction() as control:
                ledger = control.execute(
                    "SELECT state,started FROM wb_agent_usage_ledger WHERE turn_id=?",
                    (state.turn_id,),
                ).fetchone()
                if ledger is None or ledger[0] != "reserved" or ledger[1]:
                    return
                self.ledger.authorize(
                    state.owner_user_id,
                    state.authz_version,
                    write=True,
                    auth_session_hash=state.auth_session_hash,
                    db=control,
                )
                with self.kb_store.transaction(state.owner_user_id) as db:
                    claimed = db.execute(
                        "UPDATE agent_turns SET state='running' WHERE turn_id=? AND state='prepared'",
                        (state.turn_id,),
                    ).rowcount
                    if not claimed:
                        return
                    meta = self.journal.metadata(db, state.turn_id)
                    control.execute(
                        "UPDATE wb_agent_usage_ledger SET state='running',started=1 WHERE turn_id=?",
                        (state.turn_id,),
                    )
            state.monitor = asyncio.create_task(self._monitor(state))
            await self.emit(
                state,
                "turn.started",
                dict(
                    sessionId=state.session_id,
                    messageId=f"{state.turn_id}:assistant",
                    reservationId=state.turn_id,
                ),
            )
            await self.emit(state, "thinking.delta", dict(phase="retrieving", status="started"))
            body = meta["request"]
            query = body["message"]
            # A declared replacement must not consume the identity it will erase.
            from .memory_policy import user_assertions

            replacements = user_assertions(query, refs=(), independent=not body.get("references"))
            state.memory_replacements = set()
            with self.kb_store.connection(state.owner_user_id) as db:
                for candidate in replacements.values():
                    if candidate.replace:
                        state.memory_replacements.update(
                            "memory:" + row[0]
                            for row in db.execute(
                                "SELECT memory_id FROM agent_memory_meta WHERE scope='global' AND slot_key=? AND condition_key=? AND manual_lock=0",
                                (candidate.slot, candidate.condition),
                            )
                        )
            tool = body.get("tool", "kb_decision_search")
            arguments = body.get("arguments", {"query": query})
            references = self.references.resolve(
                state.owner_user_id,
                body.get("references", []),
                context=SkillContext(self.skills, state),
                resolved=True,
            )
            state.references = references
            if "tool" not in body:
                for mention, name in (
                    ("@研究查询", "research_query"),
                    ("@拆解报告", "decompose_report"),
                    ("@跨报告对比", "compare_reports"),
                    ("@检索笔记", "note_lookup"),
                ):
                    if query.startswith(mention):
                        tool = name
                        tail = query.removeprefix(mention).strip()
                        arguments = (
                            {"query": tail, "days": 30}
                            if name == "research_query"
                            else {"query": tail}
                            if name == "note_lookup"
                            else {"focus": tail}
                            if name == "compare_reports"
                            else {}
                        )
                        break
            arguments = self.skills.reference_arguments(tool, arguments, references)
            if tool == "kb_decision_search":
                # Attached private references enter the same lineage fence as retrieved evidence.
                with self.kb_store.connection(state.owner_user_id) as db:
                    refs = set()
                    for chip in references:
                        if chip["kind"] in {"report", "section", "note"}:
                            if chip["kind"] == "note":
                                refs.add("note:" + chip["noteId"])
                            else:
                                for node_id in chip["nodeIds"]:
                                    row = db.execute(
                                        "SELECT * FROM kb_nodes WHERE node_id=?", (node_id,)
                                    ).fetchone()
                                    if row is None:
                                        raise fail("not_found")
                                    refs.update(
                                        self.skills.authorize_node(
                                            SkillContext(self.skills, state), db, row
                                        )[0]
                                    )
                    self.track_sources(state, refs)
                    self.verify_sources(state, refs, db=db)
            evidence = await self.skills.call(state, tool, arguments)
            await self.emit(state, "thinking.delta", dict(phase="retrieving", status="completed"))
            context = SkillContext(self.skills, state)
            if self.answer_generator is None:
                answer = deterministic_answer(evidence, tool)
            else:
                await context.checkpoint()
                self.verify_sources(state, state.source_ids)
                answer = self.answer_generator(context=context, query=query, evidence=evidence)
                if inspect.isawaitable(answer):
                    answer = await answer
            pieces, proposals, citations = [], [], []

            async def consume(value):
                if isinstance(value, str):
                    value = {"text": value}
                if type(value) is not dict or set(value) - {
                    "text",
                    "citations",
                    "memory_proposals",
                }:
                    raise fail("invalid_request")
                text = value.get("text", "")
                new_proposals = value.get("memory_proposals", [])
                new_citations = value.get("citations", [])
                if (
                    not isinstance(text, str)
                    or type(new_proposals) is not list
                    or any(not isinstance(body, str) for body in new_proposals)
                    or type(new_citations) is not list
                ):
                    raise fail("invalid_request")
                refs = tuple(state.source_ids)
                for payload in split_message_delta_chunks(
                    text,
                    turn_id=state.turn_id,
                    message_id=f"{state.turn_id}:assistant",
                    at=self.clock(),
                    payload_extra={"sourceArchived": False} if refs else None,
                ):
                    await self.emit(state, "message.delta", payload, source_ids=refs)
                pieces.append(text)
                proposals.extend(new_proposals)
                citations.extend(new_citations)

            if hasattr(answer, "__aiter__"):
                try:
                    async for piece in answer:
                        await consume(piece)
                finally:
                    close = getattr(answer, "aclose", None)
                    if close is not None:
                        await close()
            else:
                await consume(answer)
            for citation in citations:
                validated, refs = self.validate_citation(state, citation)
                await self.emit(
                    state,
                    "citation.attached",
                    dict(
                        messageId=f"{state.turn_id}:assistant", citationId=str(uuid4()), **validated
                    ),
                    source_ids=refs,
                )
            await self.wait_connected(state)
            async with state.lock:
                self.check_side_effects(state)
                self.verify_sources(state, state.source_ids)
                # Hold the authoritative auth transaction through private commits,
                # with no I/O/await inside. Revocation serializes at this boundary.
                with self.control_store.transaction() as control:
                    self.ledger.authorize(
                        state.owner_user_id,
                        state.authz_version,
                        write=True,
                        auth_session_hash=state.auth_session_hash,
                        db=control,
                    )
                    with self.kb_store.transaction(state.owner_user_id) as db:
                        self.check_side_effects(state)
                        refs, _ = self.journal.persist_refs(
                            state.owner_user_id,
                            db,
                            state.source_ids,
                            "message",
                            f"{state.turn_id}:assistant",
                            session_id=state.session_id,
                            retained_source_ids=state.retained_source_ids,
                        )
                        real_excerpts = {
                            ref
                            for ref in refs - state.retained_source_ids
                            if db.execute(
                                "SELECT 1 FROM kb_sources WHERE source_key=?", (ref,)
                            ).fetchone()
                        }
                        self.kb_store.append_message(
                            state.owner_user_id,
                            state.session_id,
                            "".join(pieces),
                            turn_id=state.turn_id,
                            message_id=f"{state.turn_id}:assistant",
                            source_ids=real_excerpts,
                            now=self.clock(),
                        )
                        db.execute(
                            "UPDATE agent_messages SET source_refs_json=? WHERE message_id=?",
                            (json_line(sorted(refs)), f"{state.turn_id}:assistant"),
                        )
                        self.journal.update_metadata(
                            state.owner_user_id,
                            state.turn_id,
                            retainedMessages={
                                f"{state.turn_id}:assistant": sorted(state.retained_source_ids)
                            },
                        )
                        if self.legacy_memory_proposals:
                            self._memories(state, proposals)
                        self.journal.update_metadata(
                            state.owner_user_id, state.turn_id, answerPersisted=True
                        )
            from .memory_extraction import extract

            candidates = await extract(
                self,
                state,
                query=query,
                answer="".join(pieces),
                evidence=evidence,
                cited={c["resourceId"] for c in citations if "resourceId" in c},
            )
            async with state.lock:
                if not state.terminal:
                    self._complete_answer(state, candidates)
        except asyncio.CancelledError:
            if not state.terminal:
                await self.cancel_turn(state.turn_id)
        except Exception as exc:
            code = exc.code if isinstance(exc, AgentRuntimeError) else "internal_error"
            if not state.terminal:
                if code in {"unauthenticated", "authz_stale", "forbidden"}:
                    await self.cancel_turn(state.turn_id)
                else:
                    async with state.lock:
                        await self._finish_locked(state, "failed", code)

    def _complete_answer(self, state, candidates=()):
        """The answer has its own commit. Optional writes cannot undo it."""
        from ..agent_storage.memory_records import commit_auto_candidates, erase_memory

        self.authorize_state(state)
        self.verify_sources(state, state.source_ids)

        def finish(batch):
            with self.control_store.transaction() as control:
                self.ledger.authorize(
                    state.owner_user_id,
                    state.authz_version,
                    write=True,
                    auth_session_hash=state.auth_session_hash,
                    db=control,
                )
                with self.kb_store.transaction(state.owner_user_id) as db:
                    self.verify_sources(state, state.source_ids, db=db)
                    db.execute(
                        "UPDATE agent_turns SET state='completed',completed_at=? WHERE turn_id=?",
                        (self.clock(), state.turn_id),
                    )
                    superseded = commit_auto_candidates(self, state, batch) if batch else ()
                    self._index_session(state)
                    self.journal.update_metadata(
                        state.owner_user_id, state.turn_id, errorCode=None, completionPending=True
                    )
                    # No further authorization reads after durable private denial facts.
                    for identity in superseded:
                        erase_memory(
                            self.kb_store, db, state.owner_user_id, identity, now=self.clock()
                        )

        try:
            if candidates:
                from ..agent_storage.optional_work import bounded_work

                with bounded_work(state.memory_deadline):
                    finish(candidates)
            else:
                finish(())
        except Exception:
            if not candidates:
                raise
            # Retry only the local completion transaction, never the model call.
            finish(())
        state.terminal, state.allow_new_side_effects = True, False
        self.finalize_completed_turn(state.owner_user_id, state.turn_id)
        state.changed.set()

    def validate_citation(self, state, citation):
        if (
            type(citation) is not dict
            or set(citation) - {"url", "resourceId"}
            or len(citation) != 1
        ):
            raise fail("invalid_request")
        if "url" in citation:
            return {"url": public_url(citation["url"])}, ()
        with self.kb_store.connection(state.owner_user_id) as db:
            row = db.execute(
                "SELECT * FROM kb_nodes WHERE node_id=?", (citation["resourceId"],)
            ).fetchone()
            if row is None:
                raise fail("not_found")
            try:
                refs, _ = self.skills.authorize_node(SkillContext(self.skills, state), db, row)
            except AgentRuntimeError:
                raise fail("not_found") from None
            retained = refs if row["retention_class"] != "source_excerpt" else ()
            self.track_sources(state, refs, retained)
        self.verify_sources(state, refs)
        return citation, tuple(refs)

    def _memories(self, state, proposals):
        if not isinstance(proposals, list):
            raise fail("invalid_request")
        for body in proposals:
            if not isinstance(body, str) or not body.strip() or len(body.encode()) > 40_000:
                raise fail("invalid_request")
            self.check_side_effects(state)
            owner, kb = state.owner_user_id, self.kb_store
            with kb.transaction(owner) as db:
                refs, _ = self.verify_sources(state, state.source_ids, db=db)
                self.journal.materialize_history_sources(owner, db, refs)
                # Derivative memories require FK-addressable identity provenance for
                # their existing confirmation API. Materialize only verified identities,
                # atomically with the derivative, never placeholders for missing rows.
                for ref in sorted(refs):
                    if db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (ref,)).fetchone():
                        continue
                    kind, _, identity = ref.partition(":")
                    if kind not in {"memory", "note"}:
                        raise fail("stream_resume_unavailable")
                    own = self.journal.source_closure(db, (ref,)) - {ref}
                    parents = [
                        key
                        for key in own
                        if db.execute(
                            "SELECT 1 FROM kb_sources WHERE source_key=?", (key,)
                        ).fetchone()
                    ]
                    kb.upsert_kb_source(
                        owner,
                        identity,
                        source_key=ref,
                        source_type=kind,
                        source_refs=parents,
                        now=self.clock(),
                    )
                session = self.live_session(owner, state.session_id)
                identity = kb.propose_memory(
                    owner,
                    state.session_id,
                    body,
                    source_ids=refs - state.retained_source_ids,
                    now=self.clock(),
                )
                self.journal.persist_refs(
                    owner,
                    db,
                    refs,
                    "memory",
                    identity,
                    session_id=state.session_id,
                    retained_source_ids=state.retained_source_ids,
                )
                db.execute(
                    "UPDATE agent_memories SET source_refs_json=? WHERE memory_id=?",
                    (json_line(sorted(refs)), identity),
                )
                # Retained evidence may be proposed, but must not be relabeled as
                # a new committed excerpt by the storage confirmation path.
                auto = (
                    session["memory_mode"] == "auto_commit_with_undo"
                    and session["consent_version"]
                    and not state.retained_source_ids
                )
                if auto:
                    memory = db.execute(
                        "SELECT * FROM agent_memories WHERE memory_id=?", (identity,)
                    ).fetchone()
                    kb._commit_memory(db, memory, self.clock(), session["consent_version"])
                self.journal.append(
                    owner,
                    state.turn_id,
                    "memory.updated" if auto else "memory.proposed",
                    dict(memoryId=identity, version=1, operation="created")
                    if auto
                    else dict(proposalId=identity, body=body),
                    source_ids=refs,
                    retained_source_ids=state.retained_source_ids,
                )

    def _index_session(self, state):
        owner = state.owner_user_id
        with self.kb_store.transaction(owner) as db:
            rows = db.execute(
                "SELECT * FROM agent_messages WHERE session_id=? ORDER BY created_at,message_id",
                (state.session_id,),
            ).fetchall()
            visible, refs, retained = [], set(), set()
            for row in rows:
                turn = db.execute(
                    "SELECT state FROM agent_turns WHERE turn_id=?", (row["turn_id"],)
                ).fetchone()
                if (
                    not row["body"]
                    or turn is None
                    or row["role"] not in {"user", "assistant"}
                    or (row["role"] == "assistant" and turn[0] != "completed")
                ):
                    continue
                try:
                    sources, kept = message_sources(self, owner, state.session_id, db, row)
                except AgentRuntimeError:
                    continue
                if sources & getattr(state, "memory_replacements", set()):
                    continue
                visible.append(row)
                refs.update(sources)
                refs.add(self.journal.history_ref(db, row))
                retained.update(kept)
            self.verify_sources(state, refs, retained_source_ids=retained)
            if retained or any(
                not ref.startswith("history:")
                and not db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (ref,)).fetchone()
                for ref in refs
            ):
                # Keep the authoritative messages; do not turn retained summaries or
                # identity-only evidence into ungraded derived excerpt nodes.
                return
            key = f"session:{state.session_id}"
            if (
                len(visible) != len(rows)
                and db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (key,)).fetchone()
            ):
                try:
                    # An existing derived source retains its old provenance. Do not
                    # overwrite or resurrect it after that lineage becomes unreadable.
                    self.verify_sources(state, (key,), db=db)
                except AgentRuntimeError:
                    return
            session = self.live_session(owner, state.session_id)
            tree = build_session_tree(
                dict(
                    session_id=state.session_id,
                    title=session["title"] if len(visible) == len(rows) else "",
                    messages=[
                        dict(body=row["body"], source_ids=json.loads(row["source_refs_json"]))
                        for row in visible
                    ],
                ),
                study_id=session["study_id"],
            )
            old = db.execute(
                "SELECT source_version FROM kb_sources WHERE source_key=?", (key,)
            ).fetchone()
            version = "history-" + str(int(old[0].removeprefix("history-")) + 1 if old else 1)
            self.journal.materialize_history_sources(owner, db, refs)
            self.kb_store.upsert_kb_source(
                owner,
                state.session_id,
                source_key=key,
                source_type="session",
                source_version=version,
                expected_source_version=old[0] if old else None,
                study_id=session["study_id"],
                source_refs=refs,
                now=self.clock(),
            )
            db.execute(
                "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,output_json,created_at) "
                "VALUES(?,?,'_history_index',?,?) ON CONFLICT(call_id) DO UPDATE SET "
                "turn_id=excluded.turn_id,output_json=excluded.output_json",
                (
                    f"{state.session_id}:history-index",
                    state.turn_id,
                    json_line(dict(version=version, sources=sorted(refs))),
                    self.clock(),
                ),
            )
            old_nodes = [
                row[0]
                for row in db.execute("SELECT node_id FROM kb_nodes WHERE source_id=?", (key,))
            ]
            if old_nodes:
                self.kb_store._delete_nodes(db, old_nodes)
            for node in tree.nodes:
                if node.level == 0:
                    continue
                self.kb_store.upsert_kb_node(
                    owner,
                    node.node_id,
                    key,
                    source_version=version,
                    source_refs=refs,
                    level=node.level,
                    kind=node.node_kind,
                    retention_class="source_excerpt",
                    title=node.title,
                    body=node.body,
                    study_id=session["study_id"],
                    session_id=state.session_id,
                    parent_node_id=node.parent_id if node.level > 1 else None,
                    now=self.clock(),
                )

    async def reconcile_disconnect_deadline(self, turn_id):
        return await self.streams.reconcile_disconnect_deadline(turn_id)

    async def cancel_turn(self, turn_id, *, authorize=None):
        state = self.states.get(turn_id)
        if state is None:
            row = self.ledger.turn(turn_id)
            state = self.state(row["owner_user_id"], turn_id)
        async with state.lock:
            if authorize is not None:
                authorize()
            self.state(state.owner_user_id, turn_id)
            was_terminal = state.terminal
            if not was_terminal:
                await self.cancel_locked(state)
            return not was_terminal

    async def cancel_locked(self, state):
        if state.terminal:
            return
        with self.kb_store.transaction(state.owner_user_id) as db:
            private = db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
            ).fetchone()
            if private[0] in TERMINAL_STATES:
                state.terminal = True
                state.cancelled = private[0] == "cancelled"
                state.allow_new_side_effects = False
                return
            self.journal.update_metadata(
                state.owner_user_id,
                state.turn_id,
                cancelRequested=True,
                errorCode="cancelled",
                disconnectDeadline=None,
            )
        state.cancelled, state.allow_new_side_effects = True, False
        state.cancel_event.set()
        state.thread_cancel_event.set()
        state.connected.set()
        if (
            state.task is not None
            and state.task is not asyncio.current_task()
            and not state.task.done()
        ):
            state.task.cancel()
        await self._finish_locked(state, "cancelled", "cancelled")

    async def _finish_locked(self, state, status, error_code):
        with self.kb_store.connection(state.owner_user_id) as db:
            persisted = self.journal.metadata(db, state.turn_id).get("answerPersisted")
        if persisted and error_code not in {"unauthenticated", "authz_stale", "forbidden"}:
            # Explicit cancellation/disconnect only cancels the optional tail.
            # Authorization/source revocation still denies completion and output.
            try:
                self._complete_answer(state)
                return
            except AgentRuntimeError:
                pass
        # prepared is proof of no send; sent_unknown is never downgraded.
        with self.control_store.connection() as db:
            prepared = db.execute(
                "SELECT call_id FROM wb_agent_calls WHERE turn_id=? AND state='prepared'",
                (state.turn_id,),
            ).fetchall()
        for row in prepared:
            try:
                self.ledger.mark_call_not_started(row[0])
            except AgentRuntimeError as exc:
                if exc.code != "idempotency_conflict":
                    raise
        ledger_code = (
            error_code
            if error_code
            in {
                "cancelled",
                "provider_unavailable",
                "tool_failed",
                "internal_error",
                "authz_stale",
                "site_budget_exhausted",
                "quota_exceeded",
            }
            else "internal_error"
        )
        with self.kb_store.transaction(state.owner_user_id) as db:
            private = db.execute(
                "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
            ).fetchone()
            if private[0] in TERMINAL_STATES:
                state.terminal = True
                state.cancelled = private[0] == "cancelled"
                state.allow_new_side_effects = False
                return
            self.journal.append(
                state.owner_user_id, state.turn_id, "error", safe_error_payload(error_code)
            )
            self.journal.update_metadata(
                state.owner_user_id, state.turn_id, errorCode=ledger_code, completionPending=True
            )
            db.execute(
                "UPDATE agent_turns SET state=?,completed_at=? WHERE turn_id=?",
                (status, self.clock(), state.turn_id),
            )
        state.terminal, state.allow_new_side_effects = True, False
        state.disconnect_deadline = None
        self.finalize_completed_turn(state.owner_user_id, state.turn_id)
        state.changed.set()

    def notify_authz_revoked(self, owner_user_id):
        tasks = []
        for state in self.states.values():
            if state.owner_user_id == owner_user_id:
                state.revoked_event.set()
                state.allow_new_side_effects = False
                state.cancel_event.set()
                state.thread_cancel_event.set()
                if not state.terminal:
                    tasks.append(asyncio.create_task(self.cancel_turn(state.turn_id)))
        return tasks

    async def aclose(self):
        self._closed = True
        try:
            for state in list(self.states.values()):
                if not state.terminal:
                    await self.cancel_turn(state.turn_id)
        finally:
            tasks = [
                task
                for state in self.states.values()
                for task in (state.task, state.watcher, state.monitor)
                if task is not None and task is not asyncio.current_task()
            ]
            for task in tasks:
                if not task.done():
                    task.cancel()
            try:
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                self.tree_cache.close()

    def session_detail(self, owner, session_id, *, include_messages=True):
        session = self.live_session(owner, session_id)
        if session["archived_at"] is not None:
            with closing_cold_records(
                load_cold_session(self.kb_store, owner, session_id, now=self.clock())
            ) as records:
                messages = [
                    record["row"] for record in records if record["table"] == "agent_messages"
                ]
                message_count = len(messages)
        else:
            with self.kb_store.connection(owner) as db:
                if include_messages:
                    messages = [
                        dict(row)
                        for row in db.execute(
                            "SELECT * FROM agent_messages WHERE session_id=? ORDER BY created_at,message_id",
                            (session_id,),
                        )
                    ]
                    message_count = len(messages)
                else:
                    message_count = db.execute(
                        "SELECT count(*) FROM agent_messages WHERE session_id=?", (session_id,)
                    ).fetchone()[0]
                    messages = []
        with self.kb_store.connection(owner) as db:
            refs = [
                row[0]
                for row in db.execute(
                    "SELECT source_id FROM agent_source_refs WHERE target_type='session' AND target_id=?",
                    (session_id,),
                )
            ]
        try:
            self.journal.verify_sources(owner, refs)
        except AgentRuntimeError:
            session.update(title="", summary="", notepad_json="{}")
        if not include_messages:
            # Index DTOs expose only the checked session header and a count.
            # Do not load/revalidate every message body just to discard it.
            return session_payload(session, message_count)
        for message in messages:
            try:
                with self.kb_store.connection(owner) as db:
                    message_sources(self, owner, session_id, db, message)
            except AgentRuntimeError:
                message.update(body="", source_refs_json="[]", source_redacted=True)
        normalized = [
            dict(
                messageId=message["message_id"],
                turnId=message["turn_id"] or "",
                sessionId=session_id,
                role=message["role"] if message["role"] != "tool" else "system",
                body=message["body"],
                sourceRefs=json.loads(message["source_refs_json"]),
                createdAt=utc_iso(message["created_at"]),
                sourceRedacted=bool(message.get("source_redacted", False)),
            )
            for message in messages
        ]
        return dict(**session_payload(session, len(normalized)), messages=normalized)
