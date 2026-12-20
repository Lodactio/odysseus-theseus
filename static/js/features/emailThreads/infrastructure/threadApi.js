/** HTTP adapter for conversation reads (GET /api/email/thread, /api/email/read). */

function accountParam(params, accountId) {
  if (accountId) params.set('account_id', String(accountId));
}

export function createThreadApi({ apiBase = '', fetchImpl = (...args) => fetch(...args) } = {}) {
  async function getJson(url, signal) {
    const res = await fetchImpl(url, signal ? { signal } : undefined);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (data && data.error) throw new Error(String(data.error));
    return data;
  }

  /** Headers of every indexed message of one conversation, oldest first. */
  function fetchThread({ threadId = '', messageId = '', accountId = '', signal } = {}) {
    const params = new URLSearchParams();
    if (threadId) params.set('thread_id', String(threadId));
    else params.set('message_id', String(messageId || ''));
    accountParam(params, accountId);
    return getJson(`${apiBase}/api/email/thread?${params.toString()}`, signal);
  }

  /** Full body of one message; `markSeen` sets \Seen like opening it does. */
  function fetchMessage({ uid, folder = 'INBOX', accountId = '', markSeen = false, signal } = {}) {
    const params = new URLSearchParams({ folder: String(folder || 'INBOX') });
    accountParam(params, accountId);
    params.set('mark_seen', markSeen ? 'true' : 'false');
    return getJson(`${apiBase}/api/email/read/${encodeURIComponent(String(uid))}?${params.toString()}`, signal);
  }

  return { fetchThread, fetchMessage };
}
