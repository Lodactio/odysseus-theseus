/** The Notes panel's Trash view: the header's Trash button swaps the list for the caller's deleted notes, each with when it was deleted, when it goes for good, Restore and Delete forever, plus Empty trash. Escape or the button again goes back to the notes. Built from DOM nodes, no HTML strings. */
import { deletedText, purgeTime, removalText, retentionText, trashSnippet, trashTitle } from '../domain/trashText.js';
import { asDate } from '../domain/historyText.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
// Icon grammar: 24-unit box, stroked in the text colour.
const TRASH_PATHS = ['M3 6h18', 'M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6', 'M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2'];
const CLOSE_PATHS = ['M6 6l12 12', 'M18 6L6 18'];
const RESTORE_PATHS = ['M3 12a9 9 0 1 0 3-6.7', 'M3 4v5h5'];

function icon(paths, size = 14, strokeWidth = 2) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  for (const [k, v] of Object.entries({ width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': strokeWidth, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) svg.setAttribute(k, String(v));
  for (const d of paths) {
    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', d);
    svg.appendChild(path);
  }
  return svg;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function button(className, label, paths, { ariaLabel } = {}) {
  const b = el('button', className);
  b.type = 'button';
  if (paths) b.appendChild(icon(paths, 12));
  b.appendChild(el('span', null, label));
  if (ariaLabel) b.setAttribute('aria-label', ariaLabel);
  return b;
}

/**
 * Ports: `trash` (application/trash.js), `clock` ({ now }), `exitSelectMode()`,
 * and `fullTime(date)` (a date in full, for tooltips).
 */
export function createTrashView({ trash, clock, exitSelectMode, fullTime = date => date.toLocaleString() }) {
  let pane = null;
  let toggle = null;
  let section = null;
  let openNow = false;
  let generation = 0;

  function syncToggle() {
    if (!toggle) return;
    toggle.classList.toggle('active', openNow);
    toggle.setAttribute('aria-pressed', openNow ? 'true' : 'false');
    toggle.title = openNow ? 'Back to notes' : 'View trash';
    toggle.setAttribute('aria-label', openNow ? 'Close trash, back to notes' : 'View trash');
    const label = el('span', 'notes-header-btn-label', 'Trash');
    toggle.replaceChildren(icon(openNow ? CLOSE_PATHS : TRASH_PATHS, 14, openNow ? 2.4 : 2), label);
  }

  /** Wire the panel's Trash button and give the view a home after the notes list. Called on every panel open. */
  function mount(nextPane, nextToggle) {
    pane = nextPane;
    toggle = nextToggle;
    openNow = false;
    section = el('section', 'notes-trash-view');
    section.hidden = true;
    section.setAttribute('aria-label', 'Trash');
    const body = pane.querySelector('.notes-pane-body');
    if (body) body.after(section); else pane.appendChild(section);
    pane.classList.remove('notes-pane-trash');
    if (toggle) toggle.addEventListener('click', () => (openNow ? close() : open()));
    syncToggle();
  }

  const isOpen = () => openNow && !!pane?.isConnected;

  async function open() {
    if (!pane?.isConnected || openNow) return;
    exitSelectMode?.();
    openNow = true;
    pane.classList.add('notes-pane-trash');
    section.hidden = false;
    syncToggle();
    status('Loading…');
    await reload({ focus: 'first' });
  }

  function close() {
    if (!openNow) return;
    openNow = false;
    generation += 1;
    if (pane) pane.classList.remove('notes-pane-trash');
    if (section) { section.hidden = true; section.replaceChildren(); }
    syncToggle();
    if (toggle?.isConnected) toggle.focus({ preventScroll: true });
  }

  function status(message, { retry = false } = {}) {
    const box = el('div', 'notes-trash-status');
    box.setAttribute('role', 'status');
    box.appendChild(el('span', null, message));
    if (retry) {
      const again = button('memory-toolbar-btn notes-trash-btn', 'Try again');
      again.addEventListener('click', () => { status('Loading…'); reload({ focus: 'first' }); });
      box.appendChild(again);
    }
    section.replaceChildren(box);
  }

  async function reload({ focus = null } = {}) {
    const mine = ++generation;
    try {
      await trash.load();
    } catch {
      if (mine === generation && openNow) status('Could not load the Trash.', { retry: true });
      return;
    }
    if (mine !== generation || !openNow) return;
    render({ focus });
  }

  function emptyState(retentionDays) {
    const box = el('div', 'notes-trash-empty-state');
    box.appendChild(icon(TRASH_PATHS, 28, 1.6));
    box.appendChild(el('p', 'notes-trash-empty-title', 'The Trash is empty'));
    box.appendChild(el('p', 'notes-trash-empty-hint', retentionText(retentionDays)));
    return box;
  }

  function row(note, retentionDays, now) {
    const item = el('li', 'notes-trash-item');
    item.dataset.noteId = note.id;
    const text = el('div', 'notes-trash-item-text');
    const title = el('span', 'notes-trash-item-title', trashTitle(note));
    title.id = `notes-trash-title-${note.id}`;
    text.appendChild(title);
    const snippet = trashSnippet(note);
    if (snippet) text.appendChild(el('span', 'notes-trash-item-snippet', snippet));
    const meta = el('span', 'notes-trash-item-meta');
    if (note.deleted_at) {
      const deleted = el('time', null, deletedText(note.deleted_at, now));
      const at = asDate(note.deleted_at);
      deleted.dateTime = at.toISOString();
      deleted.title = fullTime(at);
      meta.appendChild(deleted);
    }
    const removal = removalText(note.deleted_at, retentionDays, now);
    if (removal) {
      if (meta.childNodes.length) meta.appendChild(el('span', 'notes-trash-item-sep', ' · '));
      const when = el('time', 'notes-trash-item-removal', removal);
      const at = purgeTime(note.deleted_at, retentionDays);
      if (at) { when.dateTime = at.toISOString(); when.title = fullTime(at); }
      meta.appendChild(when);
    }
    if (meta.childNodes.length) text.appendChild(meta);
    item.appendChild(text);

    const actions = el('div', 'notes-trash-item-actions');
    const name = trashTitle(note);
    const restore = button('memory-toolbar-btn notes-trash-btn', 'Restore', RESTORE_PATHS, { ariaLabel: `Restore ${name}` });
    restore.dataset.act = 'restore';
    const purge = button('memory-toolbar-btn danger notes-trash-btn', 'Delete forever', TRASH_PATHS, { ariaLabel: `Delete ${name} forever` });
    purge.dataset.act = 'purge';
    restore.addEventListener('click', () => act(note.id, 'restore', [restore, purge]));
    purge.addEventListener('click', () => act(note.id, 'purge', [restore, purge]));
    actions.append(restore, purge);
    item.appendChild(actions);
    return item;
  }

  function render({ focus = null, after = null } = {}) {
    if (!section || !openNow) return;
    const { notes, retentionDays } = trash.snapshot();
    const now = new Date(clock.now());
    const head = el('div', 'notes-trash-head');
    head.appendChild(el('p', 'notes-trash-intro', retentionText(retentionDays)));
    if (notes.length) {
      const emptyBtn = button('memory-toolbar-btn danger notes-trash-btn notes-trash-empty-btn', 'Empty trash', TRASH_PATHS);
      emptyBtn.addEventListener('click', async () => {
        emptyBtn.disabled = true;
        await trash.empty();
        if (!openNow) return;
        render({ focus: 'first' });
      });
      head.appendChild(emptyBtn);
    }
    if (!notes.length) {
      section.replaceChildren(emptyState(retentionDays));
      if (focus) toggle?.focus({ preventScroll: true });
      return;
    }
    const list = el('ul', 'notes-trash-list');
    list.setAttribute('aria-label', 'Deleted notes');
    for (const note of notes) list.appendChild(row(note, retentionDays, now));
    section.replaceChildren(head, list);
    // Keep the keyboard where the removed row was: the next row, else the last.
    let target = null;
    if (after != null) {
      const rows = [...list.children];
      target = rows[Math.min(after, rows.length - 1)]?.querySelector('[data-act="restore"]');
    } else if (focus === 'first') {
      target = list.querySelector('[data-act="restore"]');
    }
    target?.focus({ preventScroll: false });
  }

  async function act(id, kind, buttons) {
    const before = trash.snapshot().notes.findIndex(n => n.id === id);
    buttons.forEach(b => { b.disabled = true; });
    const done = kind === 'restore' ? await trash.restore(id) : await trash.purge(id);
    if (!openNow) return;
    if (!done) {
      buttons.forEach(b => { if (b.isConnected) b.disabled = false; });
      // A cancelled confirm leaves the row; give the keyboard back to it.
      if (kind === 'purge') buttons[1]?.focus({ preventScroll: true });
      return;
    }
    render({ after: Math.max(before, 0) });
  }

  return { mount, open, close, isOpen, toggle: () => (openNow ? close() : open()) };
}
