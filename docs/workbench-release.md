# Private workbench release artifact

The main site is [workbench.sage.org.ai](https://workbench.sage.org.ai/).
GitHub Pages remains the [public archive mirror](https://lab.sage.org.ai/auto-research-report-website/).
Set its `VITE_WORKBENCH_ORIGIN` to `https://workbench.sage.org.ai`; keep the main-site
root base and the Pages subpath builds separate. Existing deployment mechanisms remain unchanged.

The website's default build remains the public Pages site. It never receives
member databases, deletion logs, OAuth secrets or private reports. Set the
public workflow variable `VITE_WORKBENCH_ORIGIN` to the reviewed fixed HTTPS
origin only when the private entry has passed acceptance. The public research
navigation shows a safe unconfigured message until then.

In a clean checkout containing the T03 workbench (website PR #87), use Node.js22:

~~~sh
npm ci
node scripts/build-workbench.mjs --output /absolute/new/private-web-release
~~~

The T04 tool requires the private build capability, fixes
`VITE_WORKBENCH_MODE=enabled`, `VITE_BASE_PATH=/`, clears the public-origin
link and all old anonymous API/discovery/proxy settings, and runs the real
TypeScript/Vite build. It refuses dirty source and an existing output.
It never pushes, publishes Pages, changes DNS or starts a backend.

To enable the authenticated research assistant, run the build command with
`VITE_CHAT_API_URL=/api/chat`. Keep the supervised SSH relay and its Unix socket
mount in place during activation. Set `WORKBENCH_CHAT_SOCKET` in the private
site configuration or keep the existing private `assistant-chat-socket` file
beside it. Confirm the built widget streams a response for a researcher and that
`POST /api/chat` rejects an anonymous session.

The output contains a `workbench-release.json` receipt with
`format=research-workbench-web-v1`, `api=same-origin`, root base, source SHA
and every file hash. The website backend in server/src/research_workbench validates this receipt
and serves only listed assets. Keep the artifact read-only after review and transfer it
through the approved deployment channel. A regular Pages build cannot be used
in its place.

T04's integration patch preserves the producer's `needs_revision` outcome
for the reader. Report and evidence status remain authoritative: revision or
insufficient-evidence flags must be specific, and a completed generation or
unknown quality must never be presented as review approval.

The release preparation also updates the existing AJV, React Router and Vite
dependencies to patched versions. Vitest is a test dependency; its older major
still had critical advisories after a minor update, so its verified patched
version is recorded in package.json and package-lock.json. The current test
suite and real workbench build must pass after any dependency change.

Validation uses controlled identities, actual backend sessions and generated
fixtures; it does not claim real GitHub OAuth or public-domain acceptance.
See [the independent website backend guide](../server/README.md) for current
startup, persistence, safe logging, migration and rollback instructions, and
[the internal protocol](../server/INTERNAL_EXECUTION_V1.md) for the engine boundary.
The execution service is also maintained here, separately packaged under
[engine/](../engine/README.md), with a locked unchanged daily program. Build its
release with engine/scripts/build-engine.py. Code ownership migration does not
switch existing listeners or private configuration. Old upstream workbench-server
instructions are historical migration provenance.

## Navigation acceptance for a release candidate

The private entry is `/#/research`; administration is a separate
`/#/research/admin` route reached through the administrator's account menu
in the global header. The enabled build shares one same-origin session
provider across these pages. The public build must not request that session.

Before approving an artifact, run the standalone website backend and a separate
authenticated controlled engine, with new isolated state directories and the
exact receipt-bearing artifact. Never use a controlled provider for a real entry.
Keep any existing preview and its state until review is complete. Record the
the shared website source commit, all three build receipts, fixed daily-program revision,
artifact paths, origin, process
IDs and controlled-identity limitation separately from production configuration.

Check the following against the composed backend, in addition to the frontend
interaction suite:

- The shared header offers compact "GitHub 登录" on all public-content and
  research routes when anonymous, and the existing account menu when signed in.
  Keep the research page's separate "使用 GitHub 登录" action. Check desktop and
  mobile home, reports, topics, MOD and research pages, including callback return,
  failure notices, revocation and sign-out outside the research route.
- In the same-origin workbench, login safely returns to the initiating local
  route or original research context. On Pages it uses only a configured,
  approved fixed HTTPS workbench origin: no Pages session/auth calls, no
  cross-origin session reads, no anonymous engine or temporary-origin fallback.
  An unconfigured origin stays safe without claiming a shared Pages cookie.
- The research guest notice is exactly "研究查询须由管理员开通，访客无权限使用。".
  Remove the old public-content explanation without moving it elsewhere;
  anonymous access to the actual public pages remains available.
- Every shared content page, including MOD data validation, must render under
  the website backend's existing strict script policy. Preserve its CSP; runtime
  schema compilation must not require unsafe-eval to expose the global header.
- An anonymous direct visit to administration requires login; an ordinary
  member cannot see the admin menu or load admin data. The admin APIs still
  reject that member directly. Ordinary owner routes retain their owner/parent
  checks even for an administrator. Explicit administrator read routes may read
  undeleted member questions and online/cold reports; they grant no write/delete
  permission over another member's content.
- A normal anonymous session offers GitHub login without a permanent check or
  retry button. Callback return, tab focus and page restoration check the
  session automatically. A network/check failure shows a safe reason and a
  retry action; recovery returns to the correct anonymous or member view.
  Do not render raw backend exceptions as a failure reason.
- A consumed admission/disabled/expired-session notice survives subsequent
  anonymous checks. Development remounts must not consume it twice. A delayed
  session or study response cannot restore private content after logout or an
  identity change. Exercise these races as controlled tests with real session
  responses, separately from browser layout inspection.
- The header contains one account menu beside the theme control, and current
  or all-device logout clears private views. Returning from administration
  preserves the selected research, report and scroll context.
- Administration lists members in a compact table with explicit username,
  role, status, daily-generation limit, unfinished-job limit and action columns.
  Each row keeps its own unsaved policy inputs when another row is saved,
  refreshed or revisited. Save/toggle confirmations, results and errors must
  identify the intended member; a failed row must not submit another row's draft.
  Keep the requested redundant quota paragraph removed rather than relocating
  it to a row, disclosure or tooltip. The calculation and execution rules remain.
  On narrow screens the table may scroll inside its own labelled container,
  while the page and its account menu stay within the viewport.
- All four admin tabs use explicit compact tables. Member inputs save both
  limits as "保存上限"; unchanged rows cannot submit, successful rows use the
  backend-confirmed member and show "上限已更新". Do not clear the ledger or
  cancel accepted work when a limit changes.
- Queue rows retain the backend's wait/running durations and oldest-first
  ordering, with manual refresh and real pagination. Expanding IDs never opens
  another member's private study, job or report.
- Daily usage preserves the selected and returned Asia/Shanghai acceptance date.
  Charged counts already exclude refunds; historical rows omit live active-job
  counts, invented zero members and unsupported model/token costs.
- Audit rows separate actor from target and paginate the actual event history.
  Only explicitly identified automatic events show a system actor; a failed
  generation remains failed even if its audit record says ok. Generic historic
  member updates must not be labelled as a particular quota or status change.
  Missing identities remain missing, and late admin responses cannot survive
  logout, account changes or management-permission loss.
- The research page has no redundant research/admin switch bar. Its compact
  research summary retains counts, expiry information and actions without a
  visibility badge. The report prompt starts empty, the approximate waiting
  notice remains, and existing reports survive additional generation.
- The generation form keeps retrieval range, generation and concise quota
  together on desktop; full policy/reset information is available on demand.
  Keep the approximate ten-minute-plus and close-and-return notice as small
  text, with an initially empty prompt and its specified placeholder. Verify
  that compact controls still submit the selected range and charge once.
- The compact sidebar retains accessible search, new-research actions,
  selection and the necessary mobile expand control, without duplicate visible
  headings. Search and creating an empty study do not create a generation.
- Each compact report card keeps its own stable job identity and actions.
  Its more-actions menu deletes only the selected terminal report after scope
  confirmation. Other reports and the study remain readable. List timestamps
  are concise; exact submission/expiry times and the explicitly labelled
  retrieval range remain available in detail.
- Quality labels reflect actual report/evidence status, including revision and
  insufficient evidence. Do not add a generic review warning, invent reasons
  or treat completion/unknown quality as approval. List layout and the shared
  status adapter must preserve the backend's `needs_revision` compatibility.
- Repeat the account menu, administration, member table and research actions on
  a narrow viewport and both themes. Check wrapping and horizontal overflow.
  Preserve the producer's `needs_revision` display when reviewing reports.

A controlled loopback preview is review evidence, not real GitHub OAuth,
public HTTPS, production data or permission to deploy. If browser inspection
cannot run, record the missing checks explicitly; DOM tests and successful
HTTP requests do not establish visual acceptance.

## Archive v3 acceptance

Use the fixed schema3 contract in [ARCHIVE_STORAGE_V3.md](../server/ARCHIVE_STORAGE_V3.md).
Website SQLite holds small metadata and the report directory, while each format
has one private immutable main file. Ordinary owner GET/HEAD and downloads stop
at exactly original engine completion plus30 days, including maintenance lag.
Undeleted archives remain readable through the current administrator's explicit
read-only paths. Target-member suspension does not grant the target access or
block a valid administrator. Delete confirmation blocks every role immediately.

Check owner online/archive/study deletion, retained minimal deletion directory
after parent-history cleanup, accurate pending physical-cleanup feedback and all
retained generation states including failed questions without invented answers.
The reader uses bounded quality and original coverage-date metadata, fetching
only the selected format. An expired preview clears on time, logout and identity
change; archive deletion metadata never becomes a body/download bypass.

Keep original login, four compact management tables, current-member/CSRF checks,
multi-study/multi-report behavior and actual quality labels. Build fresh complete
frontend/backend artifacts after module integration. Never send an intermediate
schema candidate to the real entry under the earlier login-only update approval.
