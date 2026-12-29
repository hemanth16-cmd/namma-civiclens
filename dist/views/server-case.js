// A server complaint in the original case-page design (views/issue.js) for signed-in staff in server mode:
// the same shell, state strip, before/after evidence, histories, "About this case", verification panel and
// case actions, built from GET /staff/complaints/{id} and acting through the complaint-management API.
// The server decides what each person may do (allowedActions); this page only offers those actions and
// re-reads the case after every change. Private evidence opens on request because every view is logged.
import {esc, assessPriority} from '../services.js';
import {icon, categoryIcon, resolutionState, workspaceShell, heading, btn, statusPill, verificationPill, witnessSummaryPanel, priorityPill, notice, panel, panelHead, toast, fmtDate, fmtDateTime, openLightbox, empty, pill, coords} from '../ui.js';
import {inspectJpegFile} from '../exif.js';
import {distanceM} from '../address-service.js';
import {renderStampedPhoto, evidenceRef} from '../photo-stamp.js';
import {setSession, addCleanup} from '../state.js';
import {navigate, rerender} from '../router.js';
import {ApiError} from '../api-client.js';
import {staffSession} from '../staff-session.js';
import {serverClient} from '../server-records.js';
import {mountRepairCapture} from './repair-capture.js';
import {figure, geoBlock, labelOf, objectURL} from './issue.js';
import {aiSections, mountAiPanels, overlayDetections} from './staff-ai.js';

const $ = id => document.getElementById(id);
const can = (r, action) => r.allowedActions.some(a => a.action === action);
const field = (id, label, control, hint = '') => `<div class="field"><label for="${id}">${label}</label>${control}${hint ? `<small class="micro">${hint}</small>` : ''}</div>`;

/** Shown where the original page had a feature that needs data the server does not hold yet. */
const pending = text => `<p class="micro">${icon('alert', 'mini-icon')} ${text}</p>`;
const WARD_METHOD = {auto: 'from an imported ward boundary', manual: 'set by a supervisor', unverified: 'unverified'};

function signedOut() {
  staffSession.clear();
  setSession(null);
  navigate('login/official');
}

function distanceComparison(origGps, repairGps) {
  if (!origGps || !repairGps || !Number.isFinite(origGps.lat) || !Number.isFinite(origGps.lng) ||
      !Number.isFinite(repairGps.lat) || !Number.isFinite(repairGps.lng)) {
    return '';
  }
  const d = Math.round(distanceM(origGps, repairGps));
  const origAcc = Number.isFinite(origGps.accuracy) ? `±${Math.round(origGps.accuracy)} m` : 'accuracy unknown';
  const repAcc = Number.isFinite(repairGps.accuracy) ? `±${Math.round(repairGps.accuracy)} m` : 'accuracy unknown';
  if (d > 200) {
    return `<p class="pill pill-amber" style="margin-top:6px; display:inline-block;">⚠️ Repair photo is ~${d} m from reported location (reported: ${origAcc}, repair: ${repAcc}). Review recommended.</p>`;
  }
  return `<p class="micro text-muted" style="margin-top:4px;">Repair location is ~${d} m from reported location (reported: ${origAcc}, repair: ${repAcc}).</p>`;
}

