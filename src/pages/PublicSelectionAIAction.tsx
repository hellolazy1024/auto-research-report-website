import { useAgentSelection } from "./AgentSelectionContext";
import type { PublicSelection } from "./public-content-source";

/** Shares the existing Agent draft bridge; never submits a turn on selection. */
export default function PublicSelectionAIAction({ selection, disabled = false, onPrepared }: {
  selection: PublicSelection; disabled?: boolean; onPrepared?: () => void;
}) {
  const assistant = useAgentSelection();
  if (!assistant) return null;
  return <button type="button" disabled={disabled} onClick={() => {
    assistant.openSelection({
      id: `public:${crypto.randomUUID()}`, kind: "public_selection",
      label: selection.source.kind === "daily" ? "日报选文" : "专题选文",
      dailyReportId: selection.target.dailyReportId, anchor: selection.target.anchor,
    }, selection.highlightText);
    onPrepared?.();
  }}>放入AI助手</button>;
}
