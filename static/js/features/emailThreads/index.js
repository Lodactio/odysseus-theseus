/** Email conversation threading: public API used by the Email list (static/js/emailLibrary). */
import { createThreadApi } from './infrastructure/threadApi.js';
import { loadThreadedPreference, saveThreadedPreference } from './infrastructure/threadPreference.js';
import { planConversation, rowHasConversation } from './domain/conversation.js';
import { mountConversation } from './ui/conversationView.js';

export { groupEmailsByThread, folderSupportsThreading, formatParticipants } from './domain/threadGrouping.js';
export { planConversation, rowHasConversation, dedupeThreadMessages } from './domain/conversation.js';
export { decorateThreadCard } from './ui/threadCard.js';
export { THREAD_BODY_CLASS } from './ui/conversationView.js';

let threaded = null;

/** Threaded (conversation) list on/off; persisted per browser. */
export function isThreadedListEnabled() {
  if (threaded === null) threaded = loadThreadedPreference();
  return threaded;
}

export function setThreadedListEnabled(enabled) {
  threaded = !!enabled;
  saveThreadedPreference(threaded);
  return threaded;
}

/**
 * Load the conversation of the opened message and mount it in the reader.
 * Best effort: a failed thread read leaves the single-message reader as is.
 *
 * @param {HTMLElement} reader
 * @param {object} opts
 * @param {object} opts.email the opened list row
 * @param {number} [opts.groupSize] loaded members of its conversation
 * @param {string} opts.folder folder the reader opened the message from
 * @param {string} [opts.accountId]
 * @param {string} [opts.apiBase]
 * @param {() => boolean} opts.isCurrent
 */
export async function openThreadConversation(reader, opts) {
  const { email, groupSize = 1, folder, accountId = '', apiBase = '', isCurrent = () => true } = opts || {};
  if (!rowHasConversation(email, groupSize)) return null;
  const api = opts.api || createThreadApi({ apiBase });
  let payload;
  try {
    payload = await api.fetchThread({ threadId: email.thread_id || '', messageId: email.message_id || '', accountId });
  } catch (err) {
    console.debug('email thread read failed', err);
    return null;
  }
  if (!isCurrent() || !reader.isConnected) return null;
  const plan = planConversation(payload?.emails || [], { ...email, folder: email.folder || folder }, folder);
  return mountConversation(reader, {
    ...opts,
    plan,
    folder,
    accountId,
    isCurrent: () => isCurrent() && reader.isConnected,
    loadMessage: (member, { markSeen }) => api.fetchMessage({
      uid: member.uid, folder: member.folder || folder, accountId, markSeen,
    }),
  });
}
