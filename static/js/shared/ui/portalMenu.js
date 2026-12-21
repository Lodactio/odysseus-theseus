// Body-portaled dropdown menus. Positions a menu against an anchor with
// viewport clamping, raises it with topPortalZ(), and dismisses through
// bindMenuDismiss so Escape, outside click, scroll, and resize share one
// teardown path.

import { bindMenuDismiss } from '/static/js/escMenuStack.js';
import { topPortalZ } from '/static/js/toolWindowZOrder.js';

export const ANCHOR_GAP = 4;
export const VIEWPORT_MARGIN = 6;

function viewportBox() {
  const view = globalThis.visualViewport;
  if (view && Number.isFinite(view.width) && Number.isFinite(view.height)) {
    return {
      top: view.offsetTop || 0,
      left: view.offsetLeft || 0,
      width: view.width,
      height: view.height,
    };
  }
  return {
    top: 0,
    left: 0,
    width: globalThis.innerWidth || 0,
    height: globalThis.innerHeight || 0,
  };
}

export function positionPortalMenu(menu, anchor, {
  gap = ANCHOR_GAP,
  margin = VIEWPORT_MARGIN,
  align = 'right',
} = {}) {
  if (!menu || !anchor || typeof anchor.getBoundingClientRect !== 'function') return;
  const rect = anchor.getBoundingClientRect();
  const view = viewportBox();
  menu.style.position = 'fixed';
  menu.style.right = 'auto';
  menu.style.bottom = 'auto';
  menu.style.maxHeight = '';
  menu.style.overflowY = '';

  const measured = menu.getBoundingClientRect();
  const menuWidth = measured.width || menu.offsetWidth || 0;
  const menuHeight = measured.height || menu.offsetHeight || 0;
  const viewRight = view.left + view.width;
  const viewBottom = view.top + view.height;

  let top = rect.bottom + gap;
  const fitsBelow = top + menuHeight <= viewBottom - margin;
  const aboveTop = rect.top - gap - menuHeight;
  if (!fitsBelow && aboveTop >= view.top + margin) {
    top = aboveTop;
  }
  top = Math.max(view.top + margin, top);

  let left = align === 'left' ? rect.left : rect.right - menuWidth;
  const maxLeft = viewRight - margin - menuWidth;
  left = Math.min(Math.max(view.left + margin, left), Math.max(view.left + margin, maxLeft));

  menu.style.top = `${Math.round(top)}px`;
  menu.style.left = `${Math.round(left)}px`;

  const placed = menu.getBoundingClientRect();
  if (placed.bottom > viewBottom - margin) {
    const capped = Math.max(80, viewBottom - margin - placed.top);
    menu.style.maxHeight = `${Math.round(capped)}px`;
    menu.style.overflowY = 'auto';
  }
}

export function openPortalMenu({
  menu,
  anchor,
  restoreParent,
  gap = ANCHOR_GAP,
  margin = VIEWPORT_MARGIN,
  align = 'right',
  zIndex,
  scrollContainers = [],
  isInside,
  onClose,
  restoreFocusOnUserDismiss = true,
} = {}) {
  if (!menu || !anchor) return () => {};
  if (typeof menu._dismiss === 'function') menu._dismiss();

  let closed = false;
  let programmaticClose = false;
  let stackClose = () => {};

  const onScrollOrResize = () => close({ restoreFocus: false });

  function detach() {
    for (const container of scrollContainers) {
      container?.removeEventListener?.('scroll', onScrollOrResize);
    }
    globalThis.removeEventListener?.('resize', onScrollOrResize);
  }

  function finish() {
    if (closed) return;
    closed = true;
    detach();
    menu.style.display = 'none';
    menu.hidden = true;
    menu.style.maxHeight = '';
    menu.style.overflowY = '';
    if (restoreParent) {
      if (menu.parentElement !== restoreParent) restoreParent.appendChild(menu);
    } else if (menu.parentNode) {
      menu.remove();
    }
    if (typeof onClose === 'function') {
      try { onClose(); } catch {}
    }
    if (!programmaticClose && restoreFocusOnUserDismiss && typeof anchor.focus === 'function') {
      try { anchor.focus(); } catch {}
    }
  }

  function close({ restoreFocus = false } = {}) {
    if (closed) return;
    programmaticClose = !restoreFocus;
    stackClose();
  }

  document.body.appendChild(menu);
  menu.hidden = false;
  menu.style.display = 'block';
  menu.style.position = 'fixed';
  menu.style.zIndex = String(zIndex ?? topPortalZ());
  positionPortalMenu(menu, anchor, { gap, margin, align });

  const isOutside = (ev) => !(
    menu.contains(ev.target)
    || anchor.contains(ev.target)
    || (typeof isInside === 'function' && isInside(ev.target))
  );
  // Outside-click and Escape land here with programmaticClose still false, so
  // finish() restores focus. Programmatic close() sets the flag first.
  stackClose = bindMenuDismiss(menu, finish, isOutside);
  menu._dismiss = () => close({ restoreFocus: false });

  for (const container of scrollContainers) {
    container?.addEventListener?.('scroll', onScrollOrResize, { passive: true });
  }
  globalThis.addEventListener?.('resize', onScrollOrResize);

  const userClose = () => close({ restoreFocus: true });
  userClose.programmatic = () => close({ restoreFocus: false });
  return userClose;
}
