import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { isInternalReview } from "../src/pages/public-reader-note-policy.mjs";

// Deliberately scan public fields, not source URLs or private review bundles.
export function assertPublicText(text, location) {
  if (isInternalReview(text))
    throw Error("Internal review queue in public reader text: " + location);
}
export async function checkPublicReaderNotes(publicRoot = new URL("../public/", import.meta.url)) {
  const json = async path => JSON.parse(await readFile(new URL(path, publicRoot), "utf8"));
  const catalog = await json("word-reports/catalog.json");
  for (const [day, record] of Object.entries(catalog.days)) {
    const current = record.versions.find(version => version.sha256 === record.current);
    if (!current) throw Error("Missing current daily report: " + day);
    const report = await json("word-reports/" + current.path);
    report.intro.forEach((parts, i) => assertPublicText(parts.map(part => part.text).join(""), `${current.path}:intro/${i}`));
    report.warnings.forEach((text, i) => assertPublicText(text, `${current.path}:warnings/${i}`));
  }
  const index = await json("feedback-pages/index.json");
  for (const version of new Set(Object.values(index))) {
    const doc = await json(`feedback-pages/documents/${version}.json`);
    doc.blocks.forEach((block, i) => {
      assertPublicText(block.text, `${doc.route}:blocks/${i}`);
      assertPublicText(block.context, `${doc.route}:blocks/${i}/context`);
    });
  }
  return { reports: Object.keys(catalog.days).length, documents: new Set(Object.values(index)).size };
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  console.log("Public reader text verified:", await checkPublicReaderNotes());
