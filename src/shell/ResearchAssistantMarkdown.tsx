import { useLayoutEffect } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { isSafeHttpUrl } from "../pages/WorkbenchAgentMessage";

const components: Components = {
  a: ({ href, children }) => href && isSafeHttpUrl(href)
    ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
    : <>{children}</>,
  img: ({ alt }) => <>{alt}</>,
  table: ({ children }) => (
    <div className="research-assistant-table" role="region" aria-label="回答表格" tabIndex={0}>
      <table>{children}</table>
    </div>
  ),
};
const remarkPlugins = [remarkGfm];

export default function ResearchAssistantMarkdown({
  text, onReady,
}: { text: string; onReady: () => void }) {
  useLayoutEffect(() => onReady(), [onReady]);
  return <Markdown skipHtml components={components} remarkPlugins={remarkPlugins}>{text}</Markdown>;
}
