/**
 * Conversation stack inside the Email reader.
 *
 * The opened (latest) message keeps the normal reader. Other messages of the
 * conversation are listed around it, oldest first: earlier ones above the
 * reader header, later ones (for example your own reply in Sent) below the
 * body. Each is a native disclosure button; expanding fetches the body and
 * renders it with the reader's own renderer and sanitizer.
 */
import { createTrustedHtmlPolicy } from '../../../shared/platform/sanitize.js';

/** Body class shared with the main reader so its body styles apply. */
export const THREAD_BODY_CLASS = 'email-thread-body';
const COLLAPSE_MIDDLE_AFTER = 4;

const SVG_NS = 'http://www.w3.org/2000/svg';
const ICONS = {
  chevron: [['polyline', { points: '6 9 12 15 18 9' }]],
  reply: [['polyline', { points: '9 17 4 12 9 7' }], ['path', { d: 'M20 18v-2a4 4 0 0 0-4-4H4' }]],
  forward: [['polyline', { points: '15 17 20 12 15 7' }], ['path', { d: 'M4 18v-2a4 4 0 0 1 4-4h12' }]],
};

/** Inline icon in the shared grammar (24 grid, 2px round stroke, aria-hidden). */
function icon(name, size, className = '') {
  const svg = document.createElementNS(SVG_NS, 'svg');
  for (const [k, v] of Object.entries({
    width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
    'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true',
  })) svg.setAttribute(k, String(v));
  if (className) svg.setAttribute('class', className);
  for (const [tag, attrs] of ICONS[name]) {
    const child = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) child.setAttribute(k, v);
    svg.appendChild(child);
  }
  return svg;
}

// The renderer passed in is the email reader's own body renderer, which
// sanitizes the message HTML (DOMPurify + remote-image placeholders). The
// policy only routes that output through a Trusted Types sink.
const bodyPolicy = createTrustedHtmlPolicy(
  'odysseus-email-thread-body',
  (_input, render, data) => String(render(data) ?? ''),
);

function textEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  el.textContent = text;
  return el;
}

function messageArticle(entry, ctx) {
  const em = entry.email;
  const article = document.createElement('article');
  article.className = 'email-thread-msg' + (em.is_read ? '' : ' is-unread');
  article.dataset.emailUid = String(em.uid ?? '');
  article.dataset.emailFolder = String(em.folder || ctx.folder || 'INBOX');
  if (ctx.accountId) article.dataset.emailAccount = String(ctx.accountId);

  const head = document.createElement('button');
  head.type = 'button';
  head.className = 'email-thread-msg-head';
  head.setAttribute('aria-expanded', 'false');
  const sender = String(em.from_name || em.from_address || '(unknown sender)');
  const from = textEl('span', 'email-thread-msg-from', sender);
  if (ctx.senderColor) from.style.color = ctx.senderColor(sender);
  if (em.from_address) from.title = String(em.from_address);
  head.append(
    textEl('span', 'email-thread-msg-dot', ''),
    from,
    textEl('span', 'email-thread-msg-folder', ctx.folderLabel ? ctx.folderLabel(em.folder) : ''),
    textEl('time', 'email-thread-msg-date', ctx.formatDate ? ctx.formatDate(em.date) : String(em.date || '')),
    icon('chevron', 12, 'email-thread-msg-chevron'),
  );
  head.querySelector('.email-thread-msg-dot').setAttribute('aria-hidden', 'true');
  if (!em.folder || em.folder === ctx.folder || !ctx.folderLabel) head.querySelector('.email-thread-msg-folder').remove();
  if (em.date) head.querySelector('time').dateTime = String(em.date);
  const hint = em.is_read ? '' : ', unread';
  head.setAttribute('aria-label', `${sender}${hint}, ${head.querySelector('time').textContent}`);

  const panel = document.createElement('div');
  panel.className = 'email-thread-msg-panel';
  panel.hidden = true;
  article.append(head, panel);

  let loaded = false;
  let loading = null;
  const load = async () => {
    if (loaded || loading) return loading;
    const status = textEl('div', 'email-thread-msg-status', 'Loading message...');
    status.setAttribute('role', 'status');
    panel.replaceChildren(status);
    loading = (async () => {
      try {
        const markSeen = !em.is_read;
        const data = await ctx.loadMessage(em, { markSeen });
        if (!ctx.isCurrent()) return;
        const body = document.createElement('div');
        body.className = `email-reader-body ${THREAD_BODY_CLASS}${data?.body_html ? ' html-body' : ''}`;
        body.dataset.emailUid = article.dataset.emailUid;
        body.dataset.emailFolder = article.dataset.emailFolder;
        if (ctx.accountId) body.dataset.emailAccount = String(ctx.accountId);
        body.innerHTML = bodyPolicy.createHTML('', ctx.renderBodyHtml, data);
        const actions = document.createElement('div');
        actions.className = 'email-thread-msg-actions';
        for (const [mode, label] of [['reply', 'Reply'], ['forward', 'Forward']]) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'memory-toolbar-btn email-thread-msg-action';
          btn.dataset.threadAct = mode;
          btn.append(icon(mode, 13), textEl('span', '', label));
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            ctx.onAction?.(mode, em, data);
          });
          actions.appendChild(btn);
        }
        panel.replaceChildren(body, actions);
        loaded = true;
        ctx.afterBodyMount?.(body, em, data);
        if (markSeen && !data?.mark_seen_failed) {
          em.is_read = true;
          article.classList.remove('is-unread');
          ctx.onMessageRead?.(em);
        }
      } catch (err) {
        if (!ctx.isCurrent()) return;
        const msg = textEl('div', 'email-thread-msg-status is-error', `Could not load this message${err?.message ? `: ${err.message}` : ''}`);
        const retry = textEl('button', 'memory-toolbar-btn email-thread-msg-retry', 'Retry');
        retry.type = 'button';
        retry.addEventListener('click', (ev) => { ev.stopPropagation(); load(); });
        msg.appendChild(retry);
        panel.replaceChildren(msg);
      } finally {
        loading = null;
      }
    })();
    return loading;
  };

  const setExpanded = (open) => {
    article.classList.toggle('is-expanded', open);
    head.setAttribute('aria-expanded', open ? 'true' : 'false');
    panel.hidden = !open;
    if (open) load();
  };
  head.addEventListener('click', (ev) => {
    ev.stopPropagation();
    setExpanded(!article.classList.contains('is-expanded'));
  });
  if (entry.expanded) setExpanded(true);
  return article;
}