export async function renderServerCase(root, id) {
  const http = await serverClient();
  const token = staffSession.get()?.token;
  if (!http || !token) return signedOut();
  let r;
  try {
    r = await http.getStaffComplaint(token, id);
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return signedOut();
    const title = err instanceof ApiError && err.status === 403 ? 'Outside your departments' : 'Case not available';
    root.innerHTML = workspaceShell({title, body: `${heading({title, lead: esc(err instanceof ApiError ? err.message : 'The case could not be loaded.')})}
      ${empty('Nothing to show', 'Check the ID, or return to the incident list.', '<a class="btn btn-secondary" href="#/official/complaints">Back to cases</a>')}`});
    return;
  }

  const solved = resolutionState(r);
  const title = `${r.category} reported by a citizen`;
  const orderRepairs = r.workOrders.flatMap(w => w.evidence.filter(e => e.phase === 'after').map(e => ({...e, order: w})));
  const repairs = (r.repairEvidence?.length ? r.repairEvidence.map(e => ({...e, order: orderRepairs.find(x => x.evidenceId === e.evidenceId)?.order})) : orderRepairs)
    .sort((a, b) => String(a.uploadedAt).localeCompare(String(b.uploadedAt)));
  const latest = repairs.at(-1);
  const activeOrder = r.workOrders.find(w => ['Open', 'In Progress'].includes(w.status));
  const team = (activeOrder || r.workOrders.at(-1))?.team || '';
  const priority = assessPriority({...r, sample: false, recurrence: 0});
  const department = r.assignment.department?.name || r.department;

  const repairHistory = repairs.length
    ? `<ol class="history-list">${repairs.slice().reverse().map(e => {
        const hasGps = e.gps && Number.isFinite(e.gps.lat) && Number.isFinite(e.gps.lng);
        const acc = hasGps && Number.isFinite(e.gps.accuracy) ? `±${Math.round(e.gps.accuracy)} m` : '';
        const src = hasGps ? (e.gps.sourceType === 'exif' ? 'photo EXIF' : (e.gps.source || 'device GPS')) : '';
        const fixTime = hasGps && e.gps.timestamp ? ` · fix ${fmtDateTime(e.gps.timestamp)}` : '';
        const captured = e.capturedAt ? `Captured ${fmtDateTime(e.capturedAt)}` : 'Capture time not recorded in the file';
        const uploaded = e.uploadedAt ? `Uploaded ${fmtDateTime(e.uploadedAt)}` : '';
        const distWarning = hasGps ? distanceComparison(r.gps, e.gps) : '';
        return `<li>
          <div class="tl-head"><strong>After-repair evidence · ${esc(e.order?.team || 'Case repair')}</strong><span class="pill">${r.status === 'Marked Resolved' ? 'Public repair evidence' : 'Staff review'}</span></div>
          <p class="micro">${e.order ? `Work order ${esc(e.order.status.toLowerCase())} · ` : ''}${uploaded}</p>
          <div class="geo-caption micro">
            ${hasGps ? `<strong>${coords(e.gps)}</strong><small>${acc ? `${acc} · ` : ''}${esc(src)}${fixTime}${e.gps.address ? ` · ${esc(e.gps.address)}` : ''}</small>` : '<strong>No GPS metadata</strong><small>Location is not verified from this file.</small>'}
            <p class="micro" style="margin:2px 0;">${esc(captured)}</p>
            ${distWarning}
          </div>
          <p class="row-actions">
            ${btn(icon('eye') + '<span>View repair photo</span>', `data-repair="${esc(e.evidenceId)}" data-order="${esc(e.order?.id || '')}"`, 'ghost', 'btn-sm')}
            ${btn(icon('download') + '<span>Stamped copy</span>', `data-stamp="${esc(e.evidenceId)}" data-order="${esc(e.order?.id || '')}"`, 'ghost', 'btn-sm')}
          </p>
        </li>`;
      }).join('')}</ol>`
    : '<p class="micro">No repair evidence has been uploaded yet.</p>';

  const verificationHistory = r.verificationLog.length
    ? `<ol class="history-list">${r.verificationLog.slice().reverse().map(e => `<li>
        <div class="tl-head"><strong>${e.type === 'response' ? `Citizen response: ${esc(e.response)}` : `Verification: ${esc(e.from || '—')} → ${esc(e.to)}`}</strong><time datetime="${esc(e.date)}">${fmtDate(e.date)}</time></div>
        ${e.note ? `<p>${esc(e.note)}</p>` : ''}<p class="micro">${e.by === 'citizen' ? 'Citizen response' : 'Civic team'} · earlier records are kept</p></li>`).join('')}</ol>`
    : '<p class="micro">No verification events yet.</p>';

  const timeline = r.timeline.slice().reverse().map(t => `<li><div class="tl-head"><strong>${esc(t.status)}</strong><time datetime="${esc(t.date)}">${fmtDate(t.date)}</time></div><p>${esc(t.text)}</p></li>`).join('');

  // The before/after figures keep the original design; the private file is fetched only on request.
  const what = r.mediaType === 'video' ? 'video' : 'photo';
  const beforeFigure = r.evidence
    ? `<figure class="evidence-figure" id="figure-before"><figcaption><span>Before · reported issue</span><span class="pill">${r.mediaType === 'video' ? 'Video' : 'Photo'}</span></figcaption>
        <div class="evidence-empty">${categoryIcon(r.category)}<p><strong>${r.shareEvidence ? 'Shared original evidence' : 'Private evidence'}</strong></p><p class="micro">Opening it records your name and the time in the access log.</p>
        ${btn(icon('eye') + `<span>View ${what}</span>`, 'data-load="before" id="staff-view-evidence"', 'primary', 'btn-sm')}</div>
        ${geoBlock(r.gps, 'No GPS metadata for this original')}</figure>`
    : figure({title: 'Before · reported issue', url: null, emptyGeo: 'No GPS metadata for this original', emptyText: 'No evidence has been uploaded for this complaint'});
  const afterFigure = latest
    ? `<figure class="evidence-figure" id="figure-after"><figcaption><span>After · repair evidence</span><span class="pill">Photo</span></figcaption>
        <div class="evidence-empty">${categoryIcon(r.category)}<p><strong>Latest repair photo</strong></p><p class="micro">Uploaded ${fmtDateTime(latest.uploadedAt)} for ${esc(latest.order?.team || 'this case')}.</p>
        ${btn(icon('eye') + '<span>View photo</span>', 'data-load="after"', 'primary', 'btn-sm')}</div>
        ${geoBlock(latest.gps, 'No GPS metadata supplied for the repair')}${distanceComparison(r.gps, latest.gps)}</figure>`
    : figure({title: 'After · repair evidence', url: null, emptyGeo: 'No GPS metadata supplied for the repair', emptyText: 'No repair evidence yet'});

  const transitions = r.allowedActions.filter(a => a.action === 'transition');
  const hasRepairPhoto = repairs.length > 0;
  const staffRole = staffSession.get()?.staff?.role || '';
  const canAttemptResolveWithoutEvidence = !hasRepairPhoto
    && !transitions.some(t => t.to === 'Marked Resolved')
    && (staffRole === 'admin'
      ? !['Marked Resolved', 'Verified Resolved', 'Disputed', 'Provisionally Closed-Unverified'].includes(r.status)
      : ['In Progress', 'Under Construction', 'Work Completed', 'Verification In Progress', 'On Hold', 'Reopened'].includes(r.status));
  const statusOptions = [
    ...transitions.map(t => `<option value="${esc(t.to)}">${esc(t.label || t.to)} → ${esc(t.to)}</option>`),
    ...(canAttemptResolveWithoutEvidence ? ['<option value="Marked Resolved">Mark resolved → Marked Resolved (requires repair photo)</option>'] : [])
  ];
  const roundsHistory = (r.resolutionRounds || []).length
    ? `<ol class="history-list">${[...r.resolutionRounds].reverse().map(rd => `<li>
        <div class="tl-head"><strong>Round ${esc(rd.roundNumber)} · ${esc(rd.outcome.replace(/_/g, ' '))}</strong><time datetime="${esc(rd.claimedAt || '')}">${fmtDateTime(rd.claimedAt)}</time></div>
        <p class="micro">Claimed by ${esc(rd.claimedBy?.displayName || 'Staff')} (${esc(rd.claimedBy?.username || '')}) · Level ${esc(rd.verificationLevel)} · Frozen evidence IDs: ${rd.evidenceIds.length ? rd.evidenceIds.map(id => `<code>${esc(id)}</code>`).join(', ') : 'none'}</p>
        ${rd.disputeReasonCode ? `<p class="micro">Disputed ${fmtDateTime(rd.disputedAt)} · Reason: <strong>${esc(rd.disputeReasonCode.replace(/_/g, ' '))}</strong>${rd.disputeNote ? ` — ${esc(rd.disputeNote)}` : ''}</p>` : ''}
        ${rd.supervisorDecision ? `<p class="micro">Supervisor decision (${esc(rd.supervisorDecidedBy?.username || 'supervisor')}): <strong>${esc(rd.supervisorDecision)}</strong> — ${esc(rd.supervisorReason || '')}</p>` : ''}
      </li>`).join('')}</ol>`
    : '<p class="micro">No closure rounds claimed yet.</p>';
  const orders = r.workOrders.map(w => `<tr data-work-order="${esc(w.id)}">
      <td>${esc(w.team)}${w.description ? `<small>${esc(w.description)}</small>` : ''}</td>
      <td>${esc(w.status)}${w.overdue ? ' <span class="pill pill-red">Overdue</span>' : ''}<small>${w.dueAt ? `Target ${fmtDate(w.dueAt)}` : 'No target date'}</small></td>
      <td class="row-actions">${w.status === 'Open' ? btn('Start', 'data-wo-to="In Progress"', 'secondary', 'btn-sm') : ''}
        ${w.status === 'In Progress' ? btn('Complete', 'data-wo-to="Completed"', 'secondary', 'btn-sm') : ''}
        ${['Open', 'In Progress'].includes(w.status) ? `${btn('Cancel', 'data-wo-to="Cancelled"', 'ghost', 'btn-sm')}
          <label class="btn btn-ghost btn-sm">${icon('upload', 'mini-icon')}<span>After photo</span><input type="file" accept="image/jpeg" data-wo-upload hidden></label>` : ''}</td></tr>`).join('');

  const adminPanel = `
    <section class="panel admin-panel" aria-labelledby="admin-title">
      ${panelHead('Case actions', '', 'Civic team only')}
      <div id="case-message" role="status" aria-live="polite"></div>
      <dl class="meta-list">
        <div><dt>Department</dt><dd>${r.assignment.department ? esc(r.assignment.department.name) : 'Not assigned (triage queue)'}</dd></div>
        <div><dt>Assigned to</dt><dd>${r.assignment.assignee ? `${esc(r.assignment.assignee.displayName)} (${esc(r.assignment.assignee.username)})` : 'Nobody yet'}</dd></div>
        <div><dt>Ward</dt><dd>${r.ward ? `${esc(r.ward.number)} · ${esc(r.ward.name)} <small>${esc(r.ward.zone.name)} zone · ${esc(WARD_METHOD[r.wardAssignmentStatus])}</small>` : 'Unverified: no ward boundary data, so it is not set automatically'}</dd></div>
        ${r.priority ? `<div><dt>Priority</dt><dd>${esc(r.priority)}${r.dueAt ? ` · due ${fmtDate(r.dueAt)}` : ''}</dd></div>` : ''}
      </dl>
      ${can(r, 'set_ward') ? `<form id="ward-form" class="stack mt">
        <h3>${r.ward ? 'Change ward' : 'Set ward'} <span class="optional">Audited · the reported GPS is kept</span></h3>
        ${field('case-ward', 'Ward', '<select id="case-ward" required><option value="">Loading your wards…</option></select>')}
        ${field('case-ward-reason', 'How the ward was confirmed', '<input id="case-ward-reason" required maxlength="500" placeholder="For example: GPS point checked against the ward map">')}
        <div class="row-actions"><button type="submit" class="btn btn-secondary">${icon('pin')}<span>Save ward</span></button></div>
      </form>` : ''}
      ${statusOptions.length ? `<form id="case-form" class="stack" novalidate>
        ${field('case-status', 'Lifecycle status', `<select id="case-status" name="to">${statusOptions.join('')}</select>`, `Now: ${esc(r.status)}.${!hasRepairPhoto ? ' Repair evidence is required before marking resolved.' : ' Only the changes the server allows you are listed.'}`)}
        ${field('case-explanation', 'Public explanation <span class="optional">Shown in public tracking · required for some changes</span>', '<textarea id="case-explanation" rows="2" maxlength="500" placeholder="What the public should know about this change"></textarea>')}
        <div class="row-actions"><button type="submit" class="btn btn-primary">${icon('check')}<span>Save status change</span></button></div>
      </form>` : pending(r.status === 'Disputed' ? 'This closure is contested. Use the supervisor dispute decision panel below.' : 'No status change is available to you at this stage.')}
      ${can(r, 'decide_dispute') ? `<form id="dispute-decision-form" class="stack mt">
        <h3>Decide contested dispute</h3>
        ${field('dispute-decision', 'Decision', '<select id="dispute-decision" required><option value="uphold">Uphold dispute → Reopened (send back for rework)</option><option value="reject">Reject dispute → Marked Resolved (awaiting verification, history kept)</option></select>')}
        ${field('dispute-reason', 'Reason <span class="optional">Public · preserved with the round</span>', '<textarea id="dispute-reason" rows="2" maxlength="500" required placeholder="Explain the supervisor decision"></textarea>')}
        <div class="row-actions"><button type="submit" class="btn btn-primary">${icon('scale')}<span>Record decision</span></button></div>
      </form>` : (r.status === 'Disputed' ? notice('<strong>Contested closure:</strong> requires review by a different supervisor or administrator. The officer who claimed closure cannot decide their own dispute.', 'warn', 'alert', 'mt') : '')}
      ${can(r, 'provisional_close') ? `<form id="provisional-close-form" class="stack mt">
        <h3>Silence after confirmation window</h3>
        <p class="micro">Marks this case <strong>Provisionally Closed-Unverified</strong> with verification <strong>Unconfirmed</strong>. Silence never counts as confirmation or verified resolution.</p>
        ${field('provisional-reason', 'Reason', '<input id="provisional-reason" maxlength="500" required placeholder="e.g. No citizen response after 7-day confirmation window">')}
        <div class="row-actions"><button type="submit" class="btn btn-secondary">${icon('clock')}<span>Provisionally close (unverified)</span></button></div>
      </form>` : ''}
      ${can(r, 'assign') ? `<form id="assign-form" class="stack mt">
        <h3>${r.assignment.department ? 'Reassign' : 'Assign'}</h3>
        ${field('case-department', 'Department', '<select id="case-department" required><option value="">Loading…</option></select>')}
        ${field('case-assignee', 'Staff username <span class="optional">Optional · officials must be members of the department</span>', '<input id="case-assignee" autocomplete="off" spellcheck="false" maxlength="64">')}
        ${field('case-reason', `Reason${r.assignment.department ? '' : ' <span class="optional">Optional</span>'}`, `<input id="case-reason" maxlength="500" ${r.assignment.department ? 'required' : ''}>`)}
        <div class="row-actions"><button type="submit" class="btn btn-secondary">${icon('user')}<span>Save assignment</span></button></div>
      </form>` : ''}
      ${can(r, 'add_public_update') ? `<form id="update-form" class="stack mt">
        ${field('case-public', 'Public update <span class="optional">Visible to the public timeline</span>', '<textarea id="case-public" rows="2" maxlength="500" required placeholder="What the public should know about progress"></textarea>')}
        <label class="check"><input type="checkbox" id="case-public-dept"> <span>This is a department response</span></label>
        <div class="row-actions"><button type="submit" class="btn btn-secondary">${icon('message')}<span>Publish update</span></button></div>
      </form>` : ''}
      <h3 class="mt">Internal notes <span class="optional">Staff only · never shown publicly</span></h3>
      ${r.notes.length ? `<ol class="history-list">${r.notes.slice().reverse().map(n => `<li><div class="tl-head"><strong>${esc(n.author?.displayName || 'Staff')}</strong><time datetime="${esc(n.createdAt)}">${fmtDateTime(n.createdAt)}</time></div><p>${esc(n.body)}</p></li>`).join('')}</ol>` : '<p class="micro">No internal notes.</p>'}
      ${can(r, 'add_note') ? `<form id="note-form" class="stack">
        ${field('case-internal', 'Add an internal note', '<textarea id="case-internal" rows="2" maxlength="2000" required></textarea>')}
        <div class="row-actions"><button type="submit" class="btn btn-secondary">Save note</button></div>
      </form>` : ''}
      ${can(r, 'request_reinspection') ? `<form id="reinspect-form" class="stack mt">
        ${field('case-note', 'Verification note <span class="optional">Required when requesting reinspection · public</span>', '<textarea id="case-note" rows="2" maxlength="500" required></textarea>')}
        <label class="check"><input type="checkbox" id="case-reopen"> <span>Also reopen the complaint (back to In Progress)</span></label>
        <div class="row-actions"><button type="submit" class="btn btn-secondary">${icon('refresh')}<span>Request reinspection</span></button></div>
      </form>` : ''}
    </section>
    <section class="panel" aria-labelledby="repair-title">
      ${panelHead('Work orders and repair evidence', '', 'Kept as history')}
      ${orders ? `<div class="table-wrap"><table class="data-table" id="work-orders"><caption class="sr-only">Work orders for ${esc(r.id)}</caption>
          <thead><tr><th scope="col">Team</th><th scope="col">Status</th><th scope="col">Actions</th></tr></thead><tbody>${orders}</tbody></table></div>
        ${field('wo-note', 'Completion note or cancellation reason', '<input id="wo-note" maxlength="1000">', 'Required to complete or cancel. Kept with the work order.')}`
        : '<p class="micro">No work orders yet.</p>'}
      ${can(r, 'create_work_order') ? `<form id="work-form" class="stack mt">
        <h3>Create a work order</h3>
        ${field('wo-team', 'Responsible team', '<input id="wo-team" required maxlength="120" placeholder="Ward maintenance team">')}
        ${field('wo-due', 'Target date', '<input id="wo-due" type="date">')}
        ${field('wo-instructions', 'Instructions for the team', '<textarea id="wo-instructions" rows="2" maxlength="1000" placeholder="Scope, safety precautions and how to confirm completion."></textarea>')}
        <div class="row-actions"><button class="btn btn-primary" type="submit">${icon('plus')}<span>Create work order</span></button></div>
      </form>` : pending('Assign the complaint before creating a work order.')}
      <a class="inline-link" href="#/official/workorders">${icon('wrench')}<span>All work orders</span></a>
    </section>`;

  const aside = `
    <section class="panel" aria-labelledby="about-title">
      <h2 id="about-title">About this case</h2>
      <p>${r.description ? esc(r.description) : '<span class="micro">No description given.</span>'}</p>
      <dl class="meta-list">
        <div><dt>Department</dt><dd>${esc(department)}</dd></div>
        <div><dt>Team</dt><dd>${esc(team || 'Awaiting assignment')}</dd></div>
        <div><dt>Neighbourhood</dt><dd>${esc(r.area)}</dd></div>
        <div><dt>Reported</dt><dd>${fmtDate(r.created)}${r.captureSource ? ` · ${esc(r.captureSource)}` : ''}</dd></div>
        <div><dt>Priority</dt><dd>${priorityPill(priority.band)} <small class="micro">Score ${priority.score} · evidence ${esc(priority.confidence)}</small></dd></div>
        <div><dt>Visibility</dt><dd>${r.shareEvidence ? 'Shared with community' : 'Private to reporter and staff'}</dd></div>
      </dl>
      <details class="explain"><summary>How this score is built</summary><ul class="contrib">${Object.entries(priority.contributions).map(([k, val]) => `<li><span>${esc(labelOf(k))}</span><strong>${val} pts</strong></li>`).join('')}</ul><p class="micro">Exposure: ${esc(priority.exposureSource)}. Weights are initial expert assumptions, not calibrated values.</p></details>
    </section>
    <section class="panel" aria-labelledby="verify-title">
      ${panelHead('Does the repair hold up?', '', 'Separate from official status')}
      <p class="micro">Lifecycle: ${statusPill(r.status)} Verification: ${verificationPill(r.verification)}</p>
      <p class="micro">${r.status === 'Marked Resolved' ? 'The reporter can confirm or dispute the repair (with a reason code) from public tracking or My Complaints.' : r.status === 'Disputed' ? 'Closure is disputed and awaiting a supervisor decision.' : r.status === 'Provisionally Closed-Unverified' ? 'No citizen response was received (unconfirmed, not verified). Remains challengeable.' : r.status === 'Verified Resolved' ? 'Level 1 confirmed (submitted repair evidence + complainant confirmation; forensic & neighbourhood checks pending).' : 'Citizen confirmation opens after the civic team marks this case resolved.'}</p>
      <p class="micro mt">Green circles show administrative completion only. A dispute or reinspection keeps the case red on the map.</p>
    </section>
    ${adminPanel}`;

  root.innerHTML = workspaceShell({title, body: `
    ${heading({eyebrow: `${esc(r.id)} · ${esc(r.category)}`, title: esc(title), lead: `${esc(r.area)} · ${esc(department)}`, actions: `<a class="btn btn-secondary" href="#/official/map">${icon('pin')}<span>View on map</span></a>`})}
    <div class="state-strip ${solved.className}">
      <span class="state-symbol" aria-hidden="true">${categoryIcon(r.category)}</span>
      <div class="state-text"><p class="state-label"><strong>${esc(solved.label)}</strong></p><p class="state-sub">${statusPill(r.status)} ${verificationPill(r.verification)}</p></div>
      <span class="pill">${icon('shield', 'pill-icon')}<span>CivicLens server</span></span>
    </div>
    <div class="detail-layout">
      <div class="stack">
        <section class="panel evidence-panel" aria-labelledby="evidence-title">
          ${panelHead('Before and after', pill(r.verification, r.verification === 'Disputed' ? 'red' : 'neutral'), 'Case evidence')}
          <p class="micro">Original report and repair evidence stay linked to this case. Geo-tags show the source; a missing tag is stated, not filled in. Repair photos are labelled <strong>submitted repair evidence</strong> until forensic checks are implemented.</p>
          <div class="evidence-pair" id="staff-evidence-view">${beforeFigure}<div class="repair-column">${afterFigure}
            <div class="repair-toolbar" aria-label="Add after-repair evidence">
              <button type="button" class="btn btn-secondary" id="case-repair-upload-button">${icon('upload')}<span>Upload repair photo</span></button>
              <input type="file" id="case-repair-upload" accept="image/jpeg" hidden>
              ${btn(icon('camera') + '<span>Take repair photo</span>', 'id="case-repair-camera"', 'primary')}
            </div>
            <p class="micro">Repair photos become visible to everyone in public tracking when this case is marked resolved (not while disputed or reopened). Original private evidence is never published publicly.</p>
            <div id="repair-capture-slot"></div><div id="repair-message" role="status" aria-live="polite"></div>
          </div></div>
          ${witnessSummaryPanel(r.witnessSummary)}
          <h3 class="mt">Resolution rounds</h3>
          ${roundsHistory}
          <h3 class="mt">Repair history</h3>
          ${repairHistory}
          <h3 class="mt">Verification history</h3>
          ${verificationHistory}
        </section>
        <section class="panel" id="case-integrity" aria-label="Evidence integrity preliminary checks">
          ${integrityPanel(r, staffRole)}
        </section>
        <section class="panel" id="case-ai" aria-label="AI analysis and repair verification">
          ${aiSections()}
        </section>
        <section class="panel" aria-labelledby="reviews-title">
          ${panelHead('Community reviews', pill('Not on the server yet'), 'Neighbourhood perspective')}
          ${empty('Community reviews need resident accounts', 'The CivicLens server has no resident sign-in yet, so neighbours cannot post reviews here. Citizens confirm or dispute a repair from public tracking.')}
        </section>
        ${duplicatePanel(r)}
        <section class="panel" aria-labelledby="timeline-title">
          ${panelHead('Progress timeline', '', 'Public updates')}
          ${timeline ? `<ol class="timeline">${timeline}</ol>` : '<p class="micro">No updates yet.</p>'}
        </section>
        <section class="panel" aria-labelledby="history-title">
          ${panelHead('Assignment history and audit', '', 'Staff only')}
          ${r.assignmentHistory.length ? `<ol class="history-list">${r.assignmentHistory.slice().reverse().map(h => `<li><div class="tl-head"><strong>${esc(h.department)}${h.assignee ? ` · ${esc(h.assignee)}` : ''}</strong><time datetime="${esc(h.at)}">${fmtDateTime(h.at)}</time></div><p class="micro">${h.reason ? esc(h.reason) : 'No reason given'} · by ${esc(h.by)}</p></li>`).join('')}</ol>` : '<p class="micro">Not assigned yet.</p>'}
          <h3 class="mt">Ward history</h3>
          ${r.wardHistory.length ? `<ol class="history-list">${r.wardHistory.slice().reverse().map(h => `<li><div class="tl-head"><strong>${h.to ? `Ward ${esc(h.to)}` : 'No ward'} · ${esc(WARD_METHOD[h.method])}</strong><time datetime="${esc(h.at)}">${fmtDateTime(h.at)}</time></div><p class="micro">${h.from ? `From ward ${esc(h.from)} · ` : ''}${esc(h.reason)}${h.by ? ` · by ${esc(h.by)}` : ''}</p></li>`).join('')}</ol>` : '<p class="micro">No ward decision recorded.</p>'}
          ${r.allocations.length ? `<h3 class="mt">Allocations</h3><ol class="history-list">${r.allocations.slice().reverse().map(a => `<li><div class="tl-head"><strong>${esc(a.kind === 'reallocated' ? 'Reallocated' : 'Allocated')} to ${esc(a.to.assignee || '—')} · ${esc(a.to.priority || '')}${a.to.dueAt ? ` · due ${fmtDate(a.to.dueAt)}` : ''}</strong><time datetime="${esc(a.at)}">${fmtDateTime(a.at)}</time></div><p class="micro">${a.from.assignee ? `Previously ${esc(a.from.assignee)} · ` : ''}${esc(a.reason)} · by ${esc(a.by)}</p></li>`).join('')}</ol>` : ''}
          <h3 class="mt">Evidence access log</h3>
          <div id="staff-access-log"><p class="micro">${r.evidence ? 'Loading…' : 'No evidence, so no access.'}</p></div>
          <h3 class="mt">Audit trail</h3>
          <div id="case-audit">${btn('Show audit trail', 'id="case-load-audit"', 'ghost', 'btn-sm')} <span class="micro">Supervisors and admins.</span></div>
        </section>
      </div>
      <aside class="stack side-col">${aside}</aside>
    </div>`});

  wire(root, http, r, latest);
}

