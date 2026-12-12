import type { PublicTarget } from "./public-content-source";

export type Evaluation = { rating: "helpful" | "problem"; reason: string | null; note: string };
type FeedbackRecord = {
  id: string;
  revision: number;
  state: "active" | "withdrawn";
  updated: string;
  assessment: "pending" | "needs_evidence" | "accepted" | "declined";
};

export type FeedbackRow = FeedbackRecord & Pick<Evaluation, "rating" | "reason"> & { source: string };
type FeedbackList = { total: number; items: FeedbackRow[] };
export type FeedbackPage = FeedbackList & { countsByState: Record<FeedbackRecord["state"], number> };
export type ReviewGroups = Record<"source" | "rating" | "reason" | "status", { value: string | null; count: number }[]>;
export type ReviewPage = FeedbackList & { groups: ReviewGroups };

export type FeedbackDetail = FeedbackRecord & Evaluation & {
  created: string;
  snapshot: {
    target: Pick<PublicTarget, "dailyReportId" | "anchor">;
    highlightText: string; pageTitle?: string; context?: string; media?: string; imageUrl?: string;
    projectionVersion: string;
    blockPointer: string; endBlockPointer?: string;
    start: number;
    end: number;
    artifactSha256: string;
  };
  result: string | null;
  historicalCorrection: string | null;
  generationChange: string | null;
};
export type ReviewDetail = FeedbackDetail & {
  owner: string;
  internalNote: string | null;
  decisionVersion: number;
  category: FeedbackCategory;
};
export type CreationReceipt = { id: string; revision: 1 };

export type FeedbackCategory = "website" | "content_error" | "expression" | "generation_pattern" | "quality_example";
