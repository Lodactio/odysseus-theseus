// Recurring-event scope dialog: "This event / This and following events /
// All events". Follows the styledConfirm contract (static/js/ui.js): a native
// <dialog closedby="any"> opened with showModal(), so the page is inert, Tab
// stays inside, Escape and a backdrop press cancel (pointer-bounds fallback
// where closedby is unsupported) and focus returns to the trigger. ui.js's
// global Escape handler defers to an open modal <dialog>.

import { scopeChoices, scopeDialogText } from '../domain/recurrenceScope.js';

const DIALOG_ID = 'cal-recur-scope-dialog';

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function ensureDialog() {
  let dialog = document.getElementById(DIALOG_ID);
  if (dialog) return dialog;
  dialog = document.createElement('dialog');
  dialog.id = DIALOG_ID;
  dialog.className = 'cal-recur-scope-dialog';
  dialog.setAttribute('closedby', 'any');
  dialog.setAttribute('aria-labelledby', `${DIALOG_ID}-title`);
  dialog.setAttribute('aria-describedby', `${DIALOG_ID}-msg`);
  const box = el('div', 'modal-content styled-confirm-box cal-recur-scope-box');
  const header = el('div', 'modal-header');
  const title = el('h4', null, '');
  title.id = `${DIALOG_ID}-title`;
  header.append(title);
  const body = el('div', 'modal-body cal-recur-scope-body');
  const msg = el('p', null, '');
  msg.id = `${DIALOG_ID}-msg`;
  const options = el('div', 'cal-recur-scope-options');
  options.setAttribute('role', 'group');
  options.setAttribute('aria-labelledby', `${DIALOG_ID}-title`);
  body.append(msg, options);
  const footer = el('div', 'modal-footer');
  const cancel = el('button', 'confirm-btn confirm-btn-secondary cal-recur-scope-cancel', 'Cancel');
  cancel.type = 'button';
  footer.append(cancel);
  box.append(header, body, footer);
  dialog.append(box);
  document.body.appendChild(dialog);
  return dialog;
}

function optionButton(choice, danger) {
  const btn = el('button', `cal-recur-scope-option${danger ? ' is-danger' : ''}`);
  btn.type = 'button';
  btn.dataset.scope = choice.scope;
  const label = el('span', 'cal-recur-scope-option-label', choice.label);
  const hint = el('span', 'cal-recur-scope-option-hint', choice.hint);
  btn.append(label, hint);
  return btn;
}

/**
 * Ask which occurrences an edit applies to. Resolves to 'occurrence',
 * 'following' or 'series', or null when cancelled.
 *
 * @param {object} opts
 * @param {'edit'|'move'|'resize'|'delete'} opts.action
 * @param {string} [opts.summary] event title, shown in the question
 * @param {boolean} [opts.seriesOnlyChanged] hide "This event"
 * @param {() => number} [opts.topZ] z-index source for the non-<dialog> fallback
 */
export function chooseRecurrenceScope({ action = 'edit', summary = '', seriesOnlyChanged = false, topZ } = {}) {
  return new Promise((resolve) => {
    const dialog = ensureDialog();
    const text = scopeDialogText(action, summary);
    const choices = scopeChoices({ action, seriesOnlyChanged });
    dialog.querySelector(`#${DIALOG_ID}-title`).textContent = text.title;
    dialog.querySelector(`#${DIALOG_ID}-msg`).textContent = text.message;
    const options = dialog.querySelector('.cal-recur-scope-options');
    const buttons = choices.map((choice) => optionButton(choice, text.danger));
    options.replaceChildren(...buttons);
    const cancelBtn = dialog.querySelector('.cal-recur-scope-cancel');
    const box = dialog.querySelector('.modal-content');
    const focusables = [...buttons, cancelBtn];

    const native = typeof dialog.showModal === 'function';
    const needsClosedByFallback = native && (
      typeof HTMLDialogElement === 'undefined' || !('closedBy' in HTMLDialogElement.prototype)
    );
    const prevFocus = native ? null : document.activeElement;
    let settled = false;
    let pressedOutside = false;

    const isOutsideBox = (e) => {
      const r = box.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const moveFocus = (dir) => {
      const i = focusables.indexOf(document.activeElement);
      focusables[(i + dir + focusables.length) % focusables.length].focus();
    };

    function finish(result) {
      if (settled) return;
      settled = true;
      options.removeEventListener('click', onOption);
      cancelBtn.removeEventListener('click', onCancel);
      dialog.removeEventListener('cancel', onDialogCancel);
      dialog.removeEventListener('close', onDialogClose);
      dialog.removeEventListener('keydown', onKey);
      dialog.removeEventListener('pointerdown', onPointerDown);
      dialog.removeEventListener('pointerup', onPointerUp);
      document.removeEventListener('keydown', onFallbackKey, true);
      if (native) {
        if (dialog.open) {
          try { dialog.close(); } catch { /* already closed */ }
        }
        dialog.returnValue = '';
      } else {
        dialog.classList.remove('cal-recur-scope-fallback-open');
        dialog.removeAttribute('open');
        dialog.style.zIndex = '';
        try { prevFocus?.focus?.(); } catch { /* trigger gone */ }
      }
      resolve(result);
    }
    function onOption(e) {
      const btn = e.target.closest('.cal-recur-scope-option');
      if (btn) finish(btn.dataset.scope);
    }
    function onCancel() { finish(null); }
    function onDialogCancel(e) { e.stopPropagation(); finish(null); }
    function onDialogClose() { finish(null); }
    function onPointerDown(e) { pressedOutside = isOutsideBox(e); }
    function onPointerUp(e) {
      const dismiss = pressedOutside && isOutsideBox(e);
      pressedOutside = false;
      if (dismiss) finish(null);
    }
    function arrowKey(e) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowRight') { e.preventDefault(); moveFocus(1); return true; }
      if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') { e.preventDefault(); moveFocus(-1); return true; }
      return false;
    }
    function onKey(e) {
      if (arrowKey(e)) return;
      // Keep document-level Escape handlers from closing the calendar
      // behind; the <dialog> still fires `cancel`.
      if (e.key === 'Escape') e.stopPropagation();
    }
    function onFallbackKey(e) {
      if (arrowKey(e)) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        finish(null);
      } else if (e.key === 'Tab') {
        e.preventDefault();
        moveFocus(e.shiftKey ? -1 : 1);
      }
    }

    options.addEventListener('click', onOption);
    cancelBtn.addEventListener('click', onCancel);
    if (native) {
      dialog.addEventListener('cancel', onDialogCancel);
      dialog.addEventListener('close', onDialogClose);
      dialog.addEventListener('keydown', onKey);
      if (needsClosedByFallback) {
        dialog.addEventListener('pointerdown', onPointerDown);
        dialog.addEventListener('pointerup', onPointerUp);
      }
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
      dialog.setAttribute('role', 'dialog');
      dialog.setAttribute('aria-modal', 'true');
      dialog.classList.add('cal-recur-scope-fallback-open');
      if (typeof topZ === 'function') dialog.style.zIndex = String(topZ() + 1000);
      dialog.addEventListener('pointerdown', onPointerDown);
      dialog.addEventListener('pointerup', onPointerUp);
      document.addEventListener('keydown', onFallbackKey, true);
    }
    // The narrowest choice first: nothing wider happens on a stray Enter.
    buttons[0].focus();
  });
}
