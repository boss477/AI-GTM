const token = document.querySelector('meta[name="csrf-token"]').content;
const $ = selector => document.querySelector(selector);
const escapeHTML = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pretty = json => escapeHTML(JSON.stringify(JSON.parse(json), null, 2));
const LABELS = {outcome_unknown: 'outcome unknown', dispatch_intent: 'dispatch intent', execution_started: 'execution started', late_result: 'late result', blocked_injection: 'blocked: possible prompt injection', clay_import: 'clay import', opengtm_import: 'OpenGTM import', dry_run: 'dry run'};
const WAITING = {
  proposed: 'No output until you approve and execute.', approved: 'Approved. Execute it to see the output.',
  dispatching: 'In progress.', failed: 'Nothing was delivered. Propose a new plan to try again.',
  expired: 'The approval no longer applies. Propose a new plan.', rejected: 'Rejected. The reason is in the decision trail.',
  superseded: 'Replaced by an edited plan.'
};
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

function actions(p, state) {
  if (p.status === 'outcome_unknown') return `<p class="waiting">The provider never confirmed this message. Check its sent folder, then settle it. It is never retried automatically.</p>
    <div class="actions"><button data-id="${p.id}" data-settle="1">It was delivered</button><button data-id="${p.id}" data-settle="0">It was not</button></div>`;
  if (p.status === 'blocked_injection') return `<div class="alarm"><b>Stopped before any agent read it.</b><ul>${JSON.parse(p.payload).blocked.map(b => `<li>${escapeHTML(b.company)}: ${escapeHTML(b.reason)}</li>`).join('')}</ul></div>`;
  const open = p.status === 'proposed' || p.status === 'approved';
  const decided = p.expires_at !== null; // an approval was recorded
  return `<div class="actions"><button data-id="${p.id}" data-action="approve" ${p.status !== 'proposed' ? 'disabled' : ''}>${decided ? '✓ Approved' : 'Approve plan'}</button>
    <button class="execute" data-id="${p.id}" data-action="execute" ${p.status !== 'approved' ? 'disabled' : ''}>${p.status === 'executed' ? '✓ Executed' : p.kind === 'message' ? 'Execute' : 'Execute locally'}</button>
    ${open && p.kind === 'message' && state.connectors.find(c => c.name === JSON.parse(p.payload).connector).editable ? `<button data-edit="${p.id}">Edit</button>` : ''}
    ${open ? `<button class="reject" data-id="${p.id}" data-reject="1">Reject</button>` : ''}</div>`;
}

// Show changed lines only when a message was edited, so the reviewer sees what is new.
function changes(p, m, plans) {
  const parent = m.revises && plans.find(q => q.id === m.revises);
  if (!parent) return '';
  const old = JSON.parse(parent.payload);
  const lines = x => [`Subject: ${x.subject}`, ...x.body.split('\n')].filter(Boolean);
  const [before, after] = [lines(old), lines(m)];
  const without = (list, other) => { const left = [...other]; return list.filter(l => { const i = left.indexOf(l); if (i < 0) return true; left.splice(i, 1); return false; }); };
  const mark = (list, other, tag) => without(list, other).map(l => `<${tag}>${escapeHTML(l)}</${tag}>`).join('');
  return `<div class="diff"><small>CHANGED FROM PLAN #${parent.id}</small>${mark(before, after, 'del')}${mark(after, before, 'ins')}</div>`;
}

