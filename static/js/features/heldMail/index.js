/**
 * Mail that an agent wrote and that waits for the user's approval: public API
 * used by the Scheduled folder of the Email window (static/js/emailLibrary).
 */
import { createHeldMailApi } from './infrastructure/heldMailApi.js';
import { createHeldMailCard } from './ui/heldMailCard.js';

// Kept while the list is drawn anew. An id names one message of one account.
const openIds = new Set();
const busyIds = new Set();

export function loadHeldMail({ apiBase = '', api = createHeldMailApi({ apiBase }) } = {}) {
  return api.list();
}

/**
 * @param {object[]} items what loadHeldMail() answered
 * @param {object} opts
 * @param {string} [opts.apiBase]
 * @param {(accountId: string | null) => string} opts.accountLabel
 * @param {(utc: string) => string} opts.formatTime
 * @param {(host: HTMLElement, item: object) => void} opts.renderHtml
 * @param {(question: string, options: object) => Promise<boolean>} opts.confirm
 * @param {(message: string) => void} opts.notify
 * @param {() => void} opts.reload shows the list as the server has it now
 */
export function createHeldMailCards(items, opts) {
  const { apiBase = '', api = createHeldMailApi({ apiBase }), accountLabel, formatTime, renderHtml, confirm, notify, reload } = opts;

  async function change(item, act, words) {
    if (busyIds.has(item.id)) return;
    busyIds.add(item.id);
    for (const card of document.querySelectorAll('.email-held-card')) {
      if (card.dataset.heldId !== item.id) continue;
      card.querySelectorAll('.email-held-actions button').forEach((node) => { node.disabled = true; });
    }
    const { outcome, error } = await act(item.id).finally(() => busyIds.delete(item.id));
    const name = `"${item.subject || '(no subject)'}"`;
    if (outcome === 'done') {
      openIds.delete(item.id);
      notify(words.done(name));
    } else if (outcome === 'refused') {
      notify(`${name} was not ${words.verb}${error ? `: ${error}` : ''}`);
    } else {
      notify(`Could not confirm that ${name} was ${words.verb}. Check this list before you try again.`);
    }
    reload();
  }

  return items.map((item) => createHeldMailCard(item, {
    from: accountLabel(item.account_id),
    written: formatTime(item.created_at),
    isOpen: openIds.has(item.id),
    isBusy: busyIds.has(item.id),
    renderHtml,
    onToggle: (open) => (open ? openIds.add(item.id) : openIds.delete(item.id)),
    onApprove: () => change(item, api.approve, {
      verb: 'approved', done: (name) => `${name} is approved and will be sent shortly`,
    }),
    onDiscard: async () => {
      const sure = await confirm(`Discard "${item.subject || '(no subject)'}"? It will not be sent, and its text is deleted.`,
        { confirmText: 'Discard', cancelText: 'Keep', danger: true });
      if (sure) await change(item, api.discard, { verb: 'discarded', done: (name) => `${name} is discarded` });
    },
  }));
}
