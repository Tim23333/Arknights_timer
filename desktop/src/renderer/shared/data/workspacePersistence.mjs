const keepaliveLimit = 60 * 1024;
const journalGuardLimit = 64 * 1024;

export function sameWorkspaceValue(left, right) {
  if (Object.is(left,right)) return true;
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object' ||
      Array.isArray(left) !== Array.isArray(right)) return false;
  if (Array.isArray(left) && left.length !== right.length) return false;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every(key =>
    Object.hasOwn(right,key) && sameWorkspaceValue(left[key],right[key]));
}

export function readBrowserWorkspace(storage, key, valid = value => !!value && typeof value === 'object') {
  const raw = storage.getItem(key);
  if (raw === null) return null;
  const data = JSON.parse(raw);
  if (!valid(data)) throw new Error('旧工作区格式无效');
  return {data,clear() {
    if (storage.getItem(key) !== raw) return false;
    storage.removeItem(key);
    return true;
  }};
}

function revisionOf(reply) {
  if (!Number.isSafeInteger(reply?.revision) || reply.revision < 0) throw new Error('工作区保存版本无效');
  return reply.revision;
}

function canonical(value) {
  return JSON.stringify(value ?? null,(_key,entry) => entry && typeof entry === 'object' && !Array.isArray(entry)
    ? Object.fromEntries(Object.keys(entry).sort().map(key => [key,entry[key]])) : entry);
}

