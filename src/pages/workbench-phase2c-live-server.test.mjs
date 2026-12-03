// @vitest-environment node
import { mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resolvePythonExecutable, startPhase2cLiveServer } from "./phase2c-live-server.mjs";

let directory;
beforeEach(() => { directory = mkdtempSync(join(tmpdir(), "phase2c-launcher-test-")); });
afterEach(() => { vi.unstubAllEnvs(); rmSync(directory, { recursive: true, force: true }); });
function interpreter(name, script) {
  const path = join(directory, name);
  writeFileSync(path, "#!/bin/sh\n" + script + "\n", { mode: 0o700 });
  return path;
}
const fixtureDirectories = () => readdirSync(directory).filter(name => name.startsWith("phase2c-http-e2e-"));

describe("Phase 2C local Python launcher", () => {
  it("probes the workbench override before PYTHON and checks both dependencies", () => {
    const first = interpreter("workbench-python", '[ "$1" = "-c" ] && [ "$2" = "import fastapi; import uvicorn" ]');
    const second = interpreter("other-python", "exit 0");
    vi.stubEnv("RESEARCH_WORKBENCH_PYTHON", first); vi.stubEnv("PYTHON", second);
    expect(resolvePythonExecutable()).toBe(first);
  });
  it.each(["missing", "missing-dependencies"])("falls back to PYTHON after a %s workbench override", reason => {
    const first = reason === "missing" ? join(directory, "missing-python") : interpreter("without-dependencies", "exit 1");
    const second = interpreter("python", "exit 0");
    vi.stubEnv("RESEARCH_WORKBENCH_PYTHON", first); vi.stubEnv("PYTHON", second);
    expect(resolvePythonExecutable()).toBe(second);
  });
  it("rejects a nonexistent executable without unhandled rejections or leftover fixture directories", async () => {
    const unhandled = vi.fn(), nativeFetch = vi.fn();
    process.on("unhandledRejection", unhandled);
    try {
      await expect(startPhase2cLiveServer(nativeFetch, { pythonExecutable: join(directory, "nonexistent-python"), tempRoot: directory })).rejects.toMatchObject({ code: "ENOENT" });
      await new Promise(resolve => setImmediate(resolve));
      expect(unhandled).not.toHaveBeenCalled(); expect(nativeFetch).not.toHaveBeenCalled();
      expect(fixtureDirectories()).toEqual([]);
    } finally { process.off("unhandledRejection", unhandled); }
  });
  it("removes the fixture directory when Python exits before readiness", async () => {
    const pythonExecutable = interpreter("exits-early", "exit 1");
    await expect(startPhase2cLiveServer(vi.fn(), { pythonExecutable, tempRoot: directory })).rejects.toThrow("exited before readiness");
    expect(fixtureDirectories()).toEqual([]);
  });
  it("terminates Python and removes the fixture directory after a startup timeout", async () => {
    const pythonExecutable = interpreter("never-ready", "exec sleep 30");
    await expect(startPhase2cLiveServer(vi.fn(), { pythonExecutable, tempRoot: directory, startupTimeoutMs: 50 })).rejects.toThrow("startup timed out");
    expect(fixtureDirectories()).toEqual([]);
  });
});
