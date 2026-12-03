/**
 * Notes integration compliance suite. Node.js 22+ built-ins ONLY; no npm install.
 * Run from the repository root:
 *   node --test docs/contracts/notes-integration/test_notes_contract.mjs
 * Python signer checks use system python3 (stdlib only). Every OpenAPI reference,
 * example, and real HTTP response is checked with built-ins on every run.
 * The schema evaluator below is bounded to the keywords used in these files.
 * Every real HTTP listener binds 127.0.0.1:0 and is closed by its test's after().
 */
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync, readdirSync } from 'node:fs';
import { isBuiltin } from 'node:module';
import { isDeepStrictEqual } from 'node:util';
import { request } from 'node:http';
import { fileURLToPath } from 'node:url';
import {
  canonicalString, generateNonce, GOLDEN_TEST_VECTOR, sha256Hex,
  sign, signHeaders, verify as verifyRequest,
} from './hmac_signer.mjs';
import {
  createDefaultFixtures, createMockNotesServer, startMockNotesServer,
  validateIdentity, validateNoteEvent, parseStrictJson,
} from './mock_server.mjs';
import { REPORT_TARGET_VECTORS, sanitizeReportTarget } from './mock_server.mjs';

const here = name => fileURLToPath(new URL(name, import.meta.url));
const schema = JSON.parse(readFileSync(here('note-event.schema.json'), 'utf8'));
// JSON is a YAML 1.2 subset; no YAML package or optional validation path.
const openapi = JSON.parse(readFileSync(here('notes.openapi.yaml'), 'utf8'));
const fixtures = createDefaultFixtures();
const integration = fixtures.integrations.int_notes_local;
const NOW = Date.parse('2026-12-01T12:00:00Z') / 1000;
const CREATED = '2026-12-01T09:00:00Z';
const UPDATED = '2026-12-01T10:00:00Z';
const BATCH = '/api/integrations/notes/v1/events:batch';
const ITEMS = '/api/notes/v1/items';
const identityA = { kind: 'workbench_user_id', value: fixtures.users.researcher.userId };
const ERROR_CODES = {
  400: ['invalid_request', 'identity_unbound'],
  401: ['unauthenticated', 'invalid_signature', 'timestamp_out_of_window', 'authz_stale'],
  403: ['forbidden', 'scope_denied', 'origin_rejected', 'csrf_invalid'],
  404: ['not_found'],
  409: ['replay_detected', 'idempotency_conflict', 'version_conflict'],
  410: ['source_deleted', 'report_archived', 'cursor_expired'],
  413: ['payload_too_large'], 422: ['validation_failed'],
  429: ['rate_limited'], 503: ['storage_unavailable'],
};
const SECURITY_SCHEMES = [
  'IntegrationId', 'IntegrationSignature', 'UserPAT', 'WorkbenchSession', 'CSRF',
  'ExactOrigin',
];
let serial = 0;
const fresh = prefix => `${prefix}-${++serial}`;

function target(kind = 'report') {
  if (kind === 'report') return {
    reportId: fixtures.reports.online.reportId, reportVersion: 'rep-v1',
    sectionId: 'methods', anchor: 'retrieval-evaluation',
  };
  if (kind === 'daily') return { dailyReportId: 'daily-2026-12-01', anchor: 'paper-01' };
  return {
    url: 'https://arxiv.org/abs/2610.35868', canonicalArxivId: '2610.35868',
    title: '跨语言划词笔记 📝',
    selectors: [
      { type: 'TextQuoteSelector', exact: '研究📝', prefix: '前文 ', suffix: ' 后文' },
      { type: 'TextPositionSelector', start: 3, end: 6 },
    ],
  };
}

function note(overrides = {}) {
  return {
    externalNoteId: fresh('note'), sourceApp: 'notes-app', version: 1,
    operation: 'upsert', projectId: fixtures.users.researcher.projectId,
    target: target(), highlightText: '研究📝', noteMarkdown: '**中文笔记** / research',
    tags: ['research'], color: 'yellow', visibility: 'private',
    createdAt: CREATED, updatedAt: UPDATED, ...overrides,
  };
}

function deletion(externalNoteId, version = 2) {
  return { externalNoteId, sourceApp: 'notes-app', version, operation: 'delete',
    visibility: 'private', createdAt: CREATED, updatedAt: UPDATED, deletedAt: UPDATED };
}

const envelope = (events, identity = identityA) => ({ schemaVersion: 1, identity, events });
const itemPath = (id, sourceApp = 'notes-app') =>
  `${ITEMS}/${encodeURIComponent(id)}?sourceApp=${encodeURIComponent(sourceApp)}`;

// Independent, fail-closed evaluator for the bundled schema keyword vocabulary.
// References retain their document context (event # points to the event root).
function resolveRef(ref, document = openapi) {
  let pointer = ref;
  if (ref.startsWith('./note-event.schema.json')) {
    document = schema;
    pointer = ref.slice('./note-event.schema.json'.length) || '#';
  }
  assert.ok(pointer.startsWith('#'), `Non-local reference: ${ref}`);
  let value = document;
  for (const part of pointer.slice(2).split('/').filter(Boolean)) {
    const key = part.replace(/~1/g, '/').replace(/~0/g, '~');
    assert.ok(Object.hasOwn(value, key), `Unresolved reference: ${ref}`);
    value = value[key];
  }
  return [value, document];
}
const keywords = new Set(['$ref', '$schema', '$id', '$defs', 'title', 'description',
  'type', 'additionalProperties', 'required', 'properties', 'items', 'const', 'enum',
  'minimum', 'maximum', 'minLength', 'maxLength', 'pattern', 'format', 'minItems',
  'maxItems', 'uniqueItems', 'allOf', 'anyOf', 'oneOf', 'not', 'if', 'then', 'default']);
function conforms(value, rule, document = openapi) {
  for (const keyword of Object.keys(rule)) assert.ok(keywords.has(keyword), `Unsupported keyword: ${keyword}`);
  const check = child => conforms(value, child, document);
  if (rule.$ref && !conforms(value, ...resolveRef(rule.$ref, document))) return false;
  const isObject = value !== null && typeof value === 'object' && !Array.isArray(value);
  if (rule.type && ![rule.type].flat().some(type => type === 'null' ? value === null
    : type === 'object' ? isObject : type === 'array' ? Array.isArray(value)
    : type === 'integer' ? typeof value === 'number' && Number.isInteger(value)
    : typeof value === type)) return false;
  if (Object.hasOwn(rule, 'const') && !isDeepStrictEqual(value, rule.const)) return false;
  if (rule.enum && !rule.enum.some(item => isDeepStrictEqual(item, value))) return false;
  if (typeof value === 'number' && (value < (rule.minimum ?? -Infinity) || value > (rule.maximum ?? Infinity))) return false;
  if (typeof value === 'string') {
    if (!value.isWellFormed() || [...value].length < (rule.minLength ?? 0) || [...value].length > (rule.maxLength ?? Infinity)) return false;
    if (rule.pattern && !new RegExp(rule.pattern, 'u').test(value)) return false;
    if (rule.format === 'uuid' && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)) return false;
    if (rule.format === 'date-time' && (!/^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$/.test(value) || !Number.isFinite(Date.parse(value)))) return false;
    if (rule.format === 'uri') { try { new URL(value); } catch { return false; } }
  }
  if (Array.isArray(value)) {
    if (value.length < (rule.minItems ?? 0) || value.length > (rule.maxItems ?? Infinity)) return false;
    if (rule.uniqueItems && value.some((item, i) => value.slice(0, i).some(other => isDeepStrictEqual(item, other)))) return false;
    if (rule.items && !value.every(item => conforms(item, rule.items, document))) return false;
  }
  if (isObject) {
    if (rule.required?.some(key => !Object.hasOwn(value, key))) return false;
    for (const key of Object.keys(value)) {
      if (Object.hasOwn(rule.properties ?? {}, key)) {
        if (!conforms(value[key], rule.properties[key], document)) return false;
      } else if (rule.additionalProperties === false) return false;
    }
  }
  return (!rule.allOf || rule.allOf.every(check)) && (!rule.anyOf || rule.anyOf.some(check))
    && (!rule.oneOf || rule.oneOf.filter(check).length === 1) && (!rule.not || !check(rule.not))
    && (!rule.if || !check(rule.if) || !rule.then || check(rule.then));
}
function walk(value, visit) {
  if (!value || typeof value !== 'object') return;
  visit(value);
  for (const child of Object.values(value)) walk(child, visit);
}
function assertWireContract(method, path, response) {
  const pathname = new URL(path, 'http://mock.invalid').pathname;
  const item = path.split('?', 1)[0].startsWith(`${ITEMS}/`);
  const operation = openapi.paths[item ? `${ITEMS}/{external_note_id}` : pathname]?.[method.toLowerCase()];
  if (!operation) return;
  let definition = operation.responses[response.status];
  assert.ok(definition, `${method} ${pathname}: undocumented HTTP ${response.status}`);
  if (definition.$ref) [definition] = resolveRef(definition.$ref);
  assert.ok(conforms(response.body, definition.content['application/json'].schema),
    `Response violates OpenAPI: ${JSON.stringify(response.body)}`);
  if (response.status !== 200) assert.ok(operation['x-error-codes'][response.status].includes(response.body.error.code));
  for (const [name, header] of Object.entries(definition.headers ?? {})) {
    if (name === 'Retry-After' && response.status !== 429) continue;
    assert.ok(conforms(response.headers[name.toLowerCase()], header.schema));
  }
}

function assertError(response, status, code) {
  assert.equal(response.status, status, JSON.stringify(response.body));
  assert.deepEqual(Object.keys(response.body), ['error']);
  assert.deepEqual(Object.keys(response.body.error).sort(), ['code', 'message', 'requestId']);
  assert.equal(response.body.error.code, code);
  assert.ok(ERROR_CODES[status].includes(code));
  assert.equal(typeof response.body.error.message, 'string');
  assert.ok(response.body.error.message.length > 0);
  assert.match(response.body.error.requestId, /^[0-9a-f-]{36}$/);
  assert.equal(response.headers['cache-control'], 'no-store');
  assert.equal(response.headers.vary, 'Cookie, Authorization');
  return response.body.error;
}

function assertResult(response, status = 'applied', index = 0) {
  assert.equal(response.status, 200, JSON.stringify(response.body));
  const result = response.body.results ? response.body.results[index] : response.body;
  assert.equal(result.status, status, JSON.stringify(response.body));
  return result;
}

function assertStored(response, event) {
  assert.equal(response.status, 200, JSON.stringify(response.body));
  const { noteId, indexState, ...stored } = response.body;
  assert.match(noteId, /^[0-9a-f-]{36}$/);
  assert.equal(indexState, 'pending');
  assert.deepEqual(stored, event.target ? { ...event, target: sanitizeReportTarget(event.target) } : event);
}

async function closeServer(server) {
  // agent:false on every request prevents client keep-alive handles. Also close
  // server connections before awaiting close, including on assertion failures.
  server.closeAllConnections();
  if (server.listening) await new Promise((resolve, reject) =>
    server.close(error => error ? reject(error) : resolve()));
}

async function localServer(t, options = {}) {
  const clock = { now: NOW };
  const server = createMockNotesServer({
    nowSeconds: () => clock.now, ...options, host: '127.0.0.1', port: 0,
  });
  t.after(() => closeServer(server));
  await new Promise((resolve, reject) => {
    const failed = error => { server.off('listening', listening); reject(error); };
    const listening = () => { server.off('error', failed); resolve(); };
    server.once('error', failed);
    server.once('listening', listening);
    server.listen(0, '127.0.0.1');
  });
  const address = server.address();
  assert.equal(address.address, '127.0.0.1');
  assert.ok(address.port > 0);
  return { server, port: address.port, origin: `http://127.0.0.1:${address.port}`, clock };
}

function http(h, { method = 'GET', path = '/healthz', headers = {}, rawBody = '' } = {}) {
  const bytes = Buffer.isBuffer(rawBody) ? rawBody : Buffer.from(rawBody, 'utf8');
  const outgoing = Array.isArray(headers)
    ? [...headers, 'Host', `127.0.0.1:${h.port}`, 'Connection', 'close', 'Content-Length', String(bytes.length)]
    : { ...headers, Connection: 'close', 'Content-Length': String(bytes.length) };
  return new Promise((resolve, reject) => {
    const req = request({ hostname: '127.0.0.1', port: h.port, method, path,
      headers: outgoing, agent: false }, res => {
      const chunks = [];
      res.on('data', chunk => chunks.push(chunk));
      res.on('error', reject);
      res.on('end', () => {
        const raw = Buffer.concat(chunks).toString('utf8');
        try {
          const response = { status: res.statusCode, headers: res.headers, raw, body: JSON.parse(raw) };
          assertWireContract(method, path, response);
          resolve(response);
        }
        catch (cause) { reject(new Error(`Non-JSON mock response (${res.statusCode})`, { cause })); }
      });
    });
    req.on('error', reject);
    req.setTimeout(4000, () => req.destroy(new Error('Local mock request timed out')));
    req.end(bytes);
  });
}

function packet(h, events = [], options = {}) {
  const method = options.method ?? 'POST';
  const path = options.path ?? BATCH;
  const rawBody = options.rawBody ?? (method === 'GET' ? Buffer.alloc(0)
    : Buffer.from(JSON.stringify(envelope(events, options.identity ?? identityA)), 'utf8'));
  const fields = {
    integrationId: options.integrationId ?? integration.integrationId,
    timestamp: options.timestamp ?? String(h.clock.now), nonce: options.nonce ?? generateNonce(),
    method, pathAndQuery: path,
    idempotencyKey: options.idempotencyKey ?? (method === 'GET' ? '' : fresh('idem')),
    rawBody,
  };
  const { canonical_sha256, body_sha256, ...headers } = signHeaders(options.secret ?? integration.secret, fields);
  return { method, path, rawBody, headers, fields };
}

const push = (h, events, options) => http(h, packet(h, events, options));
const ownerPath = (path, owner = identityA.value) =>
  `${path}${path.includes('?') ? '&' : '?'}owner_user_id=${encodeURIComponent(owner)}`;
const pull = (h, path = '/notes/export?limit=100') =>
  http(h, packet(h, [], { method: 'GET', path: path.includes('owner_user_id=') ? path : ownerPath(path) }));
