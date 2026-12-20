/**
 * Pure conversation grouping for the Email list.
 *
 * The list/search responses carry `thread_id` (null when a message has no
 * Message-ID or is not threaded yet) and `thread_size` (distinct indexed
 * messages of the conversation in any folder). Grouping keeps the server
 * order of the newest member of each conversation, so date sections and
 * pagination behave exactly as in the flat list.
 */

/** Stable grouping key: the server thread id, else the message itself. */
export function threadKeyFor(email) {
  const tid = String(email?.thread_id ?? '').trim();
  if (tid) return `t:${tid}`;
  return `m:${String(email?.folder ?? '')}/${String(email?.uid ?? '')}`;
}

/** Sortable time for an email row (epoch seconds, else parsed ISO date). */
export function emailTime(email) {
  const epoch = Number(email?.date_epoch);
  if (Number.isFinite(epoch) && epoch > 0) return epoch;
  const parsed = Date.parse(String(email?.date ?? ''));
  return Number.isFinite(parsed) ? parsed / 1000 : 0;
}

/** Display name for a sender; falls back to the address. */
export function senderLabel(email) {
  return String(email?.from_name || email?.from_address || '').trim();
}

/**
 * Unique participant names, oldest message first, so the reader sees who
 * started the conversation and who answered last.
 */
export function participantNames(members) {
  const ordered = [...(members || [])].sort((a, b) => emailTime(a) - emailTime(b));
  const seen = new Set();
  const out = [];
  for (const em of ordered) {
    const label = senderLabel(em);
    if (!label) continue;
    const key = String(em?.from_address || label).toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(label);
  }
  return out;
}

/**
 * Compact participant line: "Ann, Bob, Cat" or "Ann, Bob +2". First names
 * only once there is more than one participant, like most threaded clients.
 */
export function formatParticipants(names, max = 3) {
  const list = (names || []).filter(Boolean);
  if (list.length <= 1) return list[0] || '';
  const short = list.map((n) => {
    const first = String(n).replace(/["']/g, '').trim().split(/[\s@]+/)[0];
    return first || n;
  });
  const limit = Math.max(1, Number(max) || 3);
  if (short.length <= limit) return short.join(', ');
  return `${short.slice(0, limit - 1).join(', ')} +${short.length - (limit - 1)}`;
}

/**
 * Group list rows by conversation.
 *
 * @param {object[]} emails rows in server order (newest first)
 * @returns {{ key: string, latest: object, members: object[], size: number,
 *   hasUnread: boolean, memberUids: any[], participants: string[] }[]}
 *   one entry per conversation in the order of its newest member.
 */
export function groupEmailsByThread(emails) {
  const groups = new Map();
  const order = [];
  for (const em of emails || []) {
    if (!em) continue;
    const key = threadKeyFor(em);
    let group = groups.get(key);
    if (!group) {
      group = { key, members: [] };
      groups.set(key, group);
      order.push(group);
    }
    group.members.push(em);
  }
  return order.map((group) => {
    const members = group.members;
    let latest = members[0];
    for (const em of members) {
      if (emailTime(em) > emailTime(latest)) latest = em;
    }
    const serverSize = Math.max(...members.map((em) => Number(em?.thread_size) || 1));
    return {
      key: group.key,
      latest,
      members,
      size: Math.max(serverSize, members.length),
      hasUnread: members.some((em) => !em?.is_read),
      memberUids: members.map((em) => em.uid),
      participants: participantNames(members),
    };
  });
}

/** Drafts open in the composer and Scheduled is not a mailbox: never group. */
export function folderSupportsThreading(folder) {
  const f = String(folder || '');
  if (f === '__scheduled__') return false;
  return !/draft/i.test(f);
}

/** Parse the stored preference. Threaded is the default. */
export function parseThreadedPreference(raw) {
  return raw !== '0' && raw !== 'false';
}