function message(p, state) {
  const m = JSON.parse(p.payload);
  const done = state.outcomes.filter(o => o.plan_id === p.id).map(o => o.outcome);
  const outcome = p.status !== 'executed' ? '' : `<div class="actions outcome"><small>What happened next?</small>${['replied', 'meeting', 'bounced', 'unsubscribed'].map(o =>
    `<button data-id="${p.id}" data-outcome="${o}" ${done.includes(o) ? 'disabled' : ''}>${done.includes(o) ? '✓ ' : ''}${o}</button>`).join('')}</div>`;
  return `<div class="letter"><small>${m.mode === 'live' ? 'LIVE' : 'DRY RUN'} · ${escapeHTML(m.connector)} · account ${escapeHTML(m.account)}</small>
    <b>To: ${escapeHTML(m.recipient)}</b><b>${escapeHTML(m.subject)}</b><p>${escapeHTML(m.body)}</p></div>
    ${(m.flags || []).map(f => `<p class="flag">⚠ ${escapeHTML(f)}</p>`).join('')}${changes(p, m, state.plans)}
    ${(m.evidence || []).length ? `<details><summary>Evidence · ${m.evidence.length}</summary><dl>${m.evidence.map(e =>
      `<dt>${escapeHTML(e.field)}</dt><dd>${escapeHTML(e.quote)}<small>${escapeHTML([e.source, e.observed_at, `confidence ${Math.round(e.confidence * 100)}%`].filter(Boolean).join(' · '))}</small></dd>`).join('')}</dl></details>` : ''}
    <form class="edit" data-revise="${p.id}" hidden><label>Subject <input name="subject" required maxlength="300" value="${escapeHTML(m.subject)}"></label><label>Message <textarea name="body" required maxlength="5000" rows="10">${escapeHTML(m.body)}</textarea></label><button>Save as a new plan</button></form>${outcome}`;
}

function drafts(p, state) {
  const result = p.kind === 'outreach' && p.result ? JSON.parse(p.result) : null;
  if (!result) return '';
  return result.drafts.map((d, lead) => `<details open><summary>${escapeHTML(d.company)} · ${escapeHTML(d.author)}</summary>${d.steps.map((s, step) =>
    `<div class="letter"><small>DAY ${s.day} · ${s.evidence.length} quoted</small><b>${escapeHTML(s.subject)}</b>${state.connectors.filter(c => c.enabled && (c.name !== 'hubspot' || step === 0)).map(c => `<button data-id="${p.id}" data-lead="${lead}" data-step="${step}" data-connector="${escapeHTML(c.name)}" title="${escapeHTML(c.purpose)}">Prepare ${escapeHTML(c.name)}</button>`).join(' ')}</div>`).join('')}</details>`).join('')
    + result.skipped.map(s => `<p class="waiting">Skipped ${escapeHTML(s.company)}: ${escapeHTML(s.reason)}</p>`).join('');
}

function comparison(p) {
  const result = p.kind === 'teardown' && p.result ? JSON.parse(p.result) : null;
  if (!result) return '';
  const names = Object.keys(result.matrix[0]?.competitors || {});
  const cell = v => `<td class="${escapeHTML(v)}">${escapeHTML(v)}</td>`;
  return `<div class="scroll"><table><thead><tr><th></th><th>US</th>${names.map(n => `<th>${escapeHTML(n)}</th>`).join('')}</tr></thead><tbody>${result.matrix.map(r =>
    `<tr><td>${escapeHTML(r.criterion)}</td>${cell(r.ours)}${names.map(n => cell(r.competitors[n])).join('')}</tr>`).join('')}</tbody></table></div>
    <p>Lead with: ${escapeHTML(result.openings.map(o => o.criterion).join(', ') || 'nothing clear')}</p>
    <a href="/api/plans/${p.id}/report.md">Download report ↗</a>`;
}

function ranking(plans) {
  const plan = plans.filter(p => p.kind === 'icp' && p.status === 'executed').pop();
  if (!plan) return '<p class="waiting">Propose, approve and execute <b>Rank leads</b> to see fit scores here.</p>';
  return JSON.parse(plan.result).ranking.map((r, i) => `<details class="rank ${r.disqualified.length ? 'out' : ''}"><summary><span>${r.disqualified.length ? '–' : i + 1}</span><b>${escapeHTML(r.company)}</b><progress max="100" value="${r.score}" aria-label="Fit score"></progress><strong>${r.score}</strong><em>${escapeHTML(r.disqualified.join('; '))}</em></summary>
    <dl>${r.reasons.map(x => `<dt>${escapeHTML(x.criterion)}</dt><dd>${x.points} of ${x.maximum}<small>${escapeHTML(x.why)}${x.source ? ` · ${escapeHTML(x.source)}` : ''}</small></dd>`).join('')}</dl></details>`).join('');
}

