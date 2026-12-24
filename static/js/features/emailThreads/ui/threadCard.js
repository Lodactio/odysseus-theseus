/** Conversation decorations on an Email list card (count badge, participants). */
import { formatParticipants } from '../domain/threadGrouping.js';

/**
 * @param {HTMLElement} card `.doclib-card` built by the Email list
 * @param {{ size: number, participants: string[] }} group
 * @param {{ showParticipants?: boolean }} [opts] false in Sent, where the
 *   card already names the recipients
 */
export function decorateThreadCard(card, group, { showParticipants = true } = {}) {
  if (!card || !group || group.size <= 1) return;
  card.classList.add('email-thread-card');
  card.dataset.threadSize = String(group.size);
  const title = card.querySelector('.memory-item-title');
  if (title && !card.querySelector('.email-thread-count')) {
    const badge = document.createElement('span');
    badge.className = 'email-thread-count';
    badge.textContent = String(group.size);
    const label = `${group.size} messages in this conversation`;
    badge.title = label;
    badge.setAttribute('aria-label', label);
    title.after(badge);
  }
  if (!showParticipants || (group.participants || []).length < 2) return;
  const sender = card.querySelector('.email-meta-sender');
  const nameEl = sender?.lastElementChild;
  if (!nameEl) return;
  nameEl.textContent = formatParticipants(group.participants);
  sender.title = group.participants.join(', ');
}