const state = async h => {
  const response = await http(h, { path: '/mock/state' });
  assert.equal(response.status, 200);
  return response.body;
};

function sessionHeaders(h, name = 'researcher') {
  const session = fixtures.sessions[name];
  return { Cookie: `__Host-workbench_session=${session.token}`, Origin: h.origin,
    'X-CSRF-Token': session.csrfToken };
}

function userRequest(h, { method = 'GET', id, sourceApp = 'notes-app', path,
  event, pat = 'researcher', headers = {}, rawBody, idempotencyKey, version = 2 } = {}) {
  const auth = pat === null ? {} : { Authorization: `Bearer ${fixtures.pats[pat].token}` };
  return http(h, { method, path: path ?? (id ? itemPath(id, sourceApp) : ITEMS),
    rawBody: rawBody ?? (event ? JSON.stringify(event) : ''),
    headers: { ...auth,
      ...(['PUT', 'DELETE'].includes(method) ? { 'Idempotency-Key': idempotencyKey ?? fresh('user-idem') } : {}),
      ...(method === 'PUT' ? { 'Content-Type': 'application/json' } : {}),
      ...(method === 'DELETE' ? { 'X-Note-Version': String(version) } : {}), ...headers },
  });
}

const put = (h, event, options = {}) => userRequest(h,
  { method: 'PUT', id: event.externalNoteId, sourceApp: event.sourceApp, event, ...options });
const get = (h, id, options = {}) => userRequest(h, { id, ...options });
const remove = (h, id, version, options = {}) => userRequest(h, { method: 'DELETE', id, version, ...options });

function cliArgs(fields, secret, command = 'sign', signature) {
  return [command, '--secret', secret, '--integration-id', fields.integrationId,
    '--timestamp', String(fields.timestamp), '--nonce', fields.nonce,
    '--method', fields.method, '--path-and-query', fields.pathAndQuery,
    '--idempotency-key', fields.idempotencyKey,
    ...(command === 'verify' ? ['--signature', signature, '--now-seconds', String(NOW)] : [])];
}

function cli(command, script, args, input = '', expectedStatus = 0) {
  let output, status = 0, stderr = '';
  try {
    output = execFileSync(command, [...(command === 'python3' ? ['-I', '-S', '-B'] : []), here(script), ...args], {
      input, encoding: 'utf8', timeout: 10000, stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
    });
  } catch (error) {
    if (typeof error.status !== 'number') throw error;
    status = error.status; output = error.stdout; stderr = error.stderr;
  }
  assert.equal(status, expectedStatus, `${script}: ${stderr}`);
  return { value: output.trim() ? JSON.parse(output) : null, output, stderr };
}

// Shared corpus is checked by the mock and the independent bounded evaluator.
// UUID/date-time/URI formats are asserted, not treated as annotations.
const validEvents = [
  ['internal report', note({ externalNoteId: 'schema-report' })],
  ['public daily report anchor, private note', note({ externalNoteId: 'schema-daily', target: target('daily') })],
  ['external arXiv and both W3C selectors', note({ externalNoteId: 'schema-arxiv', target: target('external') })],
  ['external web without an arXiv ID', note({ externalNoteId: 'schema-web', target: {
    url: 'https://example.test/paper', title: 'Web paper',
    selectors: [{ type: 'TextQuoteSelector', exact: 'paper' }],
  } })],
  ['minimal delete tombstone', deletion('schema-deleted')],
];
const without = (value, key) => { const copy = structuredClone(value); delete copy[key]; return copy; };
const invalidEvents = [
  ['public visibility', note({ visibility: 'public' })],
  ['zero version', note({ version: 0 })],
  ['unsafe version', note({ version: Number.MAX_SAFE_INTEGER + 1 })],
  ['mixed report/daily target', note({ target: { ...target(), ...target('daily') } })],
  ['mixed report/external target', note({ target: { ...target(), ...target('external') } })],
  ['mixed daily/external target', note({ target: { ...target('daily'), ...target('external') } })],
  ['delete without deletedAt', without(deletion('bad-delete'), 'deletedAt')],
  ['delete with null deletedAt', { ...deletion('bad-delete-null'), deletedAt: null }],
  ['upsert with non-null deletedAt', note({ deletedAt: UPDATED })],
  ['arXiv version suffix', note({ target: { ...target('external'), canonicalArxivId: '2610.35868v2' } })],
  ['non-HTTP external URL', note({ target: { ...target('external'), url: 'ftp://example.test/paper' } })],
  ['unknown field', note({ unknown: true })],
  ['upsert without target', without(note(), 'target')],
  ['invalid UUID', note({ projectId: 'not-a-uuid' })],
];
const validIdentities = [
  identityA, { kind: 'github_id', value: 10001 },
  { kind: 'external_binding', provider: 'notes-app', external_user_id: 'ext-user-10001' },
];
const invalidIdentities = [
  { kind: 'github_login', value: 'mutable-login' }, { kind: 'username', value: 'mutable-name' },
  { kind: 'email', value: 'user@example.test' }, { ...identityA, github_login: 'injected-login' },
  { ...identityA, username: 'injected-name' }, { ...identityA, email: 'user@example.test' },
  { kind: 'github_id', value: 0 }, { kind: 'github_id', value: '10001' },
  { kind: 'workbench_user_id', value: 'not-a-uuid' },
  { kind: 'external_binding', provider: 'notes-app' },
];
const batchCases = [
  ...validIdentities.map((identity, i) => [`valid batch ${i}`, envelope(validEvents.map(([, e]) => e), identity), true]),
  ['empty batch', envelope([]), false],
  ['too many events', envelope(Array.from({ length: 101 }, () => validEvents[0][1])), false],
  ['wrong schemaVersion', { ...envelope([validEvents[0][1]]), schemaVersion: 2 }, false],
  ['unknown envelope field', { ...envelope([validEvents[0][1]]), user_id: fixtures.users.researcher.userId }, false],
  ['invalid identity in envelope', envelope([validEvents[0][1]], invalidIdentities[0]), false],
  ['invalid nested event', envelope([invalidEvents[0][1]]), false],
];

describe('Group A — OpenAPI 3.1 / JSON Schema 2020-12 static contract', () => {
  it('fixes dialect, ID, strict private visibility and safe version range', () => {
    assert.equal(schema.$schema, 'https://json-schema.org/draft/2020-12/schema');
    assert.equal(schema.$id, 'urn:workbench:notes:event:v1');
    assert.equal(schema.additionalProperties, false);
    assert.equal(schema.properties.visibility.const, 'private');
    assert.deepEqual(schema.properties.version, { type: 'integer', minimum: 1, maximum: 9007199254740991 });
  });

  it('has exactly three mutually exclusive Target branches', () => {
    const branches = schema.$defs.Target.oneOf;
    assert.equal(branches.length, 3);
    assert.deepEqual(branches.map(branch => branch.required), [
      ['reportId', 'sectionId', 'anchor'], ['dailyReportId', 'anchor'], ['url', 'title', 'selectors'],
    ]);
    for (const branch of branches) assert.ok(branch.not.anyOf.length > 0);
    assert.equal(schema.$defs.Target.additionalProperties, false);
  });

  it('Identity permits only immutable UUID/github_id or explicit external binding', () => {
    const branches = schema.$defs.Identity.oneOf;
    assert.deepEqual(branches.map(branch => branch.properties.kind.const),
      ['workbench_user_id', 'github_id', 'external_binding']);
    for (const branch of branches) {
      assert.equal(branch.additionalProperties, false);
      for (const forbidden of ['github_login', 'username', 'email'])
        assert.equal(Object.hasOwn(branch.properties, forbidden), false);
    }
  });

  it('matches all business and test-only endpoint/method mappings', () => {
    assert.equal(openapi.openapi, '3.1.0');
    assert.equal(openapi.jsonSchemaDialect, schema.$schema);
    const expected = { [BATCH]: ['post'], [ITEMS]: ['get'],
      [`${ITEMS}/{external_note_id}`]: ['get', 'put', 'delete'], '/notes/export': ['get'],
      '/healthz': ['get'], '/mock/state': ['get'], '/mock/reset': ['post'] };
    assert.deepEqual(Object.keys(openapi.paths).sort(), Object.keys(expected).sort());
    for (const [path, methods] of Object.entries(expected)) {
      assert.deepEqual(Object.keys(openapi.paths[path]).filter(key => key !== 'parameters'), methods);
      for (const method of methods) assert.ok(openapi.paths[path][method].operationId);
    }
  });

  it('advertises only implemented security schemes and required HMAC pull headers', () => {
    assert.deepEqual(Object.keys(openapi.components.securitySchemes).sort(), [...SECURITY_SCHEMES].sort());
    assert.deepEqual(openapi.paths['/notes/export'].get.security,
      [{ IntegrationId: [], IntegrationSignature: [] }]);
    for (const name of ['Timestamp', 'Nonce']) {
      assert.equal(openapi.components.parameters[name].required, true);
      assert.ok(openapi.paths['/notes/export'].get.parameters.some(p => p.$ref === `#/components/parameters/${name}`));
    }
    for (const method of ['put', 'delete']) assert.deepEqual(
      openapi.paths[`${ITEMS}/{external_note_id}`][method].security,
      [{ UserPAT: [] }, { WorkbenchSession: [], CSRF: [], ExactOrigin: [] }]);
  });

  it('documents exact endpoint error codes and no top-level batch lifecycle conflicts', () => {
    assert.deepEqual(openapi.components.schemas.ErrorCode.enum, Object.values(ERROR_CODES).flat());
    for (const path of Object.values(openapi.paths)) for (const op of Object.values(path)) {
      if (!op.responses) continue;
      assert.deepEqual(Object.keys(op.responses), ['200', ...Object.keys(op['x-error-codes'])]);
      for (const [status, codes] of Object.entries(op['x-error-codes'])) {
        for (const code of codes) assert.ok(ERROR_CODES[status].includes(code));
        assert.equal(op.responses[status].description, codes.join(', ') + '.');
      }
    }
    assert.equal(openapi.paths[BATCH].post.responses['410'], undefined);
    assert.deepEqual(openapi.paths[BATCH].post['x-error-codes']['409'], ['replay_detected', 'idempotency_conflict']);
  });

  it('resolves every OpenAPI and event-schema reference without external packages', () => {
    let count = 0;
    for (const document of [openapi, schema]) walk(document, value => {
      if (value.$ref) { resolveRef(value.$ref, document); count++; }
    });
    assert.ok(count > 30);
  });

  for (const [name, event] of validEvents) it(`accepts schema instance: ${name}`, () => {
    assert.deepEqual(validateNoteEvent(event), { valid: true, errors: [] });
  });
  for (const [name, event] of invalidEvents) it(`rejects schema instance: ${name}`, () => {
    const result = validateNoteEvent(event);
    assert.equal(result.valid, false);
    assert.ok(result.errors.length > 0);
  });
  for (const identity of validIdentities) it(`accepts identity: ${identity.kind}`, () => {
    assert.equal(validateIdentity(identity).valid, true);
  });
  for (const [index, identity] of invalidIdentities.entries()) it(`rejects strict identity case ${index}: ${identity.kind}`, () => {
    assert.equal(validateIdentity(identity).valid, false);
  });

  it('always validates every OpenAPI example and the full schema corpus using built-ins', t => {
    let checked = 0;
    walk(openapi, value => {
      if (!value.schema) return;
      const examples = [...(Object.hasOwn(value, 'example') ? [value.example] : []),
        ...Object.values(value.examples ?? {}).filter(e => Object.hasOwn(e, 'value')).map(e => e.value)];
      for (const example of examples) {
        assert.ok(conforms(example, value.schema), JSON.stringify(example));
        // Event examples also pass semantic validation, beyond JSON Schema.
        for (const event of example?.events ?? (example?.operation ? [example] : [])) {
          const { noteId, indexState, ...input } = event;
          assert.equal(validateNoteEvent(input).valid, true);
        }
        checked++;
      }
    });
    for (const [name, event] of validEvents) assert.ok(conforms(event, schema, schema), name);
    for (const [name, event] of invalidEvents) assert.equal(conforms(event, schema, schema), false, name);
    for (const [name, instance, expected] of batchCases) {
      assert.equal(conforms(instance, schema.$defs.BatchPushRequest, schema), expected, name);
      assert.equal(conforms(instance, openapi.components.schemas.BatchPushRequest), expected, name);
    }
    for (const identity of validIdentities) assert.ok(conforms(identity, schema.$defs.Identity, schema));
    for (const identity of invalidIdentities) assert.equal(conforms(identity, schema.$defs.Identity, schema), false);
    assert.ok(checked > 30);
    t.diagnostic(`Built-in OpenAPI example checks: ${checked}`);
  });
});

