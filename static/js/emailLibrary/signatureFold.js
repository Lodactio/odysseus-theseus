// static/js/emailLibrary/signatureFold.js
//
// Heuristics that turn raw HTML email bodies into folded structures —
// "Earlier reply" details collapsing the quoted history, and "Signature"
// details collapsing the trailing corporate disclaimer / boilerplate.
//
// New text must stay in view: when it is not clear that a piece is a quote or
// a signature, it is not folded.
//
// All pure functions of HTML strings or DOM nodes. No module state,
// no fetch, no globals. The icons (`_SIG_ICON`, `_QUOTE_ICON`) live here
// since `_foldSummary` is the only caller and other modules pass them in
// via that helper.

import {
  _TALON_WROTE,
  _SIG_BLOAT_MIN_CHARS,
} from './utils.js';
import { _htmlToPlainText } from '../document/domain/documentKinds.js';

// No leading icon on the signature fold — the user explicitly does not
// want a star/emoji-style glyph in this header.
export const _SIG_ICON = '';
export const _QUOTE_ICON = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>';

// HTML-escape used by `_extractQuoteMeta`. Inlined here (rather than
// imported from utils) so this module remains free of cross-file links.
function _esc(text) {
  const div = document.createElement('div');
  div.textContent = text || '';
  return div.innerHTML;
}

// Looks like a signature / corporate disclaimer rather than a quoted email.
// Heuristic: scores known "this is a disclaimer" tells against
// "this is a real email" tells. 3+ disclaimer hits with ≤1 conversational
// hit → signature.
export function _looksLikeSignature(html) {
  if (!html) return false;
  const txt = _htmlToPlainText(html).replace(/\s+/g, ' ').trim();
  if (!txt) return false;
  let score = 0;
  const SIG_TELLS = [
    /\bregistered\s+in\b/i,
    /\blimited\s+liability\s+partnership\b/i,
    /\b(Pte\.?\s*Ltd|GmbH|S\.A\.|S\.A\.S|LLC|LLP|Inc\.?)\b/,
    /\bintended\s+solely\s+for\b/i,
    /\bconfidential(?:ity)?\s+(?:notice|information)\b/i,
    /\b(?:disclaimer|please\s+(?:notify|delete))\b/i,
    /\bunsubscribe\b/i,
    /\bUEN\b\s*\w/i,
    /\b\+\d[\d\s().-]{6,}\b/, // phone number
  ];
  for (const re of SIG_TELLS) if (re.test(txt)) score++;
  const PRIOR_TELLS = [
    /\bHi\s+[A-Z][a-z]+\b/,
    /\bDear\s+[A-Z][a-z]+\b/,
    /\bRegards\b/i,
    /\?\s*$/,
  ];
  let priorScore = 0;
  for (const re of PRIOR_TELLS) if (re.test(txt)) priorScore++;
  return score >= 3 && priorScore <= 1;
}

// Whether a line only says who wrote the quote below it, in the way mail
// programs do: "On Tue, Apr 14, 2026 at 9:31 AM Jane <jane@x> wrote:". It must
// start with its date and hold a full date or an address. A sentence such as
// "This is what Jane wrote:" is the sender's own text.
const _ATTRIBUTION_RE = new RegExp(
  `^(?=\\D{0,24}\\d)(?=.*(?:\\d{4}|\\d{1,2}[/.-]\\d{1,2}[/.-]\\d{2}|@)).*(?:${_TALON_WROTE}|ha scritto).*:$`, 'i',
);
const _ATTRIBUTION_MAX_CHARS = 300;

export function _isAttribution(text) {
  const line = String(text || '').replace(/\s+/g, ' ').trim();
  return line.length <= _ATTRIBUTION_MAX_CHARS && _ATTRIBUTION_RE.test(line);
}

const _BLOCK_TAGS = new Set(['DIV', 'P', 'TABLE', 'UL', 'OL', 'LI', 'PRE', 'BLOCKQUOTE', 'SECTION', 'H1', 'H2', 'H3', 'H4']);