function wire(root, http, r, latest) {
  const token = () => staffSession.get()?.token;
  const message = $('case-message');
  const fail = (err, slot = message) => {
    if (err instanceof ApiError && err.status === 401) return signedOut();
    if (slot?.isConnected) slot.innerHTML = notice(esc(err instanceof ApiError ? err.message : 'The request failed.'), 'error', 'alert');
  };
  const run = async (button, fn, done) => {
    if (button) button.disabled = true;
    if (message) message.innerHTML = '';
    try {
      await fn();
      toast(done, 'success');
      rerender();  // re-read the case from the server
    } catch (err) {
      if (button) button.disabled = false;
      fail(err);
    }
  };
  const value = id => ($(id)?.value || '').trim();
  wireDuplicates(http, r, run, fail);
  wireIntegrity(root, http, r, run, fail, token);

  // Evidence: fetched only on request; each view is written to the access log by the server.
  const show = async (slotId, load, mediaType, gps, captured, uploaded, label, titleText) => {
    const fig = $(slotId);
    fig.querySelector('button')?.setAttribute('disabled', '');
    try {
      const blob = await load();
      if (!fig.isConnected) return;
      fig.outerHTML = figure({title: titleText, url: objectURL(blob), mediaType: blob.type.startsWith('video/') ? 'video' : mediaType, gps, emptyGeo: 'No GPS metadata', captured, uploaded, label, altText: titleText});
      root.querySelectorAll('[data-enlarge]').forEach(b => b.onclick = () => openLightbox(b.dataset.enlarge, b.dataset.alt));
      loadAccessLog(http, r);
    } catch (err) {
      fig.querySelector('button')?.removeAttribute('disabled');
      fail(err, fig.querySelector('.evidence-empty'));
    }
  };
  // AI analysis and repair verification (app/ai): suggestions for staff, loaded with the staff session.
  // The before/after viewers use the same staff evidence endpoints, so each view is in the access log.
  const showInto = async (target, load, evidenceId, alt) => {
    target.innerHTML = '<p class="micro" role="status">Loading evidence…</p>';
    try {
      const blob = await load();
      if (!target.isConnected) return;
      const url = objectURL(blob);
      target.innerHTML = blob.type.startsWith('video/')
        ? `<video class="receipt-media" controls playsinline src="${url}" aria-label="${esc(alt)}"></video>`
        : `<img class="receipt-media" src="${url}" alt="${esc(alt)}">`;
      overlayDetections(target, evidenceId);
      target.insertAdjacentHTML('beforeend', '<p class="micro">Viewing is recorded in the evidence access log.</p>');
      loadAccessLog(http, r);
    } catch (err) {
      fail(err, target);
    }
  };
  mountAiPanels(http, r, {
    onError: (err, slot) => fail(err, slot),
    viewOriginal: (target, evidenceId) => showInto(target, () => http.fetchStaffEvidence(token(), r.id), evidenceId, 'Original evidence'),
    viewAfter: (target, workOrderId, evidenceId) => showInto(target, () => (workOrderId ? http.fetchWorkOrderEvidence(token(), workOrderId, evidenceId) : http.fetchCaseRepairEvidence(token(), r.id, evidenceId)), evidenceId, 'After-repair evidence')
  });

  root.querySelector('[data-load="before"]')?.addEventListener('click', () => show('figure-before', () => http.fetchStaffEvidence(token(), r.id),
    r.mediaType, r.gps, r.capturedAt, r.uploadedAt, 'Reported', 'Before — reported issue'));
  root.querySelector('[data-load="after"]')?.addEventListener('click', () => show('figure-after', () => (latest.order ? http.fetchWorkOrderEvidence(token(), latest.order.id, latest.evidenceId) : http.fetchCaseRepairEvidence(token(), r.id, latest.evidenceId)),
    'photo', latest.gps, latest.capturedAt, latest.uploadedAt, 'Repair', 'After — repair evidence'));
  root.querySelectorAll('[data-repair]').forEach(b => b.addEventListener('click', async () => {
    try {
      const blob = await (b.dataset.order ? http.fetchWorkOrderEvidence(token(), b.dataset.order, b.dataset.repair) : http.fetchCaseRepairEvidence(token(), r.id, b.dataset.repair));
      openLightbox(objectURL(blob), 'Repair evidence');
      loadAccessLog(http, r);
    } catch (err) { fail(err); }
  }));
  root.querySelectorAll('[data-stamp]').forEach(b => b.addEventListener('click', async () => {
    b.setAttribute('disabled', '');
    try {
      const evId = b.dataset.stamp;
      const orderId = b.dataset.order;
      const blob = await (orderId ? http.fetchWorkOrderEvidence(token(), orderId, evId) : http.fetchCaseRepairEvidence(token(), r.id, evId));
      const evItem = repairs.find(x => x.evidenceId === evId);
      const ref = await evidenceRef(blob);
      const stampedBlob = await renderStampedPhoto(blob, {
        complaintId: r.id,
        evidenceRef: ref,
        includeLocation: true,
        gps: evItem?.gps || null,
        address: evItem?.gps?.address || null,
        capturedAt: evItem?.capturedAt || evItem?.uploadedAt || null
      });
      openLightbox(objectURL(stampedBlob), 'Stamped repair evidence');
      loadAccessLog(http, r);
    } catch (err) { fail(err); } finally { b.removeAttribute('disabled'); }
  }));
  if (r.evidence) loadAccessLog(http, r);

  const uploadRepair = async (file, userMeta = null) => {
    const slot = $('repair-message');
    const controls = root.querySelectorAll('.repair-toolbar input, .repair-toolbar button');
    controls.forEach(el => { el.disabled = true; });
    if (slot) slot.textContent = 'Uploading repair evidence…';
    try {
      if (!file || file.type !== 'image/jpeg') throw new Error('Choose a JPEG photo. Use Take repair photo to capture a JPEG.');
      if (file.size > 20 * 1024 * 1024) throw new Error('Choose a photo smaller than 20 MB.');
      let meta = userMeta;
      if (!meta) {
        const info = await inspectJpegFile(file);
        meta = {};
        if (info.gps && Number.isFinite(info.gps.lat) && Number.isFinite(info.gps.lng)) {
          meta.gps = {lat: info.gps.lat, lng: info.gps.lng, accuracy: null, source: 'EXIF', sourceType: 'gps'};
        }
        if (info.captureTime) {
          meta.capturedAt = info.captureTime;
        }
      }
      await http.uploadCaseRepairEvidence(token(), r.id, file, meta);
      toast('Repair photo saved. It will be public once the case is marked resolved.', 'success');
      rerender();
    } catch (err) {
      controls.forEach(el => { el.disabled = false; });
      if (slot?.isConnected) slot.innerHTML = notice(esc(err.message || 'The repair photo could not be uploaded.'), 'error', 'alert');
    }
  };
  $('case-repair-upload-button')?.addEventListener('click', () => $('case-repair-upload').click());
  $('case-repair-upload')?.addEventListener('change', e => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (file) uploadRepair(file);
  });
  let closeCamera = null;
  addCleanup(() => closeCamera?.());
  $('case-repair-camera')?.addEventListener('click', () => {
    closeCamera?.();
    closeCamera = mountRepairCapture($('repair-capture-slot'), uploadRepair);
  });

  $('case-form')?.addEventListener('submit', e => {
    e.preventDefault();
    const to = value('case-status');
    run(e.submitter, () => http.transitionComplaint(token(), r.id, {to, expectedStatus: r.status, explanation: value('case-explanation')}), `Status changed to ${to}.`);
  });
  $('dispute-decision-form')?.addEventListener('submit', e => {
    e.preventDefault();
    const decision = value('dispute-decision');
    run(e.submitter, () => http.decideDispute(token(), r.id, {decision, reason: value('dispute-reason'), expectedStatus: r.status}),
      decision === 'uphold' ? 'Dispute upheld; complaint reopened.' : 'Dispute rejected; returned to awaiting verification.');
  });
  $('provisional-close-form')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.provisionalClose(token(), r.id, {reason: value('provisional-reason'), expectedStatus: r.status}),
      'Provisionally closed as unverified (Unconfirmed).');
  });
  const departments = $('case-department');
  if (departments) {
    http.listDepartments(token()).then(list => {
      if (!departments.isConnected) return;
      departments.innerHTML = '<option value="">Choose a department</option>' + list.map(d => `<option value="${esc(d.code)}" ${r.assignment.department?.code === d.code ? 'selected' : ''}>${esc(d.name)}</option>`).join('');
    }).catch(err => fail(err));
  }
  if ($('ward-form')) {
    http.supervisorScope(token()).then(scope => {
      const select = $('case-ward');
      if (!select?.isConnected) return;
      select.innerHTML = '<option value="">Choose a ward</option>' + scope.zones.map(z => `<optgroup label="${esc(z.name)} zone">${z.wards.map(w =>
        `<option value="${w.number}" ${r.ward?.number === w.number ? 'selected' : ''}>${w.number} · ${esc(w.name)}</option>`).join('')}</optgroup>`).join('');
    }).catch(err => fail(err));
  }
  $('ward-form')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.setComplaintWard(token(), r.id, {ward: Number(value('case-ward')), reason: value('case-ward-reason')}), 'Ward saved.');
  });
  $('assign-form')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.assignComplaint(token(), r.id, {department: value('case-department'), assignee: value('case-assignee').toLowerCase() || null,
      reason: value('case-reason'), expectedStatus: r.status}), 'Assignment saved.');
  });
  $('update-form')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.addPublicUpdate(token(), r.id, {text: value('case-public'), kind: $('case-public-dept').checked ? 'department_response' : 'progress'}), 'Public update published.');
  });
  $('note-form')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.addStaffNote(token(), r.id, value('case-internal')), 'Internal note saved.');
  });
  $('reinspect-form')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.requestReinspection(token(), r.id, {note: value('case-note'), reopen: $('case-reopen').checked, expectedStatus: r.status}),
      'Reinspection requested. Earlier records are kept.');
  });
  $('work-form')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.createWorkOrder(token(), r.id, {team: value('wo-team'), dueAt: value('wo-due') || null, description: value('wo-instructions')}),
      'Work order created.');
  });
  $('work-orders')?.addEventListener('click', e => {
    const to = e.target.closest('[data-wo-to]')?.dataset.woTo;
    const row = e.target.closest('[data-work-order]');
    const order = row && r.workOrders.find(w => w.id === row.dataset.workOrder);
    if (to && order) run(e.target.closest('button'), () => http.changeWorkOrder(token(), order.id, {to, expectedStatus: order.status, note: value('wo-note')}),
      `Work order ${to === 'In Progress' ? 'started' : to.toLowerCase()}.`);
  });
  $('work-orders')?.addEventListener('change', async e => {
    const file = e.target.closest('[data-wo-upload]')?.files?.[0];
    const orderId = e.target.closest('[data-work-order]')?.dataset.workOrder;
    if (file && orderId) {
      const info = await inspectJpegFile(file);
      const meta = {};
      if (info.gps && Number.isFinite(info.gps.lat) && Number.isFinite(info.gps.lng)) {
        meta.gps = {lat: info.gps.lat, lng: info.gps.lng, accuracy: null, source: 'EXIF', sourceType: 'gps'};
      }
      if (info.captureTime) {
        meta.capturedAt = info.captureTime;
      }
      run(null, () => http.uploadRepairEvidence(token(), orderId, file, meta), 'After-repair photo uploaded.');
    }
  });
  $('case-load-audit')?.addEventListener('click', async () => {
    const slot = $('case-audit');
    try {
      const entries = await http.getAuditTrail(token(), r.id);
      if (!slot.isConnected) return;
      slot.innerHTML = entries.length
        ? `<ol class="history-list">${entries.map(a => `<li><div class="tl-head"><strong>${esc(a.action.replace(/_/g, ' '))}</strong><time datetime="${esc(a.at)}">${fmtDateTime(a.at)}</time></div><p class="micro">${esc(a.actorType === 'staff' ? `${a.actorName || ''} (${a.actor || ''})` : a.actorType)}</p></li>`).join('')}</ol>`
        : '<p class="micro">No audit entries yet.</p>';
    } catch (err) { fail(err, slot); }
  });
}

