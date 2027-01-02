// The API is deliberately polled so every snapshot passes through session
// middleware. Never replay a previous account's badge from browser storage.
const RETRY_MS = 15000;

export function watchJobStatus() {
  const targets = ['tool-cookbook-btn', 'rail-cookbook']
    .map(id => document.getElementById(id)).filter(Boolean);
  if (!targets.length) return;
  const badges = targets.map(target => {
    const badge = document.createElement('span');
    badge.className = 'job-status-badge';
    badge.hidden = true;
    badge.setAttribute('role', 'status');
    target.append(badge);
    return badge;
  });

  function paint(jobs = 0, pending = 0) {
    const description = [jobs && `${jobs} active job${jobs === 1 ? '' : 's'}`,
      pending && `${pending} pending approval${pending === 1 ? '' : 's'}`].filter(Boolean).join(', ');
    for (const badge of badges) {
      badge.hidden = !description;
      badge.title = description;
      badge.setAttribute('aria-label', description);
      badge.textContent = description ? (pending ? `!${pending}` : String(jobs)) : '';
    }
  }

  let timer;
  let current;
  async function refresh() {
    clearTimeout(timer);
    current?.abort();
    if (document.hidden) return paint();
    const controller = current = new AbortController();
    let delay = RETRY_MS;
    const timeout = setTimeout(() => controller.abort(), RETRY_MS);
    try {
      const res = await fetch('/api/jobs/status', {
        credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      });
      if (!res.ok) throw new Error('Status unavailable');
      const { active_jobs: jobs, pending_approvals: pending, poll_after_ms: poll } = await res.json();
      if (current !== controller || controller.signal.aborted) return;
      if (![jobs, pending, poll].every(n => Number.isSafeInteger(n) && n >= 0) || !poll) {
        throw new Error('Invalid job status');
      }
      paint(jobs, pending);
      delay = poll;
    } catch {
      if (current === controller) paint();
    } finally {
      clearTimeout(timeout);
      if (current === controller && !document.hidden) timer = setTimeout(refresh, delay);
    }
  }

  document.addEventListener('visibilitychange', refresh);
  window.addEventListener('pageshow', event => { if (event.persisted) refresh(); });
  refresh();
}
