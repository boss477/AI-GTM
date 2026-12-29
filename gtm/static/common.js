const token = document.querySelector('meta[name="csrf-token"]').content;
const $ = selector => document.querySelector(selector);
const escapeHTML = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pretty = json => escapeHTML(JSON.stringify(JSON.parse(json), null, 2));
const LABELS = {outcome_unknown: 'outcome unknown', dispatch_intent: 'dispatch intent', execution_started: 'execution started', late_result: 'late result', blocked_injection: 'blocked: possible prompt injection', clay_import: 'clay import', opengtm_import: 'OpenGTM import', dry_run: 'dry run', outcome_detected: 'outcome detected', auto_suppressed: 'suppressed', followups_resumed: 'follow-ups resumed'};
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

function showError(error) { $('#message').textContent = error.message; }
// Run one action, show its message, then reload the page's data.
async function perform(work, controls, reload) {
  controls.forEach(c => { c.disabled = true; });
  try { $('#message').textContent = await work(); }
  catch (error) { showError(error); }
  finally {
    controls.forEach(c => { c.disabled = false; });
    await reload().catch(showError);
  }
}