describe('Group B — Python ↔ Node raw-byte HMAC-SHA256 parity', () => {
  it('passes Python CLI golden-vector self-test', () => {
    const result = cli('python3', 'hmac_signer.py', ['--self-test']).value;
    assert.equal(result.signature, GOLDEN_TEST_VECTOR.signature);
    assert.equal(result.body_sha256, GOLDEN_TEST_VECTOR.body_sha256);
    assert.equal(Object.hasOwn(result, 'secret'), false);
  });

  it('passes Node CLI golden-vector self-test', () => {
    const result = cli(process.execPath, 'hmac_signer.mjs', ['--self-test']).value;
    assert.equal(result.signature, GOLDEN_TEST_VECTOR.signature);
    assert.equal(result.canonical, GOLDEN_TEST_VECTOR.canonical);
    assert.equal(Object.hasOwn(result, 'secret'), false);
  });

  const fields = {
    integrationId: integration.integrationId, timestamp: String(NOW),
    nonce: 'wb_test_nonce_cross_language_0123456789', method: 'POST',
    pathAndQuery: BATCH, idempotencyKey: 'wb-test-cross-language',
    rawBody: Buffer.from('{"message":"hello"}', 'utf8'),
  };
  const payloads = [
    ['ASCII JSON', fields],
    ['Unicode CJK highlight and markdown', { ...fields,
      rawBody: Buffer.from(JSON.stringify({ highlightText: '研究 📝 café', noteMarkdown: '**中文**\n第二行' }) + '\n', 'utf8') }],
    ['literal query path', { ...fields, pathAndQuery: `${BATCH}?query=1&b=2` }],
    ['empty-body GET and empty idempotency line', { ...fields, method: 'GET',
      pathAndQuery: '/notes/export?query=1&b=2', idempotencyKey: '', rawBody: Buffer.alloc(0) }],
  ];
  for (const [name, sample] of payloads) it(`signs and cross-verifies identical bytes: ${name}`, () => {
    const python = cli('python3', 'hmac_signer.py', cliArgs(sample, integration.secret), sample.rawBody).value;
    const nodeAPI = signHeaders(integration.secret, sample);
    const nodeCLI = cli(process.execPath, 'hmac_signer.mjs', cliArgs(sample, integration.secret), sample.rawBody).value;
    assert.deepEqual(python, nodeAPI);
    assert.deepEqual(nodeCLI, nodeAPI);
    assert.equal(python.body_sha256, sha256Hex(sample.rawBody));
    assert.equal(verifyRequest(python['X-Signature-256'], integration.secret, sample, { nowSeconds: NOW }), true);
    const verified = cli('python3', 'hmac_signer.py',
      cliArgs(sample, integration.secret, 'verify', nodeAPI['X-Signature-256']), sample.rawBody).value;
    assert.deepEqual(verified, { valid: true });
    const canonical = canonicalString(sample);
    assert.equal(canonical.split('\n').length, 8);
    assert.equal(canonical.endsWith('\n'), false);
    assert.equal(python.canonical_sha256, sha256Hex(canonical));
  });

  const tampered = Buffer.from(fields.rawBody); tampered[12] ^= 1;
  const tamperCases = [
    ['one byte of body', { ...fields, rawBody: tampered }, integration.secret],
    ['query string', { ...fields, pathAndQuery: `${BATCH}?query=1` }, integration.secret],
    ['method', { ...fields, method: 'PUT' }, integration.secret],
    ['expired timestamp', { ...fields, timestamp: String(NOW - 301) }, integration.secret],
    ['future timestamp', { ...fields, timestamp: String(NOW + 301) }, integration.secret],
    ['wrong secret', fields, 'wb_test_wrong_secret_never_production'],
  ];
  for (const [name, changed, secret] of tamperCases) it(`rejects tampering/window violation in both languages: ${name}`, () => {
    // Time cases use a correctly signed old/future timestamp; other cases retain
    // the original signature, so each assertion isolates the intended failure.
    const signature = name.includes('timestamp') ? sign(integration.secret, changed) : sign(integration.secret, fields);
    assert.equal(verifyRequest(signature, secret, changed, { nowSeconds: NOW }), false);
    const result = cli('python3', 'hmac_signer.py', cliArgs(changed, secret, 'verify', signature), changed.rawBody, 1);
    assert.deepEqual(result.value, { valid: false });
  });

  for (const key of ['integrationId', 'timestamp', 'nonce', 'method', 'pathAndQuery', 'idempotencyKey']) for (const newline of ['\r', '\n']) {
    it(`rejects ${JSON.stringify(newline)} injection in signed field ${key} in both languages`, () => {
      const changed = { ...fields, [key]: `${fields[key]}${newline}Injected` };
      assert.throws(() => signHeaders(integration.secret, changed), TypeError);
      const failed = cli('python3', 'hmac_signer.py', cliArgs(changed, integration.secret), changed.rawBody, 2);
      assert.deepEqual(JSON.parse(failed.stderr), { error: 'invalid_input' });
      assert.equal(failed.stderr.includes(integration.secret), false);
    });
  }

  it('generates independent URL-safe nonces with 192 random bits', () => {
    const nonces = Array.from({ length: 64 }, generateNonce);
    assert.equal(new Set(nonces).size, nonces.length);
    for (const nonce of nonces) assert.match(nonce, /^[A-Za-z0-9_-]{32}$/);
  });
});

