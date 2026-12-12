import test from "node:test";
import assert from "node:assert/strict";
import { lstat, mkdir, mkdtemp, readFile, rm, writeFile, symlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { gunzipSync } from "node:zlib";
import { deterministicGzip, isAllowedWebsiteOrigin, isCompressibleExtension, sealBuild } from "../build-workbench.mjs";

const sha256 = (value) => createHash("sha256").update(value).digest("hex");
const asciiOrder = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
async function createBuild(context, assets = {}) {
  const directory = await mkdtemp(path.join(tmpdir(), "workbench-encodings-"));
  context.after(() => rm(directory, { recursive: true, force: true }));
  for (const [relative, bytes] of Object.entries({ "index.html": "entry", ...assets })) {
    await mkdir(path.dirname(path.join(directory, relative)), { recursive: true });
    await writeFile(path.join(directory, relative), bytes);
  }
  return directory;
}

test("workbench receipt fixes same-origin mode, source version and exact file bytes", async () => {
  const dir = await mkdtemp(path.join(tmpdir(), "workbench-release-"));
  await writeFile(path.join(dir, "index.html"), "<html>controlled workbench</html>");
  const receipt = await sealBuild(dir, "a".repeat(40));
  assert.equal(receipt.format, "research-workbench-web-v1");
  assert.equal(receipt.api, "same-origin");
  assert.equal(receipt.mode, "workbench");
  assert.equal(receipt.base, "/");
  assert.equal(receipt.sourceCommit, "a".repeat(40));
  assert.equal(receipt.files["index.html"], createHash("sha256").update(await readFile(path.join(dir, "index.html"))).digest("hex"));
  await assert.rejects(() => sealBuild(dir, "a".repeat(40)), /already exists/);
});

test("runtime database and symlink do not become static workbench assets", async () => {
  const privateDir = await mkdtemp(path.join(tmpdir(), "workbench-private-"));
  await writeFile(path.join(privateDir, "index.html"), "entry");
  await writeFile(path.join(privateDir, "workbench.sqlite3"), "PRIVATE");
  await assert.rejects(() => sealBuild(privateDir, "a".repeat(40)), /runtime/);
  const linkedDir = await mkdtemp(path.join(tmpdir(), "workbench-linked-"));
  await writeFile(path.join(linkedDir, "index.html"), "entry");
  if (process.platform === "win32") {
    await mkdir(path.join(linkedDir, "assets"));
    await symlink(path.join(linkedDir, "assets"), path.join(linkedDir, "linked-assets"), "junction");
  } else {
    await symlink(path.join(linkedDir, "index.html"), path.join(linkedDir, "copy.html"));
  }
  await assert.rejects(() => sealBuild(linkedDir, "a".repeat(40)), /symlink/);
});

test("deterministic gzip fixes header metadata and preserves the exact input bytes", () => {
  for (const input of [Buffer.alloc(0), Buffer.from("controlled public asset\n".repeat(100)), Buffer.from([0, 255, 128, 1])]) {
    const first = deterministicGzip(input);
    const second = deterministicGzip(input);
    assert.deepEqual(first, second);
    assert.equal(sha256(first), sha256(second));
    assert.ok(first.length >= 10);
    assert.deepEqual([...first.subarray(0, 4)], [0x1f, 0x8b, 0x08, 0x00]);
    assert.deepEqual([...first.subarray(4, 8)], [0, 0, 0, 0]);
    assert.equal(first[9], 0);
    assert.equal(Buffer.compare(gunzipSync(first), input), 0);
  }
});

test("compression eligibility uses only case-insensitive text extensions", () => {
  for (const extension of [".html", ".js", ".mjs", ".css", ".json", ".svg", ".txt", ".xml"]) {
    assert.equal(isCompressibleExtension("assets/file" + extension), true);
    assert.equal(isCompressibleExtension("assets/file" + extension.toUpperCase()), true);
  }
  for (const extension of [".png", ".jpg", ".jpeg", ".webp", ".pdf", ".docx", ".zip", ".woff2", ".gz", ".bin", ""]) {
    assert.equal(isCompressibleExtension("assets/file" + extension), false);
  }
  assert.equal(isCompressibleExtension("assets/file.js.gz"), false);
  assert.equal(isCompressibleExtension("assets/file.json/image.png"), false);
});

test("text precompression records exact encodings and remains compatible with every v1 receipt check", async (context) => {
  const names = ["index.html", "assets/index-AbCd1234.js", "assets/module.MJS", "assets/Z.css",
    "assets/a.json", "images/icon.SVG", "assets/_notes.TXT", "sitemap.xml"];
  const assets = Object.fromEntries(names.map((name, index) => [name, Buffer.from(("controlled public asset " + index + "\n").repeat(100))]));
  const directory = await createBuild(context, assets);
  const receipt = await sealBuild(directory, "b".repeat(40));
  const manifestBytes = await readFile(path.join(directory, "static-encodings.json"));
  const manifest = JSON.parse(manifestBytes);
  assert.equal(manifestBytes.at(-1), 10);
  assert.deepEqual(Object.keys(manifest), ["format", "files"]);
  assert.equal(manifest.format, "research-workbench-encodings-v1");
  assert.deepEqual(Object.keys(manifest.files), [...names].sort(asciiOrder));
  for (const [relative, identity] of Object.entries(assets)) {
    const gzipPath = `encoded/${relative}.gz`;
    const compressed = await readFile(path.join(directory, gzipPath));
    assert.deepEqual(manifest.files[relative], {
      identitySha256: sha256(identity), identitySize: identity.length,
      gzipPath, gzipSha256: sha256(compressed), gzipSize: compressed.length,
    });
    assert.ok(compressed.length * 100 <= identity.length * 95);
    assert.deepEqual(compressed, deterministicGzip(identity));
    assert.deepEqual(gunzipSync(compressed), identity);
  }
  assert.deepEqual(Object.keys(receipt), ["format", "mode", "api", "base", "sourceCommit", "files"]);
  assert.equal(receipt.format, "research-workbench-web-v1");
  assert.equal(receipt.mode, "workbench");
  assert.equal(receipt.api, "same-origin");
  assert.equal(receipt.base, "/");
  assert.equal(receipt.sourceCommit, "b".repeat(40));
  const expectedPaths = [...names, ...names.map(name => `encoded/${name}.gz`), "static-encodings.json"].sort(asciiOrder);
  assert.deepEqual(Object.keys(receipt.files), expectedPaths);
  for (const [relative, expected] of Object.entries(receipt.files)) {
    assert.equal(typeof expected, "string");
    assert.match(expected, /^[0-9a-f]{64}$/);
    assert.equal(path.posix.isAbsolute(relative), false);
    assert.equal(relative.includes("\\"), false);
    assert.ok(relative.split("/").every(segment => segment && !segment.startsWith(".")));
    assert.ok(path.resolve(directory, relative).startsWith(directory + path.sep));
    assert.doesNotMatch(path.posix.extname(relative).toLowerCase(), /^\.(?:db|sqlite|sqlite3|key|pem|log)$/);
    let full = directory;
    for (const segment of relative.split("/")) {
      full = path.join(full, segment);
      assert.equal((await lstat(full)).isSymbolicLink(), false);
    }
    assert.equal((await lstat(full)).isFile(), true);
    assert.equal(sha256(await readFile(full)), expected);
  }
  assert.deepEqual(JSON.parse(await readFile(path.join(directory, "workbench-release.json"))), receipt);

  const repeatedDirectory = await createBuild(context, Object.fromEntries(Object.entries(assets).reverse()));
  const repeated = await sealBuild(repeatedDirectory, "b".repeat(40));
  assert.deepEqual(repeated, receipt);
  assert.deepEqual(await readFile(path.join(repeatedDirectory, "static-encodings.json")), manifestBytes);
});

test("compression enforces the 512-byte minimum and the five-percent savings threshold", async (context) => {
  const entropy = Buffer.concat(Array.from({ length: 16 }, (_, index) => createHash("sha256").update("entropy-" + index).digest()));
  assert.ok(entropy.length >= 512);
  assert.ok(deterministicGzip(entropy).length * 100 > entropy.length * 95);
  const directory = await createBuild(context, {
    "small.txt": Buffer.alloc(511, "a"), "minimum.txt": Buffer.alloc(512, "a"), "entropy.txt": entropy,
  });
  const receipt = await sealBuild(directory, "a".repeat(40));
  const manifest = JSON.parse(await readFile(path.join(directory, "static-encodings.json")));
  assert.deepEqual(Object.keys(manifest.files), ["minimum.txt"]);
  assert.equal(manifest.files["minimum.txt"].identitySize, 512);
  assert.ok(receipt.files["encoded/minimum.txt.gz"]);
  for (const relative of ["small.txt", "entropy.txt"]) {
    assert.ok(receipt.files[relative]);
    assert.equal(receipt.files[`encoded/${relative}.gz`], undefined);
    await assert.rejects(() => lstat(path.join(directory, `encoded/${relative}.gz`)), { code: "ENOENT" });
  }
});

test("binary assets remain untouched and an empty encoding manifest creates no encoded directory", async (context) => {
  const names = [".png", ".jpg", ".jpeg", ".webp", ".pdf", ".docx", ".zip", ".woff2", ".gz"]
    .map(extension => "assets/repetitive" + extension);
  const assets = Object.fromEntries(names.map(name => [name, Buffer.alloc(2048, "a")]));
  const directory = await createBuild(context, assets);
  const receipt = await sealBuild(directory, "a".repeat(40));
  const bytes = await readFile(path.join(directory, "static-encodings.json"));
  assert.equal(bytes.at(-1), 10);
  assert.deepEqual(JSON.parse(bytes), { format: "research-workbench-encodings-v1", files: {} });
  assert.deepEqual(Object.keys(receipt.files), ["index.html", "static-encodings.json", ...names].sort(asciiOrder));
  assert.equal(receipt.files["static-encodings.json"], sha256(bytes));
  for (const [relative, identity] of Object.entries(assets)) {
    assert.deepEqual(await readFile(path.join(directory, relative)), identity);
    assert.equal(receipt.files[relative], sha256(identity));
  }
  await assert.rejects(() => lstat(path.join(directory, "encoded")), { code: "ENOENT" });
});

for (const reserved of ["workbench-release.json", "static-encodings.json", "encoded"]) {
  for (const kind of ["file", "directory"]) {
    test(`sealing rejects an existing reserved ${reserved} ${kind} before generating files`, async (context) => {
      const directory = await createBuild(context, { "index.html": Buffer.alloc(1024, "a") });
      const target = path.join(directory, reserved);
      if (kind === "file") await writeFile(target, "existing");
      else await mkdir(target);
      await assert.rejects(() => sealBuild(directory, "a".repeat(40)), /already exists/);
      if (reserved !== "encoded") await assert.rejects(() => lstat(path.join(directory, "encoded")), { code: "ENOENT" });
      if (reserved !== "static-encodings.json") await assert.rejects(() => lstat(path.join(directory, "static-encodings.json")), { code: "ENOENT" });
      if (kind === "file") assert.equal(await readFile(target, "utf8"), "existing");
    });
  }
}

const acceptedOrigins = [
  "https://github.com/XilingGao/auto-research-report-website.git",
  "https://github.com/XilingGao/auto-research-report-website",
  "git@github.com:XilingGao/auto-research-report-website.git",
  "git@github.com:XilingGao/auto-research-report-website",
  "ssh://git@github.com:XilingGao/auto-research-report-website.git",
  "ssh://git@github.com:XilingGao/auto-research-report-website",
  "https://github.com/KazzeMaru/auto-research-report-website.git",
  "https://github.com/KazzeMaru/auto-research-report-website",
  "git@github.com:KazzeMaru/auto-research-report-website.git",
  "https://github.com/intellistream/auto-research-report-website.git",
  "https://github.com/intellistream/auto-research-report-website",
  "git@github.com:intellistream/auto-research-report-website.git",
  "git@github.com:intellistream/auto-research-report-website",
  "ssh://git@github.com/intellistream/auto-research-report-website.git",
  "ssh://git@github.com/intellistream/auto-research-report-website",
];

for (const origin of acceptedOrigins) {
  test("website origin accepts " + origin, () => {
    assert.equal(isAllowedWebsiteOrigin(origin), true);
  });
}

test("website origin rejects unrelated repositories, forks, and alternate transports", () => {
  const rejected = [
    "https://github.com/intellistream/auto-research-report.git",
    "git@github.com:intellistream/auto-research-report",
    "ssh://git@github.com/intellistream/auto-research-report.git",
    "https://github.com/other-org/auto-research-report-website.git",
    "git@github.com:other-org/auto-research-report-website",
    "ssh://git@github.com/other-org/auto-research-report-website.git",
    "https://github.com/intellistream/unrelated.git",
    "http://github.com/intellistream/auto-research-report-website.git",
    "git://github.com/intellistream/auto-research-report-website.git",
    "file:///intellistream/auto-research-report-website.git",
    "https://token@github.com/intellistream/auto-research-report-website.git",
    "https://user:token@github.com/intellistream/auto-research-report-website",
    "ssh://token@github.com/intellistream/auto-research-report-website.git",
    "https://github.com.evil.example/intellistream/auto-research-report-website.git",
    "https://github.com@evil.example/intellistream/auto-research-report-website.git",
    "git@github.com.evil.example:intellistream/auto-research-report-website.git",
    "ssh://git@github.com.evil.example/intellistream/auto-research-report-website.git",
    "https://evil.example/github.com/intellistream/auto-research-report-website.git",
    "https://github.com:443/intellistream/auto-research-report-website.git",
    "", null, undefined, 42,
  ];
  for (const origin of acceptedOrigins) {
    rejected.push(
      origin + "/", origin + "/extra", origin + ".evil",
      origin + "?ref=main", origin + "#main",
      " " + origin, origin + " ", origin + "\n", origin + "\r\n",
      origin + "\0", origin.replace("website", "website-backup"),
    );
  }
  for (const origin of rejected) {
    assert.equal(isAllowedWebsiteOrigin(origin), false, "Unexpected accepted origin: " + JSON.stringify(origin));
  }
});
