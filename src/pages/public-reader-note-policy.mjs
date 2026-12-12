// Shared at runtime by the browser sanitizer and the publication gate.
// Python uses the same semantics and the same cross-language contract cases.
const BREAKS = /\r\n?|[\u0085\u2028\u2029]/g;
const SPACES = /[\u0009\u000b\u000c\u0020\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/g;
const URL = /https?:\/\/[^ \n<>"'，。！？；、（）《》「」【】]+/gi;
const CODES = "upstream_alert_unresolved|claim_not_supported|reader_receipt_missing|needs_revision|draft_missing|checkpoint_receipt_missing_or_unconfirmed";
const BOUNDARY = "(?<![A-Za-z0-9_./:@-])";
const IDENTITY = new RegExp(BOUNDARY + "(?:github[ ]*:[ ]*pull[ ]*:|arxiv[ ]*:[ ]*(?:[0-9]{4}\\.[0-9]{4,5}|[a-z.-]+/[0-9]{7})[ ]*@[ ]*v[0-9]*(?![A-Za-z0-9_./:@-]))", "im");
const CARD = new RegExp(BOUNDARY + "[\"']?card_id[\"']?[ ]*[:=]", "im");
const REASONS = new RegExp(BOUNDARY + "[\"']?reasons?[\"']?[ ]*[:=]", "im");
const CHECKLIST = /(?:^|[\n,{])[ ]*(?:[-*][ ]*)?["']?review_checklist["']?[ ]*[:：][ ]*(?:[\[{]|$)/im;
const FIELD = new RegExp("(?:^|[\\n,{;；])[ ]*[\"']?(?:review_status|review_state|reasons?|status)[\"']?[ ]*[:=][ ]*\\[?[ ]*[\"']?[ ]*(?:" + CODES + ")(?![A-Za-z0-9_./:@-])", "im");
const MARKER = new RegExp("^[ ]*(?:[-*][ ]*)?(?:" + CODES + ")(?:[ ]*[:：=][ ]*[A-Za-z0-9_./@#:-]+)?[ ]*[;；]?[ ]*$", "im");
const CHINESE = /待人工审稿(?:签字|[:：])/;
const PENDING_QUEUE = /待核条目[:：][^（）()]*[（(](?:[a-z][a-z0-9]*_)+[a-z0-9_]+[）)]/im;

export function isInternalReview(text) {
  text = text.replace(/\p{Cf}/gu, "").replace(BREAKS, "\n").replace(SPACES, " ");
  // Preserve complete source URLs. Only remaining labels, serialized fields or
  // isolated machine-marker lines establish review-queue context.
  text = text.replace(URL, " ");
  const compact = text.replace(/[ \n]/g, "");
  return CHINESE.test(compact) || PENDING_QUEUE.test(compact) || IDENTITY.test(text)
    || (CARD.test(text) && REASONS.test(text)) || CHECKLIST.test(text)
    || FIELD.test(text) || MARKER.test(text);
}