describe('Group C — full end-to-end HTTP contract (127.0.0.1:0 only)', () => {
  it('defaults to 127.0.0.1:18795 without opening the default port', () => {
    // Intercept listen in an isolated child: assert real default arguments while
    // keeping every actual listener in this suite on an ephemeral port.
    const code = `
import assert from 'node:assert/strict';
import { Server } from 'node:http';
import { startMockNotesServer } from ${JSON.stringify(new URL('./mock_server.mjs', import.meta.url).href)};
let called = false;
Server.prototype.listen = function(port, host) {
  assert.equal(host, '127.0.0.1'); assert.equal(port, 18795); called = true;
  queueMicrotask(() => this.emit('listening')); return this;
};
await startMockNotesServer(); assert.equal(called, true);
`;
    const env = { ...process.env };
    delete env.NOTES_MOCK_HOST; delete env.NOTES_MOCK_PORT;
    execFileSync(process.execPath, ['--input-type=module', '-e', code], { env, timeout: 10000 });
  });

  it('rejects wildcard binds unless explicitly opted in (no wildcard socket is opened)', async t => {
    assert.throws(() => createMockNotesServer({ host: '0.0.0.0', port: 0 }), /Non-loopback/);
    await assert.rejects(startMockNotesServer({ host: '0.0.0.0', port: 0 }), /Non-loopback/);
    const unbound = createMockNotesServer({ host: '0.0.0.0', port: 0, unsafeAllowNonLoopback: true });
    t.after(() => closeServer(unbound));
    assert.equal(unbound.listening, false);
  });

  it('serves health and a state summary containing no raw HMAC/PAT/session/CSRF secrets', async t => {
    const h = await localServer(t);
    const health = await http(h);
    assert.equal(health.status, 200);
    assert.equal(health.body.status, 'ok');
    assert.equal(health.body.host, '127.0.0.1');
    assert.equal(health.body.port, h.port);
    assertResult(await push(h, [note()]));
    const response = await http(h, { path: '/mock/state' });
    assert.equal(response.status, 200);
    assert.equal(response.body.testOnly, true);
    const secrets = [
      ...Object.values(fixtures.integrations).map(item => item.secret),
      ...Object.values(fixtures.pats).flatMap(item => [item.token, /^wb_pat_[^_]+_(.+)$/.exec(item.token)[1]]),
      ...Object.values(fixtures.sessions).flatMap(item => [item.token, item.csrfToken]),
    ];
    for (const secret of secrets) assert.equal(response.raw.includes(secret), false);
    for (const field of ['secret', 'token', 'csrfToken', 'signature', 'secretHash', 'csrfHash'])
      assert.equal(response.raw.includes(`"${field}"`), false);
  });

  it('pushes all three targets in one batch and reads them through list/item APIs', async t => {
    const h = await localServer(t);
    const events = ['report', 'daily', 'external'].map(kind => note({ target: target(kind) }));
    const response = await push(h, events);
    assert.equal(response.body.results.length, 3);
    for (let i = 0; i < events.length; i++) {
      assertResult(response, 'applied', i);
      assertStored(await get(h, events[i].externalNoteId), events[i]);
    }
    const listed = await userRequest(h, { path: `${ITEMS}?sourceApp=notes-app` });
    assert.equal(listed.status, 200);
    assert.deepEqual(listed.body.items.map(item => item.externalNoteId), events.map(event => event.externalNoteId));
    assert.equal(listed.body.hasMore, false);
    assert.equal(listed.body.nextCursor, null);
  });

  for (const identity of validIdentities) it(`maps explicitly bound S2S identity ${identity.kind}`, async t => {
    const h = await localServer(t);
    const event = note();
    assertResult(await push(h, [event], { identity }));
    assertStored(await get(h, event.externalNoteId), event);
  });
  for (const kind of ['github_login', 'username', 'email']) it(`rejects mutable S2S identity ${kind}`, async t => {
    const h = await localServer(t);
    assertError(await push(h, [note()], { identity: { kind, value: 'mutable' } }), 422, 'validation_failed');
    assert.equal((await state(h)).pullCursorHead, 0);
  });

  it('rejects valid HMAC for an existing but unbound user', async t => {
    const h = await localServer(t);
    const request = packet(h, [note()], { identity: {
      kind: 'workbench_user_id', value: fixtures.users.unboundUser.userId,
    } });
    assert.equal(verifyRequest(request.headers['X-Signature-256'], integration.secret, request.fields), true);
    assertError(await http(h, request), 400, 'identity_unbound');
  });

  for (const delta of [-301, -300, 300, 301]) it(`enforces inclusive timestamp window at ${delta}s`, async t => {
    const h = await localServer(t);
    const response = await push(h, [note()], { timestamp: String(NOW + delta) });
    if (Math.abs(delta) <= 300) assertResult(response);
    else assertError(response, 401, 'timestamp_out_of_window');
  });

  it('rejects an identical replayed packet before idempotent lookup', async t => {
    const h = await localServer(t);
    const request = packet(h, [note()]);
    assertResult(await http(h, request));
    assertError(await http(h, request), 409, 'replay_detected');
    assert.equal((await state(h)).pullCursorHead, 1);
  });

  it('returns the exact cached result on new timestamp/nonce with same key and raw body', async t => {
    const h = await localServer(t);
    const first = packet(h, [note()]);
    const applied = await http(h, first);
    assertResult(applied);
    const before = await state(h);
    h.clock.now++;
    const retry = packet(h, [], { rawBody: first.rawBody, idempotencyKey: first.fields.idempotencyKey });
    assert.notEqual(retry.fields.nonce, first.fields.nonce);
    assert.notEqual(retry.fields.timestamp, first.fields.timestamp);
    assert.deepEqual(retry.rawBody, first.rawBody);
    const cached = await http(h, retry);
    assertResult(cached);
    assert.deepEqual(cached.body, applied.body);
    const after = await state(h);
    assert.equal(after.pullCursorHead, before.pullCursorHead);
    assert.equal(after.counts.exportEvents, before.counts.exportEvents);
    assert.equal(after.counts.idempotencyKeys, 1);
  });

  it('rejects same idempotency key with different raw body and preserves the original', async t => {
    const h = await localServer(t);
    const event = note(), key = fresh('conflicting-key');
    assertResult(await push(h, [event], { idempotencyKey: key }));
    assertError(await push(h, [{ ...event, version: 2, noteMarkdown: 'changed' }], { idempotencyKey: key }),
      409, 'idempotency_conflict');
    assertStored(await get(h, event.externalNoteId), event);
    assert.equal((await state(h)).pullCursorHead, 1);
  });

  it('rejects a forged HMAC signature', async t => {
    const h = await localServer(t);
    const request = packet(h, [note()]);
    const signature = request.headers['X-Signature-256'];
    request.headers['X-Signature-256'] = signature.slice(0, -1) + (signature.endsWith('0') ? '1' : '0');
    assertError(await http(h, request), 401, 'invalid_signature');
  });

  for (const header of ['X-Signature-256', 'X-Nonce']) it(`rejects duplicate ${header} over raw HTTP headers`, async t => {
    const h = await localServer(t);
    const request = packet(h, [note()]);
    const rawHeaders = Object.entries(request.headers).flat();
    rawHeaders.push(header.toLowerCase(), request.headers[header]);
    assertError(await http(h, { ...request, headers: rawHeaders }), 400, 'invalid_request');
  });

  for (const kind of ['disabled', 'unknown']) it(`rejects ${kind} integration with the same safe signature error`, async t => {
    const h = await localServer(t);
    const fixture = kind === 'disabled' ? fixtures.integrations.int_notes_disabled : {
      integrationId: 'int_unknown_test', secret: 'wb_test_unknown_integration_secret',
    };
    assertError(await push(h, [note()], { integrationId: fixture.integrationId, secret: fixture.secret }), 401, 'invalid_signature');
  });

  it('rejects disabled users after explicit identity binding', async t => {
    const h = await localServer(t);
    assertError(await push(h, [note()], { identity: {
      kind: 'workbench_user_id', value: fixtures.users.disabledUser.userId,
    } }), 403, 'forbidden');
  });

  it('rejects sourceApp outside the integration namespace', async t => {
    const h = await localServer(t);
    assertError(await push(h, [note({ sourceApp: 'another-app' })]), 403, 'forbidden');
  });

  for (const transport of ['PUT', 'batch']) {
    const write = (h, event) => transport === 'PUT' ? put(h, event) : push(h, [event]);
    it(`${transport}: ignores stale v2 after v3 without a new log entry`, async t => {
      const h = await localServer(t);
      const event = note({ version: 3 });
      assertResult(await write(h, event));
      const stale = assertResult(await write(h, { ...event, version: 2, noteMarkdown: 'stale' }), 'ignored_stale');
      assert.equal(stale.currentVersion, 3);
      assertStored(await get(h, event.externalNoteId), event);
      assert.equal((await state(h)).pullCursorHead, 1);
    });
    it(`${transport}: treats identical v3 under a fresh idempotency key as duplicate`, async t => {
      const h = await localServer(t);
      const event = note({ version: 3 });
      assertResult(await write(h, event));
      const result = assertResult(await write(h, event), 'duplicate');
      assert.equal(result.currentVersion, 3);
      assert.equal((await state(h)).pullCursorHead, 1);
    });
    it(`${transport}: conflicts on changed v3 and preserves the original v3`, async t => {
      const h = await localServer(t);
      const event = note({ version: 3 });
      assertResult(await write(h, event));
      const response = await write(h, { ...event, noteMarkdown: 'same-version changed body' });
      if (transport === 'PUT') assertError(response, 409, 'version_conflict');
      else assert.equal(assertResult(response, 'version_conflict').errorCode, 'version_conflict');
      assertStored(await get(h, event.externalNoteId), event);
      assert.equal((await state(h)).pullCursorHead, 1);
    });
  }

  for (const transport of ['DELETE', 'batch']) {
    it(`${transport}: permanent v4 tombstone erases body, rejects higher versions and ignores v3`, async t => {
      const h = await localServer(t);
      const event = note({ version: 3 });
      assertResult(await put(h, event));
      assertResult(transport === 'DELETE' ? await remove(h, event.externalNoteId, 4)
        : await push(h, [deletion(event.externalNoteId, 4)]), 'deleted');
      assertError(await get(h, event.externalNoteId), 404, 'not_found');
      assertResult(await put(h, event), 'ignored_stale');
      assertResult(await push(h, [event]), 'ignored_stale');
      assertError(await put(h, { ...event, version: 4 }), 409, 'version_conflict');
      assert.equal(assertResult(await push(h, [{ ...event, version: 4 }]), 'version_conflict').errorCode, 'version_conflict');
      for (const targetKind of ['report', 'daily', 'external']) {
        const higher = { ...event, version: 5, target: target(targetKind) };
        assertError(await put(h, higher), 410, 'source_deleted');
        const blocked = assertResult(await push(h, [higher]), 'source_deleted');
        assert.equal(blocked.errorCode, 'source_deleted');
        assert.equal(blocked.currentVersion, 4);
        assert.equal(blocked.indexState, 'deleted');
      }
      const summary = await state(h);
      assert.equal(summary.counts.activeNotes, 0);
      assert.equal(summary.counts.tombstones, 1);
      assert.equal(summary.pullCursorHead, 2);
      const exported = await pull(h);
      assert.equal(exported.body.events.length, 1);
      assert.equal(exported.body.events[0].operation, 'delete');
      for (const field of ['target', 'highlightText', 'noteMarkdown', 'tags', 'color'])
        assert.equal(Object.hasOwn(exported.body.events[0], field), false);
      assert.equal(exported.raw.includes(event.noteMarkdown), false);
    });

    it(`${transport}: deleting unknown v2 permanently blocks that identity`, async t => {
      const h = await localServer(t);
      const event = note();
      assertResult(transport === 'DELETE' ? await remove(h, event.externalNoteId, 2)
        : await push(h, [deletion(event.externalNoteId)]), 'deleted');
      assertResult(await put(h, event), 'ignored_stale');
      assertResult(await push(h, [event]), 'ignored_stale');
      assertError(await put(h, { ...event, version: 3 }), 410, 'source_deleted');
      assert.equal(assertResult(await push(h, [{ ...event, version: 3 }]), 'source_deleted').errorCode, 'source_deleted');
      assertError(await get(h, event.externalNoteId), 404, 'not_found');
      assert.equal((await state(h)).counts.activeNotes, 0);
    });
  }

  it('batch: permanent deletion rejects reuse per item while a new identity is applied', async t => {
    const h = await localServer(t), erased = note(), replacement = note();
    assertResult(await put(h, erased));
    const response = await push(h, [deletion(erased.externalNoteId, 2), { ...erased, version: 3 }, replacement]);
    assertResult(response, 'deleted', 0);
    const blocked = assertResult(response, 'source_deleted', 1);
    assert.equal(blocked.errorCode, 'source_deleted');
    assert.equal(blocked.currentVersion, 2);
    assertResult(response, 'applied', 2);
    assertError(await get(h, erased.externalNoteId), 404, 'not_found');
    assertStored(await get(h, replacement.externalNoteId), replacement);
    const exported = await pull(h);
    assert.deepEqual(exported.body.events.map(e => [e.externalNoteId, e.operation]),
      [[erased.externalNoteId, 'delete'], [replacement.externalNoteId, 'upsert']]);
  });

  for (const transport of ['PUT', 'batch']) {
    for (const lifecycle of ['deleted', 'archived']) it(`${transport}: enforces ${lifecycle} report source barrier`, async t => {
      const h = await localServer(t);
      const event = note({ target: { ...target(), reportId: fixtures.reports[lifecycle].reportId } });
      if (lifecycle === 'archived') assert.ok(NOW * 1000 - Date.parse(fixtures.reports.archived.archivedAt) > 30 * 86400000);
      const response = transport === 'PUT' ? await put(h, event) : await push(h, [event]);
      const code = lifecycle === 'deleted' ? 'source_deleted' : 'report_archived';
      if (transport === 'PUT') assertError(response, 410, code);
      else assert.equal(assertResult(response, code).errorCode, code);
      assert.equal((await state(h)).counts.activeNotes, 0);
    });
    it(`${transport}: permits self-written text without highlight on a >30-day archived report`, async t => {
      const h = await localServer(t);
      const event = note({ target: { ...target(), reportId: fixtures.reports.archived.reportId },
        highlightText: '', noteMarkdown: '仅保留我自己写的归档笔记。' });
      assertResult(transport === 'PUT' ? await put(h, event) : await push(h, [event]));
      assertStored(await get(h, event.externalNoteId), event);
    });
  }

  it('read+write PAT supports PUT, GET, list and DELETE', async t => {
    const h = await localServer(t), event = note();
    assertResult(await put(h, event));
    assertStored(await get(h, event.externalNoteId), event);
    assert.equal((await userRequest(h)).body.items.length, 1);
    assertResult(await remove(h, event.externalNoteId, 2), 'deleted');
    assertError(await get(h, event.externalNoteId), 404, 'not_found');
  });

  it('read-only PAT reads but cannot PUT or DELETE', async t => {
    const h = await localServer(t), event = note();
    assertResult(await put(h, event));
    assertStored(await get(h, event.externalNoteId, { pat: 'readOnly' }), event);
    assert.equal((await userRequest(h, { pat: 'readOnly' })).status, 200);
    assertError(await put(h, { ...event, version: 2 }, { pat: 'readOnly' }), 403, 'scope_denied');
    assertError(await remove(h, event.externalNoteId, 2, { pat: 'readOnly' }), 403, 'scope_denied');
  });

  it('write-only PAT writes but cannot GET or list', async t => {
    const h = await localServer(t), event = note();
    assertResult(await put(h, event, { pat: 'writeOnly' }));
    assertError(await get(h, event.externalNoteId, { pat: 'writeOnly' }), 403, 'scope_denied');
    assertError(await userRequest(h, { pat: 'writeOnly' }), 403, 'scope_denied');
    assertResult(await remove(h, event.externalNoteId, 2, { pat: 'writeOnly' }), 'deleted');
  });

  for (const [pat, code] of [['stale', 'authz_stale'], ['revoked', 'unauthenticated'], ['expired', 'unauthenticated']]) {
    it(`rejects ${pat} PAT`, async t => {
      const h = await localServer(t);
      assertError(await userRequest(h, { pat }), 401, code);
    });
  }

  it('viewer with notes:write cannot PUT but can read and DELETE its own note namespace', async t => {
    const h = await localServer(t);
    const event = note({ projectId: fixtures.users.viewer.projectId, target: target('daily') });
    assertError(await put(h, event, { pat: 'viewer' }), 403, 'forbidden');
    // The viewer fixture starts with no active notes. An authorized list is 200;
    // an item read is safe 404, and DELETE can create its own unknown-note tombstone.
    const listed = await userRequest(h, { pat: 'viewer' });
    assert.equal(listed.status, 200);
    assert.deepEqual(listed.body.items, []);
    assertResult(await remove(h, event.externalNoteId, 2, { pat: 'viewer' }), 'deleted');
    assertError(await get(h, event.externalNoteId, { pat: 'viewer' }), 404, 'not_found');
    const tombstones = await userRequest(h, { pat: 'viewer', path: `${ITEMS}?includeTombstones=true` });
    assert.equal(tombstones.status, 200);
    assert.equal(tombstones.body.items[0].externalNoteId, event.externalNoteId);
    assert.equal((await state(h)).tombstones[0].ownerUserId, fixtures.users.viewer.userId);
  });

  it('rejects mixing PAT Authorization and session Cookie', async t => {
    const h = await localServer(t);
    assertError(await userRequest(h, { headers: sessionHeaders(h) }), 400, 'invalid_request');
  });

  it('valid session Cookie + exact bound Origin + CSRF permits PUT/DELETE and session GET', async t => {
    const h = await localServer(t), event = note();
    const options = { pat: null, headers: sessionHeaders(h) };
    assertResult(await put(h, event, options));
    assertStored(await get(h, event.externalNoteId, { pat: null,
      headers: { Cookie: sessionHeaders(h).Cookie } }), event);
    assertResult(await remove(h, event.externalNoteId, 2, options), 'deleted');
  });

  for (const method of ['PUT', 'DELETE']) {
    for (const invalid of ['missing', 'wrong']) it(`session ${method} rejects ${invalid} CSRF`, async t => {
      const h = await localServer(t), event = note();
      const headers = sessionHeaders(h);
      if (invalid === 'missing') delete headers['X-CSRF-Token'];
      else headers['X-CSRF-Token'] = 'wrong-test-csrf';
      const options = { pat: null, headers };
      assertError(method === 'PUT' ? await put(h, event, options)
        : await remove(h, event.externalNoteId, 2, options), 403, 'csrf_invalid');
    });
    for (const invalid of ['missing', 'foreign']) it(`session ${method} rejects ${invalid} Origin`, async t => {
      const h = await localServer(t), event = note();
      const headers = sessionHeaders(h);
      if (invalid === 'missing') delete headers.Origin;
      else headers.Origin = 'https://evil.example';
      const options = { pat: null, headers };
      assertError(method === 'PUT' ? await put(h, event, options)
        : await remove(h, event.externalNoteId, 2, options), 403, 'origin_rejected');
    });
  }

  it('rejects a stale session authz_version', async t => {
    const h = await localServer(t);
    assertError(await put(h, note(), { pat: null, headers: sessionHeaders(h, 'stale') }), 401, 'authz_stale');
  });

  for (const auth of ['PAT', 'session']) {
    for (const mismatch of ['external_note_id', 'sourceApp']) it(`${auth} PUT rejects ${mismatch} mismatch with 422`, async t => {
      const h = await localServer(t), event = note();
      const options = auth === 'session' ? { pat: null, headers: sessionHeaders(h) } : {};
      if (mismatch === 'external_note_id') options.id = 'different-path-id';
      else options.sourceApp = 'different-app';
      assertError(await put(h, event, options), 422, 'validation_failed');
      assert.equal((await state(h)).pullCursorHead, 0);
    });
  }

  it('isolates User A notes from User B reads and list results', async t => {
    const h = await localServer(t), event = note();
    assertResult(await put(h, event));
    assertError(await get(h, event.externalNoteId, { pat: 'otherResearcher' }), 404, 'not_found');
    const listed = await userRequest(h, { pat: 'otherResearcher' });
    assert.equal(listed.status, 200);
    assert.deepEqual(listed.body.items, []);
  });

  it('prevents User B from attaching notes to User A project', async t => {
    const h = await localServer(t);
    assertError(await put(h, note({ target: target('daily') }), { pat: 'otherResearcher' }), 404, 'not_found');
  });

  it('prevents User B from attaching notes to User A report even in B project', async t => {
    const h = await localServer(t);
    assertError(await put(h, note({ projectId: fixtures.users.otherResearcher.projectId }),
      { pat: 'otherResearcher' }), 404, 'not_found');
  });

  it('rejects raw batch >1 MiB before parsing otherwise valid small events', async t => {
    const h = await localServer(t);
    const events = Array.from({ length: 100 }, () => note({ noteMarkdown: 'x'.repeat(11000) }));
    const request = packet(h, events);
    assert.ok(request.rawBody.length > 1048576);
    assert.ok(events.every(event => Buffer.byteLength(JSON.stringify(event)) < 131072));
    assertError(await http(h, request), 413, 'payload_too_large');
  });

  for (const transport of ['PUT', 'batch']) it(`${transport}: rejects a single note >128 KiB in UTF-8 bytes`, async t => {
    const h = await localServer(t);
    // Under the 50,000-code-point limit, but over the byte limit.
    const event = note({ noteMarkdown: '中'.repeat(45000) });
    assert.equal(validateNoteEvent(event).valid, true);
    assert.ok(Buffer.byteLength(JSON.stringify(event)) > 131072);
    assertError(transport === 'PUT' ? await put(h, event) : await push(h, [event]), 413, 'payload_too_large');
  });

  const semanticCases = [
    ['public visibility', () => note({ visibility: 'public' })],
    ['createdAt after updatedAt', () => note({ createdAt: '2026-12-01T11:00:00Z' })],
    ['position end equal to start', () => note({ target: { ...target('external'),
      selectors: [{ type: 'TextPositionSelector', start: 3, end: 3 }] } })],
    ['position end before start', () => note({ target: { ...target('external'),
      selectors: [{ type: 'TextPositionSelector', start: 4, end: 3 }] } })],
    ['duplicate selector types', () => note({ target: { ...target('external'), selectors: [
      { type: 'TextQuoteSelector', exact: 'one' }, { type: 'TextQuoteSelector', exact: 'two' },
    ] } })],
    ['empty highlight and note', () => note({ highlightText: '', noteMarkdown: '' })],
    ['whitespace-only highlight and note', () => note({ highlightText: ' \n', noteMarkdown: '\t' })],
    ['URL embedded credentials', () => note({ target: { ...target('external'), url: 'https://u:p@arxiv.org/abs/2610.35868' } })],
  ];
  for (const transport of ['PUT', 'batch']) {
    for (const [name, makeEvent] of semanticCases) it(`${transport}: rejects ${name} without coercion`, async t => {
      const h = await localServer(t), event = makeEvent();
      assertError(transport === 'PUT' ? await put(h, event) : await push(h, [event]), 422, 'validation_failed');
      assert.equal((await state(h)).counts.activeNotes, 0);
    });
  }

  it('Pull Sync paginates upserts/tombstones and advances a checkpoint for later polling', async t => {
    const h = await localServer(t);
    const first = note(), deleted = note(), third = note({ target: target('daily') });
    assertResult(await put(h, first));
    assertResult(await put(h, deleted));
    assertResult(await remove(h, deleted.externalNoteId, 2), 'deleted');
    assertResult(await put(h, third));
    const expected = [[first.externalNoteId, 'upsert'], [deleted.externalNoteId, 'delete'], [third.externalNoteId, 'upsert']];
    let cursor;
    for (let i = 0; i < expected.length; i++) {
      const path = `/notes/export?limit=1${cursor ? `&since_cursor=${encodeURIComponent(cursor)}` : ''}`;
      const page = await pull(h, path);
      assert.equal(page.status, 200);
      assert.equal(page.body.events.length, 1);
      assert.deepEqual([page.body.events[0].externalNoteId, page.body.events[0].operation], expected[i]);
      assert.equal(page.body.hasMore, i < expected.length - 1);
      assert.equal(typeof page.body.nextCursor, 'string');
      assert.notEqual(page.body.nextCursor, cursor);
      cursor = page.body.nextCursor;
    }
    const empty = await pull(h, `/notes/export?since_cursor=${encodeURIComponent(cursor)}&limit=1`);
    assert.equal(empty.status, 200);
    assert.deepEqual(empty.body.events, []);
    assert.equal(empty.body.hasMore, false);
    assert.equal(typeof empty.body.nextCursor, 'string');
    const later = note();
    assertResult(await put(h, later));
    const resumed = await pull(h, `/notes/export?limit=1&since_cursor=${encodeURIComponent(empty.body.nextCursor)}`);
    assert.equal(resumed.status, 200);
    assert.equal(resumed.body.events[0].externalNoteId, later.externalNoteId);
    assert.notEqual(resumed.body.nextCursor, empty.body.nextCursor);
  });

  for (const cursor of ['expired_cursor', 'unknown_cursor_test_only']) it(`rejects unavailable Pull Sync cursor ${cursor}`, async t => {
    const h = await localServer(t);
    assertError(await pull(h, `/notes/export?since_cursor=${cursor}`), 410, 'cursor_expired');
  });

  it('expires a real issued Pull Sync cursor after 24 hours', async t => {
    const h = await localServer(t);
    const first = await pull(h);
    assert.equal(first.status, 200);
    h.clock.now += 86401;
    assertError(await pull(h, `/notes/export?since_cursor=${encodeURIComponent(first.body.nextCursor)}`), 410, 'cursor_expired');
  });

  it('rate-limits the fourth valid integration request with a limit of three', async t => {
    const h = await localServer(t, { rateLimitPerMinute: 3 });
    for (let i = 0; i < 3; i++) assertResult(await push(h, [note()]));
    const fourth = await push(h, [note()]);
    assertError(fourth, 429, 'rate_limited');
    assert.equal(fourth.headers['retry-after'], '60');
    assert.equal((await state(h)).pullCursorHead, 3);
  });
});

