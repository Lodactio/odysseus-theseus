// frontend/src/features/documents/domain/csvDocument.js
/**
 * CSV as a text document: parse with Papa Parse, write back as little as possible.
 *
 * Papa Parse (MIT, `static/lib/papaparse.min.js`) is a classic script that
 * `static/index.html` loads before any module runs. This domain module never
 * reads page globals: callers pass the library as `options.papa` (the UI gets
 * it from ui/vendorLibraries.js; tests load the same vendored file).
 *
 * The table view edits records, but the document is text. `parseCsvDocument`
 * keeps the detected delimiter and newline and, for every record, its exact
 * source span and which fields were quoted. `applyCsvRowEdits` then rewrites
 * only the records whose values changed, and inside those only the changed
 * fields, so blank lines, CRLF newlines, unchanged quoting and the delimiter
 * all survive an edit.
 */

const DELIMITERS_TO_GUESS = [',', '\t', ';', '|'];
// How many leading lines delimiter detection reads; detection only needs a
// representative sample, and Papa Parse would otherwise scan the whole file.
const DETECT_PREVIEW_ROWS = 50;

function papaFrom(options = {}) {
  const lib = options.papa;
  if (!lib || typeof lib.parse !== 'function') {
    throw new Error('csvDocument needs the Papa Parse library as options.papa');
  }
  return lib;
}

function detectNewline(text) {
  const lf = text.indexOf('\n');
  const cr = text.indexOf('\r');
  if (cr !== -1 && (lf === -1 || cr < lf)) return text[cr + 1] === '\n' ? '\r\n' : '\r';
  return '\n';
}

function detectDelimiter(papa, text, newline) {
  // Blank lines have a single field and spoil Papa's consistency-based guess,
  // so sniff on a sample with them skipped and parse the whole text afterwards.
  const sample = papa.parse(text, {
    delimitersToGuess: DELIMITERS_TO_GUESS,
    newline,
    skipEmptyLines: true,
    preview: DETECT_PREVIEW_ROWS,
  });
  const found = sample.meta && sample.meta.delimiter;
  return DELIMITERS_TO_GUESS.includes(found) ? found : ',';
}

/**
 * Measure one record's source span from its parsed values. Returns
 * { end, quoted } where `end` is the offset just past the record (before its
 * newline), or null if the source isn't the plain encoding of those values
 * (stray spaces around quotes, malformed quoting); callers then fall back to
 * rewriting the whole document.
 */
function measureRecord(text, start, fields, delimiter, newline, quoteChar) {
  let pos = start;
  const quoted = [];
  for (let k = 0; k < fields.length; k++) {
    const value = fields[k];
    if (text[pos] === quoteChar) {
      const raw = quoteChar + value.split(quoteChar).join(quoteChar + quoteChar) + quoteChar;
      if (!text.startsWith(raw, pos)) return null;
      pos += raw.length;
      quoted.push(true);
    } else {
      if (!text.startsWith(value, pos)) return null;
      pos += value.length;
      quoted.push(false);
    }
    if (k < fields.length - 1) {
      if (!text.startsWith(delimiter, pos)) return null;
      pos += delimiter.length;
    }
  }
  if (pos !== text.length && !text.startsWith(newline, pos)) return null;
  return { end: pos, quoted };
}

/**
 * Parse CSV text (with `options.papa`, the Papa Parse library) into a document model:
 * { text, delimiter, newline, quoteChar, exact, records }
 * where each record is { fields, start, end, quoted, blank }. `blank` marks an
 * empty line (including the empty "record" after a final newline). `exact` is
 * false when spans could not be measured, in which case start/end/quoted are
 * absent and edits rewrite the whole text.
 */