// ---------- Evidence Integrity Score (Task 3): preliminary checks for human review ----------

const CHECK_TONES = {pass: 'green', warning: 'coral', fail: 'red', not_available: 'neutral'};
const OUTCOME_TONES = {
  passes_preliminary_checks: 'green',
  request_better_evidence: 'coral',
  flagged_for_human_inspection: 'red',
  not_assessed_video: 'neutral'
};

export function integrityPanel(r, staffRole = '') {
  const assessments = r.integrityAssessments || [];
  const acks = r.integrityAcknowledgements || [];
  const unacked = r.unacknowledgedFlags || [];
  const isSup = ['supervisor', 'admin'].includes(staffRole);
  if (!assessments.length) {
    return `${panelHead('Evidence integrity (preliminary checks)', pill('Not assessed yet'), 'Preliminary checks')}
      <p class="micro">Upload submitted repair evidence to run deterministic preliminary checks. Illustrative prototype weights, not validated forensic probabilities.</p>`;
  }
  const latest = assessments[0];
  const scoreText = latest.overallScore != null ? `${latest.overallScore.toFixed(1)} / 100` : 'N/A';
  const rows = (latest.checks || []).map(c => {
    const tone = CHECK_TONES[c.status] || 'neutral';
    const matches = Array.isArray(c.measurement?.matches) && c.measurement.matches.length
      ? `<br><span class="micro">Matches: ${c.measurement.matches.map(m => `${esc(m.complaintId)} (${esc(m.evidenceId)}, ${esc(m.matchType)})`).join(', ')}</span>`
      : '';
    return `<tr>
      <th scope="row">${esc(c.name)}</th>
      <td>${pill(c.status.replace(/_/g, ' '), tone)}</td>
      <td>${c.originalWeight.toFixed(0)}%</td>
      <td>${c.availability === 'available' ? `${c.effectiveWeight.toFixed(2)}%` : '—'}</td>
      <td>${c.score != null ? c.score.toFixed(1) : '—'}</td>
      <td>${c.availability === 'available' ? c.weightedContribution.toFixed(2) : '—'}</td>
      <td>${esc(c.explanation)}${matches}</td>
    </tr>`;
  }).join('');
  const flagBoxes = unacked.length
    ? unacked.map(f => `<div class="notice notice-warn mt" role="note">
        ${icon('alert', 'notice-icon')}
        <div>
          <strong>Flagged for human inspection</strong> · Evidence <code class="code-inline">${esc(f.evidenceId)}</code>${f.roundNumber != null ? ` · Round ${esc(f.roundNumber)}` : ''}
          <ul>${f.inspectionFlags.map(msg => `<li>${esc(msg)}</li>`).join('')}</ul>
          ${isSup ? `<form class="stack mt" data-ei-ack="${esc(f.assessmentId)}">
            <label class="micro" for="ei-note-${esc(f.assessmentId)}">Supervisor acknowledgement note (required before verifying or rejecting dispute)</label>
            <input id="ei-note-${esc(f.assessmentId)}" maxlength="500" required placeholder="Describe what you inspected and why you are proceeding">
            <div class="row-actions"><button type="submit" class="btn btn-secondary btn-sm">${icon('check')}<span>Acknowledge flag</span></button></div>
          </form>` : '<p class="micro mt">A supervisor or admin must acknowledge this flag before verifying or rejecting a dispute.</p>'}
        </div>
      </div>`).join('')
    : '';
  const history = assessments.length > 1
    ? `<details class="mt"><summary>Assessment history (${assessments.length} immutable records)</summary>
        <ol class="history-list mt">${assessments.map(a => `<li><div class="tl-head"><strong>${esc(a.label)}${a.overallScore != null ? ` · ${a.overallScore.toFixed(1)}/100` : ''}</strong><time datetime="${esc(a.assessedAt)}">${fmtDateTime(a.assessedAt)}</time></div>
          <p class="micro">Assessment <code class="code-inline">${esc(a.assessmentId)}</code> · Evidence <code class="code-inline">${esc(a.evidenceId)}</code> · ${esc(a.algorithmVersion)}${a.eventId ? ` · Event <code class="code-inline">${esc(a.eventId)}</code>` : ''}${a.acknowledged ? ' · Acknowledged' : ''}</p></li>`).join('')}</ol>
      </details>`
    : '';
  const ackList = acks.length
    ? `<details class="mt"><summary>Supervisor acknowledgements (${acks.length})</summary>
        <ol class="history-list mt">${acks.map(k => `<li><div class="tl-head"><strong>${esc(k.acknowledgedBy?.displayName || k.acknowledgedBy?.username || 'Supervisor')}</strong><time datetime="${esc(k.acknowledgedAt)}">${fmtDateTime(k.acknowledgedAt)}</time></div>
          <p class="micro">${esc(k.note)} · Evidence <code class="code-inline">${esc(k.evidenceId)}</code></p></li>`).join('')}</ol>
      </details>`
    : '';
  return `${panelHead('Evidence integrity (preliminary checks)', pill(latest.label, OUTCOME_TONES[latest.outcome] || 'neutral'), 'Preliminary checks')}
    <p class="micro"><strong>Evidence Integrity Score:</strong> ${esc(scoreText)} · Evidence <code class="code-inline">${esc(latest.evidenceId)}</code> · Algorithm <code class="code-inline">${esc(latest.algorithmVersion)}</code></p>
    <p class="micro"><em>${esc(latest.disclaimer || 'Illustrative prototype weights, not validated forensic probabilities.')}</em></p>
    ${flagBoxes}
    ${rows ? `<div class="table-wrap mt"><table class="data-table"><caption class="sr-only">Evidence integrity checks</caption>
      <thead><tr><th scope="col">Check</th><th scope="col">Result</th><th scope="col">Original weight</th><th scope="col">Effective weight</th><th scope="col">Score</th><th scope="col">Contribution</th><th scope="col">Explanation</th></tr></thead>
      <tbody>${rows}</tbody></table></div>` : `<p class="micro mt">${esc(latest.label)} — automated image checks apply only to still JPEG photos.</p>`}
    <div class="row-actions mt">
      ${btn(icon('refresh') + '<span>Reassess latest repair evidence</span>', `data-ei-reassess="${esc(latest.evidenceId)}"`, 'secondary', 'btn-sm')}
    </div>
    ${history}${ackList}`;
}

