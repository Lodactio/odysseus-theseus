// Chat composer feature entry point, used by static/app.js and fileHandler.js.

export {
  DEFAULT_PASTE_TO_DOCUMENT_CHARS,
  normalizePastedText,
  pastedTextName,
  pasteLimit,
  shouldAttachPastedText,
} from './domain/pastedText.js';
