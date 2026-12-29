// Citizen-facing Resolution Receipt view (#/verify/<ID>): fetches cryptographic hash-chain
// verification from GET /api/v1/complaints/{id}/verify and renders the verified/failed/unavailable
// state, three-state closure status, append-only event timeline with truncated + copyable SHA-256
// hashes, QR code pointing to this human-readable verification page, and the exact technical claim.
import {esc} from '../services.js';
import {icon, btn, statusPill, verificationPill, resolutionState, heading, notice, publicTopbar, fmtDateTime, pill} from '../ui.js';
import {reportMode} from '../report-gateway.js';
import {loadApiConfig} from '../api-config.js';
import {serverClient} from '../server-records.js';
import {renderQrSvg} from '../qr.js';

export const RECEIPT_CLAIM_TEXT = 'This receipt verifies the recorded history has not been altered. It does not by itself prove the physical repair.';

const EVENT_LABELS = {
  submitted: 'Complaint submitted',
  assigned: 'Assigned to department',
  evidence_added: 'Evidence recorded',
  status_changed: 'Status updated',
  closure_claimed: 'Closure claimed (evidence attached)',
  citizen_confirmed: 'Complainant confirmed repair',
  citizen_cannot_confirm: 'Complainant could not confirm',
  citizen_disputed: 'Complainant disputed closure',
  supervisor_decision: 'Supervisor dispute decision',
  dispute_upheld: 'Supervisor upheld dispute',
  dispute_rejected: 'Supervisor rejected dispute',
  provisionally_closed_unverified: 'Provisionally closed (unverified)',
  reopened: 'Reopened for rework',
  verified: 'Verified resolved (Level 1)',
  neighbourhood_confirmation: 'Neighbourhood confirmation',
  inspection_recorded: 'Inspection recorded',
  legacy_history_boundary: 'Pre-ledger history boundary',
};

const ROLE_LABELS = {
  citizen: 'Citizen',
  staff: 'Municipal staff',
  neighbour: 'Neighbour',
  inspector: 'Inspector',
  system: 'System',
};

export const shortHash = h => (typeof h === 'string' && h.length > 16 ? `${h.slice(0, 10)}…${h.slice(-6)}` : (h || 'GENESIS'));

/** Builds the human-readable verification URL for the QR code from the active origin/path (never hardcoded). */
export function buildVerificationPageUrl(id, loc = globalThis.location) {
  const origin = loc?.origin && loc.origin !== 'null' ? loc.origin : '';
  const pathname = loc?.pathname || '/';
  return `${origin}${pathname}#/verify/${encodeURIComponent(id)}`;
}

