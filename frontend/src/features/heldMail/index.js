/**
 * Mail that an agent wrote and that waits for the user's approval: public API
 * used by the Scheduled folder of the Email window (static/js/emailLibrary).
 */
import { createHeldItemsApi } from '../../shared/platform/heldItemsApi.js';
import { createHeldItemCard, createHeldItemState, element } from '../../shared/ui/heldItemCard.js';

// An id names one message of one account.
const state = createHeldItemState();

const createApi = (apiBase) => createHeldItemsApi({ base: `${apiBase}/api/email/pending`, key: 'pending' });

export function loadHeldMail({ apiBase = '', api = createApi(apiBase) } = {}) {
  return api.list();
}

function messageBody(item, renderHtml) {
  const body = element('div', 'held-body');
  if (!item.body_html) {
    body.textContent = item.body || '(no text)';
    return body;
  }
  // What the recipients will see, not the plain text that goes with it.
  body.classList.add('email-reader-body', 'html-body', 'held-body-html');
  renderHtml(body, item);
  return body;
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
  const { apiBase = '', api = createApi(apiBase), accountLabel, formatTime, renderHtml, confirm } = opts;

  return items.map((item) => {
    const title = item.subject || '(no subject)';
    const name = `"${title}"`;
    const files = item.attachments || [];
    const onDiscard = async () => {
      const sure = await confirm(`Discard ${name}? It will not be sent, and its text is deleted.`,
        { confirmText: 'Discard', cancelText: 'Keep', danger: true });
      if (sure) await state.change(item.id, name, api.discard, { verb: 'discarded', done: () => `${name} is discarded` }, opts);
    };
    const onApprove = () => state.change(item.id, name, api.approve, {
      verb: 'approved', done: () => `${name} is approved and will be sent shortly`,
    }, opts);
    return createHeldItemCard({
      id: item.id,
      title,
      badge: 'NEEDS APPROVAL',
      line: `To: ${item.to_addr || '(no recipient)'} · Written ${formatTime(item.created_at)}`,
      fields: [
        ['From', accountLabel(item.account_id)], ['To', item.to_addr], ['Cc', item.cc], ['Bcc', item.bcc],
        [files.length === 1 ? 'Attachment' : 'Attachments', files.join('\n')],
      ],
      body: [messageBody(item, renderHtml)],
      actions: [
        { label: 'Discard', kind: 'secondary', onClick: onDiscard },
        { label: 'Approve and send', kind: 'primary', onClick: onApprove },
      ],
      ...state.cardState(item.id),
    });
  });
}