export function createWorkspacePersistence({request,readLegacy,keyOf,targetOf,applyWrite,
  includesLegacy = sameWorkspaceValue,onProblem,onSaved,recovery,affectedKeys = data => [keyOf(data)],readTarget}) {
  let baseline, revision, legacy, migrationComplete, startup, running, keepalive = false;
  let active, journalTimer, journalProblem = false;
  let pending = new Map();
  const parked = new Map();

  function adopt(reply) {
    revision = revisionOf(reply);
    baseline = reply.data ?? null;
    migrationComplete = reply.migrationComplete === true;
  }

  async function initialize() {
    let browser;
    try {browser = readLegacy?.();}
    catch (error) {onProblem?.(error,'migration');}
    let reply = await (readTarget && !browser ? readTarget({}) : request('read'));
    revisionOf(reply);
    try {
      if (browser) {
        legacy = browser.data;
        if (reply.migrationComplete !== true) {
          const migrated = await request('migrate',legacy);
          revisionOf(migrated);
          reply = migrated;
        }
        if (reply.migrationComplete === true && includesLegacy(legacy,reply.data) && browser.clear()) legacy = null;
      }
    } catch (error) {
      onProblem?.(error,'migration');
    }
    adopt(readTarget ? {...reply,data:null} : reply);
    await restoreJournal();
  }

  async function restore() {
    if (startup || revision === undefined) {
      startup ??= initialize().catch(error => {
        onProblem?.(error,'read');
        throw error;
      }).finally(() => {startup = null;});
      await startup;
    }
    const local = [...parked.values()].reduce((document,{snapshot}) => applyWrite(document,snapshot),baseline);
    return {data:baseline,legacy:legacy ?? null,revision,migrationComplete,
      ...(parked.size && {localRecovery:local})};
  }

  function queue(data,{verified = true,observed} = {}) {
    const serialized = JSON.stringify(data);
    const snapshot = JSON.parse(serialized);
    const key = keyOf(snapshot);
    const prior = pending.get(key);
    const change = {snapshot,serialized,...readTarget && {observed:prior?.observed ?? observed}};
    if (!verified || (readTarget && !change.observed) || intersectsParked(snapshot)) {
      if (!parked.has(key)) onProblem?.(new Error('尚未核验原工作区，当前编辑可导出'),'recovery');
      parked.set(key,change);
      scheduleCheckpoint();
      return;
    }
    pending.delete(key);
    pending.set(key,change);
    scheduleCheckpoint();
  }

  function intersectsParked(snapshot) {
    if (!parked.size) return false;
    const affected = new Set(affectedKeys(snapshot));
    return [...parked.values()].some(change => affectedKeys(change.snapshot).some(key => affected.has(key)));
  }

  async function commit({snapshot,serialized,observed}) {
    const send = async expectedRevision => {
      const reply = await request('write',snapshot,{revision:expectedRevision,
        keepalive:keepalive && new TextEncoder().encode(serialized).length <= keepaliveLimit});
      revision = revisionOf(reply);
      if (!readTarget) baseline = applyWrite(baseline,snapshot);
    };
    try {
      await send(observed?.revision ?? revision);
    } catch (error) {
      if (error?.status !== 409) throw error;
      const latest = await (readTarget ? readTarget(snapshot) : request('read'));
      const actual = targetOf(latest.data,snapshot);
      const expected = targetOf(applyWrite(readTarget ? latest.data : baseline,snapshot),snapshot);
      if (sameWorkspaceValue(actual,expected)) {
        if (readTarget) revision = revisionOf(latest);
        else adopt(latest);
        return;
      }
      if (!sameWorkspaceValue(actual,observed ? observed.value : targetOf(baseline,snapshot))) throw error;
      if (!readTarget) adopt(latest);
      await send(revisionOf(latest));
    }
  }

  async function drain() {
    try {await restore();}
    catch {return false;}
    while (pending.size) {
      const [key,change] = pending.entries().next().value;
      pending.delete(key);
      if (intersectsParked(change.snapshot)) {
        parked.set(key,change);
        scheduleCheckpoint();
        continue;
      }
      active = change;
      try {await commit(change);}
      catch (error) {
        onProblem?.(error,'write');
        if (error?.status === 409) {
          parked.set(key,pending.get(key) ?? change);
          pending.delete(key);
          continue;
        }
        if (!pending.has(key)) pending = new Map([[key,change],...pending]);
        return false;
      } finally {
        active = undefined;
        scheduleCheckpoint();
      }
      if (!parked.size) onSaved?.(change.snapshot,revision);
    }
    return !parked.size;
  }

  function flush(options) {
    keepalive ||= options?.keepalive === true;
    if (running) return running.then(ok => ok && pending.size ? flush(options) : ok);
    if (!pending.size) {
      keepalive = false;
      return Promise.resolve(!parked.size);
    }
    running = drain().finally(() => {running = null;keepalive = false;});
    return running;
  }

  function pendingJournal() {
    let document = baseline, previous;
    const changes = [];
    for (const change of [active,...pending.values()]) {
      if (!change) continue;
      const {snapshot} = change;
      const entry = {snapshot};
      if (revision !== undefined && !startup) {
        const value = canonical(readTarget ? change.observed?.value : targetOf(document,snapshot));
        if (value.length <= journalGuardLimit) entry.expected = value;
        else if (previous && keyOf(previous) === keyOf(snapshot) &&
            canonical(targetOf(applyWrite(null,previous),snapshot)) === value) entry.previous = changes.length - 1;
        else if (!changes.length) entry.expectedRevision = change.observed?.revision ?? revision;
        document = applyWrite(document,snapshot);
        previous = snapshot;
      }
      changes.push(entry);
    }
    for (const change of parked.values()) {
      if (!change.recovered) changes.push({snapshot:change.snapshot});
    }
    return changes.length ? {version:1,recordedAt:Date.now(),changes} : null;
  }

  function checkpoint() {
    if (!recovery) return false;
    clearTimeout(journalTimer);
    journalTimer = undefined;
    try {
      recovery.write(pendingJournal());
      journalProblem = false;
      return true;
    } catch (error) {
      if (!journalProblem) onProblem?.(error,'recovery');
      journalProblem = true;
      return false;
    }
  }

  function scheduleCheckpoint() {
    if (recovery && journalTimer === undefined) journalTimer = setTimeout(checkpoint,200);
  }

  function matchesJournal(entry, entries, actual, currentRevision) {
    if (typeof entry.expected === 'string') return actual === entry.expected;
    if (Number.isSafeInteger(entry.expectedRevision)) return currentRevision === entry.expectedRevision;
    if (Number.isInteger(entry.previous) && entries[entry.previous]?.snapshot) {
      const previous = entries[entry.previous].snapshot;
      return actual === canonical(targetOf(applyWrite(null,previous),entry.snapshot));
    }
    return false;
  }

  async function restoreJournal() {
    if (!recovery) return;
    try {
      for (const journal of recovery.read()) {
        const {changes} = journal.value;
        const unresolved = [];
        for (const entry of changes) {
          const {snapshot} = entry;
          const latest = readTarget ? await readTarget(snapshot) : {data:baseline,revision};
          const observed = {value:targetOf(latest.data,snapshot),revision:revisionOf(latest)};
          const actual = canonical(observed.value);
          const desired = canonical(targetOf(applyWrite(latest.data,snapshot),snapshot));
          if (actual === desired) continue;
          if (!intersectsParked(snapshot) && matchesJournal(entry,changes,actual,observed.revision)) {
            try {await commit({snapshot,serialized:JSON.stringify(snapshot),observed});continue;}
            catch (error) {onProblem?.(error,'recovery');}
          }
          parked.set(keyOf(snapshot),{snapshot,recovered:true});
          // The original referenced predecessor may be acknowledged and removed.
          unresolved.push(entry.previous === undefined ? entry : {snapshot});
        }
        recovery.replace(journal,unresolved.length ? {...journal.value,changes:unresolved} : null);
      }
      if (parked.size) onProblem?.(new Error('已有工作区更新，未提交的编辑可导出'),'recovery');
    } catch (error) {onProblem?.(error,'recovery');}
  }

  function project(document) {
    return [active,...pending.values(),...parked.values()].reduce((value,change) =>
      change ? applyWrite(value,change.snapshot) : value,document);
  }

  return {restore,queue,flush,checkpoint,project};
}
