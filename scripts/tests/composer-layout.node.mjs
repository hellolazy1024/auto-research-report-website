import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// jsdom has no layout engine, so a layout regression cannot be measured in
// vitest. These guards keep the rules that squeezed the composer (#175) from
// coming back without anyone noticing.
const read = file => readFileSync(new URL(`../../src/pages/${file}`, import.meta.url), "utf8");
const css = [read("workbench-agent.css"), read("workbench-agent-layout.css")].join("\n");

test("the composer textarea always spans the composer width", () => {
  const rule = /\.wb-agent-composer textarea\s*\{([^}]*)\}/.exec(css);
  assert.ok(rule, "missing .wb-agent-composer textarea rule");
  assert.match(rule[1], /width:\s*100%/, "composer textarea lost its full width");
});

test("a selected skill never narrows the composer textarea", () => {
  assert.doesNotMatch(css, /:has\([^)]*skill[^)]*\)\s*textarea[^{]*\{[^}]*width:\s*auto/,
    "a skill-scoped rule must not reset the textarea width to auto");
  assert.doesNotMatch(css, /min-width:\s*min\(100%,\s*180px\)/,
    "the 180px skill minimum must not return");
  assert.doesNotMatch(css, /wb-agent-reference-bar[^{]*:has\([^)]*skill[^)]*\)\s*\{[^}]*float:\s*left/,
    "the skill chip row must not float beside the textarea");
});

test("a long reference title stays on one truncated line", () => {
  assert.match(css, /\.wb-agent-composer \.wb-agent-reference-chip > span\s*\{[^}]*text-overflow:\s*ellipsis/,
    "composer reference chips must truncate long titles");
});

test("the textarea keeps a soft focus outline for pointer and keyboard focus", () => {
  assert.match(css, /\.wb-agent-composer textarea:focus\s*\{[^}]*outline:\s*2px solid rgba\(20,\s*96,\s*77,\s*\.16\)/,
    "focused textarea must keep a soft outline");
  assert.doesNotMatch(css, /\.wb-agent-composer textarea:focus-visible\s*\{[^}]*outline:\s*none/,
    "the textarea must not drop its focus outline");
});