/** Pure HTML builder for the Resolution Receipt body, exported for deterministic unit tests. */
export function renderReceiptHtml(result, {pageUrl, apiUrl = null, error = null} = {}) {
  const claimBanner = notice(`<strong>Verification scope:</strong> ${esc(result?.claim || RECEIPT_CLAIM_TEXT)}`, 'info', 'shield', 'mt');

  if (error) {
    return `${notice(`<strong>Verification unavailable.</strong> ${esc(error)} No integrity badge can be shown until the server responds.`, 'warn', 'alert', 'mt')}${claimBanner}`;
  }
  if (!result) {
    return `${notice('<strong>Verification unavailable.</strong> No complaint with that ID was found on the CivicLens server.', 'warn', 'alert', 'mt')}${claimBanner}`;
  }

  const state_ = resolutionState({status: result.status, verification: result.verification});
  let verdictTone = 'warn';
  let verdictIcon = 'alert';
  let verdictTitle = 'Legacy history — not cryptographically verified';
  let verdictBody = esc(result.legacyNotice || 'This complaint was recorded before hash chaining and has no verified event chain yet.');

  if (result.verified === true && result.chainStatus === 'verified') {
    verdictTone = 'success';
    verdictIcon = 'check';
    verdictTitle = `Hash chain verified (${result.verifiedEvents} ${result.verifiedEvents === 1 ? 'event' : 'events'})`;
    verdictBody = `Every SHA-256 link from genesis to head recomputed cleanly at ${esc(fmtDateTime(result.verifiedAt))}.`;
  } else if (result.verified === true && result.chainStatus === 'verified_from_boundary') {
    verdictTone = 'info';
    verdictIcon = 'check';
    verdictTitle = `Chain verified from boundary (${result.verifiedEvents} hashed ${result.verifiedEvents === 1 ? 'event' : 'events'})`;
    verdictBody = `All hashed events from the boundary event onward verified at ${esc(fmtDateTime(result.verifiedAt))}. ${esc(result.legacyNotice || '')}`;
  } else if (result.chainStatus === 'tampered') {
    verdictTone = 'error';
    verdictIcon = 'alert';
    const f = result.failure || {};
    verdictTitle = `Verification failed — chain integrity broken`;
    verdictBody = `First broken event: ${f.seq != null ? `seq ${esc(f.seq)}` : 'unknown'}${f.eventId ? ` (<span class="code-inline">${esc(f.eventId)}</span>)` : ''}. ${esc(f.reason || 'Hash mismatch detected.')} Verified before failure: ${esc(result.verifiedEvents)}.`;
  }

  const qrBlock = pageUrl
    ? (() => {
        let svg = '';
        try { svg = renderQrSvg(pageUrl, {label: `QR code to verify resolution receipt for ${result.complaintId}`, px: 176}); } catch { svg = ''; }
        return `<section class="panel mt" id="receipt-qr" aria-labelledby="receipt-qr-title">
          <h2 id="receipt-qr-title">Independent verification QR code</h2>
          <div class="row-actions" style="align-items:center;gap:1.25rem;flex-wrap:wrap">
            ${svg ? `<div style="background:#fff;padding:.5rem;border:1px solid var(--border,#dce3ea);border-radius:.5rem;display:inline-flex">${svg}</div>` : ''}
            <div style="min-width:220px;flex:1">
              <p class="micro">Scan on another device to open this human-readable verification page and re-run the server check live.</p>
              <p class="micro"><strong>Verification URL:</strong> <a class="inline-link code-inline" href="${esc(pageUrl)}" style="word-break:break-all">${esc(pageUrl)}</a></p>
              ${btn(icon('copy') + '<span>Copy verification URL</span>', `data-copy="${esc(pageUrl)}"`, 'secondary', 'btn-sm')}
              ${apiUrl ? `<p class="micro mt">Raw JSON proof: <a class="inline-link code-inline" href="${esc(apiUrl)}" target="_blank" rel="noopener" style="word-break:break-all">${esc(apiUrl)}</a></p>` : ''}
            </div>
          </div>
        </section>`;
      })()
    : '';

  const events = (result.events || []).map(ev => {
    const label = EVENT_LABELS[ev.eventType] || ev.eventType;
    const roleLabel = ROLE_LABELS[ev.actorRole] || ev.actorRole;
    const meta = ev.metadata || {};
    const extras = [];
    if (ev.roundNumber != null) extras.push(`Round ${ev.roundNumber}`);
    if (meta.decision) extras.push(`Decision: ${meta.decision}`);
    if (ev.reasonCode) extras.push(`Reason: ${ev.reasonCode.replace(/_/g, ' ')}`);
    if (Array.isArray(meta.evidenceIds) && meta.evidenceIds.length) extras.push(`Pinned evidence IDs: ${meta.evidenceIds.join(', ')}`);
    else if (meta.evidenceId) extras.push(`Evidence ID: ${meta.evidenceId} (${meta.evidenceRole || 'file'})`);
    if (meta.departmentCode) extras.push(`Department: ${meta.departmentCode}`);
    if (meta.notice) extras.push(meta.notice);
    const fullHash = esc(ev.hash || '');
    const fullPrev = esc(ev.previousHash || 'GENESIS');
    return `<li>
      <div class="tl-head">
        <strong>#${esc(ev.seq)} · ${esc(label)}</strong>
        <time datetime="${esc(ev.timestamp)}">${fmtDateTime(ev.timestamp)}</time>
      </div>
      <p class="micro">Actor role: <strong>${esc(roleLabel)}</strong>${extras.length ? ` · ${esc(extras.join(' · '))}` : ''}</p>
      <p class="micro">
        Hash: <code class="code-inline" title="${fullHash}">${esc(shortHash(ev.hash))}</code>
        ${btn('Copy hash', `data-copy="${fullHash}"`, 'ghost', 'btn-sm')}
        · Prev: <code class="code-inline" title="${fullPrev}">${esc(shortHash(ev.previousHash))}</code>
      </p>
    </li>`;
  }).join('');

  return `<article class="panel mt" id="resolution-receipt" aria-labelledby="receipt-id-title" data-chain-status="${esc(result.chainStatus)}" data-verified="${String(result.verified === true)}">
      <header class="track-head">
        <div><p class="eyebrow">Hash-chained Resolution Receipt · ${esc(result.hashAlgorithm)} v${esc(result.hashVersion)}</p><h2 id="receipt-id-title" class="code-inline">${esc(result.complaintId)}</h2></div>
        <div class="pill-row">${statusPill(result.status)}${verificationPill(result.verification)}</div>
      </header>
      <p class="micro"><strong>Closure state:</strong> ${esc(state_.label)} · Checked ${esc(fmtDateTime(result.verifiedAt))}</p>
      ${notice(`<strong>${verdictTitle}</strong><br>${verdictBody}`, verdictTone, verdictIcon, 'mt')}
      ${claimBanner}
      ${result.failure && result.chainStatus === 'tampered' ? `<dl class="meta-list two-col mt">
        <div><dt>Broken event</dt><dd class="code-inline">${esc(result.failure.eventId || '—')} (seq ${esc(result.failure.seq ?? '—')})</dd></div>
        <div><dt>Verified before failure</dt><dd>${esc(result.verifiedEvents)}</dd></div>
        <div><dt>Stored hash</dt><dd class="code-inline" style="word-break:break-all">${esc(result.failure.storedHash || '—')}</dd></div>
        <div><dt>Recomputed hash</dt><dd class="code-inline" style="word-break:break-all">${esc(result.failure.recomputedHash || '—')}</dd></div>
        ${result.failure.expectedPrevHash !== undefined ? `<div><dt>Expected previous hash</dt><dd class="code-inline" style="word-break:break-all">${esc(result.failure.expectedPrevHash ?? 'GENESIS')}</dd></div>` : ''}
      </dl>` : ''}
      <footer class="track-foot mt">
        <a class="btn btn-secondary" href="#/track/${esc(result.complaintId)}">${icon('search')}<span>Back to public tracking</span></a>
        ${pill(`${result.verifiedEvents} / ${result.totalEvents} verified`, result.verified ? 'green' : 'red', result.verified ? 'check' : 'alert')}
      </footer>
    </article>
    ${qrBlock}
    <section class="panel mt" aria-labelledby="receipt-timeline-title">
      <h2 id="receipt-timeline-title">Cryptographic event timeline</h2>
      <p class="micro">Chronological append-only ledger events. Personal details, raw notes, staff names, and private evidence URLs are never included here.</p>
      ${events ? `<ol class="timeline mt">${events}</ol>` : '<p class="micro mt">No hash-chained events recorded yet for this complaint.</p>'}
    </section>`;
}

