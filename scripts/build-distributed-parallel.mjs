import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const root = new URL("../src/pages/distributed-parallel-data/", import.meta.url);
const read = async name => JSON.parse(await readFile(new URL(name, root), "utf8"));
const [questions, papers, prs] = await Promise.all([read("questions.json"), read("papers.json"), read("prs.json")]);
const used = new Set();
function resolve(ids, cards) {
  return ids.map(id => {
    const matches = cards.filter(card => card.id === id);
    if (matches.length !== 1 || used.has(id)) throw new Error(`Missing or duplicate evidence: ${id}`);
    used.add(id);
    return matches[0];
  });
}
const output = questions.map(({ paperIds, prIds, ...question }) => ({ ...question, papers: resolve(paperIds, papers), prs: resolve(prIds, prs) }));
if (used.size !== papers.length + prs.length) throw new Error("Unassigned evidence card");
const text = JSON.stringify(output, null, 2) + "\n";
const target = new URL("problems.json", root);
if (process.argv.includes("--check")) {
  if ((await readFile(target, "utf8")).replace(/\r\n/g, "\n") !== text) throw new Error("Stale distributed parallel data: run node scripts/build-distributed-parallel.mjs");
  console.log("Distributed parallel maintenance sources match generated data.");
} else {
  await writeFile(target, text);
  console.log(`Generated ${fileURLToPath(target)}`);
}
