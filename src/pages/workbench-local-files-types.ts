export type LocalFileUploadTarget = { sessionId: string; studyId?: never } | { studyId: string; sessionId?: never };
export type LocalFileFormat = "pdf" | "txt" | "md" | "html";
export type LocalFileContext = { sessionId: string; studyId?: never; manage?: never } | { studyId: string; sessionId?: never; manage?: never } | { manage: true; sessionId?: never; studyId?: never };
export type LocalFileBinding = { bindingId: string; scope: "session" | "study" | "global"; sessionId?: string; studyId?: string };
export type NewFileBinding = Omit<LocalFileBinding, "bindingId">;
export type LocalFileLocation = { kind: "pdf"; page: number; bbox?: [number, number, number, number]; pageWidth?: number; pageHeight?: number; rotation?: number }
  | { kind: "text"; lineStart?: number; lineEnd?: number; heading?: string; paragraph?: number; charStart?: number; charEnd?: number };
export interface LocalFileAnchor { selection?: { start: number; end: number }; textSelection?: { start: number; end: number }; fileId: string; parseVersion: string; locationId: string; location?: LocalFileLocation; representation?: "native" | "ocr" | "visual_description"; aiReviewed?: boolean; }
export interface LocalFileIssue { code?: string; category?: string; message: string; retryable?: boolean; page?: number; bbox?: number[]; }
export interface LocalFileCoverage { totalPages: number; usablePages: number[]; missing: (number | LocalFileIssue)[]; issues: LocalFileIssue[]; }
export interface LocalFileRecord {
  fileId: string; filename: string; format: LocalFileFormat; byteLength: number; state: "processing" | "ready" | "failed" | "deleted";
  phase: "queued" | "parsing" | "complete" | "failed" | "deleted"; parseVersion: string | null; error: LocalFileIssue | null;
  bindings: LocalFileBinding[]; coverage: LocalFileCoverage; createdAt: number; updatedAt: number;
}
/** A reader projection. Coverage diagnostics and management fields have not been loaded. */
export interface LocalFileReaderMetadata {
  fileId: string; filename: string; format: LocalFileFormat; byteLength: number; parseVersion: string | null; totalPages: number;
}
export interface LocalFileLimits { singleFileBytes: Record<LocalFileFormat, number>; accountBytes: number; accountFiles: number; }
export interface LocalFileQuota { limits: LocalFileLimits; usage: { bytes: number; files: number }; remaining: { bytes: number; files: number }; }
export interface LocalFileList { files: LocalFileRecord[]; total: number; limit: number; offset: number; }
export interface LocalFileSegment extends LocalFileAnchor { text: string; title?: string; nodeId?: string; }
export interface LocalFileContent { fileId: string; parseVersion: string; segments: LocalFileSegment[]; coverage: LocalFileCoverage; total: number; limit?: number; offset?: number; }
export interface LocalFileNoteTarget {
  fileId: string; parseVersion: string; locationId: string; sessionId?: string; selection?: { start: number; end: number }; textSelection?: { start: number; end: number }; title?: string;
  reportId?: never; reportVersion?: never; sectionId?: never; dailyReportId?: never; anchor?: never; url?: never; canonicalArxivId?: never; selectors?: never;
}
export function filePositionLabel(location?: LocalFileLocation): string {
  if (!location) return "原文片段";
  return location.kind === "pdf" ? `第 ${location.page} 页${location.bbox ? " · 原文区域" : ""}`
    : [location.heading, location.lineStart ? `第 ${location.lineStart}${location.lineEnd && location.lineEnd !== location.lineStart ? `–${location.lineEnd}` : ""} 行` : location.paragraph ? `第 ${location.paragraph} 段` : "原文片段"].filter(Boolean).join(" · ");
}
export function fileBytes(bytes: number): string {
  return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MiB` : bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KiB` : `${bytes} B`;
}

export function fileHasPublishedContent(file: LocalFileRecord): boolean { return !!file.parseVersion && (file.state === "ready" || file.state === "processing"); }
