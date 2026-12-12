# Website backend

Independent Python3.11+ research_workbench package, no SAGE or upstream checkout.
Common modules originate from reviewed e485fd1 composition. The complete website
includes reviewed T01 auth and T02 owned-research/durable-delivery modules; the
frontend remains at repository root. No upstream Python package is required.

Install: python -m pip install -e ./server[dev]
Backend tests: cd server && python -m pytest
See INTERNAL_EXECUTION_V1.md for server protocol and parallel module exports.
The website owns accounts, sessions, admission, limits, the single usage ledger,
research/report ownership, access, retention and audit. The separate engine owns
only authenticated execution and its independent execution database.
Model credentials/generation code belong only to the separate engine.
No private backend data/configuration belongs under public.

Archive v3 uses nineteen website tables plus one private main file per actual format.
Owner reading ends exactly thirty days after original engine completion; undeleted cold
archives remain available through current-admin explicit read-only routes. Owner deletion
wins for every role and queues durable physical purge. Ordinary owner routes never gain an
admin write/delete bypass. See ARCHIVE_STORAGE_V3.md for the fixed module/API contract.

## Independent operation and configuration

The website is an actual Python process, while public Pages is static only. Keep the
existing private workbench origin for page/API/OAuth callback, cookie host/path semantics,
and business SQLite. The browser never receives an internal service token.

Website:
- install python -m pip install -e ./server[dev] in its own environment (no SAGE/upstream).
- build frontend with Node22: node scripts/build-workbench.mjs --output /absolute/new/web.
- validate python -m research_workbench.runner --config /absolute/private/site.json --check.
- run the same command without --check, with --port for the reviewed loopback listener.

The private mode0600 site JSON includes WORKBENCH_ORIGIN/DATA_DIR/WEB_DIR, the existing
WORKBENCH_GITHUB_CLIENT_ID/SECRET/BOOTSTRAP_GITHUB_ID and other existing website policies.
WORKBENCH_ARTIFACT_ROOT defaults to DATA_DIR/report-artifacts, must be private and outside
all static content. Production WORKBENCH_REPORT_DAYS is fixed at30; old90-day configuration
requires explicit review during offline migration, not a silent startup reinterpretation.
Add WORKBENCH_ENGINE_ORIGIN/TOKEN/GENERATION_CONFIG for the separate fixed execution service.
EngineConfig absence preserves authenticated history; generation readiness is unavailable.
HTTPS_PROXY/NO_PROXY must be explicitly configured when needed; ambient proxies are
discarded. Preserve the original proxy settings privately. Never include model credentials
in site JSON: the website runner rejects them. Never set engine credentials as VITE values.

Engine installation/startup is in this website repository: see ../engine/README.md.
It is a separate research_execution package/environment; only its fixed unmodified daily
program dependency supplies the original generation algorithms and model backends. The engine uses a separate private directory
and executions.sqlite3, cannot read the website account database, and serves no browser
login or public report routes. Keep both listeners private; any reverse proxy must protect
internal routes and omit request query/body/Cookie/Authorization from logs.

## Safe archive migration, backup and recovery

The approved archive change is isolated implementation/rehearsal only; real schema migration,
actual permission switching and existing8767/8768 service changes require separate authority.
The earlier login-only build is an independent reviewed version, not a schema3 rollout.

Use ARCHIVE_MIGRATION.md and ARCHIVE_BACKUP.md. Existing schema2 is refused before auth,
WAL/schema or maintenance writes. A new site initializes schema3 only with the complete
research module. Offline stage requires a private new candidate and a latest consistent backup;
original bytes, IDs, valid sessions/CSRF, ledger/keys/executions and deletion facts are checked
BEFORE legacy big columns are cleared from the candidate. The original source stays intact.
A pending marker blocks service startup and cannot be bypassed by manually removing it.

A future real transition additionally requires stopped business/maintenance writers, drained
executions, prevented automatic restart, original OS lock and fresh consistent backup before
candidate writes. The tool only verifies conditions; it never stops/masks or promotes services.
Keep private OAuth, model/internal settings and original proxy modifications unchanged.

