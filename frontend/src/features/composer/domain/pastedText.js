// When a paste into the chat composer becomes an attached text document, and
// how that document is named.
//
// Pure: no DOM, no fetch.

/** Mirrors `paste_to_document_chars` in src/settings.py DEFAULT_SETTINGS. */
export const DEFAULT_PASTE_TO_DOCUMENT_CHARS = 5000;

// Survives the server's file name cleaning unchanged.
const NAME_STEM = 'pasted-text';
const NAME_EXTENSION = '.txt';

/** The stored setting as a usable limit; 0 turns the feature off. */
export function pasteLimit(value) {
  const limit = Number(value);
  return value !== null && value !== '' && Number.isFinite(limit) && limit >= 0
    ? limit
    : DEFAULT_PASTE_TO_DOCUMENT_CHARS;
}

/** Line endings as a textarea stores them. */
export function normalizePastedText(text) {
  return String(text ?? '').replace(/\r\n?/g, '\n');
}

/**
 * `draft` is the message text around the paste. A slash command takes its
 * argument from the message itself, so a paste into one stays there.
 */
export function shouldAttachPastedText({ text, limit, draft = '' }) {
  if (!limit || text.length <= limit || !text.trim()) return false;
  return !draft.trimStart().startsWith('/');
}

/** "pasted-text.txt", then "pasted-text-2.txt" and so on. */
export function pastedTextName(takenNames = []) {
  const taken = new Set(takenNames);
  let name = NAME_STEM + NAME_EXTENSION;
  for (let n = 2; taken.has(name); n += 1) name = `${NAME_STEM}-${n}${NAME_EXTENSION}`;
  return name;
}
