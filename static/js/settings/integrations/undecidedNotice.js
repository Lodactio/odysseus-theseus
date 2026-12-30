// Tells the person in a chat that agents cannot use what they asked for yet.
import { openMcpServer } from './unified.js';

/** @param {{server_id: string, server: string, tools: string[]}} waiting */
export function showUndecidedNotice(chatBox, { server_id: serverId, server, tools }) {
  for (const old of chatBox.querySelectorAll('.tools-undecided')) {
    if (old.dataset.server === serverId) old.remove();
  }
  const note = document.createElement('div');
  note.className = 'stopped-indicator tools-undecided';
  note.dataset.server = serverId;
  note.setAttribute('role', 'status');
  const text = document.createElement('span');
  const what = tools.length === 1 ? `the tool ${tools[0]}` : `${tools.length} tools`;
  text.textContent = `Agents cannot use ${what} of ${server} until you decide about ${tools.length === 1 ? 'it' : 'them'}.`;
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'admin-btn-sm';
  open.textContent = 'Decide in Settings';
  open.addEventListener('click', () => openMcpServer(serverId));
  note.append(text, open);
  chatBox.append(note);
}
