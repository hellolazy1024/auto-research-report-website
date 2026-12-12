import { createHash } from "node:crypto";
import { readFile, readdir } from "node:fs/promises";

import { verifyReaderRelease } from "./public-feedback-release.mjs";
import { checkPublicReaderNotes } from "./check-public-reader-notes.mjs";

const root = new URL("../public/feedback-pages/", import.meta.url);
const indexBytes = await readFile(new URL("index.json", root));
await verifyReaderRelease(indexBytes);
const index = JSON.parse(indexBytes);
const hash = /^[a-f0-9]{64}$/;
const checkedMedia = new Set();
async function verified(relative, expected) {
  if (!hash.test(expected)) throw Error("Invalid public feedback digest");
  const bytes = await readFile(new URL(relative, root));
  if (createHash("sha256").update(bytes).digest("hex") !== expected)
    throw Error("Public feedback hash mismatch: " + relative);
  return bytes;
}
const required = ["/", "/reports", "/topics", "/contributors", "/group-mods"];
const catalog = JSON.parse(await readFile(new URL("../word-reports/catalog.json", root), "utf8"));
for (const [day, record] of Object.entries(catalog.days)) {
  required.push("/reports/" + day);
  for (const version of record.versions) required.push("/reports/" + day + "?version=" + version.sha256);
}
const topics = JSON.parse(await readFile(new URL("../word-reports/topics.json", root), "utf8"));
for (const topic of topics.topics) {
  const path = "/topics/" + topic.id;
  required.push(path);
  if (!topic.report) continue;
  const folder = new URL("../word-reports/topic-reports/" + topic.id + "/", root);
  for (const version of await readdir(folder)) {
    if (hash.test(version)) required.push(path + "?view=report&version=" + version);
  }
}
for (const route of required) {
  if (!Object.hasOwn(index, route)) throw Error("Missing public feedback view: " + route);
}
for (const version of new Set(Object.values(index))) {
  const doc = JSON.parse(await verified("documents/" + version + ".json", version));
  if (index[doc.route] !== version || !doc.blocks.length)
    throw Error("Publication index disagrees with " + doc.route);
  for (const block of doc.blocks) {
    if (typeof block.text !== "string" || !block.text.trim() || typeof block.context !== "string")
      throw Error("Invalid block: " + doc.route);
    if (block.imageUrl && !/^https?:\/\//.test(block.imageUrl))
      throw Error("Invalid external image reference");
    if (block.media && !checkedMedia.has(block.media)) {
      await verified("media/" + block.media + ".png", block.media);
      checkedMedia.add(block.media);
    }
  }
}
console.log(
  Object.keys(index).length + " public views and " + checkedMedia.size + " archived graphics verified",
);
console.log("Public reader text verified:", await checkPublicReaderNotes());
