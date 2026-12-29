import {test} from 'node:test';
import assert from 'node:assert/strict';

const storage = new Map();
const shim = {getItem: k => (storage.has(k) ? storage.get(k) : null), setItem: (k, v) => storage.set(k, String(v)), removeItem: k => storage.delete(k)};
globalThis.localStorage = shim;
globalThis.sessionStorage = shim;

const {api, mediaDB, verificationStates, disputeReasons} = await import('../dist/services.js');
const {resolutionState} = await import('../dist/presentation.js');
const {witnessSummaryPanel} = await import('../dist/ui.js');
const {createApiClient, toPublicRecord, toStaffComplaint} = await import('../dist/api-client.js');

const media = new Map();
mediaDB.put = async (k, v) => { media.set(k, v); };
mediaDB.get = async k => media.get(k) ?? null;
mediaDB.delete = async k => { media.delete(k); };
mediaDB.clear = async () => media.clear();

const admin = {role: 'official', email: 'official@civiclens.demo', name: 'Civic official'};
const owner = {role: 'resident', email: 'owner@example.com', name: 'Owner'};
const BASE = 'http://localhost:8000/api/v1';
const STAFF_TOKEN = 'staff_' + 'S'.repeat(40);
const RES_TOKEN = 'res_' + 'R'.repeat(40);
const json = (status, body) => new Response(JSON.stringify(body), {status, headers: {'Content-Type': 'application/json'}});

function recorder(response) {
  const calls = [];
  const fn = async (url, init = {}) => {
    calls.push({url, init});
    return response.clone();
  };
  fn.calls = calls;
  return fn;
}

test('resolutionState distinguishes submitted, marked resolved, verified resolved, disputed, reopened, and provisionally closed-unverified', () => {
  const sub = resolutionState({status: 'Submitted', verification: 'Pending Verification'});
  const marked = resolutionState({status: 'Marked Resolved', verification: 'Pending Verification'});
  const verified = resolutionState({status: 'Verified Resolved', verification: 'Citizen Confirmed'});
  const disputed = resolutionState({status: 'Disputed', verification: 'Disputed'});
  const reopened = resolutionState({status: 'Reopened', verification: 'Reinspection Required'});
  const provisional = resolutionState({status: 'Provisionally Closed-Unverified', verification: 'Unconfirmed'});

  assert.equal(sub.solved, false);
  assert.match(sub.label, /Submitted/);
  assert.equal(marked.solved, true);
  assert.match(marked.label, /awaiting verification/i);
  assert.equal(verified.solved, true);
  assert.equal(verified.label, 'Verified resolved');
  assert.equal(disputed.solved, false);
  assert.match(disputed.label, /Disputed/);
  assert.equal(reopened.solved, false);
  assert.match(reopened.label, /Reopened/);
  assert.equal(provisional.solved, false);
  assert.match(provisional.label, /unverified/i);
  assert.ok(verificationStates.includes('Unconfirmed'));
  assert.deepEqual(disputeReasons.map(r => r.code), [
    'still_unresolved', 'incorrect_repair', 'wrong_location', 'issue_returned', 'insufficient_evidence'
  ]);
});

test('witnessSummaryPanel is honest and never shows a three-witness verified badge when false', () => {
  const html = witnessSummaryPanel({
    verificationLevel: 1,
    repairEvidence: 'submitted_unverified',
    citizenConfirmation: 'confirmed',
    neighbourhoodVerification: 'not_implemented',
    threeWitnessVerified: false,
    closureState: 'verified_resolved',
    label: 'Verified resolved'
  });
  assert.match(html, /forensic checks pending/i);
  assert.match(html, /Pending \/ not implemented/i);
  assert.match(html, /Not three-witness verified/i);
});

