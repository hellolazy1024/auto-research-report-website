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

from ..agent_storage.cold_retention import iter_cold_session, load_cold_session
from ..agent_storage.user_kb_store import _summary_chars, build_safe_fts_query
from ..feedback_lookup import (
    feedback_snapshot,
    normalize_arguments,
    verify_feedback_source,
)
from ..feedback_store import FeedbackError
from ..public_content_search import search_publications
from ..public_content_source import SourceResolutionError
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
from .auto_retrieval import LABELS as AUTO_LABELS
from .auto_retrieval import merge_search_results, model_queries, plan_retrieval, search_variants
from .conversation_history import message_sources
from .history_links import index_cold_history_links, restore_links
from .ledger import AgentLedgerManager, integer
from .reference_contract import ReferenceResolver, clean_string
from .session_service import SessionService, closing_cold_records, session_payload
from .sse import (
    CONTENT_EVENTS,
    DEFAULT_SETTINGS,
    REPLAY_EVENTS,
    REPLAY_SECONDS,
    SAFE_ERROR_MESSAGES,
    TERMINAL_STATES,
    AgentRuntimeError,
    EventJournal,
    StreamCoordinator,
    TurnRuntimeState,
    fail,
    json_line,
    observe_lifecycle,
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

_RETRYABLE_TURN_ERRORS = frozenset(
    {
        "cancelled",
        "stream_start_timeout",
        "provider_unavailable",
        "local_file_context_too_large",
        "answer_timeout",
        "answer_stream_interrupted",
        "answer_invalid_response",
        "answer_empty",
        "tool_failed",
        "internal_error",
        "rate_limited",
        "quota_exceeded",
        "site_budget_exhausted",
        "stream_conflict",
    }
)

# Public composer/SDK identities only. Internal or injected tools are never labels.
_PUBLIC_SKILL_NAMES = frozenset(
    {
        "auto_retrieval",
        "kb_decision_search",
        "report_section_reader",
        "note_lookup",
        "feedback_lookup",
        "public_daily_search",
        "research_query",
        "decompose_report",
        "compare_reports",
    }
)


def requested_skill(request):
    name = request.get("tool") if type(request) is dict else None
    if name == "auto_retrieval":
        arguments = request.get("arguments", {})
        if type(arguments) is not dict or arguments.get("automatic") is True:
            return None
    return name if isinstance(name, str) and name in _PUBLIC_SKILL_NAMES else None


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
    hit_sources: dict = field(default_factory=dict)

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
        await self.run_sync(
            lambda context: context.runtime.service.authorize_state(context.state, write=True),
            content=False,
        )

    async def run_sync(self, function, *, content=True):
        if getattr(self.state, "local_context_turn", False):
            from .context_work import context_work

            return await context_work(
                self.runtime.service,
                self.state,
                lambda worker, snapshot: function(
                    SkillContext(worker.skills, snapshot, self.call_id)
                ),
                content=content,
            )
        return function(self)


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


def public_url_or_none(value):
    """Reject one unusable retrieval link without swallowing source/auth errors."""
    try:
        return public_url(value)
    except AgentRuntimeError as error:
        if error.code != "invalid_request":
            raise
        return None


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
                SkillSpec("auto_retrieval", self.auto_retrieval, frozenset({"query", "automatic"})),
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
                SkillSpec(
                    "note_lookup",
                    self.note_lookup,
                    frozenset({"query", "noteId", "offset", "limit"}),
                ),
                SkillSpec("public_daily_search", self.public_daily_search, frozenset({"query"})),
                SkillSpec(
                    "feedback_lookup",
                    self.feedback_lookup,
                    frozenset(
                        {"query", "offset", "limit", "state", "rating", "status", "feedbackId"}
                    ),
                ),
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
        context = SkillContext(self, state, str(uuid4()))
        owner = state.owner_user_id
        draft = name == "research_query"

        def start(context):
            service, state = context.runtime.service, context.state
            service.check_side_effects(state)
            if draft:
                return
            with service.kb_store.transaction(owner) as db:
                service.check_side_effects(state)
                db.execute(
                    "INSERT INTO agent_tool_calls(call_id,turn_id,tool_name,input_json,created_at) VALUES(?,?,?,?,?)",
                    (
                        context.call_id,
                        state.turn_id,
                        name,
                        json_line(arguments),
                        service.clock(),
                    ),
                )

        await context.run_sync(start, content=False)
        if not draft:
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
        from ..local_files.retrieval import enrich_output

        output = await context.run_sync(
            lambda context: enrich_output(context.runtime, context, output)
        )
        await context.checkpoint()
        if len(json_line(output.data).encode()) > 32_000:
            raise fail("tool_failed")

        def finish(context):
            service, state = context.runtime.service, context.state
            with service.kb_store.transaction(owner) as db:
                service.check_side_effects(state)
                refs, archived = service.journal.persist_refs(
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
                    # Persist the original roots and their retention class atomically
                    # with the tool receipt. SSE replay metadata alone can expire.
                    provenance = service.journal.metadata(db, state.turn_id).get(
                        "toolProvenance", {}
                    )
                    roots = set(output.source_refs)
                    retained = roots & set(output.retained_source_ids)
                    provenance[context.call_id] = dict(
                        version=1,
                        sources=sorted(roots),
                        retained=sorted(retained),
                        excerpts=sorted(roots - retained),
                    )
                    service.journal.update_metadata(owner, state.turn_id, toolProvenance=provenance)
            return refs, archived

        refs, archived = await context.run_sync(finish, content=False)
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

    def authorize_node(self, context, db, row, *, control=None, source_checks=None):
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
        if source_checks is None:
            refs, archived = self.service.journal.verify_sources(
                context.owner_user_id,
                refs,
                excerpt=retention == "source_excerpt",
                session_id=context.session_id,
                db=db,
                control=control,
            )
        else:
            source_checks.append((set(refs), retention == "source_excerpt"))
            archived = False
        from ..local_files.retrieval import filter_refs

        location = db.execute(
            "SELECT l.file_id,l.parse_version,f.parse_version AS current_version FROM local_file_locations l JOIN local_files f ON f.file_id=l.file_id WHERE l.node_id=?",
            (row["node_id"],),
        ).fetchone()
        if location:
            chosen = next(
                (
                    c.get("parseVersion")
                    for c in context.state.references
                    if c.get("kind") == "local_file" and c["fileId"] == location["file_id"]
                ),
                location["current_version"],
            )
            if location["parse_version"] != chosen:
                raise fail("stream_resume_unavailable")
        filter_refs(context, db, refs)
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
                                    context.session_id,
                                    sorted(getattr(context.state, "excluded_file_ids", ())),
                                    [
                                        (c.get("fileId"), c.get("parseVersion"))
                                        for c in context.state.references
                                        if c.get("kind") == "local_file"
                                    ],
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
        settings = await context.run_sync(
            lambda context: context.runtime.settings(context), content=False
        )
        if (
            not settings["use_public_daily"]
            or self.service.public_daily_provider is None
            or context.state.references
        ):
            return await self._private_decision_search(context, query)
        public = await self.public_daily_search(context, query, catalog_only=True)
        exclusive = not any(
            settings[key] for key in ("use_reports", "use_notes", "use_global_memory")
        ) or (
            "日报" in query
            and not any(
                word in query for word in ("项目", "归档", "摘要", "笔记", "记忆", "混合", "同时")
            )
        )
        if exclusive:
            from ..local_files.policy import allowed

            with (
                self.service.kb_store.connection(context.owner_user_id) as db,
                self.service.control_store.connection() as control,
            ):
                local_candidate = any(
                    row[0] not in getattr(context.state, "excluded_file_ids", ())
                    and allowed(
                        db, row[0], context.session_id, control=control, owner=context.owner_user_id
                    )
                    for row in db.execute(
                        "SELECT file_id FROM local_files WHERE parse_version IS NOT NULL AND deleted_at IS NULL"
                    )
                )
            if not local_candidate:
                return public
        private = await self._private_decision_search(context, query)
        facts = [
            hit
            for hit in private.data.get("hits", [])
            if hit.get("sourceType") not in {"session", "history", "public_daily"}
        ]
        candidates = public.data["hits"][:5] + facts[:5] if public.data.get("hits") else facts
        data = self.bounded_items(
            "hits",
            candidates,
            mode="published_and_private",
            coverage=public.data.get("coverage"),
        )
        return self._selected_search_output(
            SkillOutput(
                data,
                citations=public.citations + private.citations,
                hit_sources={**public.hit_sources, **private.hit_sources},
            ),
            data,
        )

    @staticmethod
    def _selected_search_output(output, data):
        refs, excerpts, selected = set(), set(), {}
        for hit in data["hits"]:
            # Generated from authorized nodes, never from client input.
            own, retained = output.hit_sources[hit["resourceId"]]
            refs.update(own)
            excerpts.update(set(own) - set(retained))
            selected[hit["resourceId"]] = (own, retained)
        urls = {hit.get("url") for hit in data["hits"]} - {None}
        citations = tuple(
            c for c in output.citations if c.get("resourceId") in selected or c.get("url") in urls
        )
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            citations,
            any(hit.get("sourceArchived") for hit in data["hits"]),
            tuple(sorted(refs - excerpts)),
            selected,
        )

    def _selected_decision_evidence(self, context, query):
        reports = [
            chip for chip in context.state.references if chip["kind"] in {"report", "section"}
        ]
        local_files = [chip for chip in context.state.references if chip["kind"] == "local_file"]
        if reports or local_files:
            from ..local_files.retrieval import selected_hits

            hits, refs, lineage = selected_hits(self, context, query)
            seen = {item["resourceId"] for item in hits}
            for chip in reports:
                resolved = self._reference_report(context, chip)
                sections, own_refs = self._report_sections(context, resolved, selected=True)
                refs.update(own_refs)
                for item in sections:
                    if not item["excerpt"] or item["nodeId"] in seen:
                        continue
                    seen.add(item["nodeId"])
                    lineage[item["nodeId"]] = (tuple(sorted(own_refs)), ())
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
            if local_files and any(
                chip["kind"] != "local_file" for chip in context.state.references
            ):
                # Give each explicitly selected source a first evidence slot before
                # filling the remaining budget with neighboring chunks.
                groups = {}
                for hit in hits:
                    if len(hit.get("text", "")) > 2500:
                        hit = dict(hit, text=hit["text"][:2500], textTruncated=True)
                    groups.setdefault(hit.get("sourceId", hit["resourceId"]), []).append(hit)
                hits = []
                while any(groups.values()):
                    for group in groups.values():
                        if group:
                            hits.append(group.pop(0))
            data = self.bounded_items("hits", hits, mode="reference")
            return SkillOutput(
                data,
                tuple(sorted(refs)),
                tuple(dict(resourceId=item["resourceId"]) for item in data["hits"]),
                hit_sources=lineage,
            )

    async def _private_decision_search(self, context, query):
        if not isinstance(query, str) or not query.strip():
            raise fail("invalid_request")
        await context.checkpoint()
        if any(
            chip["kind"] in {"report", "section", "local_file"} for chip in context.state.references
        ):
            if getattr(context.state, "local_context_turn", False):
                from .context_work import context_work

                return await context_work(
                    self.service,
                    context.state,
                    lambda worker, snapshot: worker.skills._selected_decision_evidence(
                        SkillContext(worker.skills, snapshot), query
                    ),
                )
            return self._selected_decision_evidence(context, query)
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
                                sourceType=row["source_type"],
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
            {hit["resourceId"]: lineage[hit["resourceId"]] for hit in data["hits"]},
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
            {
                node.node_id: (
                    tuple(node.source_ids),
                    tuple(node.source_ids) if node.retention_class != "source_excerpt" else (),
                )
                for node in hit_nodes
            },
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
            sourceType=hit.node.source_type,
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

    async def note_lookup(self, context, query="", noteId=None, offset=0, limit=20):
        if not self.settings(context)["use_notes"] or not isinstance(query, str):
            raise SkillNotAllowedError()
        self._page_arguments(offset, limit)
        if len(query) > 4000 or (noteId is not None and not isinstance(noteId, str)):
            raise fail("invalid_request")
        # A page scans at most 100 candidate notes, including inaccessible/non-matching
        # rows. Never fetch the entire personal library or call a partial count a total.
        notes, provenance, positions = [], {}, {}
        scanned = 0
        with self.service.kb_store.connection(context.owner_user_id) as db:
            candidates = db.execute(
                "SELECT note_id FROM highlight_notes WHERE deleted_at IS NULL AND (? IS NULL OR note_id=?) ORDER BY updated_at DESC,note_id LIMIT 101 OFFSET ?",
                (noteId, noteId, offset),
            ).fetchall()
            for note in candidates[:100]:
                scanned += 1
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
                positions[note["note_id"]] = offset + scanned
                if len(notes) == limit:
                    break
        lookup = dict(query=query, limit=limit, **({"noteId": noteId} if noteId else {}))
        data = self.bounded_items("notes", notes, limit=limit, lookup=lookup)
        # The byte budget may cut this page earlier than the requested row limit.
        # Resume after the last returned note, so trimmed matches are not lost.
        consumed = positions[data["notes"][-1]["noteId"]] - offset if data["notes"] else scanned
        next_offset = offset + consumed if consumed < len(candidates) else None
        data = dict(
            notes=data["notes"],
            returnedNotes=len(data["notes"]),
            scannedNotes=consumed,
            hasMore=next_offset is not None,
            nextOffset=next_offset,
            truncated=data["truncated"] or next_offset is not None,
            countScope="page",
            lookup=lookup,
        )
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

    async def auto_retrieval(self, context, query, automatic=False):
        if type(automatic) is not bool:
            raise fail("invalid_request")
        settings = self.settings(context)
        selected = []
        for chip in context.state.references:
            if chip["kind"] == "public_selection":
                if not settings["use_public_daily"]:
                    raise SkillNotAllowedError()
                selected.append(self.service.references.public_selection(chip)["highlightText"])
            elif chip["kind"] == "section" and "anchor" in chip:
                if not settings["use_reports"]:
                    raise SkillNotAllowedError()
                selected.append(
                    self.service.references.private_selection(
                        context.owner_user_id, chip, context=context
                    )["highlightText"]
                )
        try:
            plan = plan_retrieval(query, " ".join(selected))
        except ValueError:
            raise fail("invalid_request") from None
        settings = self.settings(context)
        expansion = []
        planning_failed = False
        planner = getattr(self.service.answer_generator, "plan_query", None)
        # Quoted phrases are exact-match intent. Selection-only/list/status requests
        # retain the existing deterministic path; no private excerpt is sent to the planner.
        from .auto_retrieval import keywords

        if (
            planner is not None
            and not plan["clarification"]
            and keywords(query)
            and not getattr(context.state, "full_file_context", None)
            and not any(c in query for c in ('"', "“", "「"))
        ):
            try:
                expansion = model_queries(await planner(context=context, query=query))
                plan["mode"] = "model_keywords_v1"
                plan["warnings"].append("使用模型扩展关键词；来源、状态与权限仍由后端限定。")
            except ValueError:
                plan["warnings"].append("模型查询计划无效，已使用原关键词检索。")
            except AgentRuntimeError as exc:
                if exc.code != "provider_unavailable":
                    raise
                planning_failed = True
                plan["warnings"].append("模型规划暂不可用，已回退规则检索，本轮不再次请求模型。")
        sources, refs, excerpts, citations = [], set(), set(), []
        groups = {}
        for step in [
            variant for step in plan["sources"] for variant in search_variants(step, expansion)
        ]:
            await context.checkpoint()
            tool = step["tool"]
            enabled = (
                settings["use_notes"]
                if tool == "note_lookup"
                else settings["use_public_daily"]
                if tool == "public_daily_search"
                else any(
                    settings[k]
                    for k in ("use_reports", "use_notes", "use_public_daily", "use_global_memory")
                )
                if tool == "kb_decision_search"
                else True
            )
            if not enabled:
                groups.setdefault(
                    tool, dict(tool=tool, label=AUTO_LABELS[tool], status="disabled", pages=[])
                )
                continue
            arguments = self.reference_arguments(tool, step["arguments"], context.state.references)
            try:
                output = await self.call(context.state, tool, arguments)
            except AgentRuntimeError as exc:
                # Authorization, cancellation, source revocation and budget failures are fatal.
                if exc.code not in {"provider_unavailable", "tool_failed"}:
                    raise
                group = groups.setdefault(
                    tool, dict(tool=tool, label=AUTO_LABELS[tool], status="unavailable", pages=[])
                )
                group["partialFailure"] = True
                continue
            group = groups.setdefault(tool, dict(tool=tool, label=AUTO_LABELS[tool], pages=[]))
            group["status"] = "completed"
            group["pages"].append(output.data)
            refs.update(output.source_refs)
            excerpts.update(output.excerpt_source_ids)
            citations.extend(output.citations)
        for group in groups.values():
            pages = group.pop("pages")
            if pages:
                group["data"] = merge_search_results(pages)
            if group.get("partialFailure"):
                plan["warnings"].append(group["label"] + "部分关键词查询失败，结果不完整。")
            sources.append(group)
        identities = {
            row.get("resourceId")
            for source in sources
            for key in ("hits", "results")
            for row in source.get("data", {}).get(key, [])
        }
        urls = {
            row.get("url")
            for source in sources
            for key in ("hits", "results")
            for row in source.get("data", {}).get(key, [])
        }
        citations = list(
            {
                json.dumps(c, sort_keys=True): c
                for c in citations
                if (c.get("resourceId") is not None and c.get("resourceId") in identities)
                or (c.get("url") is not None and c.get("url") in urls)
            }.values()
        )
        summary = "；".join(
            item["label"]
            + {
                "completed": "已检索",
                "disabled": "已关闭，未检索",
                "unavailable": "暂不可用，未取得结果",
            }[item["status"]]
            for item in sources
        )
        if not summary:
            summary = plan["clarification"] or "没有可用的检索范围，请补充主题或通过 @ 选择功能。"
        data = dict(
            mode="auto_retrieval",
            routingMode=plan["mode"],
            modelPlanningFailed=planning_failed,
            expandedQueries=expansion,
            sources=sources,
            warnings=plan["warnings"],
            clarification=plan["clarification"],
            summary="自动选择（仅本人权限）：" + summary,
            truncated=any(item.get("data", {}).get("truncated") for item in sources),
        )
        return SkillOutput(
            data,
            tuple(sorted(refs)),
            tuple(citations),
            any(item.get("data", {}).get("sourceArchived") for item in sources),
            tuple(sorted(refs - excerpts)),
        )

    async def feedback_lookup(self, context, **arguments):
        try:
            args = normalize_arguments(**arguments)
        except (ValueError, TypeError):
            raise fail("invalid_request") from None
        try:
            data, version = feedback_snapshot(
                self.service.feedback_store, context.owner_user_id, args
            )
        except FeedbackError as exc:
            raise fail("not_found" if exc.status == 404 else "tool_failed") from None
        except ValueError:
            raise fail("tool_failed") from None
        identity = json.dumps(
            dict(arguments=args, digest=version),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        key = "feedback-query:" + hashlib.sha256(identity.encode()).hexdigest()
        with self.service.kb_store.connection(context.owner_user_id) as db:
            exists = db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (key,)).fetchone()
        if not exists:
            self.service.kb_store.upsert_kb_source(
                context.owner_user_id,
                source_id=identity,
                source_key=key,
                source_type="feedback",
                source_version=version,
                now=self.service.clock(),
            )
        self.service.track_sources(context.state, (key,))
        self.service.verify_sources(context.state, (key,))
        return SkillOutput(data, (key,))

    async def public_daily_search(self, context, query, *, catalog_only=False):
        if not self.settings(context)["use_public_daily"] or not isinstance(query, str):
            raise SkillNotAllowedError()
        if not query.strip() or len(query) > 4000:
            raise fail("invalid_request")
        provider = self.service.public_daily_provider
        if not catalog_only and self.service.public_source_resolver is not None:
            try:
                page = await asyncio.to_thread(
                    search_publications, self.service.public_source_resolver, query
                )
            except SourceResolutionError:
                raise fail("provider_unavailable") from None
            await context.checkpoint()
            data = self.bounded_items(
                "results",
                page["results"],
                mode=page["mode"],
                scannedDocuments=page["scannedDocuments"],
                totalDocuments=page["totalDocuments"],
            )
            data["truncated"] |= page["truncated"]
            originals = {item["resourceId"]: item for item in page["results"]}
            context.state.public_sources.update(
                {
                    item["resourceId"]: dict(
                        originals[item["resourceId"]],
                        sourceKey=self.service.register_public_source(
                            context.state, item["target"], originals[item["resourceId"]]["text"]
                        ),
                    )
                    for item in data["results"]
                }
            )
            self.service.verify_sources(context.state, context.state.source_ids)
            return SkillOutput(
                data,
                tuple(
                    context.state.public_sources[item["resourceId"]]["sourceKey"]
                    for item in data["results"]
                ),
                tuple({"resourceId": item["resourceId"]} for item in data["results"]),
            )
        results, provenance = [], []
        if provider is not None:
            rows = provider(query)
            if inspect.isawaitable(rows):
                rows = await rows
            if isinstance(rows, dict):
                hits, refs, citations = [], set(), []
                with self.service.kb_store.transaction(context.owner_user_id):
                    self.service.check_side_effects(context.state)
                    for row in rows.get("results", [])[:10]:
                        url = public_url_or_none(row.get("url"))
                        if row.get("url") is not None and url is None:
                            continue
                        source_id = (
                            "public-daily:" + hashlib.sha256(row["resourceId"].encode()).hexdigest()
                        )
                        self.service.kb_store.upsert_kb_source(
                            context.owner_user_id,
                            source_id,
                            source_key=source_id,
                            source_type="public_daily",
                            source_version=row["version"],
                            title=f"{row['day']} · {row['title']}",
                        )
                        refs.add(source_id)
                        hits.append(
                            dict(
                                resourceId=row["resourceId"],
                                sourceId=source_id,
                                sourceType="public_daily",
                                title=row["title"],
                                day=row["day"],
                                text=f"{row['day']} · {row['title']}\n{row['text']}",
                                url=url,
                                reportUrl=row["reportUrl"],
                                sourcePath=f"公开日报 > {row['day']} > {row['title']}",
                                sourceArchived=False,
                                score=row["score"],
                                scoreKind="retrieval_relevance",
                                modelId="published_catalog",
                                level=3,
                            )
                        )
                        if url:
                            citations.append(dict(url=url))
                data = self.bounded_items(
                    "hits", hits, mode="published_catalog", coverage=rows.get("coverage")
                )
                output = SkillOutput(
                    data,
                    tuple(sorted(refs)),
                    tuple(citations),
                    hit_sources={hit["resourceId"]: ((hit["sourceId"],), ()) for hit in hits},
                )
                return self._selected_search_output(output, data)
            for row in rows[:20]:
                url = public_url_or_none(row.get("url"))
                if url is None:
                    continue
                refs, archived = self.service.journal.verify_sources(
                    context.owner_user_id, row.get("source_ids", ()), session_id=context.session_id
                )
                results.append(dict(text=str(row.get("text", "")), url=url))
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
                    url = public_url_or_none(source[0])
                    if url is None:
                        continue
                    results.append(dict(text=row["body"], url=url))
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
        public_daily_provider=None,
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
        self.public_daily_provider = public_daily_provider
        self.public_source_resolver = None
        self.feedback_store = None
        self.circuit_breaker = CircuitBreaker(clock=clock)
        self.ledger = AgentLedgerManager(control_store, kb_store, clock=clock)
        self.journal = EventJournal(
            kb_store,
            clock=clock,
            control_store=control_store,
            public_source_validator=self.verify_public_source,
            feedback_source_validator=lambda owner, source: verify_feedback_source(
                self.feedback_store, owner, source
            ),
        )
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

    def authorize_state(self, state, *, auth_session_hash=None, write=True, db=None):
        return self.ledger.authorize(
            state.owner_user_id,
            state.authz_version,
            write=write,
            auth_session_hash=auth_session_hash or state.auth_session_hash,
            db=db,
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
        local = getattr(state, "local_context_turn", False)

        async def refresh():
            if local:
                from .context_work import context_work

                lease = await context_work(
                    self,
                    state,
                    lambda worker, snapshot: worker.streams.refresh_execution_connection(snapshot),
                    content=False,
                )
                self.streams._apply_execution_connection(state, lease)
            else:
                self.streams.refresh_execution_connection(state)

        await refresh()
        while not state.allow_new_side_effects:
            if state.terminal or state.cancelled or state.cancel_event.is_set():
                raise asyncio.CancelledError
            if local:
                from .context_work import context_work

                await context_work(
                    self,
                    state,
                    lambda worker, snapshot: worker.authorize_state(snapshot, write=True),
                    content=False,
                )
            else:
                self.authorize_state(state, write=True)
            await self.reconcile_disconnect_deadline(state.turn_id)
            await refresh()
            try:
                await asyncio.wait_for(state.connected.wait(), timeout=self.streams.tick)
            except TimeoutError:
                pass
        if local:
            from .context_work import context_work

            await context_work(
                self,
                state,
                lambda worker, snapshot: worker.check_side_effects(snapshot),
                content=False,
            )
        else:
            self.check_side_effects(state)

    @staticmethod
    def track_sources(state, source_ids, retained_source_ids=()):
        state.source_ids.update(source_ids)
        state.excerpt_source_ids.update(set(source_ids) - set(retained_source_ids))
        state.retained_source_ids.update(retained_source_ids)
        state.retained_source_ids.difference_update(state.excerpt_source_ids)

    def verify_public_source(self, source):
        """Revalidate durable public provenance for replay, history and derivatives."""
        try:
            if self.public_source_resolver is None:
                return False
            target = json.loads(source["source_id"])
            resolved = self.public_source_resolver.resolve(target)
            return (
                hashlib.sha256(resolved["highlightText"].encode()).hexdigest()
                == source["source_version"]
            )
        except (SourceResolutionError, ValueError, TypeError, KeyError):
            return False

    def register_public_source(self, state, target, text):
        # Reuse existing provenance rows, never store another copy of public text.
        identity = json.dumps(target, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        version = hashlib.sha256(text.encode()).hexdigest()
        key = "sealed-public:" + hashlib.sha256(identity.encode()).hexdigest()
        with self.kb_store.connection(state.owner_user_id) as db:
            exists = db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (key,)).fetchone()
        if not exists:
            self.kb_store.upsert_kb_source(
                state.owner_user_id,
                source_id=identity,
                source_key=key,
                source_type="public_daily",
                source_version=version,
                now=self.clock(),
            )
        self.track_sources(state, (key,))
        self.verify_sources(state, (key,))
        return key

    def verify_sources(
        self,
        state,
        source_ids,
        *,
        excerpt=True,
        retained_source_ids=None,
        db=None,
        control=None,
        authorized=False,
    ):
        # A batch owns both connections and one fresh authorization snapshot.
        if db is None or control is None:
            with ExitStack() as stack:
                db = (
                    db
                    if db is not None
                    else stack.enter_context(self.kb_store.connection(state.owner_user_id))
                )
                control = (
                    control
                    if control is not None
                    else stack.enter_context(self.control_store.connection())
                )
                return self.verify_sources(
                    state,
                    source_ids,
                    excerpt=excerpt,
                    retained_source_ids=retained_source_ids,
                    db=db,
                    control=control,
                    authorized=authorized,
                )
        if not authorized:
            self.authorize_state(state, write=True, db=control)
        try:
            self.kb_store._session(db, state.session_id, writable=False)
        except ValueError:
            raise fail("not_found") from None
        from ..local_files.policy import verify_selected_versions

        verify_selected_versions(db, control, state)
        for item in state.public_sources.values():
            try:
                if self.public_source_resolver is None:
                    raise SourceResolutionError("source_unavailable")
                self.public_source_resolver.resolve(item["target"], expected_text=item["text"])
            except SourceResolutionError:
                raise fail("not_found") from None
        for chip in state.references:
            if chip["kind"] == "public_selection":
                self.references.public_selection(chip)
            elif chip["kind"] == "section" and "anchor" in chip:
                self.references.private_selection(
                    state.owner_user_id, chip, context=SkillContext(self.skills, state)
                )
        refs, archived = self.journal.verify_sources(
            state.owner_user_id,
            source_ids,
            excerpt=excerpt,
            retained_source_ids=state.retained_source_ids
            if retained_source_ids is None
            else retained_source_ids,
            session_id=state.session_id,
            db=db,
            control=control,
        )
        from ..local_files.retrieval import filter_refs

        filter_refs(SkillContext(self.skills, state), db, refs)
        return refs, archived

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
        appended = False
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
                    appended = True
        if appended:
            observe_lifecycle(
                "terminal_settlement",
                at=self.clock(),
                turn_id=turn_id,
                reason=meta.get("errorCode"),
                status=settlement["settlement_state"],
            )
        return settlement

    def _state_records(self, owner, turn_id):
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
        return dict(ledger), dict(turn), meta

    async def load_state(self, owner, turn_id):
        from .context_work import context_work

        pending = TurnRuntimeState("state-read", owner, "", 0)
        recover_answer = turn_id not in self.states

        def read(worker, snapshot):
            records = worker._state_records(owner, turn_id)
            if (
                recover_answer
                and records[2].get("answerPersisted")
                and records[1]["state"] not in TERMINAL_STATES
            ):
                # Cold recovery commits stay in the thread that owns its handles.
                worker.state(owner, turn_id, records=records)
                records = worker._state_records(owner, turn_id)
            return records

        records = await context_work(self, pending, read, content=False)
        return self.state(owner, turn_id, records=records)

    def state(self, owner, turn_id, *, records=None):
        ledger, turn, meta = records if records is not None else self._state_records(owner, turn_id)
        state = self.states.get(turn_id)
        if state is None:
            state = TurnRuntimeState(turn_id, owner, ledger["session_id"], ledger["authz_version"])
            state.local_context_turn = any(
                chip.get("kind") == "local_file"
                for chip in meta.get("request", {}).get("references", [])
            )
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

    def _recovery_session(self, owner, session_id):
        self.ledger.authorize(owner)
        session = self.live_session(owner, session_id)
        with self.kb_store.connection(owner) as db:
            if db.execute(
                "SELECT 1 FROM kb_tombstones WHERE source_type='session' AND source_id IN (?,?) AND permanently_blocked=1",
                (session_id, "session:" + session_id),
            ).fetchone():
                raise fail("not_found")
        if session["study_id"]:
            self.project_settings(owner, session["study_id"])
            with self.control_store.connection() as db:
                if db.execute(
                    "SELECT 1 FROM wb_research_tombstones WHERE kind='study' AND object_id=?",
                    (session["study_id"],),
                ).fetchone():
                    raise fail("not_found")
        return session

    def _cold_turn_data(self, records, turn_ids):
        """Use only the storage loader's redacted view; never reopen raw archives."""
        result = {
            identity: dict(meta={}, user=None, high=0, first=None, error=None, sequences=set())
            for identity in turn_ids
        }
        cutoff = self.clock() - REPLAY_SECONDS
        for record in records:
            row, table = record["row"], record["table"]
            data = result.get(row.get("turn_id"))
            if data is None:
                continue
            if table == "agent_turns":
                data["turn"] = row
            elif table == "agent_messages" and row["role"] == "user":
                if data["user"] is None or row["message_id"] == row["turn_id"] + ":user":
                    data["user"] = row
            elif table == "agent_tool_calls" and row["call_id"] == row["turn_id"] + ":runtime":
                data["meta"] = json.loads(row["output_json"])
                data["redacted"] = row.get("source_redacted", False)
            elif table == "agent_turn_events":
                data["high"] = max(data["high"], row["seq"])
                if row["created_at"] >= cutoff:
                    data["sequences"].add(row["seq"])
                if row["event_type"] == "error":
                    prior = data["error"]
                    if prior is None or row["seq"] > prior[0]:
                        data["error"] = (row["seq"], json.loads(row["payload_json"]).get("code"))
        for data in result.values():
            sequences = data.pop("sequences")
            data["first"] = max(
                (seq for seq in sequences if seq - 1 not in sequences), default=None
            )
        return result

    def _recovery_ledger(self, owner, turn_id, data=None):
        with self.control_store.connection() as db:
            row = db.execute(
                "SELECT * FROM wb_agent_usage_ledger WHERE turn_id=?", (turn_id,)
            ).fetchone()
        if row is not None:
            if row["owner_user_id"] != owner:
                raise fail("not_found")
            return dict(row)
        # Old private history may predate the control ledger. Its owner-scoped
        # session proves read access, but absent accounting never proves settlement.
        turn = data.get("turn") if data else None
        if turn is None:
            with self.kb_store.connection(owner) as db:
                turn = db.execute(
                    "SELECT session_id FROM agent_turns WHERE turn_id=?", (turn_id,)
                ).fetchone()
        if turn is None:
            raise fail("not_found")
        return dict(
            session_id=turn["session_id"],
            state="pending",
            authz_version=self.ledger.authorize(owner)["authz_version"],
        )

    def _turn_data(self, owner, turn_id, *, ledger=None):
        with self.kb_store.connection(owner) as db:
            turn = db.execute("SELECT * FROM agent_turns WHERE turn_id=?", (turn_id,)).fetchone()
            if turn is None:
                if ledger is None:
                    raise fail("not_found")
                # A crash between reservation and private materialization is
                # readable without retrying phase 2 or inventing a user message.
                status = {
                    "reserved": "prepared",
                    "running": "running",
                    "released": "cancelled",
                }.get(ledger["state"], "failed" if ledger.get("error_code") else "completed")
                return dict(
                    turn=dict(
                        turn_id=turn_id,
                        session_id=ledger["session_id"],
                        state=status,
                        created_at=ledger["created_at"],
                        completed_at=ledger.get("settled_at"),
                    ),
                    meta={},
                    user=None,
                    high=0,
                    first=None,
                    error=None,
                )
            user = db.execute(
                "SELECT * FROM agent_messages WHERE turn_id=? AND role='user' ORDER BY (message_id=?) DESC,created_at,message_id LIMIT 1",
                (turn_id, turn_id + ":user"),
            ).fetchone()
            high, first = db.execute(
                "SELECT COALESCE(MAX(seq),0),MAX(CASE WHEN created_at>=? AND NOT EXISTS (SELECT 1 FROM agent_turn_events p WHERE p.turn_id=e.turn_id AND p.seq=e.seq-1 AND p.created_at>=?) THEN seq END) FROM agent_turn_events e WHERE turn_id=?",
                (self.clock() - REPLAY_SECONDS, self.clock() - REPLAY_SECONDS, turn_id),
            ).fetchone()
            error = db.execute(
                "SELECT seq,payload_json FROM agent_turn_events WHERE turn_id=? AND event_type='error' ORDER BY seq DESC LIMIT 1",
                (turn_id,),
            ).fetchone()
            return dict(
                turn=dict(turn),
                meta=self.journal.metadata(db, turn_id),
                user=dict(user) if user is not None else None,
                high=high,
                first=first,
                error=(error[0], json.loads(error[1]).get("code")) if error else None,
            )

    def _recovery_references(self, owner, request, context, *, redacted=False):
        if type(request) is not dict:
            return [], True
        chips = request.get("references", [])
        if redacted or type(chips) is not list or len(chips) > 16:
            return [], True
        valid, unavailable = [], False
        for chip in chips:
            try:
                # Persisted report chips must pin their original version. Missing
                # history is not permission to substitute the current version.
                if type(chip) is not dict or (
                    chip.get("kind") in {"report", "section"} and not chip.get("reportVersion")
                ):
                    raise fail("invalid_request")
                resolved = self.references.resolve(owner, [chip], context=context, resolved=True)[0]
                valid.append({key: value for key, value in resolved.items() if key != "nodeIds"})
            except AgentRuntimeError:
                unavailable = True
        return valid, unavailable

    def _retry_input(self, owner, session, data, references, context):
        """Reapply the create-request contract without executing a skill or reserving."""
        request, user = data["meta"].get("request", {}), data["user"]
        try:
            self.ledger.authorize(owner, write=True)
            if (
                session["archived_at"] is not None
                or data.get("redacted")
                or type(request) is not dict
                or "message" not in request
            ):
                return None
            with self.kb_store.connection(owner) as db:
                if db.execute(
                    "SELECT 1 FROM kb_tombstones WHERE source_type='message' AND source_id IN (?,?) AND permanently_blocked=1",
                    (context.turn_id + ":user", "message:" + context.turn_id + ":user"),
                ).fetchone():
                    return None
                refs = [
                    row[0]
                    for row in db.execute(
                        "SELECT source_id FROM agent_source_refs WHERE (target_type='turn' AND target_id=?) OR (target_type='tool' AND target_id=?)",
                        (context.turn_id, context.turn_id + ":runtime"),
                    )
                ]
                self.journal.verify_sources(owner, refs, session_id=context.session_id, db=db)
                if user is not None:
                    if user.get("source_redacted"):
                        return None
                    message_sources(self, owner, context.session_id, db, user)
            message = user["body"] if user is not None else request.get("message")
            if not isinstance(message, str) or not 1 <= len(message.strip()) <= 32000:
                return None
            retry = dict(message=message, references=references)
            if "excludedFileIds" in request:
                retry["excludedFileIds"] = request["excludedFileIds"]
            if "arguments" in request and "tool" not in request:
                return None
            if "tool" in request:
                tool, arguments = request["tool"], request.get("arguments", {})
                self.skills.registry.resolve(tool, arguments)
                self.references.revalidate_arguments(
                    owner,
                    tool,
                    arguments,
                    data["meta"].get("reportArgumentVersions"),
                    context=context,
                )
                # Explicit tool identities need the same owner/source checks as chips.
                effective = self.skills.reference_arguments(tool, arguments, references)
                if (
                    tool in {"decompose_report", "report_section_reader"}
                    and not any(key in arguments for key in ("reportId", "resourceId"))
                    and any(key in effective for key in ("reportId", "resourceId"))
                ):
                    self.references.report(
                        owner,
                        report_id=effective.get("reportId"),
                        resource_id=effective.get("resourceId"),
                        version=effective.get("reportVersion"),
                        json_pointer=effective.get("jsonPointer"),
                        section_id=effective.get("sectionId"),
                        context=context,
                    )
                if tool == "compare_reports" and not any(
                    key in arguments for key in ("reportIds", "resourceIds")
                ):
                    for key in ("reportIds", "resourceIds"):
                        if key in effective:
                            if type(effective[key]) is not list or len(effective[key]) > 16:
                                return None
                            for identity in effective[key]:
                                self.references.report(
                                    owner,
                                    **{
                                        "report_id"
                                        if key == "reportIds"
                                        else "resource_id": identity
                                    },
                                    version=next(
                                        chip["reportVersion"]
                                        for chip in references
                                        if chip.get("reportId") == identity
                                    ),
                                    context=context,
                                )
                if tool == "note_lookup" and effective.get("noteId"):
                    self.references.resolve(
                        owner,
                        [
                            dict(
                                id="retry-note",
                                kind="note",
                                label="Note",
                                noteId=effective["noteId"],
                            )
                        ],
                        context=context,
                    )
                if tool in {"research_query", "research_query_draft"}:
                    for key in ("projectId", "studyId"):
                        if arguments.get(key) is not None:
                            self.project_settings(owner, arguments[key])
                            with self.control_store.connection() as db:
                                if db.execute(
                                    "SELECT 1 FROM wb_research_tombstones WHERE kind='study' AND object_id=?",
                                    (arguments[key],),
                                ).fetchone():
                                    return None
                retry["tool"] = tool
                if "arguments" in request:
                    retry["arguments"] = arguments
            json_line(retry)
            return retry
        except (AgentRuntimeError, ValueError, TypeError, RecursionError):
            return None

    def turn_payload(self, owner, turn_id, *, _data=None):
        """Owner-only durable projection. This path never hydrates execution state."""
        row = self._recovery_ledger(owner, turn_id, _data)
        session = self._recovery_session(owner, row["session_id"])
        if _data is None and session["archived_at"] is not None:
            with closing_cold_records(
                load_cold_session(self.kb_store, owner, row["session_id"], now=self.clock())
            ) as records:
                _data = self._cold_turn_data(records, {turn_id})[turn_id]
        data = _data if _data is not None else self._turn_data(owner, turn_id, ledger=row)
        if "turn" not in data or data["turn"]["session_id"] != row["session_id"]:
            raise fail("not_found")
        turn, meta = data["turn"], data["meta"]
        if turn["state"] not in TERMINAL_STATES | {"prepared", "running"}:
            raise fail("internal_error")
        raw_error = next(
            (
                value
                for value in (
                    meta.get("publicErrorCode"),
                    meta.get("errorCode"),
                    row.get("error_code"),
                    data["error"][1] if data["error"] else None,
                )
                if value is not None
            ),
            None,
        )
        code = (
            raw_error
            if isinstance(raw_error, str) and raw_error in SAFE_ERROR_MESSAGES
            else "internal_error"
            if raw_error is not None or turn["state"] == "failed"
            else "cancelled"
            if turn["state"] == "cancelled"
            else None
        )
        high = max(data["high"], meta.get("lastSeq", 0))
        first = max(1, meta.get("firstSeq", 1), high - REPLAY_EVENTS + 1, data["first"] or high + 1)
        if data["high"] != high:
            first = high + 1  # A removed tail is not a replayable window.
        context = SkillContext(
            self.skills, TurnRuntimeState(turn_id, owner, row["session_id"], row["authz_version"])
        )
        request = meta.get("request", {})
        references, unavailable = self._recovery_references(
            owner, request, context, redacted=data.get("redacted", False)
        )
        # Native erasure may scrub the entire request record. Missing evidence
        # is unavailable; never reconstruct erased labels or retry options.
        unavailable |= type(request) is not dict or "message" not in request
        unavailable |= self._report_arguments_unavailable(owner, meta, context)
        payload = dict(
            turnId=turn_id,
            sessionId=row["session_id"],
            state=turn["state"],
            errorCode=code,
            retryable=False,
            settlementState="settled" if row["state"] in {"settled", "released"} else "pending",
            lastEventId=f"{turn_id}:{high}" if high else None,
            eventsUrl=f"/api/agent/turns/{turn_id}/events",
            createdAt=utc_iso(turn["created_at"]),
            completedAt=utc_iso(turn["completed_at"]) if turn["completed_at"] is not None else None,
            userMessageId=data["user"]["message_id"] if data["user"] is not None else None,
            requestedSkill=requested_skill(request),
            references=references,
            excludedFileIds=request.get("excludedFileIds", []) if type(request) is dict else [],
            sourceNotices=[],
            referencesUnavailable=unavailable,
            replayStartSeq=first,
            retryInput=None,
        )
        if (
            turn["state"] in {"failed", "cancelled"}
            and payload["settlementState"] == "settled"
            and not unavailable
            and code in _RETRYABLE_TURN_ERRORS
        ):
            payload["retryInput"] = self._retry_input(owner, session, data, references, context)
            payload["retryable"] = payload["retryInput"] is not None
        self.revalidate_turn_payload(owner, payload)
        return payload

    def _report_arguments_unavailable(self, owner, meta, context):
        request = meta.get("request", {})
        if type(request) is not dict or type(request.get("arguments", {})) is not dict:
            return True
        try:
            self.references.revalidate_arguments(
                owner,
                request.get("tool"),
                request.get("arguments", {}),
                meta.get("reportArgumentVersions"),
                context=context,
            )
            return False
        except (AgentRuntimeError, ValueError, TypeError):
            return True

    def revalidate_turn_payload(self, owner, payload):
        with self.kb_store.connection(owner) as db:
            payload["sourceNotices"] = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT cursor FROM note_sync_cursors WHERE source_app LIKE ? ORDER BY source_app LIMIT 100",
                    ("@local-files:deleted:" + payload["turnId"] + ":%",),
                )
            ]
        session = self._recovery_session(owner, payload["sessionId"])
        row = self._recovery_ledger(
            owner, payload["turnId"], dict(turn=dict(session_id=payload["sessionId"]))
        )
        # Every state must use the current owner-scoped request, including the
        # storage loader's redacted cold view, rather than a previously built DTO.
        payload["requestedSkill"] = None
        if session["archived_at"] is not None:
            with closing_cold_records(
                load_cold_session(self.kb_store, owner, payload["sessionId"], now=self.clock())
            ) as records:
                data = self._cold_turn_data(records, {payload["turnId"]})[payload["turnId"]]
        else:
            try:
                data = self._turn_data(owner, payload["turnId"], ledger=row)
            except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                data = dict(meta={}, user=None)
        meta = data["meta"] if type(data["meta"]) is dict else {}
        request = meta.get("request")
        request_unavailable = (
            data.get("redacted", False) or type(request) is not dict or "message" not in request
        )
        if not request_unavailable:
            payload["requestedSkill"] = requested_skill(request)
        with self.kb_store.connection(owner) as db:
            if db.execute(
                "SELECT 1 FROM kb_tombstones WHERE source_type='turn' AND source_id IN (?,?) AND permanently_blocked=1",
                (payload["turnId"], "turn:" + payload["turnId"]),
            ).fetchone():
                payload.update(
                    references=[],
                    referencesUnavailable=True,
                    retryable=False,
                    retryInput=None,
                    requestedSkill=None,
                )
        context = SkillContext(
            self.skills,
            TurnRuntimeState(payload["turnId"], owner, payload["sessionId"], row["authz_version"]),
        )
        references, unavailable = self._recovery_references(
            owner, dict(references=payload["references"]), context
        )
        payload["references"] = references
        payload["referencesUnavailable"] |= unavailable
        payload["settlementState"] = (
            "settled" if row["state"] in {"released", "settled"} else "pending"
        )
        if payload["retryable"]:
            payload["referencesUnavailable"] |= request_unavailable
            payload["referencesUnavailable"] |= self._report_arguments_unavailable(
                owner, meta, context
            )
            payload["retryInput"] = (
                None
                if payload["referencesUnavailable"] or payload["settlementState"] != "settled"
                else self._retry_input(owner, session, data, references, context)
            )
            payload["retryable"] = payload["retryInput"] is not None
        references, unavailable = self._recovery_references(
            owner, dict(references=payload["references"]), context
        )
        payload["references"] = references
        payload["referencesUnavailable"] |= unavailable
        if unavailable:
            payload.update(retryable=False, retryInput=None)
        self._recovery_session(owner, payload["sessionId"])

    async def turn_status(self, owner, turn_id):
        return self.turn_payload(owner, turn_id)

    def start_turn(self, state):
        if self._closed:
            raise fail("internal_error")
        if getattr(state, "local_context_turn", False):
            # The worker's atomic claim is the execution authority. Avoid a
            # duplicate synchronous pre-read on the streaming event loop.
            if state.task is None and not state.terminal:
                state.task = asyncio.create_task(self._execute(state))
            return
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
            if getattr(state, "local_context_turn", False):
                from .context_work import context_work

                try:
                    await context_work(
                        self,
                        state,
                        lambda worker, snapshot: worker.authorize_state(snapshot, write=True),
                        content=False,
                        cancellable=False,
                    )
                    await self.reconcile_disconnect_deadline(state.turn_id)
                except AgentRuntimeError:
                    state.revoked_event.set()
                    await self.cancel_turn(state.turn_id)
                    return
                await asyncio.sleep(self.streams.tick)
                continue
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
            if getattr(state, "local_context_turn", False):
                from .context_work import context_work

                await context_work(
                    self,
                    state,
                    lambda worker, snapshot: worker._emit_checked(
                        snapshot, event_type, payload, source_ids, retained_source_ids
                    ),
                    content=False,
                )
            else:
                self._emit_checked(state, event_type, payload, source_ids, retained_source_ids)
            state.changed.set()

    def _emit_checked(self, state, event_type, payload, source_ids, retained_source_ids):
        self.check_side_effects(state)
        retained = state.retained_source_ids if retained_source_ids is None else retained_source_ids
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

    def _claim_execution(self, state):
        self.check_side_effects(state)
        # The control writer lock serializes claim/cancel across service instances.
        with self.control_store.transaction() as control:
            ledger = control.execute(
                "SELECT state,started FROM wb_agent_usage_ledger WHERE turn_id=?",
                (state.turn_id,),
            ).fetchone()
            if ledger is None or ledger[0] != "reserved" or ledger[1]:
                return None
            if not control.execute(
                "SELECT 1 FROM wb_agent_stream_leases WHERE turn_id=? AND lease_until>?",
                (state.turn_id, self.clock()),
            ).fetchone():
                return None
            self.ledger.authorize(
                state.owner_user_id,
                state.authz_version,
                write=True,
                auth_session_hash=state.auth_session_hash,
                db=control,
            )
            with self.kb_store.transaction(state.owner_user_id) as db:
                meta = self.journal.metadata(db, state.turn_id)
                if meta.get("cancelRequested"):
                    return None
                claimed = db.execute(
                    "UPDATE agent_turns SET state='running' WHERE turn_id=? AND state='prepared'",
                    (state.turn_id,),
                ).rowcount
                if not claimed:
                    return None
                control.execute(
                    "UPDATE wb_agent_usage_ledger SET state='running',started=1 WHERE turn_id=?",
                    (state.turn_id,),
                )
        return meta

    async def _execute(self, state):
        pieces, paragraphs, saved_citations = [], [], []
        state.answer_progress = dict(
            pieces=pieces, paragraphs=paragraphs, citations=saved_citations
        )
        try:
            if self.memory_config.enabled and not self.legacy_memory_proposals:
                from ..agent_storage.memory_records import migrate_proposals

                if getattr(state, "local_context_turn", False):
                    from .context_work import context_work

                    await context_work(
                        self,
                        state,
                        lambda worker, snapshot: migrate_proposals(
                            worker.kb_store, snapshot.owner_user_id, now=worker.clock()
                        ),
                        content=False,
                    )
                else:
                    migrate_proposals(self.kb_store, state.owner_user_id, now=self.clock())
            await self.wait_connected(state)
            if getattr(state, "local_context_turn", False):
                from .context_work import context_work

                meta = await context_work(
                    self,
                    state,
                    lambda worker, snapshot: worker._claim_execution(snapshot),
                    content=False,
                )
            else:
                meta = self._claim_execution(state)
            if meta is None:
                return
            observe_lifecycle(
                "turn_started", at=self.clock(), turn_id=state.turn_id, status="running"
            )
            state.monitor = asyncio.create_task(self._monitor(state))
            state.local_context_turn = any(
                chip.get("kind") == "local_file"
                for chip in meta.get("request", {}).get("references", [])
            )
            await self.emit(
                state,
                "turn.started",
                dict(
                    sessionId=state.session_id,
                    messageId=f"{state.turn_id}:assistant",
                    reservationId=state.turn_id,
                    requestedSkill=requested_skill(meta.get("request")),
                ),
            )
            await self.emit(state, "thinking.delta", dict(phase="retrieving", status="started"))
            body = meta["request"]
            query = body["message"]
            # A declared replacement must not consume the identity it will erase.
            from .memory_policy import user_assertions

            replacements = user_assertions(query, refs=(), independent=not body.get("references"))
            state.memory_replacements = set()
            replace_candidates = [
                candidate for candidate in replacements.values() if candidate.replace
            ]
            if replace_candidates:
                with self.kb_store.connection(state.owner_user_id) as db:
                    for candidate in replace_candidates:
                        state.memory_replacements.update(
                            "memory:" + row[0]
                            for row in db.execute(
                                "SELECT memory_id FROM agent_memory_meta WHERE scope='global' AND slot_key=? AND condition_key=? AND manual_lock=0",
                                (candidate.slot, candidate.condition),
                            )
                        )
            state.excluded_file_ids = tuple(body.get("excludedFileIds", ()))
            tool = body.get("tool", "kb_decision_search")
            arguments = body.get("arguments", {"query": query})
            if getattr(state, "local_context_turn", False):
                from .context_work import context_work

                references = await context_work(
                    self,
                    state,
                    lambda worker, snapshot: worker.references.resolve(
                        snapshot.owner_user_id,
                        body.get("references", []),
                        context=SkillContext(worker.skills, snapshot),
                        resolved=True,
                    ),
                    content=False,
                )
            else:
                references = self.references.resolve(
                    state.owner_user_id,
                    body.get("references", []),
                    context=SkillContext(self.skills, state),
                    resolved=True,
                )
            state.references = references
            from ..local_files.full_context import prepare_selected_context

            await prepare_selected_context(self, state, query)
            if "tool" not in body:
                for mention, name in (
                    ("@研究查询", "research_query"),
                    ("@拆解报告", "decompose_report"),
                    ("@跨报告对比", "compare_reports"),
                    ("@检索笔记", "note_lookup"),
                    ("@检索公开资料", "public_daily_search"),
                    ("@查询我的反馈", "feedback_lookup"),
                ):
                    if query.lstrip().startswith(mention):
                        tool = name
                        tail = query.lstrip().removeprefix(mention).strip()
                        arguments = (
                            {"query": tail, "days": 30}
                            if name == "research_query"
                            else {"query": tail}
                            if name in {"note_lookup", "public_daily_search", "feedback_lookup"}
                            else {"focus": tail}
                            if name == "compare_reports"
                            else {}
                        )
                        break
            arguments = self.skills.reference_arguments(tool, arguments, references)
            state.answer_tool = tool
            if tool == "kb_decision_search" and not (
                getattr(state, "full_file_context", None)
                and all(chip["kind"] == "local_file" for chip in references)
            ):
                # Attached private references enter the same lineage fence as retrieved evidence.
                def attach_sources(context):
                    from .context_work import check_cancelled

                    service, snapshot = context.runtime.service, context.state
                    with service.kb_store.connection(snapshot.owner_user_id) as db:
                        refs = set()
                        for chip in snapshot.references:
                            check_cancelled(snapshot)
                            if chip["kind"] == "local_file":
                                refs.add("local_file:" + chip["fileId"])
                            if chip["kind"] in {"report", "section", "note"}:
                                if chip["kind"] == "note":
                                    refs.add("note:" + chip["noteId"])
                                else:
                                    for node_id in chip["nodeIds"]:
                                        check_cancelled(snapshot)
                                        row = db.execute(
                                            "SELECT * FROM kb_nodes WHERE node_id=?", (node_id,)
                                        ).fetchone()
                                        if row is None:
                                            raise fail("not_found")
                                        refs.update(
                                            context.runtime.authorize_node(context, db, row)[0]
                                        )
                        service.track_sources(snapshot, refs)
                        service.verify_sources(snapshot, refs, db=db)

                await SkillContext(self.skills, state).run_sync(attach_sources, content=False)
            file_settings = None
            if tool == "kb_decision_search" and getattr(state, "full_file_context", None):
                file_settings = await SkillContext(self.skills, state).run_sync(
                    lambda context: context.runtime.settings(context), content=False
                )
            if file_settings is not None and not any(file_settings.values()):
                evidence = SkillOutput(
                    dict(mode="selected_files", hits=[]), tuple(state.source_ids)
                )
            else:
                evidence = await self.skills.call(state, tool, arguments)
            selected_public = [
                self.references.public_selection(chip)
                for chip in references
                if chip["kind"] == "public_selection"
            ]

            def private_selections(context):
                from .context_work import check_cancelled

                service, snapshot = context.runtime.service, context.state
                selected = []
                for chip in snapshot.references:
                    check_cancelled(snapshot)
                    if chip["kind"] == "section" and "anchor" in chip:
                        selected.append(
                            service.references.private_selection(
                                snapshot.owner_user_id, chip, context=context
                            )
                        )
                if selected:
                    if not context.runtime.settings(context)["use_reports"]:
                        raise SkillNotAllowedError()
                    with service.kb_store.connection(snapshot.owner_user_id) as db:
                        selected_refs = set()
                        for item in selected:
                            for node_id in item["nodeIds"]:
                                check_cancelled(snapshot)
                                row = db.execute(
                                    "SELECT * FROM kb_nodes WHERE node_id=?", (node_id,)
                                ).fetchone()
                                if row is None:
                                    raise fail("not_found")
                                selected_refs.update(
                                    context.runtime.authorize_node(context, db, row)[0]
                                )
                        service.track_sources(snapshot, selected_refs)
                        service.verify_sources(snapshot, selected_refs, db=db)
                return selected

            selected_private = await SkillContext(self.skills, state).run_sync(
                private_selections, content=False
            )
            if selected_public:
                if not self.skills.settings(SkillContext(self.skills, state))["use_public_daily"]:
                    raise SkillNotAllowedError()
                for item in selected_public:
                    self.register_public_source(state, item["target"], item["highlightText"])
            if selected_public or selected_private:
                evidence.data = dict(
                    evidence.data,
                    selectedContent=self.skills.bounded_items(
                        "items",
                        [
                            dict(target=item["target"], excerpt=item["highlightText"])
                            for item in [*selected_public, *selected_private]
                        ],
                    ),
                )
            if getattr(state, "full_file_context", None):
                evidence.data = dict(evidence.data, selectedFiles=state.full_file_context)
                evidence.citations = tuple(
                    [
                        *evidence.citations,
                        *(
                            dict(resourceId=segment["resourceId"])
                            for file in state.full_file_context
                            for segment in file["segments"]
                        ),
                    ]
                )
            await self.emit(state, "thinking.delta", dict(phase="retrieving", status="completed"))
            context = SkillContext(self.skills, state)
            if self.answer_generator is None or (
                tool == "auto_retrieval"
                and not getattr(state, "full_file_context", None)
                and (evidence.data.get("clarification") or evidence.data.get("modelPlanningFailed"))
            ):
                answer = (
                    dict(text="暂时无法生成回答。", paragraphIndex=0)
                    if getattr(state, "full_file_context", None)
                    else deterministic_answer(evidence, tool, request=body)
                )
            else:
                await context.checkpoint()
                if getattr(state, "local_context_turn", False):
                    from .context_work import context_work

                    await context_work(
                        self,
                        state,
                        lambda worker, snapshot: worker.verify_sources(
                            snapshot, snapshot.source_ids
                        ),
                        content=False,
                    )
                else:
                    self.verify_sources(state, state.source_ids)
                answer = self.answer_generator(context=context, query=query, evidence=evidence)
                if inspect.isawaitable(answer):
                    answer = await answer
            proposals, citations = [], []
            attached_identities = set()

            async def consume(value):
                if isinstance(value, str):
                    value = {"text": value}
                if type(value) is not dict or set(value) - {
                    "text",
                    "citations",
                    "memory_proposals",
                    "paragraphIndex",
                }:
                    raise fail("invalid_request")
                text = value.get("text", "")
                new_proposals = value.get("memory_proposals", [])
                new_citations = value.get("citations", [])
                index = value.get("paragraphIndex")
                if (
                    not isinstance(text, str)
                    or type(new_proposals) is not list
                    or any(not isinstance(body, str) for body in new_proposals)
                    or type(new_citations) is not list
                ):
                    raise fail("invalid_request")
                if index is not None:
                    if type(index) is not int or not 0 <= index <= len(paragraphs) or index >= 4096:
                        raise fail("invalid_request")
                    if index == len(paragraphs):
                        paragraphs.append(dict(text="", citations=[]))
                    paragraph = paragraphs[index]
                    wire_text = ("\n\n" if index and not paragraph["text"] and text else "") + text
                    paragraph["text"] += text
                else:
                    wire_text = text
                pieces.append(wire_text)
                refs = tuple(state.source_ids)
                extra = {"sourceArchived": False} if refs else {}
                if index is not None:
                    extra["paragraphIndex"] = index
                for payload in split_message_delta_chunks(
                    wire_text,
                    turn_id=state.turn_id,
                    message_id=f"{state.turn_id}:assistant",
                    at=self.clock(),
                    payload_extra=extra,
                ):
                    await self.emit(state, "message.delta", payload, source_ids=refs)
                proposals.extend(new_proposals)
                if index is None:
                    citations.extend(new_citations)
                    return
                for citation in new_citations:
                    if type(citation) is not dict:
                        continue
                    identity = (index, citation.get("resourceId"), citation.get("url"))
                    if identity in attached_identities:
                        continue
                    catalog = getattr(state, "answer_source_catalog", None)
                    if catalog is not None and citation not in catalog.values():
                        continue
                    try:
                        from .context_work import context_work

                        validated, refs = await context_work(
                            self,
                            state,
                            lambda worker, snapshot: worker.validate_citation(snapshot, citation),
                            content=False,
                        )
                    except AgentRuntimeError:
                        # Invalid numbering drops only this entry; revocation still fences the answer.
                        self.verify_sources(state, state.source_ids)
                        continue
                    attached_identities.add(identity)
                    attached = dict(
                        messageId=f"{state.turn_id}:assistant",
                        citationId=str(uuid4()),
                        paragraphIndex=index,
                        **validated,
                    )
                    await self.emit(state, "citation.attached", attached, source_ids=refs)
                    saved_citations.append(attached)
                    paragraph["citations"].append(attached)

            answer_error = None
            if hasattr(answer, "__aiter__"):
                try:
                    async for piece in answer:
                        await consume(piece)
                except AgentRuntimeError as exc:
                    if (
                        exc.code
                        not in {
                            "answer_timeout",
                            "answer_stream_interrupted",
                            "answer_invalid_response",
                            "provider_unavailable",
                            "rate_limited",
                        }
                        or not "".join(pieces).strip()
                    ):
                        raise
                    answer_error = exc
                finally:
                    close = getattr(answer, "aclose", None)
                    if close is not None:
                        await close()
            else:
                await consume(answer)
            if not "".join(pieces).strip():
                self.journal.update_metadata(
                    state.owner_user_id,
                    state.turn_id,
                    answerDiagnostics=dict(
                        stage="answer", error_code="empty_answer", error_kind="empty_answer"
                    ),
                )
                raise fail("answer_empty")
            for citation in citations:
                from .context_work import context_work

                validated, refs = await context_work(
                    self,
                    state,
                    lambda worker, snapshot: worker.validate_citation(snapshot, citation),
                    content=False,
                )
                attached = dict(
                    messageId=f"{state.turn_id}:assistant", citationId=str(uuid4()), **validated
                )
                await self.emit(state, "citation.attached", attached, source_ids=refs)
                saved_citations.append(attached)
            await self.wait_connected(state)
            async with state.lock:

                def persist(worker, snapshot):
                    worker._persist_generated_answer(
                        snapshot,
                        "".join(pieces),
                        paragraphs,
                        saved_citations,
                        proposals,
                        complete=answer_error is None,
                        draft_error=answer_error.code if answer_error is not None else None,
                    )

                if getattr(state, "local_context_turn", False):
                    from .context_work import context_work

                    await context_work(self, state, persist, content=False)
                else:
                    persist(self, state)
            if answer_error is not None:
                raise answer_error
            from .memory_extraction import extract

            candidates = await extract(
                self,
                state,
                query=query,
                answer="".join(pieces),
                evidence=evidence,
                cited={c["resourceId"] for c in saved_citations if "resourceId" in c},
            )
            async with state.lock:
                if not state.terminal:
                    if getattr(state, "local_context_turn", False):
                        from .context_work import context_work

                        await context_work(
                            self,
                            state,
                            lambda worker, snapshot: worker._complete_answer(snapshot, candidates),
                            publish=("terminal", "allow_new_side_effects"),
                            content=False,
                        )
                        state.changed.set()
                    else:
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
                        if paragraphs and "".join(pieces).strip():
                            try:
                                self._persist_generated_answer(
                                    state,
                                    "".join(pieces),
                                    paragraphs,
                                    saved_citations,
                                    complete=False,
                                    draft_error=code
                                    if code
                                    in {
                                        "answer_timeout",
                                        "answer_stream_interrupted",
                                        "answer_invalid_response",
                                        "provider_unavailable",
                                        "rate_limited",
                                    }
                                    else None,
                                )
                            except AgentRuntimeError:
                                pass
                        await self._finish_locked(state, "failed", code)
        finally:
            # Full source text is request-local, never a completed-turn memory cache.
            state.full_file_context = []
            state.full_file_context_bytes = None
            state.prepared_local_context = None
            state.required_answer_data = {}
            state.answer_source_catalog = {}
            state.answer_progress = None

    def _persist_generated_answer(
        self,
        state,
        answer_body,
        paragraphs,
        saved_citations,
        proposals=(),
        *,
        complete=True,
        disconnected=False,
        draft_error=None,
    ):
        from .answer_paragraphs import paragraph_ranges

        with self.kb_store.connection(state.owner_user_id) as db:
            metadata = self.journal.metadata(db, state.turn_id)
            if metadata.get("answerPersisted") or metadata.get("answerDraft"):
                return
        if draft_error is not None:
            prefix = "未完成草稿（流式中断，不可作为最终结论）\n\n"
            answer_body = prefix + answer_body
            if paragraphs:
                # Keep the model's paragraph indexes and citation ownership. The
                # draft notice is visible in both body and paragraph-based history.
                paragraphs = [
                    dict(paragraphs[0], text=prefix + paragraphs[0]["text"]),
                    *paragraphs[1:],
                ]
        if disconnected:
            self.authorize_state(state, write=True)
        else:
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
                current = db.execute(
                    "SELECT state FROM agent_turns WHERE turn_id=?", (state.turn_id,)
                ).fetchone()
                if current is None or current[0] in TERMINAL_STATES:
                    raise fail("stream_conflict")
                if not disconnected:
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
                    if db.execute("SELECT 1 FROM kb_sources WHERE source_key=?", (ref,)).fetchone()
                }
                self.kb_store.append_message(
                    state.owner_user_id,
                    state.session_id,
                    answer_body,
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
                if (
                    complete
                    and self.legacy_memory_proposals
                    and not any(ref.startswith("local_file:") for ref in state.source_ids)
                ):
                    self._memories(state, proposals)
                self.journal.update_metadata(
                    state.owner_user_id,
                    state.turn_id,
                    answerPersisted=complete,
                    answerPartialPersisted=not complete,
                    answerCitations=saved_citations,
                    **({"answerParagraphs": paragraph_ranges(paragraphs)} if paragraphs else {}),
                    **(
                        {"answerDraft": dict(state="incomplete", errorCode=draft_error)}
                        if draft_error is not None
                        else {}
                    ),
                )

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
        try:
            return self.validate_citations(state, [citation])[0]
        except AgentRuntimeError as exc:
            if (
                exc.code == "stream_resume_unavailable"
                and type(citation) is dict
                and citation.get("resourceId") not in state.public_sources
            ):
                raise fail("not_found") from None
            raise

    def validate_citations(self, state, citations, *, ignore_invalid=False):
        """Validate unique request identities on one fresh control/private snapshot."""
        from .context_work import check_cancelled

        if len(citations) > 16384:
            raise fail("invalid_request")
        with (
            self.control_store.connection() as control,
            self.kb_store.connection(state.owner_user_id) as db,
            self._citation_snapshot(control),
            self._citation_snapshot(db),
        ):
            self.authorize_state(state, write=True, db=control)
            try:
                self.kb_store._session(db, state.session_id, writable=False)
            except ValueError:
                raise fail("not_found") from None
            from ..local_files.policy import verify_selected_versions

            verify_selected_versions(db, control, state)
            checks, results, refs, excerpts = [], [], set(state.source_ids), set()
            for citation in citations:
                check_cancelled(state)
                check_count = len(checks)
                try:
                    result = self._validate_citation(state, citation, db, control, checks)
                except AgentRuntimeError:
                    if not ignore_invalid:
                        raise
                    del checks[check_count:]
                    result = None
                results.append(result)
            for own, is_excerpt in checks:
                refs.update(own)
                if is_excerpt:
                    excerpts.update(own)
            retained = (refs - excerpts) & (
                state.retained_source_ids
                | {ref for own, is_excerpt in checks if not is_excerpt for ref in own}
            )
            self.verify_sources(
                state, refs, retained_source_ids=retained, db=db, control=control, authorized=True
            )
            self.track_sources(state, refs, retained)
            return results

    @staticmethod
    @contextmanager
    def _citation_snapshot(db):
        nested = db.in_transaction
        if not nested:
            db.execute("BEGIN")
        try:
            yield
        finally:
            if not nested:
                db.rollback()

    def _validate_citation(self, state, citation, db, control, checks):
        if (
            type(citation) is not dict
            or set(citation) - {"url", "resourceId"}
            or len(citation) != 1
        ):
            raise fail("invalid_request")
        if "url" in citation:
            return {"url": public_url(citation["url"])}, ()
        clean_string(citation["resourceId"])
        published = state.public_sources.get(citation["resourceId"])
        if published is not None:
            checks.append(({published["sourceKey"]}, True))
            return {
                "resourceId": citation["resourceId"],
                "publicTarget": published["target"],
                "title": published["title"],
            }, (published["sourceKey"],)
        row = db.execute(
            "SELECT * FROM kb_nodes WHERE node_id=?", (citation["resourceId"],)
        ).fetchone()
        if row is None:
            raise fail("not_found")
        try:
            refs, _ = self.skills.authorize_node(
                SkillContext(self.skills, state),
                db,
                row,
                control=control,
                source_checks=checks,
            )
        except AgentRuntimeError:
            raise fail("not_found") from None
        from ..local_files.policy import citation_fields

        fields = citation_fields(db, row["node_id"])
        if fields and row["node_id"] not in getattr(state, "local_file_evidence", set()):
            raise fail("not_found")
        citation = dict(citation, **fields)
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
                    from ..local_files.retrieval import filter_refs

                    # Index only history allowed by this turn's selection/exclusions.
                    # An unrelated older file must not fail an otherwise valid answer.
                    filter_refs(SkillContext(self.skills, state), db, sources)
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
        progress = getattr(state, "answer_progress", None)
        if progress and progress["paragraphs"] and "".join(progress["pieces"]).strip():
            try:
                self._persist_generated_answer(
                    state,
                    "".join(progress["pieces"]),
                    progress["paragraphs"],
                    progress["citations"],
                    complete=False,
                    disconnected=True,
                )
            except (AgentRuntimeError, asyncio.CancelledError):
                # Revocation/deletion and another terminal writer always win.
                pass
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
                "local_file_context_too_large",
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
                state.owner_user_id,
                state.turn_id,
                errorCode=ledger_code,
                publicErrorCode=error_code
                if error_code in SAFE_ERROR_MESSAGES
                else "internal_error",
                completionPending=True,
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

    def session_detail(
        self, owner, session_id, *, include_messages=True, turns_cursor=None, turns_limit=50
    ):
        session = self._recovery_session(owner, session_id)
        if session.get("title_origin") == "pending" and session["archived_at"] is None:
            from ..agent_storage.session_titles import summarize_title

            with self.kb_store.connection(owner) as db:
                first = db.execute(
                    "SELECT body FROM agent_messages WHERE session_id=? AND role='user' AND trim(body)<>'' ORDER BY created_at,message_id LIMIT 1",
                    (session_id,),
                ).fetchone()
            if first:
                session = dict(session, title=summarize_title(first[0]))
        cold_data = {}
        initial_cold_links = None
        if not include_messages:
            if session["archived_at"] is not None:
                # Stream only a count; never materialize cold turn/request bodies
                # for the index or run the recovery projection for summaries.
                with iter_cold_session(
                    self.kb_store, owner, session_id, now=self.clock()
                ) as records:
                    message_count = sum(record["table"] == "agent_messages" for record in records)
            else:
                with self.kb_store.connection(owner) as db:
                    message_count = db.execute(
                        "SELECT count(*) FROM agent_messages WHERE session_id=?", (session_id,)
                    ).fetchone()[0]
            messages = []
        elif session["archived_at"] is not None:
            with closing_cold_records(
                load_cold_session(self.kb_store, owner, session_id, now=self.clock())
            ) as records:
                messages = [
                    record["row"] for record in records if record["table"] == "agent_messages"
                ]
                skills = {
                    record["row"]["turn_id"]: requested_skill(
                        json.loads(record["row"]["output_json"] or "{}").get("request")
                    )
                    for record in records
                    if record["table"] == "agent_tool_calls"
                    and record["row"]["call_id"] == record["row"]["turn_id"] + ":runtime"
                }
                for message in messages:
                    message["requested_skill"] = skills.get(message["turn_id"])
                message_count = len(messages)
                turns, next_cursor = self.sessions.turn_page(
                    owner,
                    session_id,
                    turns_cursor=turns_cursor,
                    turns_limit=turns_limit,
                    records=records,
                )
                cold_data = self._cold_turn_data(records, {turn["turn_id"] for turn in turns})
                cold_index = index_cold_history_links(records)
                initial_cold_links = {
                    message["message_id"]: restore_links(
                        self, owner, session, message, cold_index=cold_index
                    )
                    for message in messages
                }
                del cold_index
        else:
            with self.kb_store.connection(owner) as db:
                messages = [
                    dict(row)
                    for row in db.execute(
                        "SELECT m.*, json_extract(t.output_json, '$.request.tool') AS requested_skill, "
                        "json_type(t.output_json, '$.request.arguments.automatic') = 'true' AS automatic_skill "
                        "FROM agent_messages m LEFT JOIN agent_tool_calls t ON t.call_id=m.turn_id||':runtime' "
                        "WHERE m.session_id=? ORDER BY m.created_at,m.message_id",
                        (session_id,),
                    )
                ]
                message_count = len(messages)
            turns, next_cursor = self.sessions.turn_page(
                owner, session_id, turns_cursor=turns_cursor, turns_limit=turns_limit
            )
        with self.kb_store.connection(owner) as db:
            refs = [
                row[0]
                for row in db.execute(
                    "SELECT source_id FROM agent_source_refs WHERE target_type='session' AND target_id=?",
                    (session_id,),
                )
            ]
        try:
            self.journal.verify_sources(owner, refs, session_id=session_id)
        except AgentRuntimeError:
            session.update(title="", summary="", notepad_json="{}")
        if not include_messages:
            # Index DTOs expose only the checked session header and a count.
            # Do not load/revalidate every message body just to discard it.
            self._recovery_session(owner, session_id)
            return session_payload(session, message_count)
        turn_payloads = [
            self.turn_payload(owner, turn["turn_id"], _data=cold_data.get(turn["turn_id"]))
            for turn in turns
        ]
        for message in messages:
            try:
                with self.kb_store.connection(owner) as db:
                    refs, _ = message_sources(self, owner, session_id, db, message)
                    from .message_citations import message_citations

                    message["citations"], message["citation_notice"] = message_citations(
                        self, db, message, refs
                    )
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
                citations=message.get("citations", []),
                citationNotice=message.get("citation_notice"),
                createdAt=utc_iso(message["created_at"]),
                sourceRedacted=bool(message.get("source_redacted", False)),
                requestedSkill=requested_skill(
                    dict(
                        tool=message.get("requested_skill"),
                        arguments={"automatic": bool(message.get("automatic_skill"))},
                    )
                )
                if message["role"] == "user" and not message.get("source_redacted")
                else None,
            )
            for message in messages
        ]
        result = dict(
            **session_payload(session, len(normalized)),
            messages=normalized,
            turns=turn_payloads,
            turnsNextCursor=next_cursor,
        )
        self.revalidate_session_detail(owner, result, initial_cold_links=initial_cold_links)
        return result

    def revalidate_session_detail(self, owner, result, *, initial_cold_links=None):
        """Last content gate, also called after the router's final auth check."""
        session_id = result["sessionId"]
        session = self._recovery_session(owner, session_id)
        for turn in result["turns"]:
            self.revalidate_turn_payload(owner, turn)
        with ExitStack() as resources:
            cold_index = None
            archived = session["archived_at"] is not None
            if archived and initial_cold_links is None and result["messages"]:
                records = resources.enter_context(
                    closing_cold_records(
                        load_cold_session(self.kb_store, owner, session_id, now=self.clock())
                    )
                )
                cold_index = index_cold_history_links(records)
            db = resources.enter_context(self.kb_store.connection(owner))
            refs = [
                row[0]
                for row in db.execute(
                    "SELECT source_id FROM agent_source_refs WHERE target_type='session' AND target_id=?",
                    (session_id,),
                )
            ]
            try:
                self.journal.verify_sources(owner, refs, session_id=session_id, db=db)
            except AgentRuntimeError:
                result["title"] = ""
            for message in result["messages"]:
                source = dict(
                    turn_id=message["turnId"],
                    message_id=message["messageId"],
                    source_refs_json=json_line(message["sourceRefs"]),
                    role=message["role"],
                    source_redacted=message["sourceRedacted"],
                    body=message["body"],
                )
                try:
                    message_sources(self, owner, session_id, db, source)
                    if not archived:
                        current = db.execute(
                            "SELECT body,source_refs_json FROM agent_messages WHERE message_id=? AND session_id=?",
                            (message["messageId"], session_id),
                        ).fetchone()
                        if (
                            current is None
                            or current["body"] != message["body"]
                            or json.loads(current["source_refs_json"]) != message["sourceRefs"]
                        ):
                            raise fail("stream_resume_unavailable")
                    if message["sourceRedacted"]:
                        message.pop("paragraphs", None)
                        message.update(citations=[], references=[])
                    elif archived and initial_cold_links is not None:
                        message.update(initial_cold_links[message["messageId"]])
                    else:
                        message.update(
                            restore_links(self, owner, session, source, cold_index=cold_index)
                        )
                except AgentRuntimeError:
                    message.pop("paragraphs", None)
                    message.update(
                        body="",
                        sourceRefs=[],
                        sourceRedacted=True,
                        requestedSkill=None,
                        citations=[],
                        references=[],
                        citationNotice=None,
                    )
        self._recovery_session(owner, session_id)
