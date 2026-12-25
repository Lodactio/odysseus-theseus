/** HTTP adapter for things that wait for the user's approval. */

/**
 * @param {object} opts
 * @param {string} opts.base the list; `POST <base>/<id>/approve` approves one, `DELETE <base>/<id>` discards it
 * @param {string} opts.key where the answer has the list
 */
export function createHeldItemsApi({ base, key, fetchImpl = (...args) => fetch(...args) }) {
  /** What waits, newest first. Throws when the answer is not a list. */
  async function list() {
    const res = await fetchImpl(base);
    const data = await res.json();
    if (!res.ok || data?.error || !Array.isArray(data?.[key])) throw new Error(data?.error || `HTTP ${res.status}`);
    return data[key];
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
      console.error('held items:', err);
      return { outcome: 'unconfirmed' };
    }
    if (res.ok && data?.success === true) return { outcome: 'done', status: data.status };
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
