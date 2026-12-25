/** Something that waits for approval: a row that opens to all of it. */

const CHEVRON = '<svg class="held-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';

export function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/**
 * @param {object} opts
 * @param {string} opts.id
 * @param {string} opts.title
 * @param {string} opts.badge
 * @param {string} opts.line shown under the title
 * @param {[string, string][]} opts.fields name and value; empty values are left out
 * @param {HTMLElement[]} opts.body
 * @param {{label: string, kind: 'primary' | 'secondary', onClick: () => void}[]} opts.actions
 * @param {boolean} opts.isOpen
 * @param {boolean} opts.isBusy a change of it has not been answered yet
 * @param {(open: boolean) => void} opts.onToggle
 */
export function createHeldItemCard({ id, title, badge, line, fields, body, actions, isOpen, isBusy, onToggle }) {
  const card = element('div', 'doclib-card memory-item held-card');
  card.dataset.heldId = id;

  const head = element('button', 'held-head');
  head.type = 'button';
  const summary = element('span', 'held-summary');
  const titleRow = element('span', 'held-title-row');
  titleRow.append(element('span', 'memory-item-title', title), element('span', 'held-badge', badge));
  summary.append(titleRow, element('span', 'held-line', line));
  head.append(summary);
  head.insertAdjacentHTML('beforeend', CHEVRON);

  const panel = element('div', 'held-panel');
  const list = element('dl', 'held-fields');
  for (const [name, value] of fields) {
    if (value) list.append(element('dt', '', name), element('dd', '', value));
  }
  const row = element('div', 'held-actions');
  for (const { label, kind, onClick } of actions) {
    const button = element('button', `confirm-btn confirm-btn-${kind}`, label);
    button.type = 'button';
    button.disabled = isBusy;
    button.addEventListener('click', onClick);
    row.append(button);
  }
  panel.append(list, ...body, row);

  const show = (open) => {
    head.setAttribute('aria-expanded', String(open));
    card.classList.toggle('is-open', open);
    panel.hidden = !open;
  };
  show(isOpen);
  head.addEventListener('click', () => {
    show(panel.hidden);
    onToggle(!panel.hidden);
  });

  card.append(head, panel);
  return card;
}

/**
 * What stays the same while a list of cards is drawn anew: which cards are
 * open, and which wait for the answer to a change.
 */
export function createHeldItemState() {
  const openIds = new Set();
  const busyIds = new Set();

  return {
    cardState: (id) => ({
      isOpen: openIds.has(id),
      isBusy: busyIds.has(id),
      onToggle: (open) => (open ? openIds.add(id) : openIds.delete(id)),
    }),

    /**
     * Make one change, say what became of it, and show the list again.
     * @param {string} id
     * @param {string} name what the user knows the item by
     * @param {(id: string) => Promise<{outcome: string, error?: string, status?: string}>} act
     * @param {{verb: string, done: (name: string, status?: string) => string}} words
     * @param {{notify: (message: string) => void, reload: () => void}} view
     */
    async change(id, name, act, words, { notify, reload }) {
      if (busyIds.has(id)) return;
      busyIds.add(id);
      for (const card of document.querySelectorAll('.held-card')) {
        if (card.dataset.heldId !== id) continue;
        card.querySelectorAll('.held-actions button').forEach((node) => { node.disabled = true; });
      }
      const { outcome, error, status } = await act(id).finally(() => busyIds.delete(id));
      if (outcome === 'done') {
        openIds.delete(id);
        notify(words.done(name, status));
      } else if (outcome === 'refused') {
        notify(`${name} was not ${words.verb}${error ? `: ${error}` : ''}`);
      } else {
        notify(`Could not confirm that ${name} was ${words.verb}. Check this list before you try again.`);
      }
      reload();
    },
  };
}