Complete backup includes SQLite, every referenced format and hash, and independent latest
facts. The old SQLite-only command rejects a file catalog. Recovery uses verified current
metadata plus matching immutable backup bytes; newer jobs/files/ledger/keys/revisions are
preserved, latest deletion wins and old sessions are revoked. If authoritative latest metadata
is missing/corrupt, do not infer lost post-backup facts or promote an old snapshot automatically.
Normal program migration intentionally preserves original valid sessions instead.

Recovered startup stays read-only through recovery-block-generations.json. The explicit
reconcile-archive-recovery operation uses authenticated GETs for original execution IDs,
refusing missing known IDs, revision/started/terminal regression or unsatisfied cancellation.
It never submits, cancels or ACKs during proof. Only reviewed --execute removes the block;
engine unavailability leaves it in place. Never launch an old worker against schema3 or
restore an old engine database in a way that replays a paid execution.

## Reviewed backend release artifact

From clean final source use:
python server/scripts/build-backend.py --output /absolute/new/backend-release

The tool runs uv build --wheel, rejects dirty source and existing output, checks the wheel
contains no execution/database/private files and no upstream/SAGE dependency, and writes
workbench-backend-release.json with exact source SHA, declared dependencies, module hashes
and wheel SHA256. Install the wheel in a new website-only environment and verify the
receipt before a reviewed transition. Build the frontend at the same final website SHA
with the existing workbench builder; preserve all three receipts at the same website SHA, plus the fixed daily-program SHA.
This creates artifacts only, never starts/promotes a service or edits private config.

## CI trust boundary

The backend job runs the standalone website suite with no upstream checkout. A
separate engine-integration job installs this repository engine package and pins the
unmodified daily-program baseline. It runs the website and engine through actual TCP in
independent environments, including the real runner/query/HTML/PDF path with controlled
external HTTP providers. No daily PR87 service package is installed. It uses the existing DAILY_REPORT_ARTIFACT_TOKEN for
upstream Contents read; the website-scoped default token cannot read a private
research repository. Missing or insufficient access fails that integration job
explicitly; it is never reported as a passed test. The ordinary frontend checks
still run, while Pages deployment additionally requires engine-integration success.
This change creates no token and expands no existing token permission.

## Operation records and filters

The management operation table includes member creation (shown as 新增用户),
disable, re-enable, and limit changes, alongside account and research lifecycle
events. New member changes write member.disable, member.enable, or
member.limits.update in the same transaction as the change. One request changing
both status and limits records both facts. No-op updates record member.update
with unchanged. Historical member.update rows remain generic: the service does
not infer or backfill which setting was changed. Existing member.admit rows
already mean a newly inserted member and are labelled 新增用户.

GET /api/admin/audit keeps current administrator authorization and no-store.
Optional filters are action (exact recorded action, or member for all member
management), actor, target, result, from and until. Actor/target accept a stable
member ID or current GitHub username, optionally prefixed with @; usernames
match without case sensitivity. Only the Chinese value 系统 denotes a system
actor, so a GitHub account named system remains filterable as a member.
Result categories are success, failed, denied, unchanged and unknown; job.fail
is a failure even when the audit insert result says ok.
The from/until bounds require timezone-aware datetimes and mean inclusive start,
exclusive end. The UI converts selected dates to their existing local-day range
and includes the whole cutoff date. Invalid or reversed ranges are rejected.

Filtering happens across both audit sources before total, limit and offset are
calculated. Loading more uses the same filters. Responses contain operation
metadata only, never question/report bodies, OAuth tokens or raw exceptions.
No schema, retention policy, member permissions or usage accounting changed.


## Owner-private local files (#174)

The v4 app mounts `/api/agent/local-files` and administrator upload limits.
Uploads use a raw file body with filename + exactly one sessionId/studyId query parameter,
Cookie, Origin, CSRF and Idempotency-Key. Limits are stored in wb_runtime_meta; private
originals live under private-agents/<owner>/local-files, never the static root. The owner
schema extension is additive and upgraded before access. Versioned locations, coverage,
knowledge nodes and FTS publish in one transaction; leases survive restart. Reusing files,
notes and positions never reparses. Explicit retryMissing can publish a new version while
preserving historical locations. Deletion uses the existing durable revocation authority,
and v4 backup manifests include validated local_file_original entries.