// The nodes right before `quote` that form its attribution line, or [].
// Nothing is moved here, and a node that holds anything else is never named.
export function _attributionNodes(quote, root) {
  let at = quote;
  let nodes = [];
  let text = '';
  let found = [];
  while (at) {
    const prev = at.previousSibling;
    if (!prev) {
      // The quote is the first thing in its wrapper: look before the wrapper.
      if (text || !at.parentNode || at.parentNode === root) break;
      at = at.parentNode;
      nodes = [];
      continue;
    }
    at = prev;
    const own = prev.textContent || '';
    if (!own.trim()) {
      if (prev.nodeName === 'IMG' || prev.querySelector?.('img')) break;
      if (text && prev.nodeName === 'BR') break;
      nodes.unshift(prev);
      text = text && own + text;
      continue;
    }
    if (prev.nodeName === 'DETAILS') break;
    nodes.unshift(prev);
    text = own + text;
    if (text.replace(/\s+/g, ' ').length > _ATTRIBUTION_MAX_CHARS * 2) break;
    if (_isAttribution(text)) found = [...nodes];
    if (_BLOCK_TAGS.has(prev.nodeName)) break;
  }
  return found;
}

// Who wrote a quote, from the quote itself. What it quotes in turn names
// somebody else, so that is left out.
export function _extractTurnMetaFromBlockquote(bq) {
  const own = bq.cloneNode(true);
  own.querySelectorAll('blockquote, details').forEach(el => el.remove());
  return _extractQuoteMeta(own.innerHTML.slice(0, 2000)) || null;
}

// "Earlier reply" / "Signature" summary header — caller supplies the
// label string + icon SVG. `meta`, when present, is split on " · " to
// promote the sender's name to the headline.
export function _foldSummary(label, iconSvg, meta) {
  let primary = label;
  let subMeta = meta || '';
  if (meta) {
    const idx = meta.indexOf(' · ');
    if (idx > 0) {
      primary = meta.slice(0, idx);
      subMeta = meta.slice(idx + 3);
    } else if (meta.length <= 80 && !/^\d/.test(meta)) {
      primary = meta;
      subMeta = '';
    }
  }
  // `meta` is derived from _extractQuoteMeta, which strips tags but then
  // un-escapes entities (to recover `<foo@bar.com>` for bubble alignment) —
  // so it can carry attacker-controlled angle brackets from a quoted block.
  // This summary is built into innerHTML, so escape both parts to stop a
  // crafted quote (e.g. `From: <img src=x onerror=...>`) from running script.
  const metaSpan = subMeta
    ? `<span class="email-fold-summary-meta">${_esc(subMeta)}</span>`
    : '';
  return (
    '<summary class="email-fold-summary">'
    + iconSvg
    + `<span class="email-fold-summary-name">${_esc(primary)}</span>`
    + metaSpan
    + '<svg class="email-summary-chevron" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="margin-left:auto;transition:transform .15s ease;"><polyline points="6 9 12 15 18 9"/></svg>'
    + '</summary>'
  );
}