export function parseCsvDocument(text, options = {}) {
  const papa = papaFrom(options);
  const source = String(text ?? '');
  const newline = detectNewline(source);
  const delimiter = detectDelimiter(papa, source, newline);
  const quoteChar = '"';
  const parsed = papa.parse(source, { delimiter, newline, quoteChar, skipEmptyLines: false });
  const rows = Array.isArray(parsed.data) ? parsed.data : [];
  const records = [];
  let pos = 0;
  let exact = true;
  for (const fields of rows) {
    // A lone empty field is a blank line, unless the source spells it `""`.
    const looksBlank = fields.length === 1 && fields[0] === '';
    if (!exact) {
      records.push({ fields, blank: looksBlank });
      continue;
    }
    const span = measureRecord(source, pos, fields, delimiter, newline, quoteChar);
    if (!span) {
      exact = false;
      records.push({ fields, blank: looksBlank });
      continue;
    }
    const blank = looksBlank && span.end === pos;
    records.push({ fields, start: pos, end: span.end, quoted: span.quoted, blank });
    pos = span.end + (span.end < source.length ? newline.length : 0);
  }
  if (exact && pos !== source.length) exact = false;
  return { text: source, delimiter, newline, quoteChar, exact, records };
}

/** The records the table shows: every record except blank lines. */
export function csvTableRecords(model) {
  return model.records.filter(record => !record.blank);
}

function encodeField(papa, model, value, forceQuotes) {
  const str = String(value ?? '');
  return papa.unparse([[str]], {
    delimiter: model.delimiter,
    newline: model.newline,
    quoteChar: model.quoteChar,
    quotes: forceQuotes ? true : false,
  });
}

/**
 * Trim the padding cells the table adds to short records: a cell past the
 * record's own field count is kept only if it, or a later one, has content.
 */
function trimPadding(values, originalLength) {
  let length = values.length;
  while (length > originalLength && values[length - 1] === '') length--;
  return values.slice(0, length);
}

function encodeRecord(papa, model, values, record) {
  if (values.length === 1 && values[0] === '') {
    // A lone empty field would serialize to an empty line, which reads back as
    // a blank line rather than a row; quote it so the row stays a row.
    return model.quoteChar + model.quoteChar;
  }
  const parts = values.map((value, k) => {
    const original = record ? record.fields[k] : undefined;
    if (record && record.quoted && original === value) {
      // Unchanged field: reuse its exact source text.
      return record.quoted[k]
        ? model.quoteChar + value.split(model.quoteChar).join(model.quoteChar + model.quoteChar) + model.quoteChar
        : value;
    }
    const wasQuoted = !!(record && record.quoted && record.quoted[k]);
    return encodeField(papa, model, value, wasQuoted);
  });
  return parts.join(model.delimiter);
}

function sameValues(a, b) {
  return a.length === b.length && a.every((value, k) => value === b[k]);
}

/**
 * Apply the table's current values to the document text.
 * `tableRows` is one array of cell strings per shown record (in order), plus
 * any rows the table added at the end. Returns the new text; unchanged records
 * and blank lines keep their exact bytes.
 */
export function applyCsvRowEdits(model, tableRows, options = {}) {
  const papa = papaFrom(options);
  const shown = csvTableRecords(model);
  const updates = new Map();
  for (let r = 0; r < shown.length && r < tableRows.length; r++) {
    const record = shown[r];
    const values = trimPadding(tableRows[r].map(v => String(v ?? '')), record.fields.length);
    if (!sameValues(values, record.fields)) updates.set(record, values);
  }
  const appended = tableRows.slice(shown.length).map(row => row.map(v => String(v ?? '')));

  let text;
  if (model.exact) {
    const pieces = [];
    let pos = 0;
    for (const record of model.records) {
      const values = updates.get(record);
      if (!values) continue;
      pieces.push(model.text.slice(pos, record.start), encodeRecord(papa, model, values, record));
      pos = record.end;
    }
    pieces.push(model.text.slice(pos));
    text = pieces.join('');
  } else {
    // Spans unknown: rewrite every record, still keeping blank lines,
    // the delimiter and the newline style.
    text = model.records
      .map(record => {
        if (record.blank) return '';
        return encodeRecord(papa, model, updates.get(record) || record.fields, null);
      })
      .join(model.newline);
  }

  if (appended.length) {
    const endsWithNewline = text.endsWith(model.newline);
    const added = appended.map(values => encodeRecord(papa, model, values, null)).join(model.newline);
    text = endsWithNewline || text === ''
      ? text + added + model.newline
      : text + model.newline + added;
  }
  return text;
}
