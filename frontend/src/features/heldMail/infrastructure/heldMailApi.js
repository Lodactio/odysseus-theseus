/** HTTP adapter for mail that waits for the user's approval (/api/email/pending). */

export function createHeldMailApi({ apiBase = '', fetchImpl = (...args) => fetch(...args) } = {}) {
  const base = `${apiBase}/api/email/pending`;

  /** The messages that wait, newest first. Throws when the answer is not a list. */
  async function list() {
    const res = await fetchImpl(base);
    const data = await res.json();
    if (!res.ok || data?.error || !Array.isArray(data?.pending)) throw new Error(data?.error || `HTTP ${res.status}`);
    return data.pending;
  }

  /**
   * `done` only when the server says so, `refused` when it says that nothing
   * changed, and otherwise `unconfirmed`: the change may have been made.
   */
  async function change(path, method) {
    let res;
    let data;
    try {
      res = await fetchImpl(`${base}/${path}`, { method });
      data = await res.json();
    } catch (err) {
      console.error('held mail:', err);
      return { outcome: 'unconfirmed' };
    }
    if (res.ok && data?.success === true) return { outcome: 'done' };
    const refused = data?.success === false || (res.status >= 400 && res.status < 500);
    if (!refused) return { outcome: 'unconfirmed' };
    const reason = data?.error || data?.detail;
    return { outcome: 'refused', error: typeof reason === 'string' ? reason : '' };
  }

  return {
    list,
    approve: (id) => change(`${encodeURIComponent(id)}/approve`, 'POST'),
    discard: (id) => change(encodeURIComponent(id), 'DELETE'),
  };
}
