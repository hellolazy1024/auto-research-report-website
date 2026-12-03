# Phase 2C Verification & Integration Sign-Off Report

- **Integration Branch**: `feat/phase2c-personal-agent-workbench`
- **Phase 2B Baseline Commit**: `63ee3e6ffbaabdb1c5e7ffd1a208bff04be11091` (aligned with `origin/main` `0b2c8858c50dec0596ef159997ea441b05bc93e9`)
- **CI SQLite Floor Sync Cherry-Pick**: `6358d2774c5509e606db4d677725a54167f0262f` (all tests use `sqlite_version_info >= (3, 42, 0)`; 0 exact `sqlite_version == "3.42.0"` assertions)
- **Merged Track Baselines (all independently audited to 0 CRITICAL / 0 HIGH / 0 MEDIUM / 0 LOW)**:
  - **Track A (`p2c-sdk-glue`)**: `9da9f57c9c5ef790a4d0144e6458154e159d9d62` (Pass-1 frozen contracts `f047ec2c7f6e32667238597d6f4e76b0639ec83f`)
  - **Track B (`p2c-workspace-chat`)**: `077f86f2163bab004e696caf42abf88236476295`
  - **Track C (`p2c-reader-notes`)**: `88007e3a7102db73412372b4652e9780df169c1f`

---

## 1. Test Environment & Honest Browser E2E Disclosure

- **Backend Runtime**: Python `3.12.13` (`/root/codex-workspaces/.venv-backend/bin/python`, engine venv `/root/codex-workspaces/.venv-engine/bin/python`), SQLite `3.42.0`, `ruff`, `pytest`.
- **Frontend Runtime**: Node `v22.14.0`, npm `10.9.2`, TypeScript `5.8.3`, Vite `6.4.6`, Vitest `4.1.12`, React `19.0.0`, jsdom `26.1.0`.
- **Browser Binary Availability**: Checked remote environment (`playwright`, `chromium`, `chromium-browser`, `google-chrome`, `firefox`, `/root/.cache/ms-playwright`) — **no pre-installed headless Chromium/Playwright browser binary exists on the remote host**.
- **Executed E2E Strategy (Zero Fabrication)**:
  1. **Full 3-Pane Integrated Compatibility Suite** (`src/pages/workbench-phase2c-compatibility.test.tsx`, **27/27 passed**): mounts the real integrated Track A + Track B + Track C React components (`ResearchWorkbench`, `WorkbenchAgentWorkspace`, `WorkbenchReportPanel`, `WorkbenchStructuredReport`, `WorkbenchReportOutline`, `WorkbenchNotesPanel`, `WorkbenchMemoryPanel`, `WorkbenchMemoryProposal`) with zero component stubs, validating v3/v4 dual-mode switching, legacy & v4 deep links, 0 `report.json` fetches on default open, DOM `window.getSelection()` across astral emoji/CJK surrogate pairs, 3-pane joint workflow, 30d archival, Viewer RBAC, breakpoint/keyboard resize rules, storage hygiene, and synchronous auth-loss eviction.
  2. **Live Loopback Full-Stack ASGI HTTP/SSE E2E Suite** (`src/pages/workbench-phase2c-fullstack-e2e.test.tsx`, **12/12 passed** + harness cleanup tests `src/pages/workbench-phase2c-live-server.test.mjs`, **6/6 passed**): spawns real temporary FastAPI/Uvicorn servers running actual `create_app()` (both v3 and v4 36-table SQLite schemas) on ephemeral `127.0.0.1:0` ports, driving unmodified frontend TypeScript SDKs (`WorkbenchApi`, `WorkbenchAgentApi`, `WorkbenchAgentStreamClient`, `WorkbenchNotesApi`, `WorkbenchMemoryApi`) and mounted React UI over real TCP loopback HTTP/SSE with real session cookies, CSRF headers, `Last-Event-ID`, `RequestBoundary` middleware, and real SQLite FTS5 erasure verification.
  3. **CI Provisioning Alignment**: `.github/workflows/pages.yml` provisions `$RUNNER_TEMP/backend-venv` and sets `RESEARCH_WORKBENCH_PYTHON` before `npm test` so GitHub Actions executes the live full-stack E2E suite with 0 skipped tests.

---

## 2. Independent Security & Reliability Audit Trail (`gpt-6-astra / xhigh`)

| Track / Phase | Final Audited Commit | Rounds & Closure Path | Final Verdict |
|---|---|---|---|
| Track A (`p2c-sdk-glue`) | `9da9f57c` | R1 (1H/3M/2L) → R2 (1H/3M/1L) → R3 (1H) → R4 clean | **PASS (0/0/0/0)** |
| Track B (`p2c-workspace-chat`) | `077f86f2` | R1 (1H/6M) → R2 (1H/7M/1L) → R3 (2H/1M) → R4 (1H/1M) → R5 (1H) → R6 clean | **PASS (0/0/0/0)** |
| Track C (`p2c-reader-notes`) | `88007e3a` | R1 (2H/4M/1L) → R2 (3H/2M/2L) → R3 (2H/1M) → R4 (1H/1M) → R5 (2M) → R6 (2M) → R7 (1M) → R8 (1M) → R9 clean | **PASS (0/0/0/0)** |
| Final Integration Glue & E2E | `wt-p2c-integrate` | R1 (1H/2M/2L) → R2 clean (memory barrier retention on availability toggle, SQLite floor, portable Python + spawn cleanup, `finally` teardown, real drawer assertions) | **PASS (0/0/0/0)** |
| Concurrency Hardening (`ledger.py`) | `wt-p2c-integrate` | Wrapped `_materialize` in `self.control_call(...)` after full-suite 100-concurrency `test_03` stress detection; verified 56 injected lock/busy failures + 100 exact-state replays | **PASS (0/0/0/0)** |

