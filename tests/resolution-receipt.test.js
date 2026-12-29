import {test} from 'node:test';
import assert from 'node:assert/strict';

const storage = new Map();
const shim = {getItem: k => (storage.has(k) ? storage.get(k) : null), setItem: (k, v) => storage.set(k, String(v)), removeItem: k => storage.delete(k)};
globalThis.localStorage = shim;
globalThis.sessionStorage = shim;

const {createApiClient, toReceiptVerification} = await import('../dist/api-client.js');
const {encodeQR, renderQrSvg} = await import('../dist/qr.js');
const {RECEIPT_CLAIM_TEXT, buildVerificationPageUrl, renderReceiptHtml, shortHash} = await import('../dist/views/verify.js');

const BASE = 'https://proofloop.example.org/api/v1';
const H1 = 'a'.repeat(64);
const H2 = 'b'.repeat(64);
const json = (status, body) => new Response(JSON.stringify(body), {status, headers: {'Content-Type': 'application/json'}});

const verifiedPayload = () => ({
  complaintId: 'NCL-2026-RCP001',
  verified: true,
  chainStatus: 'verified',
  hashAlgorithm: 'SHA-256',
  hashVersion: 1,
  verifiedAt: '2026-12-29T03:30:00.000Z',
  status: 'Verified Resolved',
  verification: 'Citizen Confirmed',
  verifiedEvents: 2,
  totalEvents: 2,
  legacyUnverifiedEvents: 0,
  legacyHistoryPresent: false,
  legacyNotice: null,
  claim: RECEIPT_CLAIM_TEXT,
  failure: null,
  events: [
    {seq: 1, eventId: 're_1', eventType: 'submitted', storedEventType: 'submitted', actorRole: 'citizen', timestamp: '2026-12-29T03:00:00.000Z', previousHash: null, hash: H1, metadata: {toStatus: 'Submitted', secretName: 'LEAK'}},
    {seq: 2, eventId: 're_2', eventType: 'closure_claimed', storedEventType: 'closure_claimed', actorRole: 'staff', roundNumber: 1, timestamp: '2026-12-29T03:20:00.000Z', previousHash: H1, hash: H2, metadata: {evidenceIds: ['ev_1234567890123456789012']}}
  ]
});

test('toReceiptVerification calls /complaints/{id}/verify and strips non-allowlisted fields', async () => {
  const http = createApiClient({baseUrl: BASE, fetchImpl: async (url) => {
    assert.equal(url, `${BASE}/complaints/NCL-2026-RCP001/verify`);
    return json(200, verifiedPayload());
  }});
  const out = await http.verifyComplaintReceipt('NCL-2026-RCP001');
  assert.equal(out.verified, true);
  assert.equal(out.chainStatus, 'verified');
  assert.ok(!JSON.stringify(out).includes('LEAK'));
  assert.deepEqual(toReceiptVerification(verifiedPayload()).events[1].metadata.evidenceIds, ['ev_1234567890123456789012']);
});

test('buildVerificationPageUrl uses active origin and path without hardcoding localhost', () => {
  const url = buildVerificationPageUrl('NCL-2026-RCP001', {origin: 'https://civiclens.example.org', pathname: '/app/'});
  assert.equal(url, 'https://civiclens.example.org/app/#/verify/NCL-2026-RCP001');
  assert.ok(!url.includes('localhost'));
});

test('QR encoder generates valid finder patterns, timing patterns, and SVG with quiet zone', () => {
  const url = 'https://civiclens.example.org/#/verify/NCL-2026-RCP001';
  const qr = encodeQR(url);
  assert.ok(qr.version >= 1 && qr.version <= 10);
  assert.equal(qr.size, 17 + 4 * qr.version);
  // Top-left finder pattern border and center
  for (let i = 0; i < 7; i++) {
    assert.equal(qr.modules[0][i], 1);
    assert.equal(qr.modules[6][i], 1);
    assert.equal(qr.modules[i][0], 1);
    assert.equal(qr.modules[i][6], 1);
  }
  assert.equal(qr.modules[3][3], 1);
  // Timing pattern alternates
  for (let i = 8; i < qr.size - 8; i++) {
    assert.equal(qr.modules[6][i], i % 2 === 0 ? 1 : 0);
  }
  const svg = renderQrSvg(url, {px: 176});
  assert.match(svg, /^<svg /);
  assert.match(svg, /<path d="M/);
  assert.match(svg, /role="img"/);
});

test('Resolution Receipt renders verified state, exact claim text, QR code, and truncated copyable hashes', () => {
  const pageUrl = 'https://civiclens.example.org/#/verify/NCL-2026-RCP001';
  const apiUrl = `${BASE}/complaints/NCL-2026-RCP001/verify`;
  const html = renderReceiptHtml(verifiedPayload(), {pageUrl, apiUrl});
  assert.match(html, /data-verified="true"/);
  assert.match(html, /Hash chain verified \(2 events\)/);
  assert.ok(html.includes(RECEIPT_CLAIM_TEXT));
  assert.ok(html.includes(shortHash(H1)));
  assert.ok(html.includes(`data-copy="${H1}"`));
  assert.ok(html.includes(pageUrl));
  assert.match(html, /<svg /);
});

test('Resolution Receipt shows failed verification, legacy unhashed, and unavailable states honestly', () => {
  const tampered = renderReceiptHtml({
    ...verifiedPayload(),
    verified: false,
    chainStatus: 'tampered',
    verifiedEvents: 1,
    failure: {eventId: 're_2', seq: 2, reason: 'Stored event hash does not match recomputed SHA-256 hash.', storedHash: '0'.repeat(64), recomputedHash: H2, expectedPrevHash: H1}
  });
  assert.match(tampered, /data-verified="false"/);
  assert.match(tampered, /Verification failed/);
  assert.match(tampered, /re_2/);
  assert.doesNotMatch(tampered, /Hash chain verified/);

  const legacy = renderReceiptHtml({
    ...verifiedPayload(),
    verified: false,
    chainStatus: 'legacy_unhashed',
    verifiedEvents: 0,
    totalEvents: 0,
    legacyUnverifiedEvents: 1,
    legacyHistoryPresent: true,
    legacyNotice: 'Recorded before hash chaining; prior history is not cryptographically verified.',
    events: []
  });
  assert.match(legacy, /data-verified="false"/);
  assert.match(legacy, /Legacy history/);
  assert.doesNotMatch(legacy, /Hash chain verified/);

  const unavail = renderReceiptHtml(null, {error: 'Server unreachable'});
  assert.match(unavail, /Verification unavailable/);
  assert.match(unavail, /Server unreachable/);
  assert.ok(unavail.includes(RECEIPT_CLAIM_TEXT));
});

