import { spawnSync } from "node:child_process";

for (const topic of ["aclgraph"]) {
  const python = process.platform === "win32" ? "python" : "python3";
  const result = spawnSync(python,
    ["scripts/import-topic-survey.py", "--topic", topic, "--source", `topics/${topic}/survey.json`, "--check"],
    { stdio: "inherit" });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status ?? 1);
}

const parallel = spawnSync(process.execPath, ["scripts/build-distributed-parallel.mjs", "--check"], { stdio: "inherit" });
if (parallel.error) throw parallel.error;
if (parallel.status !== 0) process.exit(parallel.status ?? 1);

const aclgraph = spawnSync(process.platform === "win32" ? "python" : "python3",
  ["-X", "utf8", "scripts/aclgraph_curation.py", "--check"], { stdio: "inherit" });
if (aclgraph.error) throw aclgraph.error;
if (aclgraph.status !== 0) process.exit(aclgraph.status ?? 1);