function wireIntegrity(root, http, r, run, fail, token) {
  const host = root.querySelector('#case-integrity');
  if (!host) return;
  host.querySelectorAll('[data-ei-reassess]').forEach(button => {
    button.addEventListener('click', () => run(button,
      () => http.reassessEvidenceIntegrity(token(), r.id, button.dataset.eiReassess),
      'New preliminary evidence assessment recorded.'));
  });
  host.querySelectorAll('[data-ei-ack]').forEach(form => {
    form.addEventListener('submit', e => {
      e.preventDefault();
      const assessmentId = form.dataset.eiAck;
      const note = form.querySelector('input')?.value.trim() || '';
      if (!note) return;
      run(e.submitter,
        () => http.acknowledgeIntegrityFlag(token(), r.id, {assessmentId, note}),
        'Inspection flag acknowledged.');
    });
  });
}

// ---------- Duplicate review (Workstream 2): suggestions only; merging needs a supervisor ----------

const LABEL_TEXT = {likely_duplicate: 'Likely duplicate', possible_duplicate: 'Possible duplicate', recurrence: 'Recurrence after a fix', nearby_separate: 'Probably a separate issue'};

function duplicatePanel(r) {
  if (r.mergedInto) {
    const active = r.merges.find(m => m.duplicate === r.id && !m.revertedAt);
    return `<section class="panel" aria-labelledby="dup-title">
      ${panelHead('Merged report', '', 'Duplicate review')}
      ${notice(`This report was merged into <a class="inline-link code-inline" href="#/issue/${esc(r.mergedInto)}">${esc(r.mergedInto)}</a> as a report of the same issue${active ? ` by ${esc(active.by)}: “${esc(active.reason)}”` : ''}. Manage it there; this record and its evidence are kept.`, 'info', 'alert')}
      ${can(r, 'revert_merge') && active ? `<form id="dup-revert" class="stack" data-merge="${esc(active.id)}">
        ${field('dup-revert-reason', 'Reason for reverting', '<input id="dup-revert-reason" maxlength="500" required>')}
        <div class="row-actions">${btn('Revert merge', 'type="submit"', 'secondary', 'btn-sm')}</div></form>` : ''}
    </section>`;
  }
  const linked = r.merges.filter(m => m.canonical === r.id && !m.revertedAt);
  if (!linked.length && !can(r, 'review_duplicates')) return '';
  return `<section class="panel" aria-labelledby="dup-title" id="dup-panel">
    ${panelHead('Possible duplicates', '', 'Suggestions only')}
    ${linked.length ? `<p class="micro">Reports merged into this complaint: ${linked.map(m => `<a class="inline-link code-inline" href="#/issue/${esc(m.duplicate)}">${esc(m.duplicate)}</a>`).join(', ')}.</p>` : ''}
    ${can(r, 'review_duplicates') ? `<p class="micro">From location (against GPS accuracy), category, time, wording and identical files. Nothing is merged without a supervisor.</p>
      <div class="row-actions">${btn(icon('search') + '<span>Find possible duplicates</span>', 'id="dup-find"', 'secondary', 'btn-sm')}</div>
      <div id="dup-list" class="mt" role="status" aria-live="polite"></div>` : ''}
  </section>`;
}