describe('Group D — local lifecycle, atomicity and safe-error regressions', () => {
  it('validates invalid BatchPushRequest envelopes over actual HTTP, also without Python packages', async t => {
    const h = await localServer(t);
    for (const [name, body, valid] of batchCases) {
      if (valid) continue;
      const response = await push(h, [], { rawBody: JSON.stringify(body) });
      assertError(response, 422, 'validation_failed');
      assert.equal((await state(h)).pullCursorHead, 0, name);
    }
  });

  it('prevalidates a whole batch before mutating any note', async t => {
    const h = await localServer(t);
    assertError(await push(h, [note(), note({ visibility: 'public' })]), 422, 'validation_failed');
    assert.equal((await state(h)).pullCursorHead, 0);
  });

  it('preflights cross-owner reports before applying any batch item', async t => {
    const h = await localServer(t);
    const foreign = note({ target: { ...target(), reportId: fixtures.reports.other.reportId } });
    assertError(await push(h, [note(), foreign]), 404, 'not_found');
    assert.equal((await state(h)).pullCursorHead, 0);
  });

  it('serializes concurrent replay checks so only one identical packet writes', async t => {
    const h = await localServer(t), request = packet(h, [note()]);
    const results = await Promise.all([http(h, request), http(h, request)]);
    assert.deepEqual(results.map(result => result.status).sort(), [200, 409]);
    assertError(results.find(result => result.status === 409), 409, 'replay_detected');
    assert.equal((await state(h)).pullCursorHead, 1);
  });

  it('serializes concurrent idempotency conflicts so only one body writes', async t => {
    const h = await localServer(t), event = note(), key = fresh('race-key');
    const results = await Promise.all([
      push(h, [event], { idempotencyKey: key }),
      push(h, [{ ...event, noteMarkdown: 'different racing content' }], { idempotencyKey: key }),
    ]);
    assert.deepEqual(results.map(result => result.status).sort(), [200, 409]);
    assertError(results.find(result => result.status === 409), 409, 'idempotency_conflict');
    assert.equal((await state(h)).pullCursorHead, 1);
  });

  it('reset clears note/nonce/idempotency state and invalidates previously issued cursors', async t => {
    const h = await localServer(t);
    assertResult(await push(h, [note()]));
    const checkpoint = (await pull(h)).body.nextCursor;
    const reset = await http(h, { method: 'POST', path: '/mock/reset', headers: { 'X-Mock-Reset': '1' } });
    assert.equal(reset.status, 200);
    assert.equal(reset.body.status, 'ok');
    const summary = await state(h);
    assert.equal(summary.pullCursorHead, 0);
    for (const count of Object.values(summary.counts)) assert.equal(count, 0);
    assertError(await pull(h, `/notes/export?since_cursor=${encodeURIComponent(checkpoint)}`), 410, 'cursor_expired');
  });

  it('rejects malformed JSON and invalid UTF-8 after valid HMAC without echoing the payload', async t => {
    const h = await localServer(t);
    for (const rawBody of [Buffer.from('{"private":"TEST_ONLY_BODY_MARKER"'), Buffer.from([0xff, 0xfe])]) {
      const response = await push(h, [], { rawBody });
      assertError(response, 400, 'invalid_request');
      assert.equal(response.raw.includes('TEST_ONLY_BODY_MARKER'), false);
      assert.equal(response.raw.includes(integration.secret), false);
      assert.equal(response.raw.includes('stack'), false);
    }
  });

  it('rejects an incorrect batch content-type with a safe 400', async t => {
    const h = await localServer(t), request = packet(h, [note()]);
    request.headers['Content-Type'] = 'text/plain';
    assertError(await http(h, request), 400, 'invalid_request');
  });

  it('maps an unexpected local storage/clock failure to a sanitized 503', async t => {
    const marker = 'TEST_ONLY_INTERNAL_ERROR_MARKER';
    const h = await localServer(t, { nowSeconds: () => { throw new Error(marker); } });
    const response = await push(h, [note({ noteMarkdown: marker })]);
    assertError(response, 503, 'storage_unavailable');
    for (const forbidden of [marker, integration.secret, 'stack', 'Error:'])
      assert.equal(response.raw.includes(forbidden), false);
  });

  it('user PUT caches identical raw bytes and rejects reserialized bytes under the same key', async t => {
    const h = await localServer(t), event = note(), key = fresh('user-retry');
    const first = await put(h, event, { idempotencyKey: key });
    assertResult(first);
    const retry = await put(h, event, { idempotencyKey: key });
    assert.deepEqual(retry.body, first.body);
    assertError(await put(h, event, { idempotencyKey: key, rawBody: JSON.stringify(event, null, 2) }),
      409, 'idempotency_conflict');
    assert.equal((await state(h)).pullCursorHead, 1);
  });

  it('list pagination hides tombstones by default and binds cursors to owner and filters', async t => {
    const h = await localServer(t), first = note(), second = note(), deleted = note();
    for (const event of [first, second, deleted]) assertResult(await put(h, event));
    assertResult(await remove(h, deleted.externalNoteId, 2), 'deleted');
    const page = await userRequest(h, { path: `${ITEMS}?limit=1&sourceApp=notes-app` });
    assert.equal(page.status, 200);
    assert.equal(page.body.items[0].externalNoteId, first.externalNoteId);
    assert.equal(page.body.hasMore, true);
    const cursor = encodeURIComponent(page.body.nextCursor);
    const next = await userRequest(h, { path: `${ITEMS}?sourceApp=notes-app&cursor=${cursor}&limit=1` });
    assert.equal(next.status, 200);
    assert.equal(next.body.items[0].externalNoteId, second.externalNoteId);
    assert.equal(next.body.hasMore, false);
    assert.equal(next.body.nextCursor, null);
    assertError(await userRequest(h, { path: `${ITEMS}?sourceApp=notes-app&cursor=${cursor}`, pat: 'otherResearcher' }),
      400, 'invalid_request');
    assertError(await userRequest(h, { path: `${ITEMS}?includeTombstones=true&sourceApp=notes-app&cursor=${cursor}` }),
      400, 'invalid_request');
    const all = await userRequest(h, { path: `${ITEMS}?includeTombstones=true` });
    assert.equal(all.status, 200);
    assert.equal(all.body.items.length, 3);
    assert.equal(all.body.items.at(-1).operation, 'delete');
  });

  it('keeps diagnostic state free of note/highlight/selector plaintext', async t => {
    const h = await localServer(t);
    const event = note({ target: target('external'), highlightText: 'PRIVATE_HIGHLIGHT_MARKER',
      noteMarkdown: 'PRIVATE_MARKDOWN_MARKER' });
    assertResult(await put(h, event));
    const response = await http(h, { path: '/mock/state' });
    assert.equal(response.status, 200);
    for (const value of [event.highlightText, event.noteMarkdown, event.target.url, event.target.selectors[0].exact])
      assert.equal(response.raw.includes(value), false);
  });

  it('allows rate-limit recovery after the next minute with the deterministic clock', async t => {
    const h = await localServer(t, { rateLimitPerMinute: 3 });
    for (let i = 0; i < 3; i++) assert.equal((await userRequest(h)).status, 200);
    assertError(await userRequest(h), 429, 'rate_limited');
    h.clock.now += 60;
    assert.equal((await userRequest(h)).status, 200);
  });

  it('programmatic start helper also starts and cleanly closes on 127.0.0.1:0', async t => {
    const server = await startMockNotesServer({ host: '127.0.0.1', port: 0, nowSeconds: NOW });
    t.after(() => closeServer(server));
    assert.equal(server.address().address, '127.0.0.1');
    const health = await http({ port: server.address().port });
    assert.equal(health.status, 200);
    assert.equal(health.body.status, 'ok');
  });
});


