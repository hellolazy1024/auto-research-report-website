#!/usr/bin/env node
/**
 * TEST-ONLY, in-memory notes contract mock. Node.js 22+; no runtime packages.
 * Run: node mock_server.mjs [--host 127.0.0.1] [--port 18795]
 * Programmatic: const server = await startMockNotesServer({ port: 0 });
 * server.address().port gives the bound port; await server.close() via callback.
 * createMockNotesServer(options) returns an unbound node:http Server.
 * Validators return { valid: boolean, errors: string[] }; they never coerce input.
 * nowSeconds accepts a Unix-seconds number or a function returning one.
 * Mutations after body collection are synchronous: nonce/idempotency/version
 * checks and commits cannot interleave in this single-process mock.
 * Deletes purge previous plaintext from storage AND the export log. Log sequence
 * numbers remain monotonic; pull readers may therefore encounter sequence gaps.
 * Restart/reset discards all data and invalidates cursors. This is not a service
 * implementation and must never be pointed at production storage.
 */
import { createServer } from 'node:http';
import { createHmac, randomBytes, randomUUID, timingSafeEqual } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { verify, sha256Hex } from './hmac_signer.mjs';

// Content-free location grammar mirrored by note_targets.py and the web writer.
const roots = new Set(('abstract researchQuestions intro summary tldr scopeSummary limitations methodology '
  + 'coverage_notice coverageNotice baselineR3SupplementNote sections chapters taxonomy gaps '
  + 'prProgress papers pullRequests references evidenceDetails hotspots insights featuredPrs '
  + 'baselineUpdates nextWatchlist allTrackedPrs pendingEvidence').split(' '));
const segments = new Set([...roots, ...('subsections paragraphs blocks text content runs items children title zhTitle title_zh '
  + 'headline label name authors triage relevance reason problem approach tradeoff description '
  + 'observation question validation status optimization effects_and_limits repository number '
  + 'body findings evidence conclusion conclusions recommendations details analysis results '
  + 'methods motivation contribution contributions limitations_and_future_work inclusionCriteria exclusionCriteria').split(' ')]);
const index = /^(?:0|[1-9][0-9]{0,15})(?![\s\S])/;
const legacy = new Map([['section-one', '/sections/0'], ['paragraph-one', '/sections/0/paragraphs/0'],
  ['methods', '/methodology'], ['retrieval-evaluation', '/methodology']]);
function pointer(value) {
  if (typeof value !== 'string' || value.length > 1000) return false;
  if (value === '' || value === '/') return true;
  const parts = value.split('/');
  return parts[0] === '' && roots.has(parts[1]) && parts.slice(2).every(p => segments.has(p) || index.test(p));
}
export function reportLocation(value) {
  if (typeof value !== 'string') return null;
  const location = value.startsWith('#') ? value.slice(1) : value;
  if (legacy.has(location)) return legacy.get(location);
  if (roots.has(location)) return `/${location}`;
  if (pointer(location)) return location || '/';
  return /^(?:sec|section|p|paragraph|blk|block|chapter|paper)-[0-9]{1,16}(?![\s\S])/.test(location) ? location : null;
}
export function sanitizeReportTarget(target) {
  if (!target || !Object.hasOwn(target, 'reportId')) return target;
  target = Object.fromEntries(Object.entries(target).filter(([key]) => ['reportId', 'reportVersion', 'sectionId', 'anchor', 'title'].includes(key)));
  const sectionId = reportLocation(target.sectionId) || '/';
  let anchor = sectionId;
  if (typeof target.anchor === 'string' && target.anchor.startsWith('wb-sel:v1?') && Array.from(target.anchor).length <= 1000) {
    try {
      const params = new Map();
      for (const part of target.anchor.slice('wb-sel:v1?'.length).split('&')) {
        const separator = part.indexOf('=');
        let key;
        try { key = decodeURIComponent(separator < 0 ? part : part.slice(0, separator)); } catch { continue; }
        if (!['ptr', 's', 'e'].includes(key)) continue;
        if (separator < 0 || params.has(key)) throw new Error('invalid position');
        params.set(key, decodeURIComponent(part.slice(separator + 1)));
      }
      const ptr = params.get('ptr'), start = params.get('s'), end = params.get('e');
      if (!pointer(ptr) || typeof start !== 'string' || typeof end !== 'string'
        || !index.test(start) || !index.test(end) || !Number.isSafeInteger(Number(end))
        || !(0 <= Number(start) && Number(start) < Number(end))) throw new Error('invalid position');
      const clean = `wb-sel:v1?ptr=${encodeURIComponent(ptr || '/')}&s=${start}&e=${end}`;
      if (clean.length <= 1000) anchor = clean;
    } catch { /* Fail closed to the verified section. */ }
  } else anchor = reportLocation(target.anchor) || sectionId;
  return { ...target, sectionId, anchor };
}