test('local updateCase enforces repair evidence gate and blocks direct verification-controlled statuses', async () => {
  await api.reset();
  const r = await api.create({category: 'Potholes', description: 'Test', gps: {lat: 13, lng: 77, accuracy: 8, source: 'GPS', timestamp: Date.now()}, mediaType: 'photo', shareEvidence: false, neighbourhood: 'Hebbal'}, new Blob(['orig'], {type: 'image/jpeg'}));
  await assert.rejects(api.updateCase(admin, r.id, {status: 'Marked Resolved'}), /Repair evidence is required before marking resolved\./);
  for (const blocked of ['Verified Resolved', 'Disputed', 'Provisionally Closed-Unverified']) {
    await assert.rejects(api.updateCase(admin, r.id, {status: blocked}), /cannot be set directly/);
  }
  await api.addRepair(admin, r.id, {blob: new Blob(['after'], {type: 'image/jpeg'}), shared: true});
  const closed = await api.updateCase(admin, r.id, {status: 'Marked Resolved'});
  assert.equal(closed.status, 'Marked Resolved');
  const disputed = await api.citizenResponse(owner, r.id, 'Still Present', {reasonCode: 'wrong_location'});
  assert.equal(disputed.status, 'Disputed');
  assert.equal(disputed.verification, 'Disputed');
});

test('toPublicRecord allowlists witnessSummary and resolutionRounds and drops private fields', () => {
  const pub = toPublicRecord({
    id: 'NCL-2026-PRF001', category: 'Potholes', area: 'Hebbal', status: 'Disputed', verification: 'Disputed',
    department: 'Road maintenance', updated: 'z', timeline: [], verificationLog: [], publicEvidence: [],
    witnessSummary: {
      verificationLevel: 1, repairEvidence: 'submitted_unverified', citizenConfirmation: 'disputed',
      neighbourhoodVerification: 'hacked', threeWitnessVerified: false, closureState: 'disputed',
      label: 'Disputed — awaiting supervisor decision', secretField: 'LEAK'
    },
    resolutionRounds: [{
      roundNumber: 1, verificationLevel: 1, outcome: 'disputed', claimedAt: 'z', repairEvidenceCount: 1,
      citizenResponse: 'Still Present', disputeReasonCode: 'incorrect_repair', disputedAt: 'z',
      roundId: 'rr_SECRET', evidenceIds: ['ev_SECRET'], claimedBy: {username: 'asha'}, disputeNote: 'private note'
    }]
  });
  const raw = JSON.stringify(pub);
  for (const secret of ['LEAK', 'hacked', 'rr_SECRET', 'ev_SECRET', 'asha', 'private note']) {
    assert.ok(!raw.includes(secret), secret);
  }
  assert.equal(pub.witnessSummary.neighbourhoodVerification, 'not_implemented');
  assert.equal(pub.resolutionRounds[0].disputeReasonCode, 'incorrect_repair');
});

test('API client supports reason-coded disputes, resident responses, supervisor decisions and provisional closure', async () => {
  const staffPayload = {
    id: 'NCL-2026-PRF001', gps: {lat: 13, lng: 77}, timeline: [],
    allowedActions: [
      {action: 'decide_dispute', label: 'Decide dispute'},
      {action: 'provisional_close', label: 'Provisionally close'},
      {action: 'unknown_action', label: 'Drop me'}
    ],
    resolutionRounds: [{roundId: 'rr_1', roundNumber: 1, verificationLevel: 1, outcome: 'disputed', repairEvidenceCount: 1, evidenceIds: ['ev_' + 'a'.repeat(22)], claimedBy: {username: 'asha', displayName: 'Asha'}, events: []}]
  };
  const staffFetch = recorder(json(200, staffPayload));
  const staffHttp = createApiClient({baseUrl: BASE, fetchImpl: staffFetch});
  const caseOut = await staffHttp.decideDispute(STAFF_TOKEN, 'NCL-2026-PRF001', {decision: 'uphold', reason: 'Still open', expectedStatus: 'Disputed'});
  await staffHttp.provisionalClose(STAFF_TOKEN, 'NCL-2026-PRF001', {reason: '7 days silence', expectedStatus: 'Marked Resolved'});
  assert.deepEqual(caseOut.allowedActions.map(a => a.action), ['decide_dispute', 'provisional_close']);
  assert.deepEqual(caseOut.resolutionRounds[0].evidenceIds, ['ev_' + 'a'.repeat(22)]);
  assert.deepEqual(staffFetch.calls.map(c => [c.url.replace(BASE, ''), JSON.parse(c.init.body)]), [
    ['/staff/complaints/NCL-2026-PRF001/dispute-decision', {decision: 'uphold', reason: 'Still open', expectedStatus: 'Disputed'}],
    ['/staff/complaints/NCL-2026-PRF001/provisional-close', {reason: '7 days silence', expectedStatus: 'Marked Resolved'}]
  ]);

  const respFetch = recorder(json(200, {verification: 'Disputed', status: 'Disputed', changed: true, roundNumber: 1, disputeReasonCode: 'issue_returned'}));
  const respHttp = createApiClient({baseUrl: BASE, fetchImpl: respFetch});
  const r1 = await respHttp.submitCitizenResponse('NCL-2026-PRF001', 'my-claim', 'Still Present', {reasonCode: 'issue_returned', note: 'Back again'});
  const r2 = await respHttp.submitResidentCitizenResponse(RES_TOKEN, 'NCL-2026-PRF001', 'Still Present', {reasonCode: 'wrong_location'});
  assert.equal(r1.status, 'Disputed');
  assert.equal(r2.disputeReasonCode, 'issue_returned');
  assert.equal(respFetch.calls[1].url, BASE + '/residents/me/complaints/NCL-2026-PRF001/citizen-responses');
  assert.equal(respFetch.calls[1].init.headers.Authorization, 'Bearer ' + RES_TOKEN);
});

