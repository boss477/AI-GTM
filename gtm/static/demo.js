const token = document.querySelector('meta[name="csrf-token"]').content;
const escapeHTML = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function refresh() {
  const response = await fetch('/api/state');
  if (!response.ok) throw new Error('Cannot read the queue');
  const state = await response.json();
  document.querySelector('#pending').textContent = state.plans.filter(p => p.status === 'proposed').length;
  document.querySelector('#completed').textContent = state.plans.filter(p => p.status === 'executed').length;
  document.querySelector('#events').textContent = state.audit.length;
  document.querySelector('#plans').innerHTML = state.plans.map(p => `<article class="plan">
    <div class="plan-top"><span class="agent">${escapeHTML(p.kind)} AGENT</span><span class="status ${escapeHTML(p.status)}">${escapeHTML(p.status)}</span></div>
    <h3>${escapeHTML(p.title)}</h3><p class="plan-id">PLAN #${String(p.id).padStart(3, '0')} · INPUT LOCKED AT PROPOSAL</p>
    <details><summary>Inspect seeded input</summary><pre>${escapeHTML(JSON.stringify(JSON.parse(p.payload), null, 2))}</pre></details>
    <div class="actions"><button data-id="${p.id}" data-action="approve" ${p.status !== 'proposed' ? 'disabled' : ''}>${p.status === 'proposed' ? 'Approve plan' : '✓ Approved'}</button>
    <button class="execute" data-id="${p.id}" data-action="execute" ${p.status !== 'approved' ? 'disabled' : ''}>${p.status === 'executed' ? '✓ Executed' : 'Execute locally'}</button></div>
    ${p.result ? `<details open><summary>Local output</summary><pre>${escapeHTML(JSON.stringify(JSON.parse(p.result), null, 2))}</pre>${p.kind === 'invoice' ? `<a href="/api/plans/${p.id}/invoice.pdf">Download invoice PDF ↗</a>` : ''}</details>` : '<p class="waiting">No output until you approve and execute.</p>'}
  </article>`).join('');
  document.querySelector('#audit').innerHTML = [...state.audit].reverse().map(a => `<tr><td><span class="status ${escapeHTML(a.event)}">${escapeHTML(a.event)}</span></td><td>#${a.plan_id}</td><td>${escapeHTML(a.actor)}</td><td>${escapeHTML(a.created_at)}<small>${escapeHTML(a.detail)}</small></td></tr>`).join('');
}
document.addEventListener('click', async event => {
  const button = event.target.closest('button');
  if (!button || button.disabled) return;
  button.disabled = true;
  try {
    const proposal = button.dataset.propose;
    const response = await fetch(proposal ? '/api/plans' : `/api/plans/${button.dataset.id}/${button.dataset.action}`, {
      method: 'POST', headers: {'X-CSRF-Token': token, ...(proposal ? {'Content-Type': 'application/json'} : {})},
      ...(proposal ? {body: JSON.stringify({kind: proposal})} : {})
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Request failed');
    document.querySelector('#message').textContent = proposal ? 'Plan proposed. Review its input before approving.' : `${button.dataset.action === 'approve' ? 'Approval recorded. You can now execute this saved plan.' : 'Execution recorded. Inspect the local output and audit trail.'}`;
  } catch (error) { document.querySelector('#message').textContent = error.message; }
  finally { button.disabled = false; await refresh().catch(showError); }
});
function showError(error) { document.querySelector('#message').textContent = error.message; }
refresh().catch(showError);