Install server dependencies, plus Tesseract + required language packs for local OCR.
Parsing uses at most two child processes by default, each with 1536 MiB address-space,
150-second CPU and 180-second wall-clock limits, 300 pages and 1,000,000 extracted characters.
OCR uncertainty is withheld until reviewed; usable text can publish with explicit coverage
and configuration/service gaps. Pure-scan PDFs are outside the first release.

`WORKBENCH_LOCAL_FILES_CONCURRENCY` (1-4), `WORKBENCH_LOCAL_FILES_TIMEOUT_SECONDS` (1-600),
`WORKBENCH_LOCAL_FILES_OCR_COMMAND` and `WORKBENCH_LOCAL_FILES_OCR_LANGUAGES` configure
controlled processing. Optional VISION_URL, VISION_MODEL and VISION_KEY under the same
WORKBENCH_LOCAL_FILES_ prefix configure an OpenAI-compatible vision provider. Image egress
is loopback-only unless an authorized operator explicitly sets VISION_REMOTE_APPROVED=1
after reviewing permission for that endpoint and material. No answer-model endpoint is
implicitly reused for private images. Missing configuration remains explicit coverage,
not fabricated OCR or successful visual review.

For isolated development only: `python server/scripts/local-files-dev.py` creates a
private `.local-files-dev` directory, real local login credentials and an actual app on
127.0.0.1:8769 for the browser origin http://127.0.0.1:5173. The generated password is
written only to `.local-files-dev/admin-password.txt`. Configure the frontend proxy for
/api, /auth and /notes with changeOrigin=false. Generate synthetic fixtures with
`python server/scripts/local-files-samples.py`, then exercise actual TCP with
`python server/scripts/verify-local-files-http.py`. These scripts never use production
configuration, public data, live model credentials or a fake identity request header.

### Member limits, retry and page-first readers

`GET /api/admin/members` and the existing member PATCH return
`local_file_bytes_limit` and `local_file_count_limit` as saved positive integers.
Omitting a field preserves it; null is rejected atomically with 422. Site
`accountBytes`/`accountFiles` are defaults for newly created members only, while
`singleFileBytes` continues to govern new uploads for every member. The additive
`@local-files:member-limits:v2` migration fills only missing components once and
preserves existing explicit values, member identities and sessions. Lowering a
member limit does not remove originals or their existing reading permissions.

Explicit `retryMissing: true` records a base version and a bounded page/region
plan on the existing parse job. Successful regions are reused; the new locations,
coverage, FTS and current-version pointer publish atomically. Old versioned
citations remain valid. When the recorded gaps cannot define a trustworthy
partial plan, the job records its reason and falls back to full parsing. Worker
slots refill independently without increasing the configured concurrency limit.

`GET /api/agent/local-files/{fileId}/reader` returns only
`{file:{fileId,filename,format,byteLength,parseVersion,totalPages}}`.
It accepts `sessionId` or `studyId`; omitting both means owner management.
The normal detail route retains complete processing diagnostics.

`GET`/`HEAD /api/agent/local-files/{fileId}/pages/{page}` requires a published
`parseVersion` and either the original `sessionId` or explicit `manage=true`.
It rechecks authentication, current scope, deletion and version validity before
returning a disposable single-page PDF. Page numbers remain physical pages of the
original, with the same coordinates, fonts, crop box and rotation. Extraction
runs in a bounded child with two non-queued slots, a 12-second timeout, 512 MiB
address-space and 16 MiB output limit. It does not run OCR or create a parse
version or persistent page cache. Unsupported structure or resource pressure
returns 503 `page_unavailable` with a reason; the client may then use the existing
controlled `/original` Range endpoint. Authorization, deletion and unavailable
version errors must stop display rather than trigger an access bypass. Full text
reading and versioned location/note routes remain available.

### Explicit file context and paragraph sources (#174)

