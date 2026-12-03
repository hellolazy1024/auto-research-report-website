// Node-only test harness. Keep process/filesystem APIs outside the browser TS build.
import { spawn, spawnSync } from "node:child_process";
import { mkdtemp, readFile } from "node:fs/promises";
import { readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

export const agentStyles = readFileSync(resolve("src/pages/workbench-agent.css"), "utf8");
const environment = () => ({ ...process.env, PYTHONPATH: resolve("server/src"), PYTHONUNBUFFERED: "1" });
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

export function resolvePythonExecutable() {
  const candidates = [...new Set([
    process.env.RESEARCH_WORKBENCH_PYTHON,
    process.env.PYTHON,
    resolve("server/.venv/bin/python"),
    "/root/codex-workspaces/.venv-backend/bin/python",
    "python3",
    "python",
  ].filter(Boolean))];
  const failures = [];
  for (const candidate of candidates) {
    try {
      const probe = spawnSync(candidate, ["-c", "import fastapi; import uvicorn"], {
        env: environment(), stdio: "ignore", timeout: 5000,
      });
      if (!probe.error && probe.status === 0) return candidate;
      failures.push(`${candidate}: ${probe.error?.code ?? probe.signal ?? `exit ${probe.status}`}`);
    } catch (error) { failures.push(`${candidate}: ${error.code ?? error.message}`); }
  }
  throw new Error("No Python interpreter can import fastapi and uvicorn. Set RESEARCH_WORKBENCH_PYTHON or PYTHON. Probes: " + failures.join("; "));
}

function spawnPython(pythonExecutable, args) {
  const child = spawn(pythonExecutable, args, { cwd: resolve("."), env: environment(), stdio: ["ignore", "pipe", "pipe"] });
  let spawnError;
  child.on("error", error => { spawnError = error; });
  const entry = { child, closed: false, diagnostics: "", get error() { return spawnError; } };
  // close also fires after a failed spawn; this promise never rejects unobserved.
  entry.exited = new Promise(resolve => child.once("close", (code, signal) => { entry.closed = true; resolve([code, signal]); }));
  child.stdout.on("data", chunk => { entry.diagnostics += String(chunk); });
  child.stderr.on("data", chunk => { entry.diagnostics += String(chunk); });
  return entry;
}

async function stopProcess(entry) {
  if (!entry) return;
  const { child } = entry;
  let timer;
  try {
    if (child.pid && !entry.closed && child.exitCode === null && child.signalCode === null) {
      child.kill("SIGTERM");
      timer = setTimeout(() => child.kill("SIGKILL"), 10000);
    }
    return await entry.exited;
  } finally {
    clearTimeout(timer);
    child.stdout?.destroy(); child.stderr?.destroy();
  }
}

export async function startPhase2cLiveServer(nativeFetch, { pythonExecutable, version = 4, tempRoot = tmpdir(), startupTimeoutMs = 25000 } = {}) {
  let tempDir, entry;
  try {
    pythonExecutable ??= resolvePythonExecutable();
    tempDir = await mkdtemp(join(tempRoot, "phase2c-http-e2e-"));
    const root = join(tempDir, `v${version}`);
    entry = spawnPython(pythonExecutable, ["-W", "error::ResourceWarning", "server/tests/phase2c_http_fixture.py", "--root", root, "--version", String(version)]);
    const deadline = Date.now() + startupTimeoutMs;
    const checkProcess = () => {
      if (entry.error) throw entry.error;
      if (entry.closed || entry.child.exitCode !== null || entry.child.signalCode !== null) {
        throw new Error("Local create_app exited before readiness: " + entry.diagnostics);
      }
    };
    while (Date.now() < deadline) {
      checkProcess();
      try {
        const metadata = JSON.parse(await readFile(join(root, "ready.json"), "utf8"));
        const response = await nativeFetch(metadata.origin + "/api/session", { signal: AbortSignal.timeout(1000) });
        await response.arrayBuffer();
        checkProcess();
        if (response.status === 401) return {
          fixture: metadata, root,
          async close() {
            try {
              const [code, signal] = await stopProcess(entry);
              if (entry.error) throw entry.error;
              if (code !== 0 && signal !== "SIGTERM") throw new Error("Uvicorn exited unexpectedly: " + entry.diagnostics);
              if (/ResourceWarning|Traceback|Application shutdown failed/.test(entry.diagnostics)) throw new Error(entry.diagnostics);
            } finally { rmSync(tempDir, { recursive: true, force: true }); }
          },
        };
      } catch { checkProcess(); }
      await pause(25);
    }
    checkProcess();
    throw new Error("Local create_app startup timed out: " + entry.diagnostics);
  } catch (error) {
    try { await stopProcess(entry); }
    finally { if (tempDir) rmSync(tempDir, { recursive: true, force: true }); }
    throw error;
  }
}

export async function startLiveServers(nativeFetch) {
  const pythonExecutable = resolvePythonExecutable();
  const servers = [];
  async function close() {
    const results = await Promise.allSettled(servers.map(server => server.close()));
    for (const result of results) if (result.status === "rejected") throw result.reason;
  }
  let v4;
  async function verifyMemoryErased(owner, memoryId, sentinel) {
    const script = `from pathlib import Path
import sys
from research_workbench.agent_storage.user_kb_store import UserKBStore
store = UserKBStore(Path(sys.argv[1]))
owner, memory, sentinel = sys.argv[2:]
try:
    with store.connection(owner) as db:
        assert not db.execute("SELECT 1 FROM kb_nodes WHERE memory_id=?", (memory,)).fetchone()
        assert not db.execute("SELECT 1 FROM kb_nodes_fts WHERE kb_nodes_fts MATCH ?", (sentinel,)).fetchone()
        assert not db.execute("SELECT 1 FROM note_sync_cursors WHERE source_app=?", ("@memory-v1:meta:" + memory,)).fetchone()
    assert store.verify_fts_integrity(owner)
finally:
    store.pool.close_all()
`;
    const entry = spawnPython(pythonExecutable, ["-W", "error::ResourceWarning", "-c", script, v4.root, owner, memoryId, sentinel]);
    const [code] = await entry.exited;
    entry.child.stdout.destroy(); entry.child.stderr.destroy();
    if (entry.error) throw entry.error;
    if (code !== 0 || /ResourceWarning/.test(entry.diagnostics)) throw new Error("Memory/FTS erasure check failed: " + entry.diagnostics);
  }
  try {
    v4 = await startPhase2cLiveServer(nativeFetch, { pythonExecutable, version: 4 }); servers.push(v4);
    const v3 = await startPhase2cLiveServer(nativeFetch, { pythonExecutable, version: 3 }); servers.push(v3);
    return { v4: v4.fixture, v3: v3.fixture, close, verifyMemoryErased };
  } catch (error) { await close(); throw error; }
}
