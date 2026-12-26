/** HTTP adapter for what agents may do with external tools. */

export function createToolPermissionsApi({ apiBase = '', fetchImpl = (...args) => fetch(...args) } = {}) {
  const base = `${apiBase}/api/tool-permissions`;

  /** Throws with the server's reason. */
  async function send(path, method, body) {
    const res = await fetchImpl(`${base}${path}`, {
      method,
      credentials: 'same-origin',
      ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || !data) throw new Error(typeof data?.detail === 'string' ? data.detail : `HTTP ${res.status}`);
    return data;
  }

  return {
    list: async (serverId) => (await send(`/${encodeURIComponent(serverId)}`, 'GET')).tools,
    decide: (choice) => send('', 'PUT', choice),
    decideAll: (answer, tools) => send('/many', 'PUT', {
      answer, tools: tools.map(({ tool, seen }) => ({ tool, seen })),
    }),
    run: (tool, seen, args) => send('/run', 'POST', { tool, seen, arguments: args }),
  };
}
