import {test} from 'node:test';
import assert from 'node:assert/strict';

const storage = new Map();
const shim = {getItem: k => (storage.has(k) ? storage.get(k) : null), setItem: (k, v) => storage.set(k, String(v)), removeItem: k => storage.delete(k)};
globalThis.localStorage = shim;
globalThis.sessionStorage = shim;

const {toPublicRecord, toCitizenIntegrity, createApiClient} = await import('../dist/api-client.js');
const {citizenIntegrityPanel} = await import('../dist/ui.js');
const {integrityPanel} = await import('../dist/views/server-case.js');

const BASE = 'https://proofloop.example.org/api/v1';

test('toPublicRecord maps citizen-safe evidenceIntegrity and drops internal fields', () => {
  const pub = toPublicRecord({
    id: 'NCL-2026-EI0001', category: 'Potholes', area: 'Hebbal', status: 'Marked Resolved',
    verification: 'Pending Verification', department: 'Road maintenance', updated: 'z',
    timeline: [], verificationLog: [], publicEvidence: [],
    evidenceIntegrity: {
      outcome: 'flagged_for_human_inspection',
      label: 'Flagged for human inspection',
      explanation: 'This repair evidence has been flagged for human review.',
      reasons: [],
      overallScore: 80,
      checks: [{id: 'image_reuse', matches: [{complaintId: 'NCL-2026-SECRET'}]}]
    }
  });
  const raw = JSON.stringify(pub);
  assert.ok(!raw.includes('overallScore'));
  assert.ok(!raw.includes('NCL-2026-SECRET'));
  assert.deepEqual(pub.evidenceIntegrity, {
    outcome: 'flagged_for_human_inspection',
    label: 'Flagged for human inspection',
    explanation: 'This repair evidence has been flagged for human review.',
    reasons: []
  });
  assert.equal(toCitizenIntegrity({outcome: 'invalid_state'}), null);
});

test('citizenIntegrityPanel uses approved honest wording and exposes no scores or internal IDs', () => {
  const html = citizenIntegrityPanel({
    outcome: 'request_better_evidence',
    label: 'Request better evidence',
    explanation: 'Please submit clearer repair evidence.',
    reasons: ['Image quality check failed (blurry).']
  });
  assert.match(html, /Request better evidence/);
  assert.match(html, /blurry/);
  assert.match(html, /Preliminary checks/);
  assert.doesNotMatch(html, /Verified genuine|Fraud detected|Forensically proven|Authentic repair confirmed/i);

  const videoHtml = citizenIntegrityPanel({
    outcome: 'not_assessed_video',
    label: 'Not assessed — video evidence',
    explanation: 'Automated preliminary image checks apply only to still JPEG photos.',
    reasons: []
  });
  assert.match(videoHtml, /Not assessed — video evidence/);
});

test('staff integrityPanel shows score, disclaimer, renormalised weights, and acknowledgement form for supervisors', () => {
  const assessment = {
    assessmentId: 'ia_1', complaintId: 'NCL-2026-EI0001', evidenceId: 'ev_1', roundNumber: 1,
    eventId: 're_1', algorithmVersion: 'integrity-v1', outcome: 'flagged_for_human_inspection',
    label: 'Flagged for human inspection', overallScore: 80.0,
    disclaimer: 'Illustrative prototype weights, not validated forensic probabilities.',
    checks: [
      {id: 'location_proximity', name: 'Location proximity', availability: 'not_available', status: 'not_available', originalWeight: 25, effectiveWeight: 0, score: null, weightedContribution: 0, explanation: 'GPS missing'},
      {id: 'image_reuse', name: 'Image-reuse detection', availability: 'available', status: 'fail', originalWeight: 20, effectiveWeight: 26.67, score: 0, weightedContribution: 0, measurement: {matches: [{complaintId: 'NCL-2026-OTHER1', evidenceId: 'ev_2', matchType: 'exact_bytes'}]}, explanation: 'Exact match found'}
    ],
    inspectionFlags: ['Evidence matches an image already submitted on another complaint.'],
    hasInspectionFlag: true, acknowledged: false, assessedAt: '2026-12-29T15:00:00.000Z'
  };
  const html = integrityPanel({
    id: 'NCL-2026-EI0001',
    integrityAssessments: [assessment],
    integrityAcknowledgements: [],
    unacknowledgedFlags: [assessment]
  }, 'supervisor');
  assert.match(html, /80\.0 \/ 100/);
  assert.match(html, /Illustrative prototype weights, not validated forensic probabilities\./);
  assert.match(html, /26\.67%/);
  assert.match(html, /NCL-2026-OTHER1/);
  assert.match(html, /data-ei-ack="ia_1"/);
  assert.doesNotMatch(html, /Verified genuine|Fraud detected|Forensically proven|Authentic repair confirmed/i);
});

test('API client calls integrity endpoints with staff bearer token in header', async () => {
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({url, init});
    return new Response(JSON.stringify({complaintId: 'NCL-2026-EI0001', assessments: [], acknowledgements: [], unacknowledgedFlags: []}), {status: 200, headers: {'Content-Type': 'application/json'}});
  };
  const http = createApiClient({baseUrl: BASE, fetchImpl});
  await http.getIntegrityReport('tok', 'NCL-2026-EI0001');
  await http.acknowledgeIntegrityFlag('tok', 'NCL-2026-EI0001', {assessmentId: 'ia_1', note: 'Reviewed'});
  assert.equal(calls[0].url, `${BASE}/staff/complaints/NCL-2026-EI0001/integrity`);
  assert.equal(calls[1].url, `${BASE}/staff/complaints/NCL-2026-EI0001/integrity/acknowledge`);
  assert.equal(calls[1].init.headers.Authorization, 'Bearer tok');
});
