"""Private Notes, scoped credentials, and consent-controlled memory routes."""

from .api import NotesRoute, build_agent_notes_router
from .hmac_auth import (
    HMACAuthenticator,
    IntegrationPrincipal,
    canonical_string,
    generate_nonce,
    sign_request_headers,
    verify,
)
from .memories_api import MemoriesService
from .pull_sync import (
    NotesPullSyncRunner,
    PullSyncProviderConfig,
    parse_pull_sync_providers,
    validate_pull_base_url,
)
from .rate_limit import BoundedRateLimiter, NotesSecurityLimits
from .secret_resolver import EnvOrFileIntegrationSecretResolver, SecretNotFoundError
from .service import NotesService
from .validation import (
    NotesError,
    NoteValidationError,
    parse_strict_json_bytes,
    validate_batch,
    validate_identity,
    validate_note_event,
)

__all__ = [
    "BoundedRateLimiter",
    "NotesSecurityLimits",
    "EnvOrFileIntegrationSecretResolver",
    "SecretNotFoundError",
    "NotesPullSyncRunner",
    "PullSyncProviderConfig",
    "parse_pull_sync_providers",
    "validate_pull_base_url",
    "generate_nonce",
    "sign_request_headers",
    "HMACAuthenticator",
    "IntegrationPrincipal",
    "MemoriesService",
    "NoteValidationError",
    "NotesError",
    "NotesRoute",
    "NotesService",
    "build_agent_notes_router",
    "canonical_string",
    "parse_strict_json_bytes",
    "validate_batch",
    "validate_identity",
    "validate_note_event",
    "verify",
]
