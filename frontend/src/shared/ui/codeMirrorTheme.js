/**
 * CodeMirror theme built only from the app's real :root tokens, so every
 * built-in theme and every user palette restyles the editor automatically:
 * --bg/--fg/--red surfaces through color-mix(), --hl-* for syntax colors.
 */

const mix = (color, percent, base = 'transparent') => `color-mix(in srgb, ${color} ${percent}%, ${base})`;

/** EditorView.theme() spec for the shared editor chrome. */
export function editorThemeSpec() {
  return {
    '&': {
      height: '100%',
      color: 'var(--fg)',
      backgroundColor: 'var(--bg)',
      fontSize: 'inherit',
    },
    '&.cm-focused': { outline: 'none' },
    '.cm-scroller': {
      fontFamily: 'inherit',
      lineHeight: 'inherit',
      scrollbarWidth: 'thin',
      scrollbarColor: `${mix('var(--fg)', 28)} transparent`,
      overscrollBehavior: 'contain',
    },
    '.cm-content': {
      caretColor: 'var(--fg)',
      padding: 'var(--cmx-pad-y, 10px) 0',
      fontVariantLigatures: 'none',
    },
    '.cm-line': { padding: '0 var(--cmx-pad-right, 12px) 0 var(--cmx-pad-left, 12px)' },
    '.cm-cursor, .cm-dropCursor': { borderLeftColor: 'var(--fg)', borderLeftWidth: '1.5px' },
    '&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground, .cm-content ::selection': {
      backgroundColor: mix('var(--red)', 32),
    },
    '.cm-selectionBackground': { backgroundColor: mix('var(--red)', 22) },
    '.cm-activeLine': { backgroundColor: mix('var(--fg)', 4) },
    '.cm-activeLineGutter': { backgroundColor: 'transparent', color: mix('var(--fg)', 70) },
    '.cm-gutters': {
      backgroundColor: 'var(--bg)',
      color: mix('var(--fg)', 30),
      border: 'none',
      fontSize: 'inherit',
    },
    '.cm-lineNumbers .cm-gutterElement': { padding: '0 6px 0 8px', minWidth: '28px' },
    '.cm-placeholder': { color: mix('var(--fg)', 25) },
    '.cm-specialChar': { color: 'var(--red)' },
    '&.cm-focused .cm-matchingBracket': {
      backgroundColor: mix('var(--hl-function, var(--fg))', 18),
      outline: `1px solid ${mix('var(--hl-function, var(--fg))', 45)}`,
    },
    '&.cm-focused .cm-nonmatchingBracket': { backgroundColor: mix('var(--red)', 30) },
    '.cm-selectionMatch': { backgroundColor: mix('var(--fg)', 10) },
    '.cm-searchMatch': { backgroundColor: mix('var(--warn, var(--red))', 28) },
    '.cmx-find-match': {
      backgroundColor: mix('var(--warn, var(--red))', 30),
      borderRadius: '2px',
    },
    '.cmx-find-current': {
      backgroundColor: mix('var(--red)', 55),
      outline: `1px solid ${mix('var(--red)', 85)}`,
      borderRadius: '2px',
    },
    '.cmx-pinned': {
      backgroundColor: mix('var(--red)', 18),
      boxShadow: `inset 0 -1px 0 ${mix('var(--red)', 60)}`,
    },
    '.cmx-suggestion': {
      backgroundColor: mix('var(--warn, var(--red))', 22),
      boxShadow: `inset 0 -2px 0 ${mix('var(--warn, var(--red))', 70)}`,
    },
    '.cm-foldPlaceholder': {
      backgroundColor: mix('var(--fg)', 8),
      border: `1px solid ${mix('var(--fg)', 18)}`,
      color: 'inherit',
    },
    '.cm-tooltip': {
      backgroundColor: 'var(--panel)',
      color: 'var(--fg)',
      border: '1px solid var(--border)',
      borderRadius: '6px',
    },
    // Unified merge view (diff review)
    '.cm-changedLine': { backgroundColor: mix('var(--green, var(--color-success))', 10) },
    '.cm-changedText': { background: mix('var(--green, var(--color-success))', 32) },
    '.cm-deletedChunk': { backgroundColor: mix('var(--red)', 12) },
    '.cm-deletedChunk .cm-deletedText': { background: mix('var(--red)', 32) },
    '.cm-insertedLine': { backgroundColor: mix('var(--green, var(--color-success))', 12) },
    '.cm-deletedLine': { backgroundColor: mix('var(--red)', 12) },
    '.cm-chunkButtons button': {
      font: 'inherit',
      fontSize: '11px',
      borderRadius: '4px',
      border: '1px solid var(--border)',
      background: 'var(--panel)',
      color: 'var(--fg)',
      cursor: 'pointer',
      padding: '1px 8px',
    },
    '.cm-chunkButtons button[name=accept]': { borderColor: mix('var(--green, var(--color-success))', 60, 'var(--border)') },
    '.cm-chunkButtons button[name=reject]': { borderColor: mix('var(--red)', 60, 'var(--border)') },
  };
}

/** Syntax highlight rules: tags -> --hl-* tokens (the same tokens hljs uses in chat code blocks). */
export function highlightSpec(t) {
  const keyword = 'var(--hl-keyword)';
  const string = 'var(--hl-string)';
  const comment = 'var(--hl-comment)';
  const fn = 'var(--hl-function)';
  const number = 'var(--hl-number, var(--hl-string))';
  const builtin = 'var(--hl-builtin, var(--hl-function))';
  const variable = 'var(--hl-variable, var(--hl-fg, var(--fg)))';
  return [
    { tag: [t.keyword, t.modifier, t.operatorKeyword, t.controlKeyword, t.definitionKeyword, t.moduleKeyword], color: keyword },
    { tag: [t.string, t.special(t.string), t.regexp, t.character, t.attributeValue], color: string },
    { tag: [t.comment, t.lineComment, t.blockComment, t.docComment, t.meta], color: comment, fontStyle: 'italic' },
    { tag: [t.function(t.variableName), t.function(t.propertyName), t.definition(t.function(t.variableName))], color: fn },
    { tag: [t.number, t.integer, t.float, t.bool, t.null, t.atom], color: number },
    { tag: [t.typeName, t.className, t.namespace, t.standard(t.variableName), t.self], color: builtin },
    { tag: [t.variableName, t.attributeName, t.labelName], color: variable },
    { tag: [t.propertyName], color: 'var(--hl-variable, var(--hl-function))' },
    { tag: [t.tagName, t.angleBracket], color: keyword },
    { tag: [t.operator, t.punctuation, t.separator, t.bracket], color: 'var(--hl-fg, var(--fg))', opacity: '0.8' },
    { tag: t.invalid, color: 'var(--red)' },
    // Markdown
    { tag: t.heading, color: fn, fontWeight: '600' },
    { tag: [t.processingInstruction, t.contentSeparator], color: 'var(--red)' },
    { tag: t.strong, fontWeight: '700' },
    { tag: t.emphasis, fontStyle: 'italic' },
    { tag: t.strikethrough, textDecoration: 'line-through' },
    { tag: [t.link, t.url], color: string, textDecoration: 'underline', textUnderlineOffset: '2px' },
    { tag: t.monospace, color: string },
    { tag: t.quote, color: comment },
    { tag: t.list, color: keyword },
  ];
}
