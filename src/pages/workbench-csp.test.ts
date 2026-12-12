// @vitest-environment node
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { expect, it } from "vitest";

it("keeps every browser source free of Ajv imports and dynamic code evaluation", () => {
  const violations: string[] = [];
  function visit(directory: string) {
    for (const file of readdirSync(directory, { withFileTypes: true })) {
      const name = path.join(directory, file.name);
      if (file.isDirectory()) { visit(name); continue; }
      if (!/\.[cm]?[jt]sx?$/.test(name) || /\.test\./.test(name)) continue;
      const source = ts.createSourceFile(name, readFileSync(name, "utf8"), ts.ScriptTarget.Latest, true);
      function scan(node: ts.Node) {
        if (ts.isStringLiteralLike(node) && /^ajv(?:-formats)?(?:\/|$)/.test(node.text)) violations.push(`${name}: Ajv module ${node.text}`);
        if (ts.isIdentifier(node) && ["eval", "Function"].includes(node.text)) violations.push(`${name}: dynamic code ${node.text}`);
        if (ts.isElementAccessExpression(node) && node.argumentExpression && ts.isStringLiteralLike(node.argumentExpression)
          && ["eval", "Function"].includes(node.argumentExpression.text)) violations.push(`${name}: dynamic code property`);
        ts.forEachChild(node, scan);
      }
      scan(source);
    }
  }
  visit(path.resolve("src"));
  expect(violations).toEqual([]);
});