---

## 3. PR #111 Reuse / Adaptation / Additive Comparison

| Category | Files | Relationship to PR #111 | Verification |
|---|---|---|---|
| **Strictly Untouched Protected Core (0 bytes diff)** | `src/pages/WorkbenchReportFiles.tsx`, all 17 legacy `src/pages/workbench*.test.*` (`439` tests) | 100% preserved byte-for-byte vs `63ee3e6f`; iframe sandbox/CSP never relaxed | `git diff 63ee3e6f..HEAD` = 0 bytes; 439/439 passed |
| **Untouched Legacy Workspace Modules** | `src/pages/WorkbenchWorkspace.tsx`, `src/pages/WorkbenchStudyCard.tsx`, `src/pages/workbench.css` | Preserved intact for v3 fallback (`authz_version === undefined`) | 0 bytes changed; v3 fallback verified in compatibility & live ASGI E2E |
| **Minimal Backward-Compatible Adaptations** | `vite.config.ts`, `src/pages/workbench-api.ts`, `src/pages/ResearchWorkbench.tsx`, `src/pages/WorkbenchSession.tsx`, `src/pages/WorkbenchWorkspaceResize.tsx`, `src/pages/workbench-navigation.ts`, `src/pages/WorkbenchReportPanel.tsx`, `src/pages/WorkbenchReport.tsx` | Dual-mode v3/v4 routing, optional `role?`/`authz_version?` parsing, dual-side left/right keyboard+pointer resize, whitelisted route params, optional `agent` 3-tab report panel (100% legacy single-view when `agent` omitted/disabled), jsdom-safe `Blob.text()` materialization | `tsc --noEmit` clean; all 17 legacy suites 439/439 green |
| **Backend Phase 2C Glue & Integration Hardening** | `server/src/research_workbench/agent_runtime/{api,engine,ledger,sse,session_service,reference_contract}.py`, `agent_notes/memories_api.py`, `security.py`, `agent_storage/user_kb_store.py` | Session rename/delete/filter pagination (preserving Track 1 jobs, crash-safe cold archive rewrite, cross-DB quota recovery, `control_call` on `_materialize`), nested RFC 6901 container reference resolution, read-only `decompose_report`/`compare_reports`, `kb_decision_search` retrieval trace fields, standalone `project_required`, atomic `PATCH /api/agent/memories/{id}` with `memoryType` + 64 KiB `RequestBoundary` alignment + atomic `_undo_memory` metadata scrub | 178/178 glue tests & 3199/3199 full backend tests pass (`-W error::ResourceWarning`) |
| **Brand-New Phase 2C Frontend Modules** | `workbench-agent-{contracts,api,stream,state}.ts`, `workbench-{notes,memory}-api.ts`, `WorkbenchAgent{Workspace,SessionList,Conversation,Composer,Message,ToolCard,Usage,ProjectSettings}.tsx`, `workbench-report-model.ts`, `Workbench{StructuredReport,ReportOutline,ReportSelection,NotesPanel,NoteEditor,MemoryPanel,MemoryProposal}.tsx`, `workbench-{agent,reader}.css` | Strict `fetch` SSE client (no `EventSource`), 3-pane Personal Agent Workbench, real Track C reader/notes/memory directly wired into Track B workspace, deterministic `tree_builder.py` pointer parity (7,263 blocks across 58 reports verified) | 1,293/1,293 workbench tests; 2,022/2,022 full Vitest |

---

## 4. Phase 2C Acceptance Matrix

