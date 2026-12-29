let mode = null; // chosen by the viewer, or live once something was sent
const rate = r => r.sent ? `${Math.round(100 * r.answered / r.sent)}%` : '–';
const place = n => n === 1 ? 'First email' : `Follow-up ${n - 1}`;
const cells = (...values) => `<tr>${values.map(v => `<td>${escapeHTML(v)}</td>`).join('')}</tr>`;
const empty = (columns, text) => `<tr><td colspan="${columns}">${text}</td></tr>`;

async function refresh() {
  const response = await fetch('/api/results');
  if (!response.ok) throw new Error('Cannot read the results');
  const data = await response.json();
  mode ??= data.live.total.sent ? 'live' : 'dry_run';
  const shown = data[mode];
  document.querySelectorAll('[data-mode]').forEach(b => b.setAttribute('aria-pressed', b.dataset.mode === mode));
  $('#practice').hidden = mode === 'live';
  $('#check').disabled = !data.inbox_connected;
  $('#checked').textContent = !data.inbox_connected ? 'No inbox connected. Record what happened on each message in the approval queue.'
    : data.last_checked ? `Last checked ${new Date(data.last_checked * 1000).toLocaleString()}` : 'Not checked yet';
  for (const name of ['sent', 'meeting', 'bounced']) $(`#${name}`).textContent = shown.total[name];
  $('#answered').textContent = `${shown.total.answered} (${rate(shown.total)})`;
  $('#positions').innerHTML = shown.by_position.map(r => cells(place(r.position), r.sent, r.answered, rate(r), r.bounced, r.unsubscribed)).join('') || empty(6, 'No emails yet.');
  $('#signals').innerHTML = data.signals.filter(r => r.mode === mode).map(r => cells(r.signal, r.executed, r.replied, r.meeting, r.bounced, r.unsubscribed, r.rejected)).join('') || empty(7, 'No emails from outreach drafts yet.');
  $('#messages').innerHTML = shown.messages.map(m => `<tr><td>${escapeHTML(m.subject)}<small>${place(m.position)} · plan #${m.plan_id}</small></td><td>${escapeHTML(m.company || m.recipient)}<small>${escapeHTML(m.recipient)}</small></td><td>${escapeHTML(new Date(m.sent_at * 1000).toLocaleString())}</td><td>${escapeHTML(m.outcomes.join(', ') || 'no answer yet')}</td></tr>`).join('') || empty(4, 'No emails yet.');
  $('#stopped').innerHTML = data.answered[mode].map(a => `<li>${escapeHTML(a)} <button data-resume="${escapeHTML(a)}">Allow follow-ups again</button></li>`).join('') || '<li>Nobody has answered yet.</li>';
}

async function check() {
  const found = await post('/api/replies/check');
  const more = found.not_checked ? ` ${found.not_checked} more to check: press again.` : '';
  const failed = found.failed ? ` ${found.failed} could not be checked.` : '';
  return `Checked ${found.checked}: ${found.replied} answered, ${found.bounced} bounced.${failed}${more}`;
}
document.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button || button.disabled) return;
  if (button.dataset.mode) { mode = button.dataset.mode; refresh().catch(showError); return; }
  perform(async () => {
    if (button.id === 'check') return check();
    await post('/api/followups/resume', {address: button.dataset.resume, mode});
    return 'Follow-ups allowed again. Each one still needs your approval.';
  }, [button], refresh);
});
refresh().catch(showError);
