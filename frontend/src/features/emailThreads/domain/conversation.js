/**
 * Pure layout plan for a conversation opened in the reader.
 *
 * GET /api/email/thread returns every indexed copy of the conversation's
 * messages across folders, oldest first. One message can sit in several
 * folders (Gmail INBOX + All Mail, a reply in Sent), so copies are folded
 * by Message-ID. The opened message is rendered by the normal reader; the
 * others are split into the ones before it and the ones after it.
 */
import { emailTime } from './threadGrouping.js';

const ALL_MAIL = /all\s*mail|archive/i;

function copyRank(email, preferredFolder) {
  const folder = String(email?.folder || '');
  if (preferredFolder && folder === preferredFolder) return 0;
  if (!ALL_MAIL.test(folder)) return 1;
  return 2;
}

/** Fold copies of one message (same Message-ID) into the best-placed one. */
export function dedupeThreadMessages(emails, preferredFolder = '') {
  const byId = new Map();
  const out = [];
  for (const em of emails || []) {
    if (!em) continue;
    const mid = String(em.message_id || '').trim();
    const key = mid || `${String(em.folder || '')}/${String(em.uid || '')}`;
    const prev = byId.get(key);
    if (!prev) {
      const slot = { em, unread: !em.is_read };
      byId.set(key, slot);
      out.push(slot);
      continue;
    }
    // A message is read once any copy is \Seen; keep the unread flag only
    // when every copy is unread.
    prev.unread = prev.unread && !em.is_read;
    if (copyRank(em, preferredFolder) < copyRank(prev.em, preferredFolder)) prev.em = em;
  }
  return out
    .map(({ em, unread }) => ({ ...em, is_read: !unread }))
    .sort((a, b) => emailTime(a) - emailTime(b));
}

function sameMessage(a, b) {
  const am = String(a?.message_id || '').trim();
  const bm = String(b?.message_id || '').trim();
  if (am && bm) return am === bm;
  return String(a?.uid ?? '') === String(b?.uid ?? '') && String(a?.folder ?? '') === String(b?.folder ?? '');
}

/**
 * @param {object[]} threadEmails payload.emails from /api/email/thread
 * @param {object} opened the message the reader shows (uid, folder, message_id)
 * @returns {{ before: {email: object, expanded: boolean}[],
 *   after: {email: object, expanded: boolean}[], total: number }}
 *   Older messages start collapsed unless unread; the opened (latest)
 *   message stays expanded in the main reader. `total` counts the opened
 *   message too.
 */
export function planConversation(threadEmails, opened, preferredFolder = '') {
  const messages = dedupeThreadMessages(threadEmails, preferredFolder || opened?.folder || '');
  const idx = messages.findIndex((em) => sameMessage(em, opened));
  const others = idx === -1 ? messages : messages.filter((_, i) => i !== idx);
  const openedTime = emailTime(opened);
  const entry = (email) => ({ email, expanded: !email.is_read });
  const before = [];
  const after = [];
  for (const email of others) {
    const isAfter = idx === -1 ? emailTime(email) > openedTime : messages.indexOf(email) > idx;
    (isAfter ? after : before).push(entry(email));
  }
  return { before, after, total: others.length + 1 };
}

/** Whether opening this row should load the conversation at all. */
export function rowHasConversation(email, groupSize = 1) {
  if (!email) return false;
  const tid = String(email.thread_id ?? '').trim();
  const mid = String(email.message_id ?? '').trim();
  if (!tid && !mid) return false;
  return Math.max(Number(email.thread_size) || 1, Number(groupSize) || 1) > 1;
}
