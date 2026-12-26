/**
 * Browser-side durable job reconnect, ordered event resume, and idempotent
 * cancellation client for routes/job_routes.py (/api/jobs/*).
 *
 * Keeps a monotonic lastEventId cursor, ignores duplicate events, surfaces
 * pending approvals without auto-approving, falls back to bounded polling when
 * SSE disconnects, and stops polling once the job reaches a terminal phase.
 */

export function createJobResumeClient({
  apiBase = '',
  fetchImpl = (...args) => fetch(...args),
  EventSourceImpl = (typeof EventSource !== 'undefined' ? EventSource : null),
  onEvent = null,
  onSnapshot = null,
  onRevoked = null,
} = {}) {
  const seenIds = new Set();
  let lastEventId = 0;

  function _emitOrdered(events) {
    if (!Array.isArray(events)) return;
    const sorted = [...events].sort((a, b) => Number(a?.id || 0) - Number(b?.id || 0));
    for (const ev of sorted) {
      const id = Number(ev?.id || 0);
      if (id <= lastEventId || seenIds.has(id)) continue;
      seenIds.add(id);
      lastEventId = id;
      if (typeof onEvent === 'function') onEvent(ev);
    }
  }

  async function fetchSnapshot(jobId) {
    const url = `${apiBase}/api/jobs/${encodeURIComponent(jobId)}/resume?last_event_id=${encodeURIComponent(lastEventId)}`;
    const res = await fetchImpl(url, { credentials: 'same-origin' });
    if (res.status === 404 || res.status === 401 || res.status === 403) {
      if (typeof onRevoked === 'function') onRevoked(jobId, res.status);
      return null;
    }
    if (!res.ok) throw new Error(`Job resume failed (HTTP ${res.status})`);
    const snap = await res.json();
    _emitOrdered(snap.events);
    if (typeof snap.last_event_id === 'number' && snap.last_event_id > lastEventId) {
      lastEventId = snap.last_event_id;
    }
    if (typeof onSnapshot === 'function') onSnapshot(snap);
    return snap;
  }

  async function cancelJob(jobId) {
    const url = `${apiBase}/api/jobs/${encodeURIComponent(jobId)}/cancel`;
    const res = await fetchImpl(url, { method: 'POST', credentials: 'same-origin' });
    if (res.status === 404 || res.status === 401 || res.status === 403) return null;
    if (!res.ok) throw new Error(`Job cancel failed (HTTP ${res.status})`);
    return res.json();
  }

  function subscribe(jobId, { fallbackPollMs = 3000 } = {}) {
    let closed = false;
    let pollTimer = null;
    let es = null;

    const stop = () => {
      closed = true;
      if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
      if (es) { try { es.close(); } catch {} es = null; }
    };

    const schedulePoll = (delayMs) => {
      if (closed || !delayMs) return;
      pollTimer = setTimeout(async () => {
        if (closed) return;
        try {
          const snap = await fetchSnapshot(jobId);
          if (!snap || snap.finished) { stop(); return; }
          schedulePoll(Math.min(Math.max(Number(snap.poll_after_ms || fallbackPollMs), 500), 15000));
        } catch {
          schedulePoll(Math.min(fallbackPollMs * 2, 15000));
        }
      }, delayMs);
    };

    if (EventSourceImpl) {
      const url = `${apiBase}/api/jobs/${encodeURIComponent(jobId)}/stream?last_event_id=${encodeURIComponent(lastEventId)}`;
      es = new EventSourceImpl(url, { withCredentials: true });
      es.addEventListener('job_event', (msg) => {
        try { _emitOrdered([JSON.parse(msg.data)]); } catch {}
      });
      es.addEventListener('snapshot', (msg) => {
        try {
          const snap = JSON.parse(msg.data);
          if (typeof onSnapshot === 'function') onSnapshot(snap);
          if (snap.finished) stop();
        } catch {}
      });
      es.addEventListener('revoked', () => {
        if (typeof onRevoked === 'function') onRevoked(jobId, 404);
        stop();
      });
      es.onerror = () => {
        if (closed) return;
        try { es.close(); } catch {}
        es = null;
        schedulePoll(fallbackPollMs);
      };
    } else {
      schedulePoll(fallbackPollMs);
    }

    return { stop, getLastEventId: () => lastEventId };
  }

  return {
    fetchSnapshot,
    cancelJob,
    subscribe,
    getLastEventId: () => lastEventId,
  };
}
