import PublicNotesDrawer from "./PublicNotesDrawer";
import type { PublicSelection } from "./public-content-source";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import PublicContentSelection from "./PublicContentSelection";
import { analysisPointer, projectAnalysis, type AnalysisText, type AnalysisSection } from "./analysis-text";
import versions from "./analysis-text-versions";

export type AnalysisTopic = keyof typeof versions;
export function AnalysisSelection({ topic, sections, version = versions[topic], children }: {
  topic: AnalysisTopic; sections: AnalysisSection[]; version?: string; children: ReactNode;
}) {
  const blocks = useMemo(() => projectAnalysis(sections), [sections]);
  const [selection,setSelection]=useState<PublicSelection|null>(null);
  const [requested,setRequested]=useState<string[]|null>(null);
  const source={kind:"topic" as const,id:topic,version,surface:"analysis" as const};
  return <><PublicContentSelection source={source} blocks={blocks} onAddNote={setSelection} onOpenNotes={setRequested}>{children}</PublicContentSelection>
    <PublicNotesDrawer key={version} source={source} selection={selection} onSelectionHandled={()=>setSelection(null)} requestedNotes={requested} onRequestedNotesHandled={()=>setRequested(null)} /></>;
}

export function PinnedAnalysis({ topic, version }: { topic: string; version: string }) {
  const [result, setResult] = useState<{ key: string; document?: AnalysisText }>();
  const key = topic + "/" + version;
  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        if (!Object.hasOwn(versions, topic) || !/^[a-f0-9]{64}$/.test(version)) throw new Error();
        const r = await fetch(import.meta.env.BASE_URL + "analysis-text/" + key + ".json", { signal: controller.signal });
        if (!r.ok) throw new Error();
        const bytes = await r.arrayBuffer();
        const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
        if (Array.from(hash, b => b.toString(16).padStart(2, "0")).join("") !== version) throw new Error();
        const document: AnalysisText = JSON.parse(new TextDecoder().decode(bytes));
        if (document.topic !== topic) throw new Error();
        if (!controller.signal.aborted) setResult({ key, document });
      } catch { if (!controller.signal.aborted) setResult({ key }); }
    }
    void load();
    return () => controller.abort();
  }, [key, topic, version]);
  if (result?.key !== key) return <p role="status">正在读取专题剖析原文…</p>;
  if (!result.document) return <p role="alert">此版本的专题剖析原文暂不可用。</p>;
  return <AnalysisSelection topic={topic as AnalysisTopic} sections={result.document.sections} version={version}>
    <article className="acl-analysis"><h1>专题剖析 · 固定版本原文</h1>{result.document.sections.map((section, i) =>
      <section className="acl-problem-section" key={section.id}><h2 data-report-pointer={analysisPointer(i)}>{section.title}</h2>
        {section.groups.map((group, j) => <section key={j}><h3 data-report-pointer={analysisPointer(i, j)}>{group.title}</h3>
          {group.paragraphs.map((text, k) => <p key={k} data-report-pointer={analysisPointer(i, j, k)}>{text}</p>)}</section>)}
      </section>)}</article>
  </AnalysisSelection>;
}