describe('Group E — independent security audit regressions', () => {
  it('contains exactly seven delivery files and only built-in or in-directory imports', () => {
    const expected = ['README.md', 'hmac_signer.mjs', 'hmac_signer.py', 'mock_server.mjs',
      'note-event.schema.json', 'notes.openapi.yaml', 'test_notes_contract.mjs'];
    assert.deepEqual(readdirSync(here('.')).filter(name => name !== '__pycache__' && !name.endsWith('.pyc')).sort(), expected.sort());
    for (const file of expected.filter(name => name.endsWith('.mjs'))) {
      const code = readFileSync(here(file), 'utf8');
      for (const match of code.matchAll(/\bfrom\s+['"]([^'"]+)['"]/g)) {
        assert.ok(isBuiltin(match[1]) || (match[1].startsWith('./') && expected.includes(match[1].slice(2))), match[1]);
      }
    }
    const code = 'import ast,sys; tree=ast.parse(open(sys.argv[1]).read()); names=[a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n,ast.Import) for a in n.names]; names += [n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n,ast.ImportFrom)]; assert all(n in sys.stdlib_module_names for n in names), names';
    execFileSync('python3', ['-I', '-S', '-B', '-c', code, here('hmac_signer.py')], { timeout: 10000 });
  });

  it('rejects malformed timestamps and Unicode identically in Python and Node APIs', () => {
    const base = { integrationId: integration.integrationId, timestamp: String(NOW), nonce: generateNonce(),
      method: 'POST', pathAndQuery: BATCH, idempotencyKey: 'audit-signer', rawBody: '研究📝' };
    const cases = [true, false, null, 1.5, -1, '1.0', '1e3', 'NaN', '300\n', '0'.repeat(17), '9007199254740992']
      .map(timestamp => ({ ...base, timestamp }));
    for (const key of ['integrationId', 'nonce', 'method', 'pathAndQuery', 'idempotencyKey', 'rawBody']) {
      cases.push({ ...base, [key]: `${base[key]}\ud800` });
    }
    for (const fields of cases) assert.throws(() => sign(integration.secret, fields));
    const python = String.raw`
import json,runpy,sys
m=runpy.run_path(sys.argv[1])
for fields in json.load(sys.stdin):
    fields={dict(integrationId='integration_id',pathAndQuery='path_and_query',idempotencyKey='idempotency_key',rawBody='raw_body').get(k,k):v for k,v in fields.items()}
    try:
        m['sign']('wb_test_audit_secret', **fields)
    except (ValueError,TypeError):
        continue
    raise AssertionError('Accepted malformed fields')
`;
    execFileSync('python3', ['-I', '-S', '-B', '-c', python, here('hmac_signer.py')],
      { input: JSON.stringify(cases), timeout: 10000 });
    for (const delta of [-300, 300]) assert.equal(verifyRequest(sign(integration.secret, base), integration.secret, base,
      { nowSeconds: NOW + delta }), true);
  });

  it('does not allocate nonces for invalid signatures, malformed timestamps, or expired signed packets', async t => {
    const h = await localServer(t);
    for (let i = 0; i < 8; i++) {
      const packetData = packet(h, [note()]);
      packetData.headers['X-Signature-256'] = `sha256=${'0'.repeat(64)}`;
      assertError(await http(h, packetData), 401, 'invalid_signature');
    }
    for (const timestamp of ['true', '1.5', 'NaN', '9007199254740992']) {
      const data = packet(h, [note()]);
      data.headers['X-Timestamp'] = timestamp;
      assertError(await http(h, data), 401, 'invalid_signature');
    }
    assertError(await push(h, [note()], { timestamp: String(NOW - 301) }), 401, 'timestamp_out_of_window');
    assert.equal((await state(h)).counts.nonces, 0);
    const valid = packet(h, [note()], { timestamp: String(NOW + 300) });
    assertResult(await http(h, valid));
    h.clock.now += 600;
    assertError(await http(h, valid), 409, 'replay_detected');
  });

  for (const header of ['X-Integration-Id', 'X-Timestamp', 'X-Nonce', 'X-Signature-256', 'Idempotency-Key',
    'Authorization', 'Cookie', 'X-CSRF-Token', 'Origin', 'X-Note-Version', 'Content-Type']) {
    it(`rejects duplicate raw security header: ${header}`, async t => {
      const h = await localServer(t), data = packet(h, [note()]);
      const entries = Object.entries(data.headers).filter(([key]) => key.toLowerCase() !== header.toLowerCase()).flat();
      entries.push(header, 'audit-test', header.toLowerCase(), 'audit-test');
      assertError(await http(h, { ...data, headers: entries }), 400, 'invalid_request');
      assert.equal((await state(h)).counts.nonces, 0);
    });
  }

  for (const transport of ['PUT', 'batch']) it(`${transport}: rejects chunked overflow and survives a later request`, async t => {
    const h = await localServer(t);
    const size = transport === 'batch' ? 1048576 : 131072;
    const method = transport === 'batch' ? 'POST' : 'PUT';
    const path = transport === 'batch' ? BATCH : itemPath('chunked');
    const response = await new Promise((resolve, reject) => {
      const req = request({ hostname: '127.0.0.1', port: h.port, method, path, agent: false,
        headers: { 'Transfer-Encoding': 'chunked', Connection: 'close' } }, res => {
        const chunks = [];
        res.on('data', chunk => chunks.push(chunk)); res.on('error', reject);
        res.on('end', () => resolve({ status: res.statusCode, headers: res.headers,
          body: JSON.parse(Buffer.concat(chunks).toString('utf8')) }));
      });
      req.on('error', reject);
      req.setTimeout(4000, () => req.destroy(new Error('chunked timeout')));
      for (let written = 0; written <= size; written += 16384) req.write(Buffer.alloc(16384, 32));
      req.end();
    });
    assertError(response, 413, 'payload_too_large');
    assertWireContract(method, path, response);
    assert.equal((await http(h)).status, 200);
    assertResult(await put(h, note()));
  });

  it('rejects undeclared/repeated query parameters and foreign project/report list filters', async t => {
    const h = await localServer(t);
    for (const path of [`${ITEMS}?unknown=1`, `${ITEMS}?limit=1&limit=2`, '/healthz?unknown=1']) {
      assertError(await userRequest(h, { path }), 400, 'invalid_request');
    }
    for (const [key, value] of [['projectId', fixtures.users.otherResearcher.projectId], ['reportId', fixtures.reports.other.reportId]]) {
      assertError(await userRequest(h, { path: `${ITEMS}?${key}=${value}` }), 404, 'not_found');
    }
  });

  it('isolates exports and checkpoints by integration, binding, and source namespace', async t => {
    const local = createDefaultFixtures();
    const second = { integrationId: 'int_audit_second', sourceApp: 'other-app',
      secret: 'wb_test_second_integration_secret', enabled: true };
    local.integrations.second = second;
    local.bindings.push({ integrationId: second.integrationId, ownerUserId: local.users.otherResearcher.userId,
      provider: 'other-app', externalUserId: 'other-test-user' });
    const h = await localServer(t, { fixtures: local });
    const own = note(), erased = note(), foreign = note({ sourceApp: 'other-app',
      projectId: local.users.otherResearcher.projectId, target: target('daily') });
    assertResult(await put(h, own)); assertResult(await put(h, erased));
    assertResult(await remove(h, erased.externalNoteId, 2), 'deleted');
    assertResult(await put(h, foreign, { pat: 'otherResearcher' }));
    const first = await pull(h);
    assert.deepEqual(first.body.events.map(e => e.externalNoteId), [own.externalNoteId, erased.externalNoteId]);
    const secondPull = path => http(h, packet(h, [], { method: 'GET', path: ownerPath(path, local.users.otherResearcher.userId),
      integrationId: second.integrationId, secret: second.secret }));
    const other = await secondPull('/notes/export');
    assert.deepEqual(other.body.events.map(e => e.externalNoteId), [foreign.externalNoteId]);
    assertError(await secondPull(`/notes/export?since_cursor=${encodeURIComponent(first.body.nextCursor)}`), 410, 'cursor_expired');
    assertError(await pull(h, `/notes/export?since_cursor=${encodeURIComponent(other.body.nextCursor)}`), 410, 'cursor_expired');
    assertError(await pull(h, `/notes/export?since_cursor=${encodeURIComponent(first.body.nextCursor + 'x')}`), 410, 'cursor_expired');
  });

  it('rejects sub-millisecond reversed chronology, unsafe identity/offsets and empty URL credentials', async t => {
    const h = await localServer(t);
    const events = [
      note({ createdAt: '2026-12-01T10:00:00.0002Z', updatedAt: '2026-12-01T10:00:00.0001Z' }),
      { ...deletion('fraction-delete'), createdAt: '2026-12-01T09:00:00.0002Z', deletedAt: '2026-12-01T09:00:00.0001Z' },
      note({ target: { ...target('external'), url: 'https://@example.test/' } }),
      note({ target: { ...target('external'), selectors: [{ type: 'TextPositionSelector', start: 0, end: 9007199254740992 }] } }),
      note({ createdAt: '2026-02-30T09:00:00Z' }),
      note({ target: { ...target('external'), canonicalArxivId: '2610.35868v2' } }),
    ];
    for (const event of events) assertError(await push(h, [event]), 422, 'validation_failed');
    for (const identity of [{ kind: 'github_id', value: 9007199254740992 },
      { kind: 'external_binding', provider: 'notes-app\n', external_user_id: 'ext-user-10001' }]) {
      assert.equal(validateIdentity(identity).valid, false);
      assert.equal(conforms(identity, schema.$defs.Identity, schema), false);
      assertError(await push(h, [note()], { identity }), 422, 'validation_failed');
    }
    assert.equal((await state(h)).pullCursorHead, 0);
  });

  it('conflicts on equal-version operation changes and preserves minimal tombstones', async t => {
    const h = await localServer(t), event = note({ version: 3 });
    assertResult(await put(h, event));
    assertError(await remove(h, event.externalNoteId, 3), 409, 'version_conflict');
    assertResult(await remove(h, event.externalNoteId, 2), 'ignored_stale');
    const deleted = deletion(event.externalNoteId, 4);
    assertResult(await push(h, [deleted]), 'deleted');
    assertResult(await push(h, [deleted]), 'duplicate');
    assert.equal(assertResult(await push(h, [{ ...deleted, deletedAt: '2026-12-01T11:00:00Z' }]), 'version_conflict').errorCode, 'version_conflict');
    h.clock.now++;
    assertResult(await remove(h, event.externalNoteId, 4), 'duplicate');
    const exported = await pull(h);
    assert.deepEqual(exported.body.events, [deleted]);
  });

  it('keeps deleted-source barriers on target changes and allows viewer session delete only', async t => {
    const h = await localServer(t), id = fresh('source-barrier');
    assertResult(await push(h, [{ ...deletion(id), target: { ...target(), reportId: fixtures.reports.deleted.reportId } }]), 'deleted');
    assertError(await put(h, note({ externalNoteId: id, version: 3, target: target('daily') })), 410, 'source_deleted');
    const viewer = { pat: null, headers: sessionHeaders(h, 'viewer') };
    const event = note({ projectId: fixtures.users.viewer.projectId, target: target('daily') });
    assertError(await put(h, event, viewer), 403, 'forbidden');
    assert.equal((await userRequest(h, viewer)).status, 200);
    assertResult(await remove(h, event.externalNoteId, 2, viewer), 'deleted');
  });
});


describe('Group F — final contract edge cases', () => {
  it('returns stale/equal-version results before lifecycle checks on non-mutating events', async t => {
    const h = await localServer(t), id = fresh('deleted-source-order');
    const tombstone = { ...deletion(id, 3), target: { ...target(), reportId: fixtures.reports.deleted.reportId } };
    assertResult(await push(h, [tombstone]), 'deleted');
    const event = note({ externalNoteId: id, version: 2, target: tombstone.target });
    assertResult(await put(h, event), 'ignored_stale');
    assertError(await put(h, { ...event, version: 3 }), 409, 'version_conflict');
    assertError(await put(h, { ...event, version: 4 }), 410, 'source_deleted');
    const archived = note({ version: 3, target: { ...target(), reportId: fixtures.reports.archived.reportId }, highlightText: '' });
    assertResult(await put(h, archived));
    assertResult(await put(h, { ...archived, version: 2, highlightText: 'stale quote' }), 'ignored_stale');
    assertError(await put(h, { ...archived, version: 4, highlightText: 'new quote' }), 410, 'report_archived');
  });

  it('rejects malformed media types and newline-bearing numeric queries', async t => {
    const h = await localServer(t), event = note();
    for (const type of ['application/json; charset="utf-8', 'application/json; charset=utf-8"']) {
      assertError(await put(h, event, { headers: { 'Content-Type': type } }), 400, 'invalid_request');
    }
    assertResult(await put(h, event, { headers: { 'Content-Type': 'application/json; charset="utf-8"' } }));
    assertError(await userRequest(h, { path: `${ITEMS}?limit=1%0A` }), 422, 'validation_failed');
    assertError(await pull(h, '/notes/export?limit=1%0A'), 422, 'validation_failed');
  });

  it('keeps README endpoints, query names, errors, and test-only credentials aligned', () => {
    const readme = readFileSync(here('README.md'), 'utf8');
    for (const [path, methods] of Object.entries(openapi.paths)) {
      assert.ok(readme.includes(path), path);
      for (const op of Object.values(methods)) {
        for (const name of op['x-query-parameters'] ?? []) assert.ok(readme.includes(name), name);
      }
    }
    for (const code of Object.values(ERROR_CODES).flat()) assert.ok(readme.includes(code), code);
    for (const value of Object.values(fixtures.integrations)) assert.ok(readme.includes(value.secret));
    for (const value of Object.values(fixtures.pats)) assert.ok(readme.includes(value.token));
    assert.match(readme, /仅限本地 Mock 测试，严禁用于生产/);
    assert.equal(readme.includes('PullSyncBearer: []'), false);
  });
});

describe('Report target normalization and retained provenance', () => {
  for (const [index, vector] of REPORT_TARGET_VECTORS.entries()) it(`structural location vector ${index + 1}`, async t => {
    const h = await localServer(t);
    const event = note({ target: { reportId: fixtures.reports.online.reportId, ...vector.input } });
    assertResult(await put(h, event));
    const stored = await get(h, event.externalNoteId);
    assert.deepEqual(stored.body.target, { reportId: fixtures.reports.online.reportId, ...vector.expected });
    assertResult(await push(h, [{ ...event, target: stored.body.target }]), 'duplicate');
    const tombstone = { ...deletion(event.externalNoteId, 2), target: event.target };
    assertResult(await push(h, [tombstone]), 'deleted');
    assertResult(await push(h, [{ ...tombstone, target: stored.body.target }]), 'duplicate');
    assertResult(await push(h, [{ ...event, version: 3 }]), 'source_deleted');
  });
  for (const operation of ['upsert', 'delete']) it(`normalizes context before ${operation} semantic comparison and preserves raw-byte idempotency`, async t => {
    const h = await localServer(t);
    const anchor = 'wb-sel:v1?ptr=%2Fsections%2F0%2Fparagraphs%2F0&s=0&e=1';
    const event = operation === 'upsert' ? note() : deletion(fresh('normalized-delete'), 2);
    event.target = { ...target(), sectionId: '/sections/0', anchor: `${anchor}&pre=REPORT%20SECRET` };
    const key = fresh('normalization-receipt');
    assertResult(await push(h, [event], { idempotencyKey: key }), operation === 'upsert' ? 'applied' : 'deleted');
    const retry = { ...event, target: { ...event.target, anchor: `${anchor}&pre=DIFFERENT%20CONTEXT` } };
    assertResult(await push(h, [retry]), 'duplicate');
    assertError(await push(h, [retry], { idempotencyKey: key }), 409, 'idempotency_conflict');
    const changed = operation === 'upsert' ? { ...retry, noteMarkdown: 'Actually changed' }
      : { ...retry, target: { ...retry.target, anchor: `${anchor.replace('e=1', 'e=2')}&pre=discarded` } };
    assertResult(await push(h, [changed]), 'version_conflict');
    if (operation === 'delete') {
      assertError(await get(h, event.externalNoteId), 404, 'not_found');
      assertResult(await push(h, [note({ externalNoteId: event.externalNoteId, version: 3 })]), 'source_deleted');
      assertError(await put(h, note({ externalNoteId: event.externalNoteId, version: 4, target: target('daily') })), 410, 'source_deleted');
    }
  });
  for (const kind of ['daily', 'external']) it(`rejects active report-to-${kind} retargeting with version_conflict`, async t => {
    const h = await localServer(t), event = note();
    assertResult(await put(h, event));
    const retarget = { ...event, version: 2, target: target(kind) };
    assertError(await put(h, retarget), 409, 'version_conflict');
    assertResult(await push(h, [retarget]), 'version_conflict');
    assertStored(await get(h, event.externalNoteId), event);
    assertResult(await put(h, note({ target: target(kind) })));
  });
});

