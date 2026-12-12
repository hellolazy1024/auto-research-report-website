import TopicDirectory from "./TopicDirectory";
import type { TopicIndex } from "./TopicPages";
import snapshot from "virtual:topic-directory-index";

// The snapshot and canonical detail assets ship in the same versioned build.
// Development and local report previews retain their live index.
export default function TopicDirectoryRoute({ index, error }: { index?: TopicIndex; error?: string }) {
  return import.meta.env.DEV ? <TopicDirectory index={index} error={error} /> : <TopicDirectory index={snapshot} />;
}
