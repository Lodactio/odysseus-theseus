/** The Notes Trash (core/note_trash.py): list the caller's deleted notes, put one back, delete one or all of them for good. The server has no "empty" route, so emptying deletes each note in turn and reports the ones it could not. */
import { countText } from '../domain/trashText.js';

/**
 * Ports: `api` ({ listTrash, restoreTrashed, purgeTrashed }) and `effects`
 * ({ confirm(message, options) → Promise<boolean>, showToast, showError,
 * notesChanged() → Promise, the main list re-read after a restore }).
 */
export function createTrash({ api, effects }) {
  let notes = [];
  let retentionDays = null;
  let loaded = false;
  const busy = new Set();

  const drop = id => { notes = notes.filter(n => n.id !== id); };
  const gone = error => error?.status === 404;

  /** Read the Trash. Throws when the server does not answer; the view offers Try again. */
  async function load() {
    const data = await api.listTrash();
    notes = Array.isArray(data?.notes) ? data.notes : [];
    retentionDays = typeof data?.retention_days === 'number' && Number.isFinite(data.retention_days) ? data.retention_days : null;
    loaded = true;
    return snapshot();
  }

  function snapshot() {
    return { notes: notes.slice(), retentionDays, loaded };
  }

  /** Put the note back where it was (the active list, or the archive if it was archived). */
  async function restore(id) {
    if (busy.has(id)) return false;
    busy.add(id);
    try {
      const note = await api.restoreTrashed(id);
      drop(id);
      try { await effects.notesChanged(); } catch {}
      effects.showToast(note?.archived ? 'Restored to the archive' : 'Restored');
      return true;
    } catch (error) {
      if (gone(error)) {
        drop(id);
        effects.showError('This note is no longer in the Trash');
        return true;
      }
      effects.showError('Could not restore the note');
      return false;
    } finally {
      busy.delete(id);
    }
  }

  /** Delete one note for good, after asking. */
  async function purge(id) {
    if (busy.has(id)) return false;
    const ok = await effects.confirm('Delete this note forever? It and its history cannot be restored.', { title: 'Delete forever', confirmText: 'Delete forever', danger: true });
    if (!ok) return false;
    busy.add(id);
    try {
      await api.purgeTrashed(id);
      drop(id);
      effects.showToast('Deleted forever');
      return true;
    } catch (error) {
      if (gone(error)) { drop(id); return true; }
      effects.showError('Could not delete the note');
      return false;
    } finally {
      busy.delete(id);
    }
  }

  /** Delete every note in the Trash for good, after asking once. Returns how many went. */
  async function empty() {
    const targets = notes.filter(n => !busy.has(n.id)).map(n => n.id);
    if (!targets.length) return 0;
    const ok = await effects.confirm(
      countText(targets.length, 'Delete the note in the Trash forever? It cannot be restored.', 'Delete all {n} notes in the Trash forever? They cannot be restored.'),
      { title: 'Empty trash', confirmText: 'Empty trash', danger: true },
    );
    if (!ok) return 0;
    targets.forEach(id => busy.add(id));
    let removed = 0, failed = 0;
    // One at a time: each purge takes the owner's write lease on the server.
    for (const id of targets) {
      try {
        await api.purgeTrashed(id);
        drop(id);
        removed += 1;
      } catch (error) {
        if (gone(error)) { drop(id); removed += 1; } else failed += 1;
      } finally {
        busy.delete(id);
      }
    }
    if (failed) effects.showError(countText(failed, 'Could not delete 1 note; it is still in the Trash', 'Could not delete {n} notes; they are still in the Trash'));
    else effects.showToast('Trash emptied');
    return removed;
  }

  return { load, snapshot, restore, purge, empty, isBusy: id => busy.has(id) };
}
