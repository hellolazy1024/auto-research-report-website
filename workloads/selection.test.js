import { expect, it } from "vitest";
import { selectRecord } from "./selection.js";

const catalog = {
  display_catalog: { classes: [{ id: "W15" }], deliverables: [{ id: "SWE" }] },
  captures: [{ id: "example", state: "ready", name: "example", source_labels: {
    source_kind: "offline", workload_ids: ["W15"], dataset_id: "SWE"
  } }]
};
it("resolves a real batch and keeps absent selections empty", () => {
  expect(selectRecord(catalog, new URLSearchParams("workload=W15&dataset=SWE")).id).toBe("example");
  expect(selectRecord(catalog, new URLSearchParams("workload=W15"))).toBeUndefined();
  expect(selectRecord(catalog, new URLSearchParams("dataset=absent"))).toBeUndefined();
  expect(() => selectRecord(catalog, new URLSearchParams("capture=absent"))).toThrow();
});