describe('Group G — audit #99 regressions (H1/H2, M1–M6/M9, L1/L4)', () => {
  for (const sameBatch of [false, true]) it(`H1: secondary delete cannot erase permanent block (${sameBatch ? 'one batch' : 'separate batches'})`, async t => {
    const h = await localServer(t), id = fresh('permanent-block');
    const events = [
      { ...deletion(id, 1), target: { ...target(), reportId: fixtures.reports.deleted.reportId } },
      note({ externalNoteId: id, version: 2, target: target('daily') }),
      { ...deletion(id, 3), target: target() },
      note({ externalNoteId: id, version: 4, target: target('daily') }),
    ];
    const expected = ['deleted', 'source_deleted', 'deleted', 'source_deleted'];
    if (sameBatch) {
      const response = await push(h, events);
      expected.forEach((status, i) => assertResult(response, status, i));
    } else {
      for (const [i, event] of events.entries()) assertResult(await push(h, [event]), expected[i]);
    }
    assertError(await put(h, { ...events[3], version: 5 }), 410, 'source_deleted');
    assertResult(await remove(h, id, 6), 'deleted');
    assertError(await put(h, { ...events[3], version: 7, target: target() }), 410, 'source_deleted');
    const exported = await pull(h);
    assert.ok(exported.body.events.every(e => e.operation === 'delete' && validateNoteEvent(e).valid));
    assert.equal((await state(h)).counts.activeNotes, 0);
  });

  for (const transport of ['PUT', 'batch']) it(`H1: rejected ${transport} upsert latches a deleted source even without an existing note`, async t => {
    const h = await localServer(t);
    const event = note({ target: { ...target(), reportId: fixtures.reports.deleted.reportId } });
    if (transport === 'PUT') assertError(await put(h, event), 410, 'source_deleted');
    else assertResult(await push(h, [event]), 'source_deleted');
    assertError(await get(h, event.externalNoteId), 404, 'not_found');
    assert.equal((await userRequest(h)).body.items.length, 0);
    assertResult(await push(h, [{ ...deletion(event.externalNoteId, 2), target: target() }]), 'deleted');
    assertResult(await push(h, [{ ...event, version: 3, target: target('daily') }]), 'source_deleted');
    assertError(await put(h, { ...event, version: 4, target: target() }), 410, 'source_deleted');
  });

  it('H2: same integration and external ID remain isolated by owner, including tombstones and cursors', async t => {
    const local = createDefaultFixtures(), ownerB = local.users.otherResearcher.userId;
    local.bindings.push({ integrationId: integration.integrationId, ownerUserId: ownerB, enabled: true });
    const h = await localServer(t, { fixtures: local });
    const a = note({ externalNoteId: 'shared-external-id', target: target('daily'), noteMarkdown: 'owner A private' });
    const b = { ...a, projectId: local.users.otherResearcher.projectId, noteMarkdown: 'owner B private' };
    const identityB = { kind: 'workbench_user_id', value: ownerB };
    assertResult(await push(h, [a]));
    assertResult(await push(h, [b], { identity: identityB }));
    const firstA = await pull(h), firstB = await pull(h, ownerPath('/notes/export', ownerB));
    assert.deepEqual(firstA.body.identity, identityA); assert.deepEqual(firstB.body.identity, identityB);
    assert.deepEqual(firstA.body.events, [a]); assert.deepEqual(firstB.body.events, [b]);
    const [encoded, mac] = firstA.body.nextCursor.split('.');
    assert.equal(Buffer.from(mac, 'base64url').length, 32);
    const payload = JSON.parse(Buffer.from(encoded, 'base64url'));
    assert.deepEqual(payload, { v: 1, integrationId: integration.integrationId, ownerUserId: identityA.value,
      epoch: 0, offset: 1, issuedAt: NOW, expiresAt: NOW + 86400 });
    assertError(await pull(h, ownerPath(`/notes/export?since_cursor=${firstA.body.nextCursor}`, ownerB)), 410, 'cursor_expired');
    assertError(await pull(h, `/notes/export?since_cursor=${firstB.body.nextCursor}`), 410, 'cursor_expired');
    const signedForA = packet(h, [], { method: 'GET', path: ownerPath('/notes/export') });
    assertError(await http(h, { ...signedForA, path: ownerPath('/notes/export', ownerB) }), 401, 'invalid_signature');
    const tombstone = deletion(a.externalNoteId, 2);
    assertResult(await push(h, [tombstone]), 'deleted');
    assert.deepEqual((await pull(h)).body.events, [tombstone]);
    assert.deepEqual((await pull(h, ownerPath('/notes/export', ownerB))).body.events, [b]);
    assert.deepEqual((await pull(h, `/notes/export?since_cursor=${firstA.body.nextCursor}`)).body.events, [tombstone]);
    assertResult(await push(h, [{ ...tombstone, version: 3 }], { identity: identityB }), 'deleted');
    const lastB = await pull(h, ownerPath('/notes/export', ownerB));
    assert.deepEqual(lastB.body.events, [{ ...tombstone, version: 3 }]);
    assert.ok(lastB.body.events.every(e => conforms(e, schema, schema) && validateNoteEvent(e).valid));
    assert.deepEqual((await pull(h)).body.events, [tombstone]);
  });

  it('H2: requires a valid, enabled binding and active single owner for export', async t => {
    const local = createDefaultFixtures();
    local.bindings.push({ integrationId: integration.integrationId, ownerUserId: local.users.otherResearcher.userId, enabled: false });
    const h = await localServer(t, { fixtures: local });
    const cases = [
      ['/notes/export', 400, 'invalid_request'],
      ['/notes/export?owner_user_id=', 422, 'validation_failed'],
      [ownerPath('/notes/export', 'not-a-uuid'), 422, 'validation_failed'],
      [ownerPath('/notes/export', local.users.unboundUser.userId), 400, 'identity_unbound'],
      [ownerPath('/notes/export', local.users.otherResearcher.userId), 400, 'identity_unbound'],
      [ownerPath('/notes/export', local.users.disabledUser.userId), 403, 'forbidden'],
      [ownerPath(ownerPath('/notes/export')), 400, 'invalid_request'],
    ];
    for (const [path, status, code] of cases) assertError(await http(h, packet(h, [], { method: 'GET', path })), status, code);
  });

  it('M1: 429 never grows nonce storage, and replay still takes precedence over rate limiting', async t => {
    const h = await localServer(t, { rateLimitPerMinute: 1 });
    const first = packet(h, [note()]);
    assertResult(await http(h, first));
    for (let i = 0; i < 8; i++) assertError(await push(h, [note()]), 429, 'rate_limited');
    assert.equal((await state(h)).counts.nonces, 1);
    assertError(await http(h, first), 409, 'replay_detected');
    h.clock.now += 60;
    assert.equal((await state(h)).counts.rateBuckets, 0);
    assertResult(await push(h, [note()]));
    assert.equal((await state(h)).counts.nonces, 2);
  });

  it('M1: nonce capacity fails closed without evicting unexpired replay protection', async t => {
    const h = await localServer(t, { maxNonces: 2 });
    const first = packet(h, [note()], { timestamp: String(NOW + 300) });
    assertResult(await http(h, first)); assertResult(await push(h, [note()]));
    assertError(await push(h, [note()]), 503, 'storage_unavailable');
    assert.equal((await state(h)).counts.nonces, 2);
    assertError(await http(h, first), 409, 'replay_detected');
    h.clock.now += 600;
    assertError(await http(h, first), 409, 'replay_detected');
    assertError(await push(h, [note()]), 503, 'storage_unavailable');
    h.clock.now++;
    assertResult(await push(h, [note()]));
    assert.equal((await state(h)).counts.nonces, 1);
    assertError(await http(h, first), 401, 'timestamp_out_of_window');
  });

  it('M1: receipt capacity evicts the oldest, and expired receipts and idle rate keys are pruned', async t => {
    const h = await localServer(t, { maxReceipts: 2, receiptTtlSeconds: 60 });
    const events = [note(), note(), note()];
    for (let i = 0; i < events.length; i++) {
      assertResult(await put(h, events[i], { idempotencyKey: `bounded-${i}` }));
      assert.ok((await state(h)).counts.idempotencyKeys <= 2);
    }
    assertError(await put(h, { ...events[2], version: 2 }, { idempotencyKey: 'bounded-2' }), 409, 'idempotency_conflict');
    assertResult(await put(h, { ...events[0], version: 2 }, { idempotencyKey: 'bounded-0' }));
    h.clock.now += 60;
    const summary = await state(h);
    assert.equal(summary.counts.idempotencyKeys, 0); assert.equal(summary.counts.rateBuckets, 0);
    assertResult(await put(h, { ...events[2], version: 2 }, { idempotencyKey: 'bounded-2' }));
  });

  it('M1: stateless cursors reject tampering, expire after the inclusive deadline, and fail after reset', async t => {
    const h = await localServer(t);
    assertResult(await push(h, [note()]));
    const first = await pull(h), token = first.body.nextCursor;
    const [encoded, mac] = token.split('.'), payload = JSON.parse(Buffer.from(encoded, 'base64url'));
    for (const patch of [{ v: 2 }, { epoch: 5 }, { offset: -1 }, { offset: 999 }, { expiresAt: NOW + 999999 }, { ownerUserId: fixtures.users.viewer.userId }]) {
      const forged = `${Buffer.from(JSON.stringify({ ...payload, ...patch })).toString('base64url')}.${mac}`;
      assertError(await pull(h, `/notes/export?since_cursor=${forged}`), 410, 'cursor_expired');
    }
    assertError(await pull(h, `/notes/export?since_cursor=${encoded}.${mac[0] === 'A' ? 'B' : 'A'}${mac.slice(1)}`), 410, 'cursor_expired');
    for (let i = 0; i < 10; i++) assert.equal((await pull(h)).body.nextCursor, token);
    h.clock.now += 86400;
    assert.equal((await pull(h, `/notes/export?since_cursor=${token}`)).status, 200);
    h.clock.now++;
    assertError(await pull(h, `/notes/export?since_cursor=${token}`), 410, 'cursor_expired');
    const freshCursor = (await pull(h)).body.nextCursor;
    assert.equal((await http(h, { method: 'POST', path: '/mock/reset', headers: { 'X-Mock-Reset': '1' } })).status, 200);
    assertError(await pull(h, `/notes/export?since_cursor=${freshCursor}`), 410, 'cursor_expired');
    assert.equal(JSON.parse(Buffer.from((await pull(h)).body.nextCursor.split('.')[0], 'base64url')).epoch, 1);
    assert.equal(readFileSync(here('mock_server.mjs'), 'utf8').includes('issuedCursors'), false);
  });

  it('M2/M3: parser decodes escapes and surrogate pairs and records exact numeric JSON Pointers', () => {
    const wire = String.raw`{"schemaVersion":1,"identity":{"value":10001},"events":[{"version":1.0000000000000001,"target":{"selectors":[{"start":0,"end":5}]}}],"a/b~":{"\uD83D\uDCDD":1e2},"__proto__":{"x":2},"escaped":"\"\\\/\b\f\n\r\t"}`;
    const parsed = parseStrictJson(wire);
    assert.deepEqual([...parsed.numberTokens], [['/schemaVersion', '1'], ['/identity/value', '10001'],
      ['/events/0/version', '1.0000000000000001'], ['/events/0/target/selectors/0/start', '0'],
      ['/events/0/target/selectors/0/end', '5'], ['/a~1b~0/📝', '1e2'], ['/__proto__/x', '2']]);
    assert.deepEqual(parsed.value, JSON.parse(wire));
    assert.equal(Object.getPrototypeOf(parsed.value), Object.prototype);
    assert.equal(parsed.value['a/b~']['📝'], 100);
    assert.doesNotThrow(() => parseStrictJson('['.repeat(32) + '0' + ']'.repeat(32)));
    assert.throws(() => parseStrictJson('['.repeat(33) + '0' + ']'.repeat(33)), e => e.code === 'invalid_request');
  });

  it('M2: raw HTTP rejects decoded duplicate keys at every depth and excessive nesting', async t => {
    const h = await localServer(t), event = note();
    const batch = JSON.stringify(envelope([event]));
    for (const rawBody of [
      batch.replace('"schemaVersion":1', '"schemaVersion":999,"schemaVersion":1'),
      batch.replace('"identity":{', '"identity":{"kind":"github_id",'),
      batch.replace('"version":1', '"version":999,"version":1'),
      batch.replace('"version":1', String.raw`"version":999,"vers\u0069on":1`),
      batch.replace('"target":{', '"target":{"anchor":"duplicate",'),
      '{"📝":0,"\\uD83D\\uDCDD":1}',
      '['.repeat(33) + '0' + ']'.repeat(33),
      '{"x":{"x":{"value":1,"val\\u0075e":2}}}',
    ]) assertError(await push(h, [], { rawBody }), 400, 'invalid_request');
    for (const key of ['"version"', String.raw`"vers\u0069on"`]) {
      const rawBody = JSON.stringify(event).replace('"version":1', `"version":999,${key}:1`);
      assertError(await put(h, event, { rawBody }), 400, 'invalid_request');
    }
    assert.equal((await state(h)).counts.activeNotes, 0);
  });

  it('M2: raw HTTP enforces RFC 8259 grammar and accepts legal escaped strings', async t => {
    const h = await localServer(t);
    for (const rawBody of ['{"x":1,}', '[1,]', '{x:1}', '{"x":01}', '{"x":+1}', '{"x":.1}', '{"x":1.}',
      '{"x":1e}', '{"x":NaN}', '{"x":Infinity}', '{"x":"\\q"}', '{"x":"\\uXYZ0"}', '{"x":"\n"}', '{}{}', '\u00a0{}']) {
      assertError(await push(h, [], { rawBody }), 400, 'invalid_request');
    }
    const event = note({ noteMarkdown: '📝\nquoted " text \\ slash / tab\t' });
    const rawBody = JSON.stringify(envelope([event])).replace('📝', String.raw`\uD83D\uDCDD`);
    assertResult(await push(h, [], { rawBody }));
    assertStored(await get(h, event.externalNoteId), event);
  });

  for (const transport of ['PUT', 'batch']) it(`M3: ${transport} validates raw version and selector integer tokens before rounding`, async t => {
    const h = await localServer(t);
    const event = note({ target: { ...target('external'), selectors: [{ type: 'TextPositionSelector', start: 0, end: 5 }] } });
    const base = JSON.stringify(transport === 'PUT' ? event : envelope([event]));
    const cases = [
      ...['1.0000000000000001', '1.0', '1e2', '1e0', '-1', '-0', '0', '9007199254740992'].map(value => ['"version":1', `"version":${value}`]),
      ['"start":0', '"start":0.0000000000000001'], ['"start":0', '"start":0.0'],
      ['"end":5', '"end":5.0000000000000001'], ['"end":5', '"end":5e0'],
    ];
    for (const [from, to] of cases) {
      const rawBody = base.replace(from, to);
      assertError(transport === 'PUT' ? await put(h, event, { rawBody }) : await push(h, [], { rawBody }), 422, 'validation_failed');
    }
    const rawBody = base.replace('"version":1', String.raw`"vers\u0069on":1.0000000000000001`);
    assertError(transport === 'PUT' ? await put(h, event, { rawBody }) : await push(h, [], { rawBody }), 422, 'validation_failed');
    const valid = { ...event, version: Number.MAX_SAFE_INTEGER };
    assertResult(transport === 'PUT' ? await put(h, valid) : await push(h, [valid]));
  });

  it('M3: batch schemaVersion and github_id value use raw wire integers', async t => {
    const h = await localServer(t), event = note();
    const base = JSON.stringify(envelope([event], { kind: 'github_id', value: 10001 }));
    for (const [from, to] of [
      ['"schemaVersion":1', '"schemaVersion":1.0000000000000001'],
      ['"schemaVersion":1', '"schemaVersion":1.0'], ['"schemaVersion":1', '"schemaVersion":1e0'],
      ['"value":10001', '"value":10001.00000000000001'], ['"value":10001', '"value":10001.0000000000000001'],
      ['"value":10001', '"value":1.0001e4'], ['"value":10001', '"value":9007199254740992'],
    ]) assertError(await push(h, [], { rawBody: base.replace(from, to) }), 422, 'validation_failed');
    assertResult(await push(h, [], { rawBody: base }));
  });

  for (const id of ['.', '..', 'a/b', 'a\\b', 'a\nb', 'a\n', 'a\r', 'a\0b', 'a\x1fb', 'a\x7fb', 'a\x80b', 'a\x9fb']) {
    it(`M4: schema and Batch/PUT/GET/DELETE reject externalNoteId ${JSON.stringify(id)}`, async t => {
      const h = await localServer(t), event = note({ externalNoteId: id });
      assert.equal(validateNoteEvent(event).valid, false);
      assert.equal(conforms(event, schema, schema), false);
      assert.equal(conforms(id, openapi.components.parameters.ExternalNoteId.schema), false);
      assertError(await push(h, [event]), 422, 'validation_failed');
      assertError(await put(h, event), 422, 'validation_failed');
      assertError(await get(h, id), 422, 'validation_failed');
      assertError(await remove(h, id, 2), 422, 'validation_failed');
      assert.equal((await state(h)).counts.activeNotes, 0);
    });
  }
  it('M4: raw and encoded dot segments are rejected while safe Unicode IDs are addressable', async t => {
    const h = await localServer(t);
    for (const id of ['%2e', '%2E%2e', '%2f', '%5c', 'a/b', '../items']) {
      for (const method of ['GET', 'PUT', 'DELETE']) assertError(await userRequest(h, { method, path: `${ITEMS}/${id}?sourceApp=notes-app` }), 422, 'validation_failed');
    }
    const event = note({ externalNoteId: '笔记📝 #?%..' });
    assertResult(await push(h, [event])); assertStored(await get(h, event.externalNoteId), event);
    assertResult(await put(h, { ...event, version: 2 })); assertResult(await remove(h, event.externalNoteId, 3), 'deleted');
  });

  it('M5: reset rejects cross-origin/simple requests and duplicate headers without clearing data', async t => {
    const h = await localServer(t);
    assertResult(await put(h, note()));
    const reset = headers => http(h, { method: 'POST', path: '/mock/reset', headers });
    assertError(await reset({ Origin: 'https://evil.example', 'X-Mock-Reset': '1' }), 403, 'origin_rejected');
    assertError(await reset({ Origin: 'null', 'X-Mock-Reset': '1' }), 403, 'origin_rejected');
    assertError(await reset({}), 403, 'csrf_invalid');
    assertError(await reset({ Origin: h.origin }), 403, 'csrf_invalid');
    assertError(await reset({ 'X-Mock-Reset': '0' }), 403, 'csrf_invalid');
    assertError(await reset(['X-Mock-Reset', '1', 'x-mock-reset', '1']), 400, 'invalid_request');
    assert.equal((await state(h)).counts.activeNotes, 1);
    assert.equal((await reset({ Origin: h.origin, 'X-Mock-Reset': '1' })).status, 200);
    assert.equal((await state(h)).counts.activeNotes, 0);
    assert.equal((await reset({ 'X-Mock-Reset': '1' })).status, 200);
  });

  it('M6: future-dated v5 deletes resolve stale/conflict before stamping a newer tombstone', async t => {
    const h = await localServer(t), future = '2027-01-01T00:00:00Z';
    const event = note({ version: 5, createdAt: future, updatedAt: '2027-01-02T00:00:00.123456789Z' });
    assertResult(await put(h, event));
    assertResult(await remove(h, event.externalNoteId, 4), 'ignored_stale');
    assertError(await remove(h, event.externalNoteId, 5), 409, 'version_conflict');
    assertStored(await get(h, event.externalNoteId), event);
    assertResult(await remove(h, event.externalNoteId, 6), 'deleted');
    assertResult(await remove(h, event.externalNoteId, 6), 'duplicate');
    const deleted = (await pull(h)).body.events[0];
    assert.equal(deleted.deletedAt, event.updatedAt); assert.equal(deleted.updatedAt, event.updatedAt);
    assert.equal(validateNoteEvent(deleted).valid, true);
  });

  it('M9: oversized Content-Length beats duplicate X-Timestamp', async t => {
    const h = await localServer(t), rawBody = Buffer.alloc(1048577, 32);
    const data = packet(h, [], { rawBody });
    const headers = [...Object.entries(data.headers).flat(), 'x-timestamp', data.headers['X-Timestamp']];
    assertError(await http(h, { ...data, headers }), 413, 'payload_too_large');
    assert.equal((await state(h)).counts.nonces, 0);
    assert.equal((await http(h)).status, 200);
  });

  it('M9: oversized chunked body beats duplicate X-Timestamp', async t => {
    const h = await localServer(t);
    const response = await new Promise((resolve, reject) => {
      const req = request({ hostname: '127.0.0.1', port: h.port, method: 'POST', path: BATCH, agent: false,
        headers: ['Host', `127.0.0.1:${h.port}`, 'Connection', 'close', 'Transfer-Encoding', 'chunked',
          'X-Timestamp', String(NOW), 'x-timestamp', String(NOW)] }, res => {
        const chunks = []; res.on('data', chunk => chunks.push(chunk)); res.on('error', reject);
        res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: JSON.parse(Buffer.concat(chunks)) }));
      });
      req.on('error', reject); req.setTimeout(4000, () => req.destroy(new Error('chunked timeout')));
      for (let i = 0; i < 65; i++) req.write(Buffer.alloc(16384, 32));
      req.end();
    });
    assertError(response, 413, 'payload_too_large');
    assert.equal((await http(h)).status, 200);
  });

  it('M9: README, OpenAPI and mock describe the exact same verification order', () => {
    const order = openapi.info.description.match(/Verification order: [^\n]+/)[0];
    assert.ok(readFileSync(here('README.md'), 'utf8').includes(order));
    assert.ok(readFileSync(here('mock_server.mjs'), 'utf8').includes(order));
    assert.ok(order.indexOf('bounded body') < order.indexOf('duplicate security header'));
    assert.ok(order.indexOf('rate limit') < order.indexOf('nonce capacity check and atomic insert'));
  });

  it('L1: uppercase owner, project and report UUIDs resolve and store as lowercase', async t => {
    const local = createDefaultFixtures(), lowerOwner = 'abcdefab-cdef-4abc-8def-abcdefabcdef';
    const oldOwner = local.users.researcher.userId;
    local.users.researcher.userId = lowerOwner.toUpperCase();
    local.users.researcher.projectId = local.users.researcher.projectId.toUpperCase();
    for (const b of local.bindings) if (b.ownerUserId === oldOwner) b.ownerUserId = lowerOwner.toUpperCase();
    for (const p of [...Object.values(local.pats), ...Object.values(local.sessions)]) if (p.ownerUserId === oldOwner) p.ownerUserId = lowerOwner.toUpperCase();
    for (const report of Object.values(local.reports)) {
      report.reportId = report.reportId.toUpperCase();
      if (report.ownerUserId === oldOwner) report.ownerUserId = lowerOwner.toUpperCase();
    }
    const h = await localServer(t, { fixtures: local });
    const event = note(), upper = { ...event, projectId: event.projectId.toUpperCase(), target: { ...event.target, reportId: event.target.reportId.toUpperCase() } };
    const upperIdentity = { kind: 'workbench_user_id', value: lowerOwner.toUpperCase() };
    assertResult(await push(h, [upper], { identity: upperIdentity }));
    assertStored(await get(h, event.externalNoteId), event);
    assertResult(await put(h, { ...upper, version: 2 }));
    const path = `${ITEMS}?projectId=${upper.projectId}&reportId=${upper.target.reportId}`;
    assert.equal((await userRequest(h, { path })).body.items.length, 1);
    const exported = await pull(h, ownerPath('/notes/export', upperIdentity.value));
    assert.deepEqual(exported.body.identity, { kind: 'workbench_user_id', value: lowerOwner });
    const cursor = exported.body.nextCursor;
    assert.equal((await pull(h, ownerPath(`/notes/export?since_cursor=${cursor}`, lowerOwner))).status, 200);
    assert.equal(JSON.parse(Buffer.from(cursor.split('.')[0], 'base64url')).ownerUserId, lowerOwner);
  });
});