| Requirement / Security Red-Line | Verification Coverage | Result |
|---|---|---|
| **Iframe & XSS Red-Line** (0 `allow-scripts`/`allow-same-origin`, 0 `dangerouslySetInnerHTML`/`innerHTML`, safe URL sanitization) | Static scan across 31 production frontend files; Track B & C XSS/URL suites; compatibility suite | **PASS** |
| **Privacy & Storage Red-Line** (0 private content in `localStorage`/`sessionStorage`, width integers only; synchronous SSE abort & memory wipe on logout/user-switch/401/403/`authz_stale`) | Static scan; `workbench-agent-workspace.test.tsx`; `workbench-phase2c-compatibility.test.tsx`; live `/api/session/logout` in `workbench-phase2c-fullstack-e2e.test.tsx` | **PASS** |
| **Strict Browser SSE & Billing Safety** (no `EventSource`, `fetch`+`Cookie`+`X-CSRF-Token`+`Last-Event-ID`, ≤64 KiB frame cap, 15s bounded reconnect, `409 stream_resume_unavailable` no silent rebill, `status_unknown` retains original idempotency key even on `409 idempotency_conflict`, explicit confirmation for `@研究查询`, standalone explicit project required, zero silent paid calls from section actions) | `workbench-agent-sdk.test.ts` (251), `workbench-agent-workspace.test.tsx` (284), `workbench-phase2c-compatibility.test.tsx` (27), `workbench-phase2c-fullstack-e2e.test.tsx` (12) | **PASS** |
| **Backend Glue & Multi-Tenant Security** (owner-only 404, Admin zero cross-owner peeking, Viewer RBAC, 30d cutoff, tombstone, FTS5 shadow-byte erasure, crash-safe cold archive rewrite, Track 1 job preservation on session delete, 24 KiB memory PATCH round-trip) | `test_phase2c_backend_glue.py` (178), `test_phase2b_fault_matrix_e2e.py` (31), `workbench-phase2c-fullstack-e2e.test.tsx` (12) | **PASS** |
| **Selection, Surrogate Pairs, Lazy `report.json` & 30d Archival** (0 `report.json` on default open & report switch, UTF-16→Unicode code points, nested `subsections` parity with `tree_builder.py`, orphaned detection, 30d excerpt stripping with authored body preserved, Viewer own-note delete & memory reject/undo/delete/`confirm_first`) | `workbench-reader-notes-memory.test.tsx` (274), `workbench-phase2c-compatibility.test.tsx` (27), `workbench-phase2c-fullstack-e2e.test.tsx` (12), `test_notes_contract.mjs` (228) | **PASS** |
| **v3/v4 Compatibility, Deep Links, Responsive & Dual Resize** (`?study=&job=`, `?conversation=&job=`, `?view=reports`, `?project=&session=&job=&tab=&section=`, 760/761/1150/1151px layouts, left+right keyboard/pointer resize) | 17 untouched legacy tests (439), `workbench-agent-workspace.test.tsx` (284), `workbench-phase2c-compatibility.test.tsx` (27), `workbench-phase2c-fullstack-e2e.test.tsx` (12) | **PASS** |

---

## 5. Final Full Regression Gate Results (All 0 Failed / 0 Skipped / 0 Errors)

| Gate | Command / Scope | Measured Result |
|---|---|---|
| Protected Files Integrity | `git diff 63ee3e6f..HEAD -- WorkbenchReportFiles.tsx <17 legacy tests>` | **0 bytes changed** |
| Python Lint & Format | `ruff check --no-cache server` & `ruff format --check server` | **0 errors; 112 files formatted** |
| Phase 2A+2B+2C Backend (`-W error::ResourceWarning`) | 5 backend suites (`test_agent_*`, `test_notes_*`, `test_phase2*`) | **1210/1210 passed, 0 ResourceWarnings** (incl. `test_phase2c_backend_glue.py` **178/178**) |
| Full Backend Suite (`-W error::ResourceWarning`) | `RESEARCH_ENGINE_PYTHON=... pytest -W error::ResourceWarning server/tests` | **3199/3199 passed, 0 failed, 0 skipped, 0 ResourceWarnings** |
| Python Script Unittests | `python3 -m unittest discover -s scripts` | **63/63 passed** |
| Notes Integration Contract | `node --test docs/contracts/notes-integration/test_notes_contract.mjs` | **228/228 passed, 0 failed, 0 skipped** |
| TypeScript Check | `npx tsc --noEmit` | **0 errors** |
| Node Script Tests (`test:scripts`) | `npm run test:scripts` (`test:group-mods` + `test:workbench-release`) | **87/87 passed (67 + 20), 0 failed, 0 skipped** |
| Full Frontend Vitest (`npm test -- --maxWorkers=2`) | All 65 suites (17 legacy untouched 439 + Track A 251 + Track B 284 + Track C 274 + Compatibility 27 + Live ASGI Fullstack E2E 12 + Live Server Harness 6 + 42 site suites) | **65/65 suites, 2,022/2,022 passed, 0 failed, 0 skipped** (workbench subset: **23/23 suites, 1,293/1,293 passed**) |
| Main Site Root Build | `npm run build` (`tsc -b && vite build`) | **PASSED** (1,772 modules, 7.54s) |
| Public Pages Mirror Build | `VITE_WORKBENCH_MODE=public VITE_BASE_PATH=/auto-research-report-website/ npm run build` | **PASSED** (1,772 modules, 7.30s) |
| Versioned Private Workbench Build | `node scripts/build-workbench.mjs --output <tmp>` (on clean committed tree) | **PASSED** (verified deterministic `workbench-release.json` receipt) |
| Python 3.14 API Scan & Secret Scan & Frontend Red-Line Scan | AST stdlib removal scan (13 Python files) + full diff secret regex scan + 31 frontend prod files scan | **CLEAN (0 hits)** |
| Working Tree & Temp Cleanup | `git status --short`, `git diff --check`, `/tmp/phase2c-http-e2e-*` | **CLEAN (0 untracked, 0 leftover temp dirs, no `git push`)** |