function records(p) {
  const result = p.result ? JSON.parse(p.result) : null;
  if (!result || !result.records) return '';
  return result.records.map(r => `<details><summary>${escapeHTML(r.company)} · ${Object.keys(r.fields).length} fields</summary><dl>${Object.entries(r.fields).map(([name, f]) =>
    `<dt>${escapeHTML(name.replace('_', ' '))}</dt><dd>${escapeHTML(f.value)}<small>${escapeHTML(f.source)} · ${escapeHTML(f.observed_at)} · confidence ${Math.round(f.confidence * 100)}%</small></dd>`).join('')}</dl></details>`).join('');
}

function card(p, state) {
  return `<article class="plan">
    <div class="plan-top"><span class="agent">${escapeHTML(LABELS[p.kind] || p.kind)} AGENT</span>${badge(p.status)}</div>
    <h3>${escapeHTML(p.title)}</h3><p class="plan-id">PLAN #${String(p.id).padStart(3, '0')} · INPUT LOCKED · ${escapeHTML(p.digest.slice(0, 12))}</p>
    ${p.kind === 'message' ? message(p, state) : ''}
    <details><summary>Inspect saved input</summary><pre>${pretty(p.payload)}</pre></details>
    ${actions(p, state)}
    ${records(p)}${drafts(p, state)}${comparison(p)}
    ${p.status === 'blocked_injection' ? '' : p.result ? `<details ${['hunter', 'strategist', 'invoice'].includes(p.kind) ? 'open' : ''}><summary>Output</summary><pre>${pretty(p.result)}</pre>${p.kind === 'invoice' ? `<a href="/api/plans/${p.id}/invoice.pdf">Download invoice PDF ↗</a>` : ''}</details>` : `<p class="waiting">${escapeHTML(WAITING[p.status] || '')}</p>`}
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
  $('#mode').textContent = controls.send_mode === 'live' ? '● LIVE SENDING ENABLED' : '● DRY-RUN';
  $('#plans').innerHTML = state.plans.map(p => card(p, state)).join('');
  $('#ranking').innerHTML = ranking(state.plans);
  $('#learning').innerHTML = state.learning.map(l => `<tr><td>${escapeHTML(l.signal)}</td><td>${l.mode === 'live' ? 'live' : 'dry run'}</td>${['executed', 'replied', 'meeting', 'bounced', 'unsubscribed', 'rejected'].map(k => `<td>${l[k]}</td>`).join('')}</tr>`).join('') || '<tr><td colspan="8">No messages yet. Prepare one from an outreach draft.</td></tr>';
  $('#pause').textContent = controls.paused ? 'Resume sending' : 'Pause all sending';
  $('#pause').dataset.pause = controls.paused ? '0' : '1';
  $('#pause').disabled = controls.paused_by_environment;
  $('#limits').textContent = `${controls.paused ? 'Paused' : 'Running'} · ${controls.send_mode.replace('_', '-')} · at most ${controls.daily_send_cap} messages per 24 hours`;
  $('#connectors').innerHTML = state.connectors.map(c => `<li>${c.enabled ? '●' : '○'} ${escapeHTML(c.name)} <small>${escapeHTML(c.purpose)} · ${escapeHTML(c.tool)}${c.enabled ? '' : ' · off'}</small></li>`).join('');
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
  if (button.dataset.outcome) { await post(`/api/plans/${id}/outcome`, {outcome: button.dataset.outcome}); return 'Outcome recorded.'; }
  if (button.dataset.step) { const made = await post(`/api/plans/${id}/messages`, {lead: Number(button.dataset.lead), step: Number(button.dataset.step), connector: button.dataset.connector}); return `Plan #${made.id} is ready to review. Nothing was sent.`; }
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
  if (button?.dataset.edit) {
    const form = $(`form[data-revise="${button.dataset.edit}"]`);
    form.hidden = !form.hidden;
    return;
  }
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
document.addEventListener('submit', event => {
  const form = event.target;
  if (!form.dataset.revise) return;
  event.preventDefault();
  run(async () => {
    const made = await post(`/api/plans/${form.dataset.revise}/revise`, Object.fromEntries([...new FormData(form)].map(([k, v]) => [k, v.replace(/\r\n/g, '\n')])));
    return `Saved as plan #${made.id}. The edit needs its own approval.`;
  }, [form.querySelector('button')]);
});
function showError(error) { $('#message').textContent = error.message; }
refresh().catch(showError);
