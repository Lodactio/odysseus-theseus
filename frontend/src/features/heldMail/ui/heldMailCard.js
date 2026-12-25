/** One message that waits for approval: a row that opens to the whole message. */

const CHEVRON = '<svg class="email-held-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(label, className, onClick) {
  const node = element('button', `confirm-btn ${className}`, label);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}

function messageBody(item, renderHtml) {
  const body = element('div', 'email-held-body');
  if (!item.body_html) {
    body.textContent = item.body || '(no text)';
    return body;
  }
  // What the recipients will see, not the plain text that goes with it.
  body.classList.add('email-reader-body', 'html-body', 'email-held-body-html');
  renderHtml(body, item);
  return body;
}

/**
 * @param {object} item a row of GET /api/email/pending
 * @param {object} opts
 * @param {string} opts.from the account it will be sent from
 * @param {string} opts.written when it was written
 * @param {boolean} opts.isOpen
 * @param {boolean} opts.isBusy a change of it has not been answered yet
 * @param {(host: HTMLElement, item: object) => void} opts.renderHtml
 * @param {(open: boolean) => void} opts.onToggle
 * @param {() => void} opts.onApprove
 * @param {() => void} opts.onDiscard
 */
export function createHeldMailCard(item, opts) {
  const card = element('div', 'doclib-card memory-item email-held-card');
  card.dataset.heldId = item.id;

  const head = element('button', 'email-held-head');
  head.type = 'button';
  const summary = element('span', 'email-held-summary');
  const titleRow = element('span', 'email-held-title-row');
  titleRow.append(
    element('span', 'memory-item-title', item.subject || '(no subject)'),
    element('span', 'email-held-badge', 'NEEDS APPROVAL'),
  );
  summary.append(titleRow, element('span', 'email-held-line', `To: ${item.to_addr || '(no recipient)'} · Written ${opts.written}`));
  head.append(summary);
  head.insertAdjacentHTML('beforeend', CHEVRON);

  const panel = element('div', 'email-held-panel');
  const fields = element('dl', 'email-held-fields');
  const files = item.attachments || [];
  for (const [name, value] of [
    ['From', opts.from], ['To', item.to_addr], ['Cc', item.cc], ['Bcc', item.bcc],
    [files.length === 1 ? 'Attachment' : 'Attachments', files.join('\n')],
  ]) {
    if (value) fields.append(element('dt', '', name), element('dd', '', value));
  }
  const actions = element('div', 'email-held-actions');
  actions.append(
    button('Discard', 'confirm-btn-secondary', opts.onDiscard),
    button('Approve and send', 'confirm-btn-primary', opts.onApprove),
  );
  for (const action of actions.children) action.disabled = opts.isBusy;
  panel.append(fields, messageBody(item, opts.renderHtml), actions);

  const show = (open) => {
    head.setAttribute('aria-expanded', String(open));
    card.classList.toggle('is-open', open);
    panel.hidden = !open;
  };
  show(opts.isOpen);
  head.addEventListener('click', () => {
    show(panel.hidden);
    opts.onToggle(!panel.hidden);
  });

  card.append(head, panel);
  return card;
}
