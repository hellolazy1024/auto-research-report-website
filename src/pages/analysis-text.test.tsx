// @vitest-environment jsdom
import { render, cleanup } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { ACLGRAPH_PROBLEMS } from "./aclgraph-analysis";
import { INFERENCE_DIAGNOSIS_PROBLEMS } from "./inference-diagnosis";
import SpecDecAnalysis from "./SpecDecAnalysis";
import { specDecProblems } from "./specdec-analysis";
import { graphSections, projectAnalysis, specSections } from "./analysis-text";
import { encodePublicAnchor, publicSelectionPath } from "./public-content-source";
import { paragraphText } from "./public-selection-dom";
import versions from "./analysis-text-versions";

afterEach(cleanup);
it.each([
  { id: "aclgraph", sections: graphSections(ACLGRAPH_PROBLEMS), page: <AclGraphAnalysis topic="aclgraph" /> },
  { id: "inference-diagnosis", sections: graphSections(INFERENCE_DIAGNOSIS_PROBLEMS, true), page: <AclGraphAnalysis topic="inference-diagnosis" problems={INFERENCE_DIAGNOSIS_PROBLEMS} copy={{background: "背景与场景", progress: "现有工作与进展", opportunity: "研究机会"}} /> },
  { id: "speculative-decoding", sections: specSections(specDecProblems), page: <SpecDecAnalysis /> },
] as const)("matches all visible editorial text in reading order for $id", ({ id, sections, page }) => {
  const { container } = render(<MemoryRouter>{page}</MemoryRouter>);
  const nodes = Array.from(container.querySelectorAll<HTMLElement>("[data-report-pointer]"));
  expect(nodes.map(node => [node.dataset.reportPointer, paragraphText(node)])).toEqual([...projectAnalysis(sections)]);
  const anchor = encodePublicAnchor("/analysis/0/1/0", 2, 8, "/analysis/0/2/0");
  expect(publicSelectionPath({ dailyReportId: `topic:${id}@${versions[id]}`, anchor })).toContain("view=analysis-source");
});

it("leaves other topics selectable through their own public page archive", () => {
  const { container, getByText } = render(<MemoryRouter>
    <AclGraphAnalysis problems={INFERENCE_DIAGNOSIS_PROBLEMS} problemLabels={{ background: "专题自定义背景" }} />
  </MemoryRouter>);
  expect(container.querySelector("[data-report-pointer]")).toBeNull();
  expect(getByText(INFERENCE_DIAGNOSIS_PROBLEMS[0].gap.background)).toBeTruthy();
});