An explicit `local_file` selection snapshots a published parse version. The answer
request receives every available position, in selection and original ordinal order,
including OCR and visual descriptions. File text bypasses lexical routing, search
pagination and evidence compaction. Merely binding a file to a scope does not select
it. Other selected reports/notes keep their existing switches and selection rules;
a valid explicit file can answer with all four corpus switches disabled.

The existing metered answer adapter asks for ordered paragraphs and IDs from the
source catalog in the actual request. It does not attach the candidate citation
list by default. Invalid/unknown IDs are ignored; live revocation still denies the
answer. Plain supplier text remains readable with no inferred sources. Text deltas
contain no JSON framing. New `message.delta` and `citation.attached` events carry
optional zero-based `paragraphIndex`; the first delta of a subsequent paragraph
includes two newlines for old clients. A paragraph deduplicates source identities,
while the same source may be attached to several paragraphs.

New message DTOs have optional `paragraphs: [{text, citations}]`; `body` joins those
texts with two newlines. Old messages are not assigned guessed paragraph sources.
Durable metadata stores answer character boundaries and verified attachments, not
another copy of file text. Hot/cold reads recheck the original source dependencies.
Missing citations never remove the body permissions. Interruptions preserve already
displayed, still-authorized paragraphs and keep the existing failed/cancelled and
settled/pending accounting states. Full selected-file text is cleared from the
in-memory turn at the end of execution.

`WORKBENCH_ANSWER_LLM_MAX_REQUEST_BYTES` (default 131072) and
`WORKBENCH_ANSWER_LLM_CONTEXT_WINDOW_TOKENS` (default 128000) bound requests.
Operators must verify the context cap for the configured provider/model. The
reviewed text path uses UTF-8 request bytes as a conservative token upper bound,
plus 1024 for framing and the configured output reservation; this is not a claim
that file bytes equal actual model tokens. Request encoding matches the HTTP JSON
body. Older optional history and automatic supplements may be reduced; mandatory
selected contents are never silently truncated. If they still do not fit,
`local_file_context_too_large` is reported before planning/answer calls. The normal
turn route may already have returned 201: the SSE error and turn `errorCode` carry
the same code, with settled zero model usage and preserved retry input. Its HTTP
error mapping is 413. Actual billable usage always comes from the supplier receipt;
unknown delivery stays pending and is never implicitly resent.


### Compact full-file model input and invalid retrieval links

Explicit files still supply every published position and exact text in the same
answer request. The internal model input now uses request-local `F1`/`S1` labels;
full file/version/location identities and precise citation receipts stay on the
server. Each file supplies `name`, `version`, `positionKind`, and one page table
`[page,width,height,rotation]`. Ordered `segments` are
`[sourceID,position,representation,aiReviewed,exactText]`. PDF positions are
`[page,bbox,charStart?,charEnd?,extra?]`; text positions are
`[lineStart,lineEnd,paragraph,charStart,charEnd,heading?,extra?]`. Absent trailing
values are omitted; unfamiliar position objects/fields remain lossless.

Each segment declares its source ID directly, so its file identity and geometry
are not repeated in `sourceCatalog`. The catalog still covers other actual
materials. Existing paragraph output, history and reader citation objects are
unchanged: the server validates the model's short ID and restores the complete
versioned source object. This internal input format is not a frontend API.

Coverage shares `[code,category]` reasons and groups precise unavailable positions
as `[reasonIndex,parentRegion,precisePositions]`; issues and original visual
regions retain their positions. Grouping does not declare a partially usable page
unavailable or remove any unavailable area. Full diagnostic messages, retry flags,
parser version and metrics remain in the file-management/retry data, not the model
request. Repeated tool summaries for the same selected file are omitted. The inner
evidence JSON and HTTP payload use compact UTF-8 JSON; context/output and account
checks still run against the actual encoded request without trimming required text.

Public retrieval adapters validate each URL before accepting its item. Unsafe
schemes, credential URLs and other links rejected by the existing public-link
policy drop that item; other valid results remain available. An empty accepted
list retains the existing no-results behavior. This filtering catches only link
validation errors, preserving authorization, provider and billing failures.
