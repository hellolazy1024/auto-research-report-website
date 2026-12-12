# Website-owned internal research execution service v1

This separate Python process belongs to the website repository. It contains the
HTTP adapter, execution SQLite, protocol, runner and safe logging migrated from
daily PR87 at 16a8b5392eeb56e6de9755d2a72e7e3065be454c.
[Migration provenance and operating boundary](MIGRATION.md) records the exact source.

ResearchWorker, run_query, html_report and render_pdf come from the reviewed daily
program at 7463944f8cb4f845ef70efeb6ce7c78c9485128b (P2.9). No daily PR87 service package,
website account package or copied generation algorithm is required. The packaged
producer-lock.json checks all 291 packaged producer code/resource files before opening an
execution database or listener. Modified producers, including an old internal_engine
package, are refused. The website in ../server installs without this package,
the daily program or SAGE. Browser requests still go only to the website.

## Separate installation and startup

Use Python 3.11+ in an engine-only virtual environment. From the website checkout,
install the producer extra with existing read access to the daily repository:

~~~sh
python3 -m venv /absolute/new/engine-venv
/absolute/new/engine-venv/bin/python -m pip install './engine[producer]'
~~~

Or use a clean daily checkout at the fixed baseline:

~~~sh
git -C /absolute/daily-program rev-parse HEAD
git -C /absolute/daily-program status --porcelain
# HEAD must be 7463944f8cb4f845ef70efeb6ce7c78c9485128b; status must be empty.
/absolute/new/engine-venv/bin/python -m pip install '/absolute/daily-program[api]' ./engine
/absolute/new/engine-venv/bin/python -m pip check
/absolute/new/engine-venv/bin/python -I -c 'from research_execution.producer import verify_producer; print(verify_producer())'
/absolute/new/engine-venv/bin/research-execution --config /absolute/private/engine.json --check
/absolute/new/engine-venv/bin/research-execution --config /absolute/private/engine.json --port 8768
~~~

The runner binds 127.0.0.1 only, one process, without an access log. --check imports
the real query dependencies without opening state, listening or making a model
request. It does not test model access/quality or optional PDF font health.
Set TOPIC_PDF_FONT to an available CJK TrueType font for production.
From clean source, create an engine wheel and immutable source/producer receipt:

~~~sh
python3 engine/scripts/build-engine.py --output /absolute/new/engine-release
~~~

The private mode 0600 JSON retains ENGINE_DATA_DIR, ENGINE_SERVER_TOKEN (32+ ASCII
characters), ENGINE_GENERATION_CONFIG, RESEARCH_MODEL_BACKEND and its existing
model credential. ENGINE_MAX_ACTIVE and ENGINE_MINIMUM_FREE_BYTES keep their
meaning. Model backends/algorithms stay in the fixed daily program. OAuth, session
and membership settings are refused. Explicit HTTP_PROXY, HTTPS_PROXY, ALL_PROXY,
NO_PROXY, lowercase variants and TLS settings are supported; ambient settings are
discarded. Never put these settings in VITE, public files, logs or Git. Change the
immutable configuration identity when the generation preset changes.

### Research execution limits and P2 opt-in

Private engine configuration accepts `RESEARCH_MAX_TOKENS` (default/hard cap
16384), `RESEARCH_TIMEOUT_SECONDS` (default/hard cap 240) and
`RESEARCH_MAX_SECONDS` (default 1800, hard cap 2400). Values are positive decimal
integers encoded as strings; booleans, nonfinite values and out-of-range limits
are refused. The query deadline, HTTP deadlines and website checkpoints reject
late results, including a result returned after the total deadline.
The wallet's inner HTTP transport uses the connection-closing deadline helper
vendored from reviewed upstream `0c70717c710ea8100a898376754e2da7c3b8a4b0`.
This bounds DNS/TCP/TLS and slow responses through the website wallet transport;
it does not modify that producer or its lock.

`RESEARCH_STAGE_POLICY="1"` explicitly enables the upstream P2
`ResearchStagePolicy` on `LLMClient`. `RESEARCH_MAX_ATTEMPTS` defaults to 64 and
accepts 24–64, including retries; P2 reserves one reading, two synthesis and two
review calls. Defaults match the reviewed upstream contract:

| Stage | Model / effort | Output tokens | Seconds | Stage tokens |
| --- | --- | ---: | ---: | ---: |
| planning | deepseek-v4.1-flash / none | 4096 | 90 | 32000 |
| reading | kimi-k3.1-pro / high | 8192 | 180 | 64000 |
| synthesis | kimi-k3.1-pro / high | 16384 | 240 | 96000 |
| review | kimi-k3.1-pro / high | 8192 | 180 | 64000 |

