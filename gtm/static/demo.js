const token = document.querySelector('meta[name="csrf-token"]').content;
const $ = selector => document.querySelector(selector);
const escapeHTML = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pretty = json => escapeHTML(JSON.stringify(JSON.parse(json), null, 2));
const LABELS = {outcome_unknown: 'outcome unknown', dispatch_intent: 'dispatch intent', execution_started: 'execution started', late_result: 'late result', blocked_injection: 'blocked: possible prompt injection', clay_import: 'clay import'};
const badge = status => `<span class="status ${escapeHTML(status)}">${escapeHTML(LABELS[status] || status)}</span>`;

async function post(url, body) {
  const response = await fetch(url, {
    method: 'POST',
    headers: {'X-CSRF-Token': token, ...(body ? {'Content-Type': 'application/json'} : {})},
    ...(body ? {body: JSON.stringify(body)} : {})
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Request failed');
  return result;
}

function actions(p) {
  if (p.status === 'outcome_unknown') return `<p class="waiting">The provider never confirmed this message. Check its sent folder, then settle it. It is never retried automatically.</p>
    <div class="actions"><button data-id="${p.id}" data-settle="1">It was delivered</button><button data-id="${p.id}" data-settle="0">It was not</button></div>`;
  if (p.status === 'blocked_injection') return `<div class="alarm"><b>Stopped before any agent read it.</b><ul>${JSON.parse(p.payload).blocked.map(b => `<li>${escapeHTML(b.company)}: ${escapeHTML(b.reason)}</li>`).join('')}</ul></div>`;
  const open = p.status === 'proposed' || p.status === 'approved';
  const decided = !['proposed', 'rejected'].includes(p.status);
  return `<div class="actions"><button data-id="${p.id}" data-action="approve" ${p.status !== 'proposed' ? 'disabled' : ''}>${decided ? '✓ Approved' : 'Approve plan'}</button>
    <button class="execute" data-id="${p.id}" data-action="execute" ${p.status !== 'approved' ? 'disabled' : ''}>${p.status === 'executed' ? '✓ Executed' : p.kind === 'message' ? 'Execute' : 'Execute locally'}</button>
    ${open ? `<button class="reject" data-id="${p.id}" data-reject="1">Reject</button>` : ''}</div>`;
}

function message(p) {
  const m = JSON.parse(p.payload);
  return `<div class="letter"><small>${escapeHTML(m.mode === 'live' ? 'LIVE' : 'DRY RUN')} · ${escapeHTML(m.connector)} · account ${escapeHTML(m.account)}</small>
    <b>To: ${escapeHTML(m.recipient)}</b><b>${escapeHTML(m.subject)}</b><p>${escapeHTML(m.body)}</p></div>`;
}

function records(p) {
  const result = p.result ? JSON.parse(p.result) : null;
  if (!result || !result.records) return '';
  return result.records.map(r => `<details><summary>${escapeHTML(r.company)} · ${Object.keys(r.fields).length} fields</summary><dl>${Object.entries(r.fields).map(([name, f]) =>
    `<dt>${escapeHTML(name.replace('_', ' '))}</dt><dd>${escapeHTML(f.value)}<small>${escapeHTML(f.source)} · ${escapeHTML(f.observed_at)} · confidence ${Math.round(f.confidence * 100)}%</small></dd>`).join('')}</dl></details>`).join('');
}

function card(p) {
  return `<article class="plan">
    <div class="plan-top"><span class="agent">${escapeHTML(LABELS[p.kind] || p.kind)} AGENT</span>${badge(p.status)}</div>
    <h3>${escapeHTML(p.title)}</h3><p class="plan-id">PLAN #${String(p.id).padStart(3, '0')} · INPUT LOCKED · ${escapeHTML(p.digest.slice(0, 12))}</p>
    ${p.kind === 'message' ? message(p) : ''}
    <details><summary>Inspect saved input</summary><pre>${pretty(p.payload)}</pre></details>
    ${actions(p)}
    ${records(p)}
    ${p.status === 'blocked_injection' ? '' : p.result ? `<details ${p.kind === 'enrich' ? '' : 'open'}><summary>Output</summary><pre>${pretty(p.result)}</pre>${p.kind === 'invoice' ? `<a href="/api/plans/${p.id}/invoice.pdf">Download invoice PDF ↗</a>` : ''}</details>` : '<p class="waiting">No output until you approve and execute.</p>'}
  </article>`;
}

async function refresh() {
  const response = await fetch('/api/state');
  if (!response.ok) throw new Error('Cannot read the queue');
  const state = await response.json();
  const count = status => state.plans.filter(p => p.status === status).length;
  const controls = state.controls;
  $('#pending').textContent = count('proposed');
  $('#completed').textContent = count('executed');
  $('#events').textContent = state.audit.length;
  $('#external').textContent = state.outbox.filter(o => o.mode === 'live' && o.state === 'sent').length;
  $('#mode').textContent = controls.send_mode === 'live' ? '● LIVE SENDING ENABLED' : '● OFFLINE FIXTURE DEMO';
  $('#plans').innerHTML = state.plans.map(card).join('');
  $('#pause').textContent = controls.paused ? 'Resume sending' : 'Pause all sending';
  $('#pause').dataset.pause = controls.paused ? '0' : '1';
  $('#pause').disabled = controls.paused_by_environment;
  $('#limits').textContent = `${controls.paused ? 'Paused' : 'Running'} · ${controls.send_mode.replace('_', '-')} · at most ${controls.daily_send_cap} messages per 24 hours`;
  $('#suppressions').innerHTML = state.suppressions.map(s => `<li>${escapeHTML(s.address)} <small>${escapeHTML(s.reason)}</small> <button type="button" data-unsuppress="${escapeHTML(s.address)}">Remove</button></li>`).join('');
  const chain = state.audit_chain;
  $('#chain').textContent = chain.valid ? `Hash chain verified · head ${chain.head.slice(0, 12)}` : `HASH CHAIN BROKEN at event ${chain.broken_at}`;
  $('#audit').innerHTML = [...state.audit].reverse().map(a => `<tr><td>${badge(a.event)}</td><td>${a.plan_id ? '#' + a.plan_id : 'workspace'}</td><td>${escapeHTML(a.actor)}</td><td>${escapeHTML(a.created_at)}<small>${escapeHTML(a.detail)}</small></td></tr>`).join('');
}

async function act(button) {
  const {id, action, propose, settle, pause, unsuppress} = button.dataset;
  if (propose) { await post('/api/plans', {kind: propose}); return 'Plan proposed. Review its input before approving.'; }
  if (settle) { await post(`/api/plans/${id}/resolve`, {delivered: settle === '1'}); return 'Outcome settled.'; }
  if (pause) { await post('/api/controls', {paused: pause === '1'}); return pause === '1' ? 'Sending paused.' : 'Sending resumed.'; }
  if (unsuppress) { await post('/api/suppressions/remove', {address: unsuppress}); return 'Address removed from the suppression list.'; }
  if (button.dataset.reject) {
    const reason = prompt('Why reject this plan? The reason is saved in the audit trail.');
    if (!reason) return '';
    await post(`/api/plans/${id}/reject`, {reason});
    return 'Plan rejected.';
  }
  if (!action) return '';
  await post(`/api/plans/${id}/${action}`);
  return action === 'approve' ? 'Approval recorded. You can now execute this saved plan.' : 'Execution recorded. Inspect the output and audit trail.';
}

async function run(work, controls) {
  controls.forEach(c => { c.disabled = true; });
  try { $('#message').textContent = await work(); }
  catch (error) { showError(error); }
  finally {
    controls.forEach(c => { c.disabled = false; });
    await refresh().catch(showError);
  }
}
document.addEventListener('click', event => {
  const button = event.target.closest('button');
  // Submit buttons are handled by their form's submit event.
  if (button && !button.disabled && !(button.form && button.type === 'submit')) run(() => act(button), [button]);
});
$('#suppress').addEventListener('submit', event => {
  event.preventDefault();
  const form = event.target;
  run(async () => {
    await post('/api/suppressions', Object.fromEntries(new FormData(form)));
    form.reset();
    return 'Address suppressed.';
  }, [form.querySelector('button:not([type])')]);
});
function showError(error) { $('#message').textContent = error.message; }
refresh().catch(showError);