// Extract sender + date from a quoted email block. Tries Outlook-style
// "From: X · Sent: Y" header first, falls back to Gmail-style
// "On <date>, <addr> wrote:". Returns a display string like
// "Jane Doe · Mon, Apr 18, 2026 at 9:31 AM" or `''`.
export function _extractQuoteMeta(html) {
  if (typeof html !== 'string' || !html) return '';
  const txt = _htmlToPlainText(html)
    .replace(/\s+/g, ' ')
    .slice(0, 1500);

  const FROM = '(?:From|Från|Von|De|Da|От|Od|Van)';
  const SENT = '(?:Sent|Skickat|Gesendet|Envoyé|Inviato|Enviado|Verzonden|Отправлено|Wysłane|Date)';
  const STOP = `(?=\\s+(?:To|Cc|Bcc|Subject|Ämne|Betreff|Objet|Oggetto|Asunto|Onderwerp|Тема|Temat|${SENT})\\s*:)`;
  const fromMatch = txt.match(new RegExp(`${FROM}\\s*:\\s*(.+?)${STOP}`, 'i'));
  const sentMatch = txt.match(new RegExp(`${SENT}\\s*:\\s*([^\\n]+?)(?=\\s+(?:To|Cc|Bcc|Subject|Ämne|Betreff|Objet|Oggetto|Asunto|Onderwerp|Тема|Temat)\\s*:)`, 'i'));
  let from = fromMatch ? fromMatch[1].trim() : '';
  let date = sentMatch ? sentMatch[1].trim() : '';

  if (!from && !date) {
    // The date may carry up to three commas before the year: the standard
    // US Gmail attribution is "On Mon, Apr 18, 2026 at 9:31 AM, Jane wrote:"
    // (weekday and day-of-month each add one). A single-comma pattern never
    // reached the year there, so the fold lost its sender/date headline.
    const gmail = txt.match(/On\s+((?:[^,]*,){0,3}?[^,]*?\d{4}[^,]*),?\s+(?:at\s+\d{1,2}[:.]\d{2}(?:\s*[AP]M)?,?\s+)?(.+?)\s+wrote\s*:/i);
    if (gmail) { date = gmail[1].trim(); from = gmail[2].trim(); }
  }

  from = from.replace(/[<>]/g, '').replace(/\s+/g, ' ').trim();
  date = date.replace(/\s+/g, ' ').trim();
  if (from.length > 60) from = from.slice(0, 57) + '…';
  if (date.length > 28) date = date.slice(0, 25) + '…';

  // Return the raw sender/date text; `_foldSummary` is the single sink that
  // builds these into HTML, so it owns escaping. Escaping here too would
  // double-encode (e.g. "Ben & Jerry" -> "Ben &amp;amp; Jerry").
  if (from && date) return `${from} · ${date}`;
  if (from) return from;
  if (date) return date;
  return '';
}

// Peel the first non-empty line off the signature tail. That line is
// usually the signer's name — keep it inline so "Kind regards, / Bob"
// reads naturally. Returns `{ preBloat, bloat }` — `bloat` is what
// should go into the fold; `preBloat` stays visible above it.
export function _peelSigNameLine(htmlAfterClosing) {
  if (!htmlAfterClosing) return { preBloat: '', bloat: '' };
  const breakRe = /<br\s*\/?>|<\/p>|<\/div>|\n/gi;
  let cursor = 0;
  let nameConsumed = false;
  let mm;
  while ((mm = breakRe.exec(htmlAfterClosing)) !== null) {
    const seg = _htmlToPlainText(htmlAfterClosing.slice(cursor, mm.index)).trim();
    if (seg.length > 0) {
      const looksBloat = /[@]|tel\.?:|mobile:|phone:|www\.|https?:\/\/|sent from|^\+?\d[\d \-().]{6,}$/i.test(seg);
      if (looksBloat) {
        return {
          preBloat: htmlAfterClosing.slice(0, cursor),
          bloat: htmlAfterClosing.slice(cursor),
        };
      }
      if (!nameConsumed) {
        nameConsumed = true;
        const off = mm.index + mm[0].length;
        return {
          preBloat: htmlAfterClosing.slice(0, off),
          bloat: htmlAfterClosing.slice(off),
        };
      }
    }
    cursor = mm.index + mm[0].length;
  }
  return { preBloat: htmlAfterClosing, bloat: '' };
}

export function _isBloatedSig(htmlFragment) {
  if (!htmlFragment) return false;
  const plain = _htmlToPlainText(htmlFragment)
    .replace(/\s+/g, ' ')
    .trim();
  return plain.length >= _SIG_BLOAT_MIN_CHARS;
}