export async function renderVerifyReceipt(root, rawId = '') {
  const id = decodeURIComponent(rawId || '').trim().toUpperCase();
  root.innerHTML = `<div class="page">
    ${publicTopbar({fallback: 'home'})}
    <main id="main" class="narrow" tabindex="-1">
      ${heading({
        eyebrow: 'Cryptographic integrity check',
        title: 'Resolution Receipt',
        lead: 'Verify that this complaint’s recorded lifecycle history has not been silently altered since it was written.'
      })}
      <div id="verify-receipt-slot" role="status" aria-live="polite"><p class="micro">Verifying event hash chain for <strong>${esc(id)}</strong>…</p></div>
    </main>
  </div>`;
  const slot = root.querySelector('#verify-receipt-slot');
  if (!id) {
    slot.innerHTML = notice('Provide a complaint ID to verify its resolution receipt.', 'warn', 'alert', 'mt');
    return;
  }
  const mode = await reportMode();
  if (mode !== 'backend') {
    slot.innerHTML = renderReceiptHtml(null, {error: 'Cryptographic receipt verification is only available in server mode.'});
    return;
  }
  const config = await loadApiConfig();
  const pageUrl = buildVerificationPageUrl(id);
  const apiUrl = config.baseUrl ? `${config.baseUrl}/complaints/${encodeURIComponent(id)}/verify` : null;
  try {
    const result = await (await serverClient()).verifyComplaintReceipt(id);
    if (!slot.isConnected) return;
    slot.innerHTML = renderReceiptHtml(result, {pageUrl, apiUrl});
  } catch (err) {
    if (!slot.isConnected) return;
    slot.innerHTML = renderReceiptHtml(null, {pageUrl, apiUrl, error: err?.message || 'The verification server could not be reached.'});
  }
}