Optional `RESEARCH_STAGE_ROUTES` is a JSON object encoded as a private config
string, keyed by those four stages. Each partial override accepts only `model`,
`reasoning_effort`, `max_tokens`, `timeout_seconds`, `stage_tokens`. Stage token
limits must be between the output cap and 128000. DeepSeek permits `none`/`high`;
Kimi permits `high`/`max`. URLs, credentials, unknown models and unknown fields
are refused. Each call still uses the same durable site-wallet transport,
pre-reserves at the existing conservative $10/M-token ceiling and settles the
provider's definitive paid-Go usage and list cost. Uncertain usage stays held;
the global site limits and breach freeze remain authoritative.

The default switch remains `0`, retaining the producer's legacy stage/attempt
limits even though the adapter's output and total timeout caps are larger.
The reviewed producer includes upstream PR #134 (P2 retrieval and synthesis),
PR #135 (daily paper-domain Gate 0), and [PR #137](https://github.com/intellistream/auto-research-report/pull/137)
(GitHub 422 fallback, local citation/body isolation, safe arXiv full-text reading,
and domain noise filtering), plus [PR #143](https://github.com/intellistream/auto-research-report/pull/143)
(P2.6 reading payload deduplication, 320k reading budget, concise PDF diagnostics,
and isolated retrieval pools), plus [PR #145](https://github.com/intellistream/auto-research-report/pull/145)
(P2.7 honest unknown-usage accounting, PR evidence text isolation, and research
plan/synthesis contract hardening), plus [PR #150](https://github.com/intellistream/auto-research-report/pull/150)
(P2.8 retrieval hardening, bilingual three-state clause guards, and HTML report
anchor cleanup; fixes upstream #146/#147/#148/#149 and website #265), plus
[PR #151](https://github.com/intellistream/auto-research-report/pull/151)
(daily report leak prevention) and
[PR #152](https://github.com/intellistream/auto-research-report/pull/152)
(P2.9 budget exhaustion guards, transport diagnostics, withdrawal consistency,
domain gates, and bounded PR recall). Set the private switch to `1` to use
the P2 stage policy; an explicit opt-in on an old producer still fails at
startup without opening a listener or sending a model request. Deploying P2
also requires matching generation identities on both services. Updating this
lock does not enable P2 on production.

## Reproducible producer lock

Build the producer wheel from a clean detached checkout outside this repository.
Only the exact reviewed 40-character commit is accepted, never a moving branch.
The script hashes raw Git blobs, selects every Python module and the resources
declared by that commit's setuptools package-data, and compares the entire wheel
package file list and bytes before writing sorted, deterministic JSON. It does
not approve hashes copied from a potentially patched site-packages directory.
The only unshipped package-tree file is workflow/README.md (documentation).

~~~sh
git clone https://github.com/intellistream/auto-research-report.git /tmp/reviewed-producer
git -C /tmp/reviewed-producer checkout --detach 7463944f8cb4f845ef70efeb6ce7c78c9485128b
test "$(git -C /tmp/reviewed-producer rev-parse HEAD)" = 7463944f8cb4f845ef70efeb6ce7c78c9485128b
ENGINE_PY=/absolute/engine-venv/bin/python
$ENGINE_PY -m pip wheel --no-deps /tmp/reviewed-producer --wheel-dir /tmp/producer-wheels
$ENGINE_PY engine/scripts/update-producer-lock.py --source /tmp/reviewed-producer --wheel /tmp/producer-wheels/auto_research_report-2.0.0-py3-none-any.whl
$ENGINE_PY -m pip install '/tmp/producer-wheels/auto_research_report-2.0.0-py3-none-any.whl[api]' ./engine
$ENGINE_PY engine/scripts/update-producer-lock.py --source /tmp/reviewed-producer --wheel /tmp/producer-wheels/auto_research_report-2.0.0-py3-none-any.whl --check --installed
$ENGINE_PY -I -c 'from research_execution.producer import verify_producer; print(verify_producer())'
~~~

Changing any locked byte or adding a Python module fails startup. Keep the wheel,
its SHA-256, Git commit/tree, engine wheel and deployment settings together as a
release receipt. Historical migration facts in provenance.json and MIGRATION.md
still describe the original ownership migration.

## Bounded research preset

The engine and website now default to `research-v1-bounded-82f280ce`. Set explicit
ENGINE_GENERATION_CONFIG and WORKBENCH_ENGINE_GENERATION_CONFIG to that same value
when upgrading existing private configuration files. Requests retain their original
configuration and digest: terminal executions and artifacts remain readable, the
same UUID cannot silently regenerate, and queued work from another preset fails
with configuration_changed before starting. Roll back the compatible website,
engine/producer wheels, lock and preset together while retaining execution facts,
budget liabilities, ACKs and tombstones; never restore an old execution database.

The adapter explicitly passes run_query(max_seconds=720), overriding its old 220s
default. Single model requests retain 65s and 5000 output tokens. All planning,
reading, synthesis, review, revision and title calls share the injected LLMClient,
BudgetTransport and producer CountedModel's ten-attempt cap. Public arXiv/GitHub
retrieval retains its separate bounded client and cancellation checkpoints. No
new provider, model, proxy or security boundary is introduced.

reading_evidence maps to analyzing, synthesizing_research to synthesizing,
reviewing_research to reviewing, revising_research to revising, and numbered
supplementing stages to supplementing. Unknown stages retain the safe processing
fallback. Cancellation and service stop are checked before further external work,
including after the budget send callback. An already sent request may finish and
settle; unsent calls are refunded and unknown sent calls remain liabilities.
Controlled source/model and send-callback cancellation tests require exit within
three seconds after releasing the in-flight response, with no subsequent source
or model request. This verifies the stop chain without a paid call; it is not a
live-network timing measurement.

## Protocol and persistence

The [unchanged internal v1 contract](../server/INTERNAL_EXECUTION_V1.md) requires
one server Authorization credential and rejects Origin/Cookie even with the token.
No CORS, anonymous fallback or browser login routes. Existing website
WORKBENCH_ENGINE_ORIGIN/TOKEN/GENERATION_CONFIG remain valid; its HTTP client and UI
need no change for this ownership migration.

PUT of the same UUID/digest returns its original execution; changed input conflicts.
A lost response stays UNKNOWN until the website reconciles the same ID. started,
stages, original finish time and monotonic revisions persist. Restart keeps queued
work and marks old running work interrupted without replay. Cancellation reserves
unknown IDs and discards late output. Started attempts cannot become unstarted refunds.

HTML/JSON and an actually produced optional PDF have immutable size/type/hash
metadata. The website validates and durably archives all formats before ACK.
ACK clears terminal payload/bytes while retaining identity/digest/started/finish
facts. Cancelled/cleared IDs cannot regenerate or resurrect deleted reports.
The two-table executions.sqlite3, private directory, instance lock and initialized
marker are unchanged. Website account data remains separate.

Back up execution facts consistently and preserve tombstones. Do not restore an old
engine DB to replay newer website mappings. [MIGRATION.md](MIGRATION.md) describes
a later offline transition; this code change does not switch existing services.

## Controlled verification

On Linux, install ./engine[dev] and fixed producer[api] in the engine environment; install
./server[dev] in a separate website environment:

~~~sh
/absolute/engine-venv/bin/python -m pytest -c engine/pyproject.toml engine/tests
RESEARCH_ENGINE_PYTHON=/absolute/engine-venv/bin/python /absolute/site-venv/bin/python -m pytest -c server/pyproject.toml server/tests/test_site_engine_integration.py
~~~

Tests run both services over actual loopback TCP with isolated synthetic identities
and state. Fault tests use the original Worker with controlled query/PDF providers.
An additional installed-runner path executes unchanged run_query, retrieval parsing,
synthesis/review, HTML and ReportLab PDF while controlling only external HTTP responses.
Its synthetic model approval is a fixture result, not model-quality evidence.
The bundled test font produces a real PDF but does not validate CJK layout.
Full-text quality integration tests require a CJK TrueType font at the documented
Linux font locations or /mnt/c/Windows/Fonts/simhei.ttf in WSL; they fail, rather
than skip, if the font is missing.
No real OAuth, paid research, production state or external model access is tested.
The acceptance scripts are test-only and must never serve a real entry.

test_research_quality_integration.py exercises both zero-paper/indirect-PR and
multi-paper/direct-PR reports through the real worker and query adapter, verifies
the quality gate, short title, citations and JSON/HTML/PDF text, checks every model
reservation/send/settlement, and forces planning/batches/revision to share ten calls.
The website environment must not contain sage_vllm_daily or auto-research-report.
Quality metadata remains inside report.json; website metadata/card projection is
the next integration stage. Execution complete means files were delivered, while
quality.status independently describes whether the question was answered.