// Shared adversarial vectors also run against the production API in pytest.
export const REPORT_TARGET_VECTORS = [
  { input: { sectionId: '/sections/0', anchor: 'retainedsecretexcerpt' }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } },
  { input: { sectionId: 'retainedsecretexcerpt', anchor: '原文秘密' }, expected: { sectionId: '/', anchor: '/' } },
  { input: { sectionId: '原文秘密', anchor: '/retainedsecretexcerpt body' }, expected: { sectionId: '/', anchor: '/' } },
  { input: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fretainedsecretexcerpt%20body&s=0&e=1' }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } },
  { input: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2Fretainedsecretexcerpt&s=0&e=1' }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } },
  { input: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=0&e=1&pre=REPORT%20SECRET&suf=old' }, expected: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=0&e=1' } },
  { input: { sectionId: '/sections/0', anchor: '/sections/0/paragraphs/0/text' }, expected: { sectionId: '/sections/0', anchor: '/sections/0/paragraphs/0/text' } },
  { input: { sectionId: '/chapters/1', anchor: '/chapters/1/subsections/0/blocks/2/text' }, expected: { sectionId: '/chapters/1', anchor: '/chapters/1/subsections/0/blocks/2/text' } },
  { input: { sectionId: '#section-one', anchor: '#paragraph-one' }, expected: { sectionId: '/sections/0', anchor: '/sections/0/paragraphs/0' } },
  { input: { sectionId: 'methods', anchor: 'retrieval-evaluation' }, expected: { sectionId: '/methodology', anchor: '/methodology' } },
  { input: { sectionId: 'abstract', anchor: 'abstract' }, expected: { sectionId: '/abstract', anchor: '/abstract' } },
  { input: { sectionId: 'sec-12', anchor: 'blk-34' }, expected: { sectionId: 'sec-12', anchor: 'blk-34' } },
  { input: { sectionId: 'section-4', anchor: 'p-2' }, expected: { sectionId: 'section-4', anchor: 'p-2' } },
  { input: { sectionId: 'sec-1\n', anchor: '/sections/0\n' }, expected: { sectionId: '/', anchor: '/' } },
  { input: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0&s=0&e=1%0A' }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } },
  { input: { sectionId: '/sections/0', anchor: 'paragraph-one?pre=REPORT SECRET' }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } },
  { input: { sectionId: '/sections/0', anchor: '{"pre":"REPORT SECRET"}' }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } },
  { input: { sectionId: '/sections/0', anchor: 'plain prose' }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } },
  { input: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0%2Ftext&s=0&e=1&%ZZ=ignored' }, expected: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0%2Ftext&s=0&e=1' } },
  ...['exact=discard', 'pre=%ZZ', '%FF=ignored', 'exact=a=b'].map(context => ({ input: { sectionId: '/sections/0', anchor: `wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=1&e=3&${context}` }, expected: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=1&e=3' } })),
  ...['ptr=%2Fsections%2F1', 's=1', 'e=3', '%70tr=%2Fsections%2F0', '%73=1', '%65=3'].map(extra => ({ input: { sectionId: '/sections/0', anchor: `wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=1&e=3&${extra}` }, expected: { sectionId: '/sections/0', anchor: '/sections/0' } })),
  { input: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0%2Ftext&s=0&e=1&pre=' + '📝'.repeat(480) }, expected: { sectionId: '/sections/0', anchor: 'wb-sel:v1?ptr=%2Fsections%2F0%2Ftext&s=0&e=1' } },
];

const SCHEMA = JSON.parse(readFileSync(new URL('./note-event.schema.json', import.meta.url), 'utf8'));
const LOOPBACK = new Set(['127.0.0.1', '::1', 'localhost']);
const SOURCE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SECURITY_HEADERS = new Set(['x-integration-id', 'x-timestamp', 'x-nonce', 'x-signature-256',
  'idempotency-key', 'authorization', 'cookie', 'x-csrf-token', 'origin', 'x-note-version', 'x-mock-reset', 'content-type']);
const DEFAULT_ORIGINS = ['https://workbench.sage.org.ai', 'http://127.0.0.1:18795', 'http://localhost:18795'];
const MESSAGES = {
  invalid_request: 'Invalid request.', identity_unbound: 'Identity is not bound to this integration.',
  unauthenticated: 'Authentication required.', invalid_signature: 'Invalid integration signature.',
  timestamp_out_of_window: 'Timestamp is outside the allowed window.', authz_stale: 'Authentication authorization is stale.',
  forbidden: 'Operation is forbidden.', scope_denied: 'Required scope is missing.',
  origin_rejected: 'Origin is not allowed.', csrf_invalid: 'Invalid CSRF token.', not_found: 'Note or source not found.',
  replay_detected: 'Nonce has already been used.', idempotency_conflict: 'Idempotency key has different request content.',
  version_conflict: 'Version has different note content.', source_deleted: 'Source was permanently deleted.',
  report_archived: 'Archived reports only accept note text without a highlight.', cursor_expired: 'Cursor is unavailable or expired.',
  payload_too_large: 'Payload exceeds the size limit.', validation_failed: 'Request does not satisfy the notes contract.',
  rate_limited: 'Rate limit exceeded.', storage_unavailable: 'Mock storage is unavailable.',
};

class HttpError extends Error {
  constructor(status, code, close = false) { super(MESSAGES[code]); this.status = status; this.code = code; this.close = close; }
}
const fail = (status, code, close = false) => { throw new HttpError(status, code, close); };
const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);
const own = (v, k) => Object.hasOwn(v, k);
const exactRegex = (regex, v) => typeof v === 'string' && !/[\r\n]/.test(v) && regex.test(v);
const equalSecret = (a, b) => typeof a === 'string' && typeof b === 'string'
  && timingSafeEqual(Buffer.from(sha256Hex(a), 'hex'), Buffer.from(sha256Hex(b), 'hex'));
const stable = v => Array.isArray(v) ? `[${v.map(stable).join(',')}]`
  : object(v) ? `{${Object.keys(v).sort().map(k => `${JSON.stringify(k)}:${stable(v[k])}`).join(',')}}` : JSON.stringify(v);

// RFC 3339 calendar validation: Date.parse alone accepts invalid days (e.g. Feb 30).
function validDateTime(value) {
  if (typeof value !== 'string' || /[\r\n]/.test(value)) return false;
  const m = /^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:[Zz]|([+-])(\d{2}):(\d{2}))$/.exec(value);
  if (!m) return false;
  const [, y, mo, d, h, mi, s, , oh = '0', om = '0'] = m;
  const year = Number(y), month = Number(mo), day = Number(d);
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return month >= 1 && month <= 12 && day >= 1 && day <= days[month - 1]
    && Number(h) <= 23 && Number(mi) <= 59 && Number(s) <= 59
    && Number(oh) <= 23 && Number(om) <= 59 && Number.isFinite(Date.parse(value));
}

function compareDateTimes(a, b) {
  const seconds = value => Date.parse(value.replace(/\.\d+/, ''));
  const delta = seconds(a) - seconds(b);
  if (delta) return delta;
  const fraction = value => /\.(\d+)/.exec(value)?.[1] ?? '';
  const x = fraction(a), y = fraction(b), width = Math.max(x.length, y.length);
  return x.padEnd(width, '0').localeCompare(y.padEnd(width, '0'));
}

function validHttpUri(value) {
  // WHATWG URL parsing repairs invalid URI characters (e.g. backslashes) and
  // accepts Unicode/invalid percent escapes. Enforce the schema's RFC 3986 URI
  // syntax first; callers must percent-encode Unicode paths and use IDNA hosts.
  const parts = /^https?:\/\/([^/?#]+)([^?#]*)(?:\?([^#]*))?(?:#(.*))?$/.exec(value);
  if (!parts) return false;
  const authority = /^(?:[A-Za-z0-9._~!$&'()*+,;=:@\[\]-]|%[0-9a-fA-F]{2})*$/;
  const path = /^(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9a-fA-F]{2})*$/;
  const queryOrFragment = /^(?:[A-Za-z0-9._~!$&'()*+,;=:@/?-]|%[0-9a-fA-F]{2})*$/;
  if (![value, ...parts.slice(1)].filter(v => v !== undefined).every(v => !/[\r\n]/.test(v))) return false;
  if (!authority.test(parts[1]) || !path.test(parts[2]) || !queryOrFragment.test(parts[3] ?? '')
      || !queryOrFragment.test(parts[4] ?? '')) return false;
  try { return ['http:', 'https:'].includes(new URL(value).protocol); } catch { return false; }
}

// A deliberately bounded evaluator for EVERY keyword used in the bundled schema.
// It is not advertised as a general-purpose JSON Schema implementation.
function schemaErrors(value, schema, path = '$') {
  const errors = [];
  const bad = keyword => errors.push(`${path}: ${keyword}`);
  if (schema.$ref) {
    const target = schema.$ref === '#' ? SCHEMA : schema.$ref.slice(2).split('/').reduce((v, k) => v[k], SCHEMA);
    errors.push(...schemaErrors(value, target, path));
  }
  if (schema.type) {
    const types = Array.isArray(schema.type) ? schema.type : [schema.type];
    const matches = t => t === 'object' ? object(value) : t === 'array' ? Array.isArray(value)
      : t === 'null' ? value === null : t === 'integer' ? typeof value === 'number' && Number.isFinite(value) && Number.isInteger(value)
      : typeof value === t;
    if (!types.some(matches)) { bad('type'); return errors; }
  }
  if (own(schema, 'const') && stable(value) !== stable(schema.const)) bad('const');
  if (schema.enum && !schema.enum.some(v => stable(v) === stable(value))) bad('enum');
  if (typeof value === 'number') {
    if (schema.minimum !== undefined && value < schema.minimum) bad('minimum');
    if (schema.maximum !== undefined && value > schema.maximum) bad('maximum');
  }
  if (typeof value === 'string') {
    const length = [...value].length;
    if (!value.isWellFormed()) bad('Unicode');
    if (schema.minLength !== undefined && length < schema.minLength) bad('minLength');
    if (schema.maxLength !== undefined && length > schema.maxLength) bad('maxLength');
    if (schema.pattern && !new RegExp(schema.pattern, 'u').test(value)) bad('pattern');
    if (schema.format === 'uuid' && !exactRegex(UUID, value)) bad('uuid');
    if (schema.format === 'date-time' && !validDateTime(value)) bad('date-time');
    if (schema.format === 'uri' && !validHttpUri(value)) bad('uri');
  }
  if (Array.isArray(value)) {
    if (schema.minItems !== undefined && value.length < schema.minItems) bad('minItems');
    if (schema.maxItems !== undefined && value.length > schema.maxItems) bad('maxItems');
    if (schema.uniqueItems && new Set(value.map(stable)).size !== value.length) bad('uniqueItems');
    if (schema.items) value.forEach((v, i) => errors.push(...schemaErrors(v, schema.items, `${path}[${i}]`)));
  }
  if (object(value)) {
    for (const k of schema.required ?? []) if (!own(value, k)) bad(`required ${k}`);
    for (const k of Object.keys(value)) {
      if (own(schema.properties ?? {}, k)) errors.push(...schemaErrors(value[k], schema.properties[k], `${path}.${k}`));
      else if (schema.additionalProperties === false) bad(`unexpected property ${k}`);
    }
  }
  for (const child of schema.allOf ?? []) errors.push(...schemaErrors(value, child, path));
  if (schema.oneOf && schema.oneOf.filter(s => schemaErrors(value, s, path).length === 0).length !== 1) bad('oneOf');
  if (schema.anyOf && !schema.anyOf.some(s => schemaErrors(value, s, path).length === 0)) bad('anyOf');
  if (schema.not && schemaErrors(value, schema.not, path).length === 0) bad('not');
  if (schema.if && schemaErrors(value, schema.if, path).length === 0 && schema.then) errors.push(...schemaErrors(value, schema.then, path));
  return errors;
}

export function validateIdentity(identity) {
  const errors = schemaErrors(identity, SCHEMA.$defs.Identity);
  return { valid: errors.length === 0, errors };
}

export function validateNoteEvent(event) {
  const errors = schemaErrors(event, SCHEMA);
  if (!errors.length) {
    if (!exactRegex(SOURCE, event.sourceApp)) errors.push('sourceApp: pattern');
    if (compareDateTimes(event.createdAt, event.updatedAt) > 0) errors.push('createdAt must not exceed updatedAt');
    if (event.operation === 'delete' && compareDateTimes(event.deletedAt, event.createdAt) < 0) errors.push('deletedAt precedes createdAt');
    if (event.operation === 'upsert' && !event.highlightText.trim() && !event.noteMarkdown.trim()) errors.push('Empty upsert');
    const target = event.target;
    if (target?.url) {
      try {
        const url = new URL(target.url);
        if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || target.url.split('/')[2].includes('@')) errors.push('Invalid external URL');
      } catch { errors.push('Invalid external URL'); }
    }
    if (target?.canonicalArxivId && !exactRegex(new RegExp(SCHEMA.$defs.Target.properties.canonicalArxivId.pattern), target.canonicalArxivId)) errors.push('Invalid canonical arXiv ID');
    if (target?.selectors) {
      if (new Set(target.selectors.map(s => s.type)).size !== target.selectors.length) errors.push('Duplicate selector type');
      for (const s of target.selectors) if (s.type === 'TextPositionSelector' && s.end <= s.start) errors.push('Selector end must exceed start');
    }
  }
  return { valid: errors.length === 0, errors };
}

export function createDefaultFixtures() {
  // Every token/secret here is a PUBLIC TEST FIXTURE. Never use in production.
  const users = {
    researcher: { userId: '11111111-1111-4111-8111-111111111111', githubId: 10001, role: 'researcher', status: 'active', authzVersion: 1, projectId: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' },
    otherResearcher: { userId: '22222222-2222-4222-8222-222222222222', githubId: 10002, role: 'researcher', status: 'active', authzVersion: 1, projectId: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb' },
    viewer: { userId: '33333333-3333-4333-8333-333333333333', githubId: 10003, role: 'viewer', status: 'active', authzVersion: 1, projectId: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc' },
    disabledUser: { userId: '44444444-4444-4444-8444-444444444444', githubId: 10004, role: 'researcher', status: 'disabled', authzVersion: 2 },
    unboundUser: { userId: '55555555-5555-4555-8555-555555555555', githubId: 10005, role: 'researcher', status: 'active', authzVersion: 1 },
  };
  const integrations = {
    int_notes_local: { integrationId: 'int_notes_local', sourceApp: 'notes-app', secret: 'wb_test_hmac_secret_local_mock_only_01', enabled: true },
    int_notes_disabled: { integrationId: 'int_notes_disabled', sourceApp: 'disabled-app', secret: 'wb_test_hmac_secret_disabled_mock_02', enabled: false },
  };
  // In-memory wb_integration_bindings: identity resolution alone is insufficient.
  const bindings = ['researcher', 'viewer', 'disabledUser'].map(name => ({ integrationId: 'int_notes_local',
    ownerUserId: users[name].userId, provider: 'notes-app', externalUserId: `ext-user-${users[name].githubId}` }));
  const reports = Object.fromEntries([
    ['online', '111111111111', 'online', 'researcher'], ['archived', '222222222222', 'archived', 'researcher'],
    ['deleted', '333333333333', 'deleted', 'researcher'], ['other', '444444444444', 'online', 'otherResearcher'],
  ].map(([name, suffix, state, owner]) => [name, { reportId: `dddddddd-dddd-4ddd-8ddd-${suffix}`,
    state, reportVersion: 'rep-v1', ownerUserId: users[owner].userId,
    ...(state === 'archived' ? { archivedAt: '2020-01-01T00:00:00Z' } : {}) }]));
  const pat = (token, owner = 'researcher', extra = {}) => ({ token, ownerUserId: users[owner].userId,
    scopes: ['notes:read', 'notes:write'], authzVersion: 1, revoked: false, expiresAt: null, ...extra });
  const pats = {
    researcher: pat('wb_pat_devrw001_mockSecretReadWriteToken1234567890'),
    readOnly: pat('wb_pat_devro002_mockSecretReadOnlyToken12345678901', 'researcher', { scopes: ['notes:read'] }),
    writeOnly: pat('wb_pat_devwo003_mockSecretWriteOnlyToken1234567890', 'researcher', { scopes: ['notes:write'] }),
    stale: pat('wb_pat_stale004_mockSecretStaleEpochToken123456789', 'researcher', { authzVersion: 0 }),
    revoked: pat('wb_pat_revok005_mockSecretRevokedToken123456789012', 'researcher', { revoked: true }),
    expired: pat('wb_pat_expir006_mockSecretExpiredToken123456789012', 'researcher', { expiresAt: '1970-01-01T00:00:00Z' }),
    viewer: pat('wb_pat_viewr007_mockSecretViewerToken1234567890123', 'viewer'),
    otherResearcher: pat('wb_pat_other008_mockSecretOtherUserToken1234567890', 'otherResearcher'),
  };
  const sessions = {
    researcher: { token: 'wb_sess_mock_researcher_001', ownerUserId: users.researcher.userId, csrfToken: 'csrf_mock_researcher_001', authzVersion: 1 },
    stale: { token: 'wb_sess_mock_stale_002', ownerUserId: users.researcher.userId, csrfToken: 'csrf_mock_stale_002', authzVersion: 0 },
    viewer: { token: 'wb_sess_mock_viewer_003', ownerUserId: users.viewer.userId, csrfToken: 'csrf_mock_viewer_003', authzVersion: 1 },
  };
  return { testOnly: true, users, integrations, bindings, reports, pats, sessions, allowedOrigins: [...DEFAULT_ORIGINS] };
}

function rejectDuplicateHeaders(req) {
  const seen = new Set();
  for (let i = 0; i < req.rawHeaders.length; i += 2) {
    const key = req.rawHeaders[i].toLowerCase();
    if (SECURITY_HEADERS.has(key) && seen.has(key)) fail(400, 'invalid_request');
    seen.add(key);
  }
}

function readBody(req, ceiling) {
  const length = req.headers['content-length'];
  if (length !== undefined && (!/^[0-9]+$/.test(length) || Number(length) > ceiling)) {
    req.pause();
    fail(413, 'payload_too_large', true);
  }
  return new Promise((resolve, reject) => {
    let count = 0;
    const chunks = [];
    const cleanup = () => { req.off('data', onData); req.off('end', onEnd); req.off('aborted', onAbort); req.off('error', onError); };
    const onError = () => { cleanup(); reject(new HttpError(400, 'invalid_request', true)); };
    const onAbort = onError;
    const onData = chunk => {
      count += chunk.length;
      if (count > ceiling) {
        chunks.length = 0;
        req.pause(); cleanup();
        reject(new HttpError(413, 'payload_too_large', true));
      } else chunks.push(chunk);
    };
    const onEnd = () => { cleanup(); resolve(Buffer.concat(chunks, count)); };
    req.on('data', onData); req.on('end', onEnd); req.on('aborted', onAbort); req.on('error', onError);
  });
}

// RFC 8259 grammar, duplicate decoded-key detection, and lossless wire numbers.
// Paths use RFC 6901 escaping. Container depth includes the root container.
export function parseStrictJson(rawText, { maxDepth = 32 } = {}) {
  let at = 0;
  const numberTokens = new Map();
  const invalid = () => fail(400, 'invalid_request');
  const whitespace = () => { while (/[\x20\t\r\n]/.test(rawText[at] ?? '\0')) at++; };
  const pointer = key => key.replace(/~/g, '~0').replace(/\//g, '~1');
  function string() {
    if (rawText[at++] !== '"') invalid();
    let value = '';
    while (at < rawText.length) {
      const char = rawText[at++];
      if (char === '"') return value;
      if (char.charCodeAt(0) < 0x20) invalid();
      if (char !== '\\') { value += char; continue; }
      const escape = rawText[at++];
      const escapes = { '"': '"', '\\': '\\', '/': '/', b: '\b', f: '\f', n: '\n', r: '\r', t: '\t' };
      if (own(escapes, escape)) value += escapes[escape];
      else if (escape === 'u') {
        const hex = rawText.slice(at, at + 4);
        if (!/^[0-9a-fA-F]{4}$/.test(hex)) invalid();
        // UTF-16 code units join naturally into surrogate pairs in JS strings.
        value += String.fromCharCode(parseInt(hex, 16)); at += 4;
      } else invalid();
    }
    invalid();
  }
  function value(path, depth) {
    whitespace();
    const char = rawText[at];
    if (char === '"') return string();
    if (char === '{' || char === '[') {
      if (depth >= maxDepth) invalid();
      at++; whitespace();
      const isObject = char === '{', end = isObject ? '}' : ']';
      const result = isObject ? {} : [], keys = new Set();
      if (rawText[at] === end) { at++; return result; }
      while (true) {
        whitespace();
        let key = result.length;
        if (isObject) {
          key = string();
          if (keys.has(key)) invalid();
          keys.add(key); whitespace();
          if (rawText[at++] !== ':') invalid();
        }
        const child = value(`${path}/${pointer(String(key))}`, depth + 1);
        // Define own properties so __proto__ remains ordinary JSON data.
        Object.defineProperty(result, key, { value: child, enumerable: true, writable: true, configurable: true });
        whitespace();
        const delimiter = rawText[at++];
        if (delimiter === end) return result;
        if (delimiter !== ',') invalid();
      }
    }
    for (const [token, parsed] of [['true', true], ['false', false], ['null', null]]) {
      if (rawText.startsWith(token, at)) { at += token.length; return parsed; }
    }
    const token = /^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/.exec(rawText.slice(at))?.[0];
    if (!token) invalid();
    at += token.length; numberTokens.set(path, token);
    return Number(token);
  }
  if (typeof rawText !== 'string') invalid();
  const parsed = value('', 0);
  whitespace();
  if (at !== rawText.length) invalid();
  return { value: parsed, numberTokens };
}
function parseJson(raw) {
  try { return parseStrictJson(new TextDecoder('utf-8', { fatal: true }).decode(raw)); }
  catch { fail(400, 'invalid_request'); }
}
function validateWireIntegers(numberTokens, batch) {
  for (const [path, token] of numberTokens) {
    const eventPath = batch ? path.replace(/^\/events\/[0-9]+(?=\/)/, '') : path;
    const selector = /^\/target\/selectors\/[0-9]+\/(start|end)$/.exec(eventPath);
    const integer = eventPath === '/version' || selector
      || (batch && ['/schemaVersion', '/identity/value'].includes(path));
    if (!integer) continue;
    if (!/^(?:0|[1-9][0-9]*)$/.test(token) || BigInt(token) > 9007199254740991n
        || (selector?.[1] !== 'start' && BigInt(token) < 1n)) fail(422, 'validation_failed');
  }
}
function normalizeEvent(event) {
  if (typeof event?.projectId === 'string') event.projectId = event.projectId.toLowerCase();
  if (typeof event?.target?.reportId === 'string') event.target.reportId = event.target.reportId.toLowerCase();
  return event;
}
function requireJson(req) {
  if (!/^application\/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?$/i.test(req.headers['content-type'] ?? '')) fail(400, 'invalid_request');
}
function idempotencyKey(req, optional = false) {
  const key = req.headers['idempotency-key'];
  if (optional && (key === undefined || key === '')) return '';
  if (typeof key !== 'string' || !/^[\x21-\x7e]{1,200}$/.test(key)) fail(400, 'invalid_request');
  return key;
}
function queryValue(url, key, fallback) {
  const all = url.searchParams.getAll(key);
  if (all.length > 1) fail(400, 'invalid_request');
  return all.length ? all[0] : fallback;
}
function queryLimit(url, fallback) {
  const value = queryValue(url, 'limit', String(fallback));
  if (!exactRegex(/^[0-9]+$/, value) || Number(value) < 1 || Number(value) > 100) fail(422, 'validation_failed');
  return Number(value);
}

function serverConfig(options) {
  const host = options.host ?? process.env.NOTES_MOCK_HOST ?? '127.0.0.1';
  const rawPort = options.port ?? process.env.NOTES_MOCK_PORT ?? 18795;
  const port = typeof rawPort === 'string' && /^[0-9]+$/.test(rawPort) ? Number(rawPort) : rawPort;
  if (!LOOPBACK.has(host) && options.unsafeAllowNonLoopback !== true) throw new Error('Non-loopback host requires --unsafe-allow-non-loopback');
  if (typeof host !== 'string' || !host || !Number.isInteger(port) || port < 0 || port > 65535) throw new Error('Invalid mock host or port');
  return { host, port };
}

export function createMockNotesServer(options = {}) {
  const { host } = serverConfig(options);
  const fixtures = options.fixtures ?? createDefaultFixtures();
  const users = new Map(Object.values(fixtures.users).map(v => [v.userId.toLowerCase(), { ...structuredClone(v), userId: v.userId.toLowerCase(),
    projectId: v.projectId?.toLowerCase(), projectIds: v.projectIds?.map(id => id.toLowerCase()) }]));
  const integrations = new Map(Object.values(fixtures.integrations).map(v => [v.integrationId, structuredClone(v)]));
  const bindings = structuredClone(fixtures.bindings).map(b => ({ ...b, ownerUserId: b.ownerUserId.toLowerCase() }));
  const reports = new Map(Object.values(fixtures.reports).map(v => [v.reportId.toLowerCase(), { ...structuredClone(v),
    reportId: v.reportId.toLowerCase(), ownerUserId: v.ownerUserId.toLowerCase() }]));
  // Store only SHA-256(secret), indexed by prefix. Raw PATs are fixture data only.
  const pats = new Map(Object.values(fixtures.pats).map(({ token, ...metadata }) => {
    const match = /^wb_pat_([A-Za-z0-9]+)_([A-Za-z0-9_-]+)$/.exec(token);
    if (!match) throw new Error('Invalid TEST-ONLY PAT fixture');
    return [match[1], { ...structuredClone(metadata), secretHash: sha256Hex(match[2]) }];
  }));
  const sessions = new Map(Object.values(fixtures.sessions).map(({ token, csrfToken, ...metadata }) =>
    [sha256Hex(token), { ...structuredClone(metadata), csrfHash: sha256Hex(csrfToken) }]));
  const allowedOrigins = new Set(options.allowedOrigins ?? fixtures.allowedOrigins ?? DEFAULT_ORIGINS);
  const clock = () => {
    const value = typeof options.nowSeconds === 'function' ? options.nowSeconds() : options.nowSeconds ?? Math.floor(Date.now() / 1000);
    if (!Number.isSafeInteger(value) || value < 0) throw new Error('Invalid mock clock');
    return value;
  };
  const maxBatchBytes = options.maxBatchBytes ?? 1024 * 1024;
  const maxSingleNoteBytes = options.maxSingleNoteBytes ?? 128 * 1024;
  const rateLimitPerMinute = options.rateLimitPerMinute ?? 1000;
  const maxNonces = options.maxNonces ?? 50000;
  const maxReceipts = options.maxReceipts ?? 10000;
  const receiptTtlSeconds = options.receiptTtlSeconds ?? 86400;
  for (const value of [maxBatchBytes, maxSingleNoteBytes, rateLimitPerMinute, maxNonces, maxReceipts, receiptTtlSeconds]) {
    if (!Number.isSafeInteger(value) || value < 1) throw new Error('Mock limits must be positive safe integers');
  }
  const digestKey = randomBytes(32);
  const keyedDigest = value => createHmac('sha256', digestKey).update(value).digest('hex');
  const cursorMacKey = randomBytes(32);
  const notes = new Map(), nonces = new Map(), receipts = new Map(), rateBuckets = new Map();
  let log = [], sequence = 0, stateEpoch = 0, lastStorageTime = 0;
  const storageTime = () => (lastStorageTime = Math.max(lastStorageTime, clock()));
  const currentNote = key => {
    const state = notes.get(key);
    return state?.event ? state : undefined;
  };
  const startedAt = Date.now();
  const noteKey = (owner, source, external) => JSON.stringify([source, owner, external]);
  const bound = (integration, owner) => bindings.some(b => b.integrationId === integration && b.ownerUserId === owner.toLowerCase() && b.enabled !== false);

  // Insertion order follows monotonic expiry; each entry is visited only on removal.
  function pruneHead(table, now = storageTime()) {
    for (const [key, entry] of table) {
      if (entry.expiresAt > now) break;
      table.delete(key);
    }
  }
  function rateLimit(key) {
    const now = storageTime();
    pruneHead(rateBuckets, now);
    const bucket = rateBuckets.get(key);
    if (!bucket) rateBuckets.set(key, { expiresAt: now + 60, count: 1 });
    else if (bucket.count >= rateLimitPerMinute) fail(429, 'rate_limited');
    else bucket.count++;
  }

  // Verification order: bounded body; duplicate security header and query checks; content-type and required-header checks; enabled integration and constant-time HMAC; ±300-second timestamp; prune expired nonces; read-only nonce replay check; rate limit; nonce capacity check and atomic insert; strict UTF-8/RFC 8259 parse and raw integer token checks; envelope and event-size checks; UUID normalization, strict identity and enabled binding; active owner, role, source and project checks; full schema and semantic validation of every event; keyed raw-body idempotency; report ownership; optimistic concurrency; permanent source block and lifecycle checks; commit and bounded receipt storage.
  function authenticateIntegration(req, raw, pull = false) {
    // The caller has already bounded the body and rejected duplicate headers/query keys.
    if (!pull) requireJson(req);
    const key = idempotencyKey(req, pull);
    for (const h of ['x-integration-id', 'x-timestamp', 'x-nonce', 'x-signature-256']) {
      if (typeof req.headers[h] !== 'string' || !req.headers[h]) fail(400, 'invalid_request');
    }
    if (pull && raw.length) fail(400, 'invalid_request');
    const integrationId = req.headers['x-integration-id'];
    const integration = integrations.get(integrationId);
    const fields = { integrationId, timestamp: req.headers['x-timestamp'], nonce: req.headers['x-nonce'],
      method: req.method, pathAndQuery: req.url, idempotencyKey: key, rawBody: raw };
    if (!integration?.enabled || !verify(req.headers['x-signature-256'], integration.secret, fields)) fail(401, 'invalid_signature');
    const now = clock();
    if (Math.abs(now - Number(fields.timestamp)) > 300) fail(401, 'timestamp_out_of_window');
    pruneHead(nonces);
    const nonceKey = JSON.stringify([integrationId, sha256Hex(fields.nonce)]);
    if (nonces.has(nonceKey)) fail(409, 'replay_detected');
    rateLimit(`integration:${integrationId}`);
    if (nonces.size >= maxNonces) fail(503, 'storage_unavailable');
    nonces.set(nonceKey, { expiresAt: storageTime() + 601 }); // Never evict an unexpired nonce.
    return { integration, key };
  }

  function authenticateUser(req) {
    const auth = req.headers.authorization;
    const cookies = (req.headers.cookie ?? '').split(';').map(v => v.trim()).filter(Boolean);
    const sessionCookies = cookies.filter(v => v.split('=', 1)[0] === '__Host-workbench_session');
    if ((auth !== undefined && sessionCookies.length) || sessionCookies.length > 1) fail(400, 'invalid_request');
    let credentials, session = false;
    if (auth !== undefined) {
      const match = /^Bearer wb_pat_([A-Za-z0-9]+)_([A-Za-z0-9_-]+)$/.exec(auth);
      if (!match) fail(401, 'unauthenticated');
      credentials = pats.get(match[1]);
      // Always execute a fixed-size constant-time comparison, even for unknown prefixes.
      const hash = Buffer.from(sha256Hex(match[2]), 'hex');
      const expected = Buffer.from(credentials?.secretHash ?? '0'.repeat(64), 'hex');
      if (!timingSafeEqual(hash, expected) || !credentials || credentials.revoked
          || (credentials.expiresAt !== null && credentials.expiresAt !== undefined
            && Date.parse(credentials.expiresAt) <= clock() * 1000)) fail(401, 'unauthenticated');
    } else {
      if (!sessionCookies.length) fail(401, 'unauthenticated');
      credentials = sessions.get(sha256Hex(sessionCookies[0].slice('__Host-workbench_session='.length)));
      session = true;
      if (!credentials || credentials.revoked || credentials.active === false
          || (credentials.expiresAt && Date.parse(credentials.expiresAt) <= clock() * 1000)) fail(401, 'unauthenticated');
    }
    const user = users.get(credentials.ownerUserId.toLowerCase());
    if (!user || user.status !== 'active') fail(403, 'forbidden');
    if (credentials.authzVersion !== user.authzVersion) fail(401, 'authz_stale');
    const writing = ['PUT', 'DELETE'].includes(req.method);
    if (!session && !credentials.scopes.includes(writing ? 'notes:write' : 'notes:read')) fail(403, 'scope_denied');
    if (session && writing) {
      if (!allowedOrigins.has(req.headers.origin)) fail(403, 'origin_rejected');
      const csrfHash = sha256Hex(req.headers['x-csrf-token'] ?? '');
      if (!equalSecret(csrfHash, credentials.csrfHash)) fail(403, 'csrf_invalid');
    }
    if (req.method === 'PUT' && user.role !== 'researcher') fail(403, 'forbidden');
    rateLimit(`user:${user.userId}`);
    return user;
  }

  function resolveIdentity(identity, integration) {
    if (!validateIdentity(identity).valid) fail(422, 'validation_failed');
    let user;
    if (identity.kind === 'workbench_user_id') user = users.get(identity.value.toLowerCase());
    else if (identity.kind === 'github_id') user = [...users.values()].find(u => u.githubId === identity.value);
    else {
      const binding = bindings.find(b => b.integrationId === integration.integrationId
        && b.provider === identity.provider && b.externalUserId === identity.external_user_id && b.enabled !== false);
      user = binding && users.get(binding.ownerUserId);
    }
    if (!user || !bound(integration.integrationId, user.userId)) fail(400, 'identity_unbound');
    return user;
  }

  function checkProject(event, user) {
    if (object(event) && own(event, 'projectId') && exactRegex(UUID, event.projectId)
        && event.projectId.toLowerCase() !== user.projectId && !(user.projectIds ?? []).includes(event.projectId.toLowerCase())) fail(404, 'not_found');
  }

  function reportProvenance(event, current) {
    return new Set([...(current?.provenanceReportIds ?? []), current?.reportId, event.target?.reportId].filter(Boolean));
  }
  function checkReportOwner(event, user, current) {
    for (const id of reportProvenance(event, current)) {
      const report = reports.get(id.toLowerCase());
      if (!report || report.ownerUserId !== user.userId) fail(404, 'not_found');
    }
  }

  function savedResponse(scope, key, digest) {
    pruneHead(receipts);
    const saved = receipts.get(JSON.stringify([scope, key]));
    if (saved && saved.digest !== digest) fail(409, 'idempotency_conflict');
    return saved?.response;
  }
  function remember(scope, key, digest, response) {
    pruneHead(receipts);
    const receiptKey = JSON.stringify([scope, key]);
    receipts.delete(receiptKey);
    while (receipts.size >= maxReceipts) receipts.delete(receipts.keys().next().value);
    receipts.set(receiptKey, { digest, response: structuredClone(response), expiresAt: storageTime() + receiptTtlSeconds });
    return response;
  }

  function result(event, current, status, errorCode) {
    return { externalNoteId: event.externalNoteId, sourceApp: event.sourceApp, version: event.version,
      status, noteId: current?.noteId ?? null, indexState: current?.indexState ?? 'not_indexed',
      ...(current ? { currentVersion: current.event.version } : {}), ...(errorCode ? { errorCode } : {}) };
  }

  function commit(event, user) {
    if (event.target) event = { ...event, target: sanitizeReportTarget(event.target) };
    const key = noteKey(user.userId, event.sourceApp, event.externalNoteId);
    const noteState = notes.get(key);
    const current = currentNote(key);
    // Content-free, monotonic provenance survives every update and tombstone.
    const provenanceReportIds = reportProvenance(event, noteState);
    checkReportOwner(event, user, noteState);
    const reportStates = [...provenanceReportIds].map(id => reports.get(id));
    const semantic = structuredClone(event);
    if (semantic.operation === 'upsert' && semantic.deletedAt === null) delete semantic.deletedAt;
    const digest = keyedDigest(stable(semantic));
    if (current && event.version < current.event.version) return result(event, current, 'ignored_stale');
    if (current && event.version === current.event.version) {
      return current.digest === digest && current.event.operation === event.operation
        ? result(event, current, 'duplicate') : result(event, current, 'version_conflict', 'version_conflict');
    }
    // Stale/equal versions cannot mutate state; return their concurrency result
    // before lifecycle checks, while ownership was already checked above.
    const permanentlyBlockedSource = noteState?.permanentlyBlockedSource === true
      || reportStates.some(report => report.state === 'deleted');
    // A failed first upsert can retain only this flag, without a note or export event.
    // Later tombstones must carry it forward even when their reportId changes.
    if (permanentlyBlockedSource) notes.set(key, { ...noteState, provenanceReportIds, permanentlyBlockedSource: true });
    if (event.operation === 'upsert') {
      if (permanentlyBlockedSource || current?.event.operation === 'delete') {
        return result(event, current, 'source_deleted', 'source_deleted');
      }
      if (reportProvenance({}, current).size && !event.target?.reportId) {
        return result(event, current, 'version_conflict', 'version_conflict');
      }
      if (reportStates.some(report => report.state === 'archived') && event.highlightText !== '') {
        return result(event, current, 'report_archived', 'report_archived');
      }
    }
    const deleting = event.operation === 'delete';
    const storedEvent = deleting ? { externalNoteId: event.externalNoteId, sourceApp: event.sourceApp,
      version: event.version, operation: 'delete', visibility: 'private', createdAt: event.createdAt,
      updatedAt: event.updatedAt, deletedAt: event.deletedAt } : structuredClone(event);
    if (deleting) {
      // Erase earlier snapshots as well as the active note. Preserve sequence slots.
      for (const entry of log) if (entry.key === key && entry.event?.operation === 'upsert') entry.event = null;
    }
    const record = { noteId: current?.noteId ?? randomUUID(), ownerUserId: user.userId, event: storedEvent,
      digest, provenanceReportIds, permanentlyBlockedSource, indexState: deleting ? 'deleted' : 'pending', sequence: ++sequence,
      reportId: event.target?.reportId ?? (deleting ? current?.reportId : undefined),
      projectId: event.projectId ?? (deleting ? current?.projectId : undefined) };
    notes.set(key, record);
    log.push({ key, ownerUserId: user.userId, sourceApp: event.sourceApp, sequence, event: structuredClone(storedEvent) });
    return result(event, record, deleting ? 'deleted' : 'applied');
  }

  function makeCursor(context, offset) {
    const issuedAt = clock();
    const payloadJson = JSON.stringify({ v: 1, ...context, epoch: stateEpoch, offset, issuedAt, expiresAt: issuedAt + 86400 });
    return `${Buffer.from(payloadJson).toString('base64url')}.${createHmac('sha256', cursorMacKey).update(payloadJson).digest('base64url')}`;
  }
  function readCursor(token, context, maxOffset, pull = false) {
    if (token === undefined) return 0;
    const invalid = () => fail(pull ? 410 : 400, pull ? 'cursor_expired' : 'invalid_request');
    try {
      if (!/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}$/.test(token)) return invalid();
      const [payload, mac] = token.split('.');
      const bytes = Buffer.from(payload, 'base64url'), signature = Buffer.from(mac, 'base64url');
      const expected = createHmac('sha256', cursorMacKey).update(bytes).digest();
      if (bytes.toString('base64url') !== payload || signature.toString('base64url') !== mac
          || signature.length !== expected.length || !timingSafeEqual(signature, expected)) return invalid();
      const value = JSON.parse(bytes.toString('utf8'));
      if (value.v !== 1 || Object.entries(context).some(([key, expected]) => value[key] !== expected)
          || value.epoch !== stateEpoch || !Number.isSafeInteger(value.issuedAt) || value.issuedAt > clock()
          || !Number.isSafeInteger(value.expiresAt) || value.expiresAt < value.issuedAt || clock() > value.expiresAt
          || !Number.isSafeInteger(value.offset) || value.offset < 0 || value.offset > maxOffset) return invalid();
      return value.offset;
    } catch { return invalid(); }
  }

  function reset() {
    notes.clear(); nonces.clear(); receipts.clear(); rateBuckets.clear();
    log = []; sequence = 0; stateEpoch++;
  }

  function stateSummary() {
    pruneHead(nonces); pruneHead(receipts); pruneHead(rateBuckets);
    const summarize = record => ({ noteId: record.noteId, ownerUserId: record.ownerUserId,
      externalNoteId: record.event.externalNoteId, sourceApp: record.event.sourceApp,
      version: record.event.version, indexState: record.indexState });
    const activeNotes = [...notes.values()].filter(n => n.event?.operation === 'upsert').map(summarize);
    const tombstones = [...notes.values()].filter(n => n.event?.operation === 'delete').map(summarize);
    return { testOnly: true, activeNotes, tombstones,
      counts: { activeNotes: activeNotes.length, tombstones: tombstones.length,
        exportEvents: log.filter(e => e.event !== null).length, nonces: nonces.size, idempotencyKeys: receipts.size, rateBuckets: rateBuckets.size },
      pullCursorHead: sequence,
      fixtureIds: { userIds: [...users.keys()], integrationIds: [...integrations.keys()], reportIds: [...reports.keys()],
        projectIds: [...users.values()].map(u => u.projectId).filter(Boolean) } };
  }

  // HTTP dispatch is defined below; every response is intentionally non-cacheable.
  const server = createServer(async (req, res) => {
    // An abort may emit error after the bounded reader has removed its listeners.
    req.on('error', () => {});
    const requestId = randomUUID();
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('Vary', 'Cookie, Authorization');
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    const send = (status, body) => { res.statusCode = status; res.end(JSON.stringify(body)); };
    try {
      // Verification order: bounded body before duplicate security headers (413 before 400).
      const rawPath = req.url?.split('?', 1)[0];
      const raw = await readBody(req, rawPath === '/api/integrations/notes/v1/events:batch' || rawPath === '/notes/export'
        ? maxBatchBytes : maxSingleNoteBytes);
      rejectDuplicateHeaders(req);
      if (!req.url?.startsWith('/') || req.url.startsWith('//')) fail(400, 'invalid_request');
      const url = new URL(req.url, 'http://mock.invalid');
      const isBatch = req.method === 'POST' && rawPath === '/api/integrations/notes/v1/events:batch';
      const isPull = req.method === 'GET' && rawPath === '/notes/export';
      const isList = req.method === 'GET' && rawPath === '/api/notes/v1/items';
      // Match the raw path so WHATWG dot-segment normalization cannot hide invalid IDs.
      const itemMatch = /^\/api\/notes\/v1\/items\/(.+)$/.exec(rawPath);
      const allowedQuery = isList ? ['sourceApp', 'projectId', 'reportId', 'includeTombstones', 'limit', 'cursor']
        : isPull ? ['owner_user_id', 'since_cursor', 'limit'] : itemMatch ? ['sourceApp'] : [];
      for (const name of url.searchParams.keys()) {
        if (!allowedQuery.includes(name) || url.searchParams.getAll(name).length !== 1) fail(400, 'invalid_request');
      }
      if (isBatch) {
        const { integration, key } = authenticateIntegration(req, raw);
        const parsed = parseJson(raw);
        const body = parsed.value;
        validateWireIntegers(parsed.numberTokens, true);
        if (!object(body) || Object.keys(body).some(k => !['schemaVersion', 'identity', 'events'].includes(k))
            || body.schemaVersion !== 1 || !Array.isArray(body.events) || body.events.length < 1 || body.events.length > 100) fail(422, 'validation_failed');
        if (body.events.some(e => Buffer.byteLength(JSON.stringify(e), 'utf8') > maxSingleNoteBytes)) fail(413, 'payload_too_large');
        body.events.forEach(normalizeEvent);
        const user = resolveIdentity(body.identity, integration);
        if (user.status !== 'active') fail(403, 'forbidden');
        for (const event of body.events) {
          if (user.role !== 'researcher' && event?.operation === 'upsert') fail(403, 'forbidden');
          if (object(event) && own(event, 'sourceApp') && event.sourceApp !== integration.sourceApp) fail(403, 'forbidden');
          checkProject(event, user);
        }
        if (body.events.some(e => !validateNoteEvent(e).valid)) fail(422, 'validation_failed');
        const scope = `integration:${integration.integrationId}`;
        const digest = createHmac('sha256', integration.secret).update(raw).digest('hex');
        const saved = savedResponse(scope, key, digest);
        if (saved) return send(200, saved);
        // Reject the entire batch for a missing/cross-owner report. Preflight every
        // item (including existing source metadata) to avoid partial mutations.
        for (const event of body.events) {
          const current = notes.get(noteKey(user.userId, event.sourceApp, event.externalNoteId));
          checkReportOwner(event, user, current);
        }
        const response = { requestId, results: body.events.map(e => commit(e, user)) };
        return send(200, remember(scope, key, digest, response));
      }
      if (isPull) {
        const { integration } = authenticateIntegration(req, raw, true);
        const owner = queryValue(url, 'owner_user_id');
        if (owner === undefined) fail(400, 'invalid_request');
        const user = resolveIdentity({ kind: 'workbench_user_id', value: owner }, integration);
        if (user.status !== 'active') fail(403, 'forbidden');
        const identity = { kind: 'workbench_user_id', value: user.userId };
        const context = { integrationId: integration.integrationId, ownerUserId: user.userId };
        const ownerLog = log.filter(e => e.ownerUserId === user.userId && e.sourceApp === integration.sourceApp);
        const limit = queryLimit(url, 100);
        const offset = readCursor(queryValue(url, 'since_cursor'), context, ownerLog.length, true);
        const available = ownerLog.slice(offset).map((entry, i) => ({ ...entry, offset: offset + i + 1 })).filter(e => e.event);
        const page = available.slice(0, limit), hasMore = available.length > limit;
        const nextOffset = hasMore ? page.at(-1).offset : ownerLog.length;
        return send(200, { identity, events: page.map(e => e.event), nextCursor: makeCursor(context, nextOffset), hasMore });
      }
      if (isList || (itemMatch && ['GET', 'PUT', 'DELETE'].includes(req.method))) {
        const user = authenticateUser(req);
        if (req.method !== 'PUT' && raw.length) fail(400, 'invalid_request');
        if (isList) {
          const sourceApp = queryValue(url, 'sourceApp');
          const projectId = queryValue(url, 'projectId')?.toLowerCase();
          const reportId = queryValue(url, 'reportId')?.toLowerCase();
          const tombstones = queryValue(url, 'includeTombstones', 'false');
          if ((sourceApp !== undefined && !exactRegex(SOURCE, sourceApp))
              || (projectId !== undefined && !exactRegex(UUID, projectId))
              || (reportId !== undefined && !exactRegex(UUID, reportId))
              || !['true', 'false'].includes(tombstones)) fail(422, 'validation_failed');
          if (projectId !== undefined) checkProject({ projectId }, user);
          if (reportId !== undefined) checkReportOwner({ target: { reportId } }, user);
          const limit = queryLimit(url, 50);
          const scope = stable([user.userId, sourceApp ?? null, projectId ?? null, reportId ?? null, tombstones]);
          const context = { kind: 'list', scope, ownerUserId: user.userId, integrationId: null };
          const offset = readCursor(queryValue(url, 'cursor'), context, sequence);
          const available = [...notes.values()].filter(n => n.event && n.ownerUserId === user.userId && n.sequence > offset
            && (tombstones === 'true' || n.event.operation !== 'delete')
            && (sourceApp === undefined || n.event.sourceApp === sourceApp)
            && (projectId === undefined || n.projectId === projectId) && (reportId === undefined || n.reportId === reportId))
            .sort((a, b) => a.sequence - b.sequence);
          const page = available.slice(0, limit), hasMore = available.length > limit;
          return send(200, { items: page.map(storedNote), nextCursor: hasMore ? makeCursor(context, page.at(-1).sequence) : null, hasMore });
        }
        let externalNoteId;
        try { externalNoteId = decodeURIComponent(itemMatch[1]); } catch { fail(400, 'invalid_request'); }
        const sourceApp = queryValue(url, 'sourceApp');
        if (schemaErrors(externalNoteId, SCHEMA.properties.externalNoteId).length) fail(422, 'validation_failed');
        if (!exactRegex(SOURCE, sourceApp)) fail(400, 'invalid_request');
        const current = currentNote(noteKey(user.userId, sourceApp, externalNoteId));
        if (req.method === 'GET') {
          if (!current || current.event.operation === 'delete') fail(404, 'not_found');
          return send(200, storedNote(current));
        }
        const key = idempotencyKey(req);
        const scope = `user:${user.userId}`;
        let event, version;
        if (req.method === 'PUT') {
          requireJson(req);
          const parsed = parseJson(raw);
          validateWireIntegers(parsed.numberTokens, false);
          event = normalizeEvent(parsed.value);
          if (!validateNoteEvent(event).valid || event.operation !== 'upsert') fail(422, 'validation_failed');
          if (event.externalNoteId !== externalNoteId || event.sourceApp !== sourceApp) fail(422, 'validation_failed');
          checkProject(event, user);
        } else {
          const input = req.headers['x-note-version'];
          if (typeof input !== 'string' || !/^[0-9]+$/.test(input) || !Number.isSafeInteger(Number(input)) || Number(input) < 1) fail(422, 'validation_failed');
          version = Number(input);
        }
        const digest = keyedDigest(Buffer.concat([Buffer.from(stable([req.method, req.url, version ?? null]) + '\n'), raw]));
        const saved = savedResponse(scope, key, digest);
        if (saved) return send(200, saved);
        if (req.method === 'DELETE') {
          if (current && version <= current.event.version) {
            if (version === current.event.version && current.event.operation !== 'delete') fail(409, 'version_conflict');
            const status = version < current.event.version ? 'ignored_stale' : 'duplicate';
            return send(200, remember(scope, key, digest, { requestId, ...result({ ...current.event, version }, current, status) }));
          }
          const now = new Date(clock() * 1000).toISOString();
          const deletedAt = [now, current?.event.createdAt, current?.event.updatedAt].filter(Boolean)
            .reduce((latest, value) => compareDateTimes(latest, value) < 0 ? value : latest);
          event = { externalNoteId, sourceApp, version, operation: 'delete', visibility: 'private',
            createdAt: current?.event.createdAt ?? now, updatedAt: deletedAt, deletedAt };
        }
        checkReportOwner(event, user, current);
        const outcome = commit(event, user);
        if (outcome.errorCode) fail(outcome.status === 'version_conflict' ? 409 : 410, outcome.errorCode);
        return send(200, remember(scope, key, digest, { requestId, ...outcome }));
      }
      if (req.method === 'GET' && ['/healthz', '/mock/state'].includes(rawPath)) {
        if (raw.length) fail(400, 'invalid_request');
      }
      if (req.method === 'GET' && rawPath === '/healthz') {
        return send(200, { status: 'ok', service: 'workbench-notes-mock', schemaVersion: 1,
          host, port: server.address()?.port ?? null, uptimeMs: Date.now() - startedAt });
      }
      if (req.method === 'GET' && rawPath === '/mock/state') return send(200, stateSummary());
      if (req.method === 'POST' && rawPath === '/mock/reset') {
        if (req.headers.origin !== undefined && !allowedOrigins.has(req.headers.origin)) fail(403, 'origin_rejected');
        if (req.headers['x-mock-reset'] !== '1') fail(403, 'csrf_invalid');
        if (raw.length) fail(400, 'invalid_request');
        reset(); return send(200, { status: 'ok', schemaVersion: 1 });
      }
      fail(404, 'not_found');
    } catch (error) {
      const known = error instanceof HttpError;
      const status = known ? error.status : 503, code = known ? error.code : 'storage_unavailable';
      if (status === 429) res.setHeader('Retry-After', '60');
      if (error.close || !req.complete) {
        req.pause(); res.setHeader('Connection', 'close');
        res.once('finish', () => req.destroy());
      }
      if (!res.headersSent && !res.destroyed) send(status, { error: { code, message: MESSAGES[code], requestId } });
    }
  });
  server.requestTimeout = 15000;
  server.headersTimeout = 10000;
  server.on('listening', () => {
    const address = server.address();
    if (!address || typeof address === 'string') return;
    if (LOOPBACK.has(address.address)) {
      allowedOrigins.add(`http://${address.address === '::1' ? '[::1]' : address.address}:${address.port}`);
      if (host === 'localhost') allowedOrigins.add(`http://localhost:${address.port}`);
    }
  });
  return server;
}

function storedNote(record) {
  return { ...structuredClone(record.event), noteId: record.noteId, indexState: record.indexState };
}

export async function startMockNotesServer(options = {}) {
  const { host, port } = serverConfig(options);
  const server = createMockNotesServer(options);
  await new Promise((resolve, reject) => {
    const onError = error => { server.off('listening', onListen); reject(error); };
    const onListen = () => { server.off('error', onError); resolve(); };
    server.once('error', onError); server.once('listening', onListen); server.listen(port, host);
  });
  return server;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const options = {};
  try {
    const args = process.argv.slice(2);
    for (let i = 0; i < args.length; i++) {
      if (args[i] === '--unsafe-allow-non-loopback') options.unsafeAllowNonLoopback = true;
      else if (['--host', '--port'].includes(args[i]) && args[i + 1] !== undefined) options[args[i].slice(2)] = args[++i];
      else throw new Error('Unknown mock option');
    }
    const server = await startMockNotesServer(options);
    const { host } = serverConfig(options);
    process.stdout.write(`TEST-ONLY workbench-notes-mock listening on http://${host === '::1' ? '[::1]' : host}:${server.address().port}\n`);
    for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, () => server.close());
  } catch {
    process.stderr.write('Unable to start TEST-ONLY mock; check host, port, and explicit non-loopback opt-in.\n');
    process.exitCode = 1;
  }
}
