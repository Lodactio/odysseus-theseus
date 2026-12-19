/**
 * Returns true while an Input Method Editor (IME) composition session is active
 * for a keyboard event, including the Safari/WebKit fallback (keyCode === 229,
 * WebKit bug 165004) where `isComposing` is already false on the confirming Enter.
 */
export function isImeEvent(e) {
  return Boolean(e && (e.isComposing || e.keyCode === 229));
}
