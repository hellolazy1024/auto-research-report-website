/** Bounded rendering of the existing note_lookup tool result. */
export interface NoteLookupArguments { query: string; limit: number; offset: number; noteId?: string; }
export interface NoteLookupItem { noteId: string; note_markdown: string; highlight_text: string; sourceArchived: boolean; textTruncated?: boolean; }
export interface NoteLookupPage {
  notes: NoteLookupItem[]; returnedNotes: number; scannedNotes: number; hasMore: boolean; nextOffset: number | null;
  lookup: Omit<NoteLookupArguments, "offset">;
}
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const integer = (value: unknown, min: number, max: number): value is number => typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;
export function noteLookupPage(value: unknown): NoteLookupPage | undefined {
  if (!object(value) || value.countScope !== "page" || !Array.isArray(value.notes) || value.notes.length > 50
    || value.returnedNotes !== value.notes.length || !integer(value.scannedNotes, 0, 100) || typeof value.hasMore !== "boolean"
    || (value.hasMore ? !integer(value.nextOffset, 1, 1_000_000) : value.nextOffset !== null) || !object(value.lookup)) return;
  const lookup = value.lookup;
  if (typeof lookup.query !== "string" || [...lookup.query].length > 4000 || !integer(lookup.limit, 1, 50)
    || (lookup.noteId !== undefined && (typeof lookup.noteId !== "string" || lookup.noteId.length > 300))) return;
  const notes: NoteLookupItem[] = [];
  for (const item of value.notes) {
    if (!object(item) || typeof item.noteId !== "string" || !item.noteId || item.noteId.length > 300
      || typeof item.note_markdown !== "string" || typeof item.highlight_text !== "string" || typeof item.sourceArchived !== "boolean") return;
    notes.push({ noteId: item.noteId, note_markdown: item.note_markdown, highlight_text: item.sourceArchived ? "" : item.highlight_text,
      sourceArchived: item.sourceArchived, textTruncated: item.textTruncated === true });
  }
  return { notes, returnedNotes: notes.length, scannedNotes: value.scannedNotes, hasMore: value.hasMore, nextOffset: value.nextOffset as number | null,
    lookup: { query: lookup.query, limit: lookup.limit, ...(typeof lookup.noteId === "string" ? { noteId: lookup.noteId } : {}) } };
}