function stack(entries, ctx, { position }) {
  const section = document.createElement('section');
  section.className = `email-thread-stack email-thread-stack-${position}`;
  const label = position === 'before'
    ? `${entries.length} earlier ${entries.length === 1 ? 'message' : 'messages'}`
    : `${entries.length} later ${entries.length === 1 ? 'message' : 'messages'}`;
  section.setAttribute('aria-label', `${label} in this conversation`);
  if (position === 'before') section.appendChild(textEl('div', 'email-thread-stack-label', label));

  const collapsible = entries.length > COLLAPSE_MIDDLE_AFTER;
  // Long threads: keep the first and the two closest-to-latest messages
  // visible, and fold the middle behind one button (unread stays visible).
  const hiddenIdx = new Set();
  if (collapsible) {
    entries.forEach((entry, i) => {
      if (i > 0 && i < entries.length - 2 && !entry.expanded) hiddenIdx.add(i);
    });
  }
  let moreBtn = null;
  const hiddenEls = [];
  entries.forEach((entry, i) => {
    const el = messageArticle(entry, ctx);
    if (hiddenIdx.has(i)) {
      el.hidden = true;
      hiddenEls.push(el);
      if (!moreBtn) {
        moreBtn = textEl('button', 'email-thread-more', '');
        moreBtn.type = 'button';
        section.appendChild(moreBtn);
      }
    }
    section.appendChild(el);
  });
  if (moreBtn) {
    moreBtn.textContent = `Show ${hiddenEls.length} more ${hiddenEls.length === 1 ? 'message' : 'messages'}`;
    moreBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      hiddenEls.forEach((el) => { el.hidden = false; });
      moreBtn.remove();
    });
  }
  return section;
}

/**
 * Mount the conversation around an already rendered reader.
 *
 * @param {HTMLElement} reader `.email-card-reader`
 * @param {object} ctx
 * @param {{ before: object[], after: object[], total: number }} ctx.plan
 * @param {(data: object) => string} ctx.renderBodyHtml sanitizing body renderer
 * @param {(email: object, opts: { markSeen: boolean }) => Promise<object>} ctx.loadMessage
 * @param {() => boolean} ctx.isCurrent false once the reader was closed or replaced
 */
export function mountConversation(reader, ctx) {
  if (!reader || !ctx?.plan) return null;
  reader.querySelectorAll(':scope > .email-thread-stack, :scope > .email-thread-summary').forEach((n) => n.remove());
  const { before, after, total } = ctx.plan;
  if (!before.length && !after.length) return null;
  reader.classList.add('email-reader-threaded');
  const summary = textEl('div', 'email-thread-summary', `Conversation · ${total} messages`);
  const firstChild = reader.firstElementChild;
  reader.insertBefore(summary, firstChild);
  if (before.length) summary.after(stack(before, ctx, { position: 'before' }));
  if (after.length) reader.appendChild(stack(after, ctx, { position: 'after' }));
  // The threaded reader scrolls as one column. Start at the first unread
  // earlier message, else at the opened message, like other mail clients;
  // everything above that point is collapsed, so later body loads do not
  // shift it.
  const target = reader.querySelector(':scope > .email-thread-stack-before .email-thread-msg.is-expanded')
    || reader.querySelector(':scope > .email-reader-header');
  if (target && before.length) {
    const offset = target.getBoundingClientRect().top - reader.getBoundingClientRect().top;
    reader.scrollTop += Math.max(0, offset - 8);
  }
  return { summary };
}