// Where the sender's cached signature (built by the `learn_sender_signatures`
// action) starts in `html`, or -1 when it is not there.
function _hintSignatureStart(html, hintSig) {
  if (!html || !hintSig || typeof hintSig !== 'string') return -1;
  if (hintSig.length < 20) return -1;
  const lines = hintSig.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  const closingsRe = /^(?:Best regards|Best wishes|Kind regards|Yours (?:truly|sincerely|faithfully)|Sincerely|Cheers|Thanks|Thank you|Regards|Warm regards|Many thanks|Take care)[,!.\s]*$/i;
  const anchor = (lines.find(l => l.length >= 8 && !closingsRe.test(l)) || lines[0] || '').trim();
  if (anchor.length < 8) return -1;
  const plain = [];
  const map = [];
  let i = 0;
  while (i < html.length) {
    if (html[i] === '<') {
      if (/^<br\s*\/?\s*>/i.test(html.slice(i, i + 6))) {
        plain.push('\n'); map.push(i);
        const e = html.indexOf('>', i);
        i = e + 1;
        continue;
      }
      const e = html.indexOf('>', i);
      if (e < 0) break;
      i = e + 1;
      continue;
    }
    if (html[i] === '&') {
      const semi = html.indexOf(';', i);
      if (semi > 0 && semi - i < 8) {
        const ent = html.slice(i + 1, semi);
        const dec = ({nbsp: ' ', amp: '&', lt: '<', gt: '>', quot: '"', apos: "'"})[ent];
        if (dec !== undefined) {
          plain.push(dec); map.push(i);
          i = semi + 1;
          continue;
        }
      }
    }
    plain.push(html[i]); map.push(i);
    i++;
  }
  const plainStr = plain.join('');
  const idx = plainStr.lastIndexOf(anchor);
  if (idx < 0) return -1;
  const htmlStart = map[idx];
  if (htmlStart == null) return -1;
  const before = html.slice(0, htmlStart);
  // The name can also stand in a sentence. A signature starts a line, and more
  // of it follows.
  if (!/(?:^|>|\n)\s*$/.test(before)) return -1;
  const others = lines.filter(l => l !== anchor && l.length >= 4);
  const following = plainStr.slice(idx + anchor.length);
  if (others.length && !others.some(l => following.includes(l))) return -1;
  return htmlStart;
}

// Escape `<` and `>` inside attribute values. The folds below are cut into the
// markup as text, and must never land inside an attribute.
export function _escapeAttributeMarkup(html) {
  return html.replace(/<[a-z][^\s<>"]*(?:\s+[^\s=<>"]+(?:="[^"]*")?)+\s*\/?>/gi, tag => (
    tag.replace(/"[^"]*"/g, value => value.replace(/</g, '&lt;').replace(/>/g, '&gt;'))
  ));
}

// Split into the text of the message and the folds that already are in it.
function _splitAtFolds(html) {
  const parts = [];
  const tags = /<(\/?)details\b[^>]*>/gi;
  let depth = 0;
  let from = 0;
  let m;
  while ((m = tags.exec(html)) !== null) {
    if (!m[1]) {
      if (depth === 0) {
        parts.push({ fold: false, html: html.slice(from, m.index) });
        from = m.index;
      }
      depth += 1;
    } else if (depth > 0) {
      depth -= 1;
      if (depth === 0) {
        parts.push({ fold: true, html: html.slice(from, tags.lastIndex) });
        from = tags.lastIndex;
      }
    }
  }
  parts.push({ fold: depth > 0, html: html.slice(from) });
  return parts;
}

const _DISCLAIMER = '(?:CONFIDENTIALITY NOTICE|DISCLAIMER|This e-?mail (?:is confidential|may contain confidential)|The information (?:contained )?in this e-?mail|This message and any attachments)';
const _DISCLAIMER_LINE_RE = new RegExp(`^${_DISCLAIMER}`, 'i');
const _CONTACT_RE = /@|\b(?:tel|phone|mobile|fax)\b|www\.|https?:\/\/|\+?\d[\d ().-]{7,}|\bregistered in\b/i;

// Whether this is a block of contact details, not text somebody wrote. People
// open a reply with "Thanks!" and type below "Sent from my iPhone", so the
// words above are not enough to fold what follows.
function _readsLikeSignature(html) {
  let contact = false;
  for (const raw of _htmlToPlainText(html).split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    if (_DISCLAIMER_LINE_RE.test(line)) return true;
    if (line.length > 120 || (/[.!?:]$/.test(line) && line.split(/\s+/).length >= 6)) return false;
    if (_CONTACT_RE.test(line)) contact = true;
  }
  return contact;
}

// Where the div that opens at `start` ends.
function _divEnd(html, start) {
  const tags = /<(\/?)div\b[^>]*>/gi;
  tags.lastIndex = start;
  let depth = 0;
  let m;
  while ((m = tags.exec(html)) !== null) {
    depth += m[1] ? -1 : 1;
    if (depth === 0) return tags.lastIndex;
  }
  return html.length;
}

