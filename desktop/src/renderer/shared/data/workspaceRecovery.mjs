const maxJournalLength = 2 * 1024 * 1024;
const maxJournals = 6;
const maxChanges = 64;

function validJournal(value) {
  return value?.version === 1 && Number.isFinite(value.recordedAt) && Array.isArray(value.changes) &&
    value.changes.length > 0 && value.changes.length <= maxChanges && value.changes.every(entry =>
      entry?.snapshot && typeof entry.snapshot === 'object' && !Array.isArray(entry.snapshot));
}

export function createBrowserWorkspaceRecovery(getStorage, namespace, instance = globalThis.crypto.randomUUID()) {
  const prefix = namespace + '.pending.v1.';
  const owned = prefix + instance;
  let lastWritten;

  function keys(storage) {
    return Array.from({length:storage.length},(_,index) => storage.key(index))
      .filter(key => key?.startsWith(prefix));
  }

  function read() {
    const storage = getStorage();
    const entries = [];
    for (const key of keys(storage)) {
      const encoded = storage.getItem(key);
      if (!encoded || encoded.length > maxJournalLength) continue;
      try {
        const value = JSON.parse(encoded);
        if (validJournal(value)) entries.push({key,encoded,value});
      } catch { /* Keep a malformed browser record for manual recovery. */ }
    }
    return entries.sort((left,right) => left.value.recordedAt - right.value.recordedAt);
  }

  function replace(entry, value) {
    const storage = getStorage();
    if (storage.getItem(entry.key) !== entry.encoded) return false;
    if (value) storage.setItem(entry.key,JSON.stringify(value));
    else storage.removeItem(entry.key);
    return true;
  }

  function write(value) {
    if (!value) {
      if (lastWritten) replace(lastWritten,null);
      lastWritten = undefined;
      return;
    }
    const storage = getStorage();
    const encoded = JSON.stringify(value);
    if (!validJournal(value) || encoded.length > maxJournalLength ||
        (storage.getItem(owned) === null && keys(storage).length >= maxJournals)) {
      throw new Error('临时编辑内容超过本地恢复容量，可导出当前草稿');
    }
    storage.setItem(owned,encoded);
    lastWritten = {key:owned,encoded};
  }

  return {read,replace,write};
}