describe('safe version ceiling on reads, exports and client deletes', () => {
  for (const transport of ['put', 'batch']) {
    it(`${transport}: preserves ceiling HEADs and checkpoints without incrementing versions`, async t => {
      const h = await localServer(t);
      const ceiling = Number.MAX_SAFE_INTEGER;
      const initial = note({ version: ceiling, highlightText: '',
        target: sanitizeReportTarget({ ...target(), reportId: fixtures.reports.archived.reportId }) });
      const send = event => transport === 'put' ? put(h, event) : push(h, [event]);
      assertResult(await send(initial));
      assertStored(await get(h, initial.externalNoteId), initial);
      const previous = await pull(h);
      assert.deepEqual(previous.body.events, [initial]);
      const checkpoint = (await state(h)).pullCursorHead;
      assertError(await remove(h, initial.externalNoteId, ceiling), 409, 'version_conflict');
      assertError(await remove(h, initial.externalNoteId, ceiling + 1), 422, 'validation_failed');
      assertError(await send({ ...initial, version: ceiling + 1 }), 422, 'validation_failed');
      assert.equal((await state(h)).pullCursorHead, checkpoint);
      assert.deepEqual((await pull(h, `/notes/export?since_cursor=${previous.body.nextCursor}`)).body.events, []);
      assertStored(await get(h, initial.externalNoteId), initial);

      const deletable = { ...initial, externalNoteId: 'ceiling-delete', version: ceiling - 1 };
      assertResult(await send(deletable));
      const tombstone = deletion(deletable.externalNoteId, ceiling);
      if (transport === 'put') assertResult(await remove(h, deletable.externalNoteId, ceiling), 'deleted');
      else assertResult(await push(h, [tombstone]), 'deleted');
      assertError(await get(h, deletable.externalNoteId), 404, 'not_found');
      const updated = await pull(h, `/notes/export?since_cursor=${previous.body.nextCursor}`);
      assert.equal(updated.body.events.length, 1);
      const published = updated.body.events[0];
      assert.equal(published.version, ceiling);
      assert.equal(published.operation, 'delete');
      assert.equal(validateNoteEvent(published).valid, true);
      for (const field of ['target', 'highlightText', 'noteMarkdown']) assert.equal(Object.hasOwn(published, field), false);
      const deletedCheckpoint = (await state(h)).pullCursorHead;
      assertResult(await remove(h, deletable.externalNoteId, ceiling), 'duplicate');
      if (transport === 'batch') assertResult(await push(h, [tombstone]), 'duplicate');
      assert.equal((await state(h)).pullCursorHead, deletedCheckpoint);
      assert.deepEqual((await pull(h, `/notes/export?since_cursor=${updated.body.nextCursor}`)).body.events, []);
    });
  }
});

describe('retained report provenance across updates and tombstones', () => {
  for (const transport of ['put', 'batch']) {
    for (const route of ['archived-online', 'online-archived-online']) {
      it(`${transport}: ${route} retains archival fences through every accepted retarget`, async t => {
        const h = await localServer(t);
        const online = target();
        const archived = { ...online, reportId: fixtures.reports.archived.reportId };
        const initial = note({ target: route === 'archived-online' ? archived : online, highlightText: '' });
        const send = async (event, expected) => {
          const response = transport === 'put' ? await put(h, event) : await push(h, [event]);
          if (transport === 'put' && ['report_archived', 'version_conflict', 'source_deleted'].includes(expected)) {
            assertError(response, expected === 'version_conflict' ? 409 : 410, expected);
          } else {
            assert.equal(response.status, 200);
            assert.equal((transport === 'put' ? response.body : response.body.results[0]).status, expected);
          }
        };
        await send(initial, 'applied');
        let version = 2;
        if (route === 'online-archived-online') {
          await send({ ...initial, version: version++, target: archived }, 'applied');
        }
        await send({ ...initial, version, target: online, highlightText: 'Q' }, 'report_archived');
        await send({ ...initial, version: version++, target: online }, 'applied');
        await send({ ...initial, version, target: online, highlightText: 'Q' }, 'report_archived');
        for (const kind of ['daily', 'external']) {
          await send({ ...initial, version, target: target(kind) }, 'version_conflict');
        }
        const stored = await get(h, initial.externalNoteId);
        assert.equal(stored.body.target.reportId, online.reportId);
        assert.equal(stored.body.highlightText, '');
        const tombstone = { ...deletion(initial.externalNoteId, version), target: online };
        if (transport === 'batch') await send(tombstone, 'deleted');
        else assert.equal((await remove(h, initial.externalNoteId, version)).body.status, 'deleted');
        await send({ ...initial, version: version + 1, target: online, highlightText: 'Q' }, 'source_deleted');
        assertError(await get(h, initial.externalNoteId), 404, 'not_found');
      });
    }
    for (const kind of ['daily', 'external']) {
      it(`${transport}: online report cannot retarget to ${kind}`, async t => {
        const h = await localServer(t);
        const initial = note();
        const response = transport === 'put' ? await put(h, initial) : await push(h, [initial]);
        assert.equal(response.status, 200);
        const changed = { ...initial, version: 2, target: target(kind) };
        const rejected = transport === 'put' ? await put(h, changed) : await push(h, [changed]);
        if (transport === 'put') assertError(rejected, 409, 'version_conflict');
        else assert.equal(rejected.body.results[0].status, 'version_conflict');
        assertStored(await get(h, initial.externalNoteId), initial);
      });
    }
  }
  it('keeps verified methodology criteria paths and rejects hostile dictionary keys', () => {
    for (const field of ['inclusionCriteria', 'exclusionCriteria']) {
      const pointer = `/methodology/${field}/0`;
      const value = { reportId: fixtures.reports.online.reportId, sectionId: '/methodology', anchor: `wb-sel:v1?ptr=${encodeURIComponent(pointer)}&s=1&e=3` };
      assert.deepEqual(sanitizeReportTarget(value), value);
    }
    for (const key of ['privateReportText', '__proto__', 'constructor', '原文', 'a~1b', 'inclusionCriteriaInjected']) {
      const pointer = `/methodology/${key}/0`;
      const value = { reportId: fixtures.reports.online.reportId, sectionId: '/methodology', anchor: `wb-sel:v1?ptr=${encodeURIComponent(pointer)}&s=1&e=3` };
      assert.equal(sanitizeReportTarget(value).anchor, '/methodology');
    }
  });
});
