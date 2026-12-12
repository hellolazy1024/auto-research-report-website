import type { WorkbenchNotesApi } from "./workbench-notes-api";
import type { PrivateNoteItem, NoteQuota } from "./workbench-agent-contracts";
import { PUBLIC_NOTES_SOURCE_APP } from "./public-notes-model";
/** The drawer and in-article marks use the same pagination boundary. */
export async function loadPublicNotes(client: Pick<WorkbenchNotesApi, "listItems">, signal?: AbortSignal) {
  const items: PrivateNoteItem[] = []; const seen = new Set<string>();
  let cursor: string | undefined;
  let quota: NoteQuota | undefined;
  let maxPages = 10;
  for (let page=0; page<maxPages; page++) {
    signal?.throwIfAborted();
    const result = await client.listItems({sourceApp: PUBLIC_NOTES_SOURCE_APP, limit:100, ...(cursor ? {cursor} : {})}, signal);
    signal?.throwIfAborted();
    quota = result.quota ?? quota;
    // Preserve read access for accounts already over the new creation limit.
    if (quota && Number.isSafeInteger(quota.used) && quota.used >= 0) maxPages = Math.max(10, Math.ceil(quota.used / 100) + 1);
    items.push(...result.items);
    if (!result.hasMore) return {items,quota,truncated:false};
    if (!result.nextCursor || seen.has(result.nextCursor)) return {items,quota,truncated:true};
    cursor=result.nextCursor; seen.add(cursor);
  }
  return {items,quota,truncated:true};
}
