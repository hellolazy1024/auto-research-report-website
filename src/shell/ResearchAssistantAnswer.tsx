import { lazy, memo, Suspense } from "react";
import { AsyncLoadBoundary } from "./AsyncLoadBoundary";

const Markdown = lazy(() => import("./ResearchAssistantMarkdown"));

export default memo(function ResearchAssistantAnswer({
  text, onReady,
}: { text: string; onReady: () => void }) {
  const plain = <div className="research-assistant-answer-plain">{text}</div>;
  return (
    <div className="research-assistant-answer">
      <AsyncLoadBoundary fallback={plain}>
        <Suspense fallback={plain}>
          <Markdown text={text} onReady={onReady} />
        </Suspense>
      </AsyncLoadBoundary>
    </div>
  );
});