function candidateRow(r, c) {
  const factors = c.factors.map(f => `<li><span>${esc(f.name)}: ${esc(f.detail)}</span><strong>${Math.round(f.contribution * 100)} pts</strong></li>`).join('');
  return `<li class="panel" data-candidate="${esc(c.id)}">
    <div class="tl-head"><strong><a class="inline-link code-inline" href="#/issue/${esc(c.id)}">${esc(c.id)}</a> · ${esc(LABEL_TEXT[c.label] || c.label)}</strong>
      <span>${Math.round(c.score * 100)}% · ${Math.round(c.distanceM)} m away</span></div>
    <p class="micro">${esc(c.category)} · ${esc(c.area)} · ${esc(c.status)} · reported ${c.created ? fmtDate(c.created) : '—'}</p>
    ${c.reasons.length ? `<ul>${c.reasons.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : ''}
    ${c.caution ? notice(esc(c.caution), 'warn', 'alert') : ''}
    <details class="explain"><summary>How the score was worked out</summary><ul class="contrib">${factors}</ul></details>
    ${can(r, 'merge') ? `${field(`dup-reason-${esc(c.id)}`, 'Reason', `<input id="dup-reason-${esc(c.id)}" maxlength="500" placeholder="e.g. same pothole, same photo angle">`)}
      <div class="row-actions">
        ${btn(`Merge this report into ${esc(c.id)}`, 'data-dup-act="merge-into"', 'secondary', 'btn-sm')}
        ${btn(`Merge ${esc(c.id)} into this report`, 'data-dup-act="merge-from"', 'secondary', 'btn-sm')}
        ${btn('Not a duplicate', 'data-dup-act="dismiss"', 'ghost', 'btn-sm')}
      </div>` : ''}
  </li>`;
}

function wireDuplicates(http, r, run, fail) {
  const token = () => staffSession.get()?.token;
  $('dup-revert')?.addEventListener('submit', e => {
    e.preventDefault();
    run(e.submitter, () => http.revertMerge(token(), e.target.dataset.merge, $('dup-revert-reason').value.trim()), 'Merge reverted.');
  });
  $('dup-find')?.addEventListener('click', async () => {
    const list = $('dup-list');
    list.innerHTML = '<p class="micro">Looking for nearby reports…</p>';
    try {
      const result = await http.getDuplicateCandidates(token(), r.id);
      if (!list.isConnected) return;
      list.innerHTML = result.note ? notice(esc(result.note), 'info', 'alert')
        : result.candidates.length ? `<p class="micro">Within ${Math.round(result.radiusM)} m and ${result.days} days, same or related category, best first.</p><ol class="stack">${result.candidates.map(c => candidateRow(r, c)).join('')}</ol>`
        : '<p class="micro">No similar reports nearby.</p>';
    } catch (err) {
      fail(err, list);
    }
  });
  $('dup-list')?.addEventListener('click', e => {
    const act = e.target.closest('[data-dup-act]')?.dataset.dupAct;
    const other = e.target.closest('[data-candidate]')?.dataset.candidate;
    if (!act || !other) return;
    const reason = ($(`dup-reason-${other}`)?.value || '').trim();
    const button = e.target.closest('button');
    if (act === 'merge-into') return run(button, () => http.mergeComplaint(token(), r.id, {canonical: other, reason}), `Merged into ${other}.`);
    if (act === 'merge-from') return run(button, () => http.mergeComplaint(token(), other, {canonical: r.id, reason}), `${other} merged into this complaint.`);
    return run(button, () => http.dismissDuplicate(token(), r.id, other, reason), 'Marked as not a duplicate.');
  });
}

async function loadAccessLog(http, r) {
  const slot = $('staff-access-log');
  try {
    const entries = await http.getEvidenceAccessLog(staffSession.get().token, r.id);
    if (!slot?.isConnected) return;
    slot.innerHTML = entries.length
      ? `<ol class="history-list">${entries.map(e => `<li><div class="tl-head"><strong>${esc(e.displayName)} (${esc(e.username)})</strong><time datetime="${esc(e.accessedAt)}">${fmtDateTime(e.accessedAt)}</time></div><p class="micro">${esc(e.action === 'view' ? 'Viewed the evidence' : e.action)}</p></li>`).join('')}</ol>`
      : '<p class="micro">Nobody has viewed this evidence yet.</p>';
  } catch (err) {
    if (slot?.isConnected) slot.innerHTML = notice(esc(err instanceof ApiError ? err.message : 'The access log could not be loaded.'), 'error', 'alert');
  }
}
