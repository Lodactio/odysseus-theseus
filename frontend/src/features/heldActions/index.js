/**
 * Calls to external tools that wait for the user's approval: public API used
 * by the Activity view of the Tasks window (static/js/tasks.js).
 */
import { createHeldItemsApi } from '../../shared/platform/heldItemsApi.js';
import { createHeldItemCard, createHeldItemState, element } from '../../shared/ui/heldItemCard.js';

const state = createHeldItemState();

// Longer values are shown as text below the short ones.
const SHORT_VALUE = 120;

const BADGES = { held: 'NEEDS APPROVAL', running: 'RUNNING', unconfirmed: 'MAY HAVE RUN' };

const createApi = (apiBase) => createHeldItemsApi({ base: `${apiBase}/api/held-actions`, key: 'actions' });

export function loadHeldActions({ apiBase = '', api = createApi(apiBase) } = {}) {
  return api.list();
}

/** Everything the tool is given. Names with the same value share one entry. */
function describeArguments(args) {
  const namesByValue = new Map();
  for (const [name, value] of Object.entries(args || {})) {
    const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
    namesByValue.set(text, [...(namesByValue.get(text) || []), name]);
  }
  const entries = [...namesByValue].map(([text, names]) => [names.join(', '), text || '(empty)']);
  const isShort = ([, text]) => text.length <= SHORT_VALUE && !text.includes('\n');
  return { short: entries.filter(isShort), long: entries.filter((entry) => !isShort(entry)) };
}

/**
 * @param {object[]} items what loadHeldActions() answered
 * @param {object} opts
 * @param {string} [opts.apiBase]
 * @param {(utc: string) => string} opts.formatTime
 * @param {(question: string, options: object) => Promise<boolean>} opts.confirm
 * @param {(message: string) => void} opts.notify
 * @param {(serverId: string) => void} [opts.openServer] shows where to decide about its tools
 * @param {() => void} opts.reload shows the list as the server has it now
 */
export function createHeldActionCards(items, opts) {
  const { apiBase = '', api = createApi(apiBase), formatTime, confirm, openServer } = opts;

  return items.map((item) => {
    const tool = item.tool.split('__').slice(2).join('__');
    const server = item.server || 'a removed server';
    const title = item.title || tool;
    const name = `"${title}"`;
    const mayHaveRun = item.status === 'unconfirmed';
    const { short, long } = describeArguments(item.arguments);

    const onDiscard = async () => {
      const question = mayHaveRun
        ? `Remove ${name} from this list? It may already have run, and that is not undone.`
        : `Discard ${name}? It will not be given to ${server}, and this copy is deleted.`;
      const sure = await confirm(question, { confirmText: mayHaveRun ? 'Remove' : 'Discard', cancelText: 'Keep', danger: true });
      if (sure) await state.change(item.id, name, api.discard, { verb: 'discarded', done: () => `${name} is discarded` }, opts);
    };
    const onApprove = async () => {
      if (mayHaveRun && !await confirm(`Run ${tool} again? If it did run the first time, it happens twice.`,
        { confirmText: 'Run again', cancelText: 'Cancel', danger: true })) return;
      await state.change(item.id, name, api.approve, {
        verb: 'run',
        done: (_, status) => (status === 'running' ? `${name} is approved and still running` : `${server} confirmed ${name}`),
      }, opts);
    };

    return createHeldItemCard({
      id: item.id,
      title,
      badge: item.denied && item.status === 'held' ? 'TOOL NOT ALLOWED' : BADGES[item.status] || item.status,
      line: `${tool} on ${server} · Written ${formatTime(item.created_at)}`,
      fields: [['Tool', tool], ['Server', server], ['Problem', item.error], ['Not sent', item.denied], ...short],
      body: long.flatMap(([names, text]) => [element('div', 'held-body-name', names), element('div', 'held-body', text)]),
      actions: item.status === 'running' ? [] : [
        { label: mayHaveRun ? 'Remove' : 'Discard', kind: 'secondary', onClick: onDiscard },
        ...(item.denied
          ? openServer ? [{ label: 'Decide about this tool', kind: 'primary', onClick: () => openServer(item.tool.split('__')[1]) }] : []
          : [{ label: mayHaveRun ? 'Run again' : 'Approve and run', kind: 'primary', onClick: onApprove }]),
      ],
      ...state.cardState(item.id),
    });
  });
}
