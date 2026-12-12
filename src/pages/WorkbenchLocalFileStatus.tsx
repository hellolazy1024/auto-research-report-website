import type { LocalFileIssue, LocalFileRecord } from "./workbench-local-files-types";
const labels = { processing: "处理中", ready: "已入库", failed: "处理失败", deleted: "来源已删除" };

function processingIssues(file: LocalFileRecord) {
  const groups = new Map<string, { message: string; category?: string; pages: Set<number> }>();
  for (const item of [...file.coverage.missing, ...file.coverage.issues]) {
    const issue: LocalFileIssue = typeof item === "number" ? { page: item, message: "未能识别" } : item;
    const key = JSON.stringify([issue.category, issue.message]);
    const group = groups.get(key) ?? { message: issue.message, category: issue.category, pages: new Set<number>() };
    if (issue.page) group.pages.add(issue.page);
    groups.set(key, group);
  }
  return [...groups.values()];
}

export default function WorkbenchLocalFileStatus({ file, compact = false, detailsOnly = false }: { file: LocalFileRecord; compact?: boolean; detailsOnly?: boolean }) {
  const issues = compact ? [] : processingIssues(file);
  return <div className="wb-file-state" data-file-state={file.state}>
    {!detailsOnly && <span className="wb-file-state-label">{file.state === "processing" && file.parseVersion ? "补充处理中 · 现有内容仍可使用" : labels[file.state]}{file.state === "ready" && file.phase === "failed" ? " · 补充处理失败" : ""}{file.state === "processing" ? file.phase === "queued" ? " · 排队中" : " · 正在解析" : ""}</span>}
    {!compact && <>
      {file.state === "processing" && <progress aria-label={`${file.filename} 处理进度`} />}
      {file.error && <p role="status">{file.error.category === "configuration" ? "处理配置不可用：" : ""}{file.error.message}</p>}
      {file.coverage.totalPages > 0 && <p>{file.coverage.usablePages.length} / {file.coverage.totalPages} 页可用</p>}
      {issues.length > 0 && <ul aria-label="解析覆盖与问题">{issues.map((issue, i) => <li key={i}>
        {issue.pages.size ? `第 ${[...issue.pages].sort((a, b) => a - b).join("、")} 页${issue.message === "未能识别" ? "" : "："}` : ""}
        {issue.category === "configuration" ? "配置或页图传输许可未就绪；" : ""}{issue.message}
      </li>)}</ul>}
    </>}
  </div>;
}
