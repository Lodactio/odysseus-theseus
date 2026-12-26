/**
 * What agents may do with the tools of one external server: public API used by
 * Settings > Integrations (static/js/settings/integrations/forms/mcp.js).
 */
import { element } from '../../shared/ui/heldItemCard.js';
import { groupTools, serverNote } from './domain/toolPermissions.js';
import { createToolPermissionsApi } from './infrastructure/toolPermissionsApi.js';
import { createToolCard } from './ui/toolCard.js';

const formatDay = (utc) => new Date(utc).toLocaleDateString();
const formatTime = (utc) => new Date(utc).toLocaleString();

/**
 * @param {HTMLElement} host
 * @param {object} opts
 * @param {string} opts.serverId
 * @param {string} opts.serverName
 * @param {{enabled: boolean, connected: boolean, needsSignIn: boolean}} [opts.server] why tools may be missing
 * @param {(reload: () => void) => Promise<Map<string, HTMLElement[]>>} opts.waitingCalls cards by tool
 * @param {(question: string, options: object) => Promise<boolean>} opts.confirm
 * @param {(message: string) => void} opts.notify
 * @param {(tools: object[]) => void} [opts.changed] after a decision
 */
export async function mountToolPermissions(host, opts) {
  const { serverId, serverName, waitingCalls, confirm, notify, changed = () => {}, server, api = createToolPermissionsApi() } = opts;
  const openTools = new Set();
  let newest = 0;
  let shown = [];

  async function decide(work, words, toolName = '') {
    try {
      const { problems = [] } = await work();
      notify(problems.length ? `${problems.length} could not be changed: ${problems[0].error}` : words);
    } catch (error) {
      notify(`Not changed: ${error.message}`);
    }
    await render();
    // The button that was pressed is gone.
    const cards = [...host.querySelectorAll('.tperm-tool')];
    (cards.find((card) => card.dataset.tool === toolName) || cards[0])?.querySelector('.tperm-head').focus({ preventScroll: true });
    changed(shown);
  }

  async function denyAll(tools) {
    const question = `Deny ${tools.length} tools of ${serverName}? You can change each one later.`;
    if (await confirm(question, { confirmText: 'Deny all', danger: true })) await decide(() => api.decideAll('denied', tools), 'Denied');
  }

  function buildGroup({ state, title, tools }, waiting) {
    const section = element('section', 'tperm-group');
    const head = element('div', 'tperm-group-head');
    head.append(element('h3', '', `${title} (${tools.length})`));
    const present = tools.filter((tool) => tool.available);
    if (state === 'undecided' && present.length > 1) {
      for (const [text, act] of [['Ask for all', () => decide(() => api.decideAll('ask', present), 'Agents ask you before each call')],
        ['Deny all', () => denyAll(present)]]) {
        const button = element('button', 'admin-btn-sm', text);
        button.type = 'button';
        button.addEventListener('click', act);
        head.append(button);
      }
    }
    section.append(head, ...tools.map((tool) => createToolCard(tool, {
      api, confirm, notify, formatDay, formatTime,
      waiting: waiting.get(tool.tool) || [],
      isOpen: openTools.has(tool.tool),
      onToggle: (open) => (open ? openTools.add(tool.tool) : openTools.delete(tool.tool)),
      save: (choice) => decide(() => api.decide(choice), `Saved for ${tool.name}`, tool.name),
    })));
    return section;
  }

  async function render() {
    const turn = newest += 1;
    let content;
    try {
      const [tools, waiting] = await Promise.all([api.list(serverId), waitingCalls(render)]);
      shown = tools;
      content = groupTools(tools).map((group) => buildGroup(group, waiting));
      const note = serverNote(serverName, tools, server);
      if (note) content.unshift(element('p', 'tperm-note', note));
      if (!content.length) content = [element('p', 'tperm-note', 'The server lists no tools.')];
    } catch (error) {
      content = [element('p', 'tperm-note', `Could not load the tools: ${error.message}`)];
    }
    if (turn !== newest) return;
    host.replaceChildren(element('p', 'tperm-note',
      'Agents can use a tool only after you decide about it. Your decision ends when the server, its sign-in or the tool changes.'),
    ...content);
  }

  await render();
}
