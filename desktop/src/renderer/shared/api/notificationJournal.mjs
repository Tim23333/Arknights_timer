// A fresh document may open after an engine status was published. Only its
// latest, still-live status is relevant at startup. Ordinary events stay live-only.
export function createNotificationReader(saved, save, dismissKeys) {
  let session = null, cursor = 0;
  return function read(journal, now = Date.now()) {
    if (!journal?.sessionId || !Number.isSafeInteger(journal.lastSeq)) return [];
    const first = session !== journal.sessionId;
    const replacedBackend = first && session !== null;
    if (first) {
      session = journal.sessionId;
      cursor = saved?.session === session && Number.isSafeInteger(saved.cursor) ? saved.cursor : 0;
    }
    if (!replacedBackend && journal.lastSeq <= cursor) return [];
    const fresh = (journal.items || []).filter(item => item.seq > cursor);
    const latest = new Map();
    for (const item of fresh) if (item.key) latest.set(item.key, item);
    const notices = [];
    const expired = new Set();
    for (const item of fresh) {
      if (item.key ? latest.get(item.key) !== item : first) continue;
      if (item.expiresAt > now) {
        notices.push({...item, duration:Math.min(item.duration, item.expiresAt - now)});
      } else if (item.key) {
        expired.add(item.key);
      } else if (item.expiresAt == null) {
        // Older backends only timestamped keyed statuses.
        notices.push(item);
      }
    }
    // Focus can hold a card past its deadline. On backend replacement, keep
    // its DOM and focus only when the new journal supplies the same key.
    if (expired.size || replacedBackend) {
      dismissKeys?.(key => expired.has(key) || (replacedBackend && !latest.has(key)));
    }
    cursor = journal.lastSeq;
    saved = {session, cursor};
    save?.(saved);
    return notices;
  };
}