const _BLOCK_BOUNDARY = '(?:<br\\s*/?>|<\\/p>|<\\/div>|<\\/li>|<p[^>]*>|<div[^>]*>|<span[^>]*>|\\n)';
const _DELIMITER_RE = new RegExp(`${_BLOCK_BOUNDARY}\\s*--(\\s|&nbsp;)*(?:<br\\s*/?>|<\\/(?:p|div|span)>|\\n)`, 'gi');
// A closing is a short line of its own: "Thanks," or "Best regards, Jane Doe".
const _CLOSING_RE = new RegExp(
  `${_BLOCK_BOUNDARY}\\s*(?:Best regards|Best wishes|Kind regards|Yours truly|Yours sincerely|Yours faithfully|Best|Cheers|Thanks|Thank you|Regards|Sincerely|Warm regards|Many thanks|Talk soon|Take care)`
  + "[,.!]*(?:\\s+[A-Z][\\w.'-]*){0,3}[,.!]*\\s*(?=<br|<\\/|<p|<div|\\n)",
  'gi',
);
// A signature ends the text, so only the last few closings are looked at.
const _CLOSINGS_TRIED = 5;

// Fold the signature of a message. What can be folded ends at the next quote,
// because people write below a quote and between quotes too. Returns the
// original html unchanged when no signature is found.
export function _foldSignature(html, hintSig) {
  if (!html || typeof html !== 'string') return html;
  if (html.length > 80000) return html;
  const parts = _splitAtFolds(_escapeAttributeMarkup(html));
  return parts.map((part, i) => (part.fold ? part.html : _foldSignatureIn(part.html, hintSig, i === 0))).join('');
}

function _foldSignatureIn(html, hintSig, isStart) {
  if (!_isBloatedSig(html)) return html;
  const wrap = (from, to = html.length) => {
    // A message is never folded whole.
    if (isStart && !_htmlToPlainText(html.slice(0, from)).trim()) return null;
    if (!_isBloatedSig(html.slice(from, to))) return null;
    return html.slice(0, from) + '<details class="email-sig-fold">'
      + _foldSummary('Signature', _SIG_ICON) + html.slice(from, to) + '</details>' + html.slice(to);
  };

  // The mail program says where the signature is, and where it ends.
  let m = html.match(/<div[^>]*(?:class="[^"]*\bgmail_signature\b|data-smartmail="gmail_signature"|id="signature")[^>]*>/i);
  if (m) return wrap(m.index, _divEnd(html, m.index)) ?? html;

  const from = _hintSignatureStart(html, hintSig);
  if (from >= 0) {
    const wrapped = wrap(from);
    if (wrapped !== null) return wrapped;
  }

  // "-- " with its space is the standard delimiter. Without it, the line may
  // be a divider in the text.
  m = [...html.matchAll(_DELIMITER_RE)].pop();
  if (m) {
    const from = m.index + m[0].length;
    if (m[1] || _readsLikeSignature(html.slice(from))) return wrap(from) ?? html;
  }

  for (const closing of [...html.matchAll(_CLOSING_RE)].slice(-_CLOSINGS_TRIED)) {
    const after = closing.index + closing[0].length;
    const { bloat } = _peelSigNameLine(html.slice(after));
    if (_isBloatedSig(bloat) && _readsLikeSignature(bloat)) return wrap(html.length - bloat.length) ?? html;
  }

  m = html.match(new RegExp(`${_BLOCK_BOUNDARY}\\s*(?:Sent from my (?:iPhone|iPad|Android|Galaxy|Pixel|phone|mobile)|Get Outlook for (?:iOS|Android))`, 'i'));
  if (m) {
    const from = m.index + m[0].length;
    if (_readsLikeSignature(html.slice(from))) return wrap(from) ?? html;
  }

  m = html.match(new RegExp(`${_BLOCK_BOUNDARY}\\s*(?=${_DISCLAIMER})`, 'i'));
  if (m) return wrap(m.index + m[0].length) ?? html;

  return html;
}