test('respondToResolution forwards dispute reasonCode and note with claim token in body', async () => {
  const {respondToResolution} = await import('../dist/report-gateway.js');
  const fetchImpl = recorder(json(200, {verification: 'Disputed', status: 'Disputed', changed: true, roundNumber: 1, disputeReasonCode: 'wrong_location'}));
  const out = await respondToResolution('NCL-2026-PRF001', 'secret-claim', 'Still Present', {
    config: {mode: 'backend', baseUrl: BASE, problem: null},
    fetchImpl,
    reasonCode: 'wrong_location',
    note: 'Different street'
  });
  assert.equal(out.status, 'Disputed');
  assert.equal(out.disputeReasonCode, 'wrong_location');
  const [call] = fetchImpl.calls;
  assert.equal(call.url, BASE + '/complaints/NCL-2026-PRF001/citizen-responses');
  assert.ok(!call.url.includes('secret-claim'));
  assert.deepEqual(JSON.parse(call.init.body), {
    claim: 'secret-claim',
    response: 'Still Present',
    reasonCode: 'wrong_location',
    note: 'Different street'
  });
});

test('claim-code public tracking view renders confirm/dispute, right-to-challenge, and supervisor decisions', async () => {
  const {verifyForm, trackResult} = await import('../dist/views/public.js');
  for (const status of ['Marked Resolved', 'Provisionally Closed-Unverified', 'Verified Resolved']) {
    const html = verifyForm({id: 'NCL-2026-PRF001', status, verification: 'Pending Verification'});
    assert.match(html, /id="verify-claim"/);
    assert.match(html, /value="Still Present"/);
    for (const reason of disputeReasons) {
      assert.match(html, new RegExp(`value="${reason.code}"`));
    }
    if (status === 'Verified Resolved') {
      assert.match(html, /Right to Challenge/);
      assert.doesNotMatch(html, /value="Appears Resolved"/);
    } else {
      assert.match(html, /value="Appears Resolved"/);
    }
  }
  const tracked = trackResult({
    id: 'NCL-2026-PRF001', category: 'Potholes', area: 'Hebbal', status: 'Reopened', verification: 'Reinspection Required',
    department: 'Road maintenance', updated: '2026-10-30T10:00:00.000Z', timeline: [], verificationLog: [],
    witnessSummary: {closureState: 'reopened', label: 'Reopened — dispute upheld'},
    resolutionRounds: [{
      roundNumber: 1, outcome: 'dispute_upheld', claimedAt: '2026-10-30T08:00:00.000Z', repairEvidenceCount: 1,
      citizenResponse: 'Still Present', disputeReasonCode: 'incorrect_repair',
      supervisorDecision: 'uphold', supervisorReason: 'Pothole still open', decidedAt: '2026-10-30T09:00:00.000Z'
    }]
  }, false, {canRespond: true});
  assert.match(tracked, /Dispute upheld \(reopened\)/);
  assert.match(tracked, /Pothole still open/);
  assert.match(tracked, /data-scroll-verify/);
  assert.doesNotMatch(tracked, /href="#verify-form"/, 'hash anchor would trigger the SPA router');
});
