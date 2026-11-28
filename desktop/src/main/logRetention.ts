import {appendFileSync, closeSync, fstatSync, ftruncateSync, lstatSync, openSync, readdirSync,
  readSync, unlinkSync, type Stats} from 'node:fs';
import path = require('node:path');

// Match the Python sidecar's ownership and quota for the shared logs directory.
export const LOG_DIRECTORY_BYTES = 300_000_000;
const retentionMs = 7 * 86400000;
const managed = /^(?:session_.*\.(?:log|jsonl(?:\..*)?)|fault_.*\.log|(?:diagnostics_|(?:ArknightsTimeline|微风的工具包)_.*_diagnostics_).*\.zip)$/;
const pythonSession = /^(?:session|fault)_\d{8}_\d{6}_(\d+)(?:_\d+)?\.(?:jsonl|log)$/;
const desktopSession = /^session_\d{17}_(\d+)_desktop\.jsonl$/;
const pendingExport = /^(?:diagnostics|session_export)_pending_(\d+)_.+\.(?:zip|log)$/;

function activeSession(name: string): boolean {
  const match = pythonSession.exec(name) ?? desktopSession.exec(name) ?? pendingExport.exec(name);
  if (!match) return false;
  const pid = Number(match[1]);
  if (!Number.isInteger(pid) || pid < 1 || pid > 0x7fffffff) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== 'ESRCH';
  }
}

function removeUnchanged(file: string, previous: Stats): boolean {
  try {
    const now = lstatSync(file, {throwIfNoEntry:false});
    if (!now) return true;
    if (!now.isFile() || now.dev !== previous.dev || now.ino !== previous.ino
        || now.size !== previous.size || now.mtimeMs !== previous.mtimeMs) return false;
    unlinkSync(file);
    return true;
  } catch (error) {
    // Locked files still occupy space. A concurrent prune may have removed one.
    return (error as NodeJS.ErrnoException).code === 'ENOENT';
  }
}

/** The fallback writer runs before startup / during shutdown, even without a sidecar. */
function makeLogSpace(root: string, current: string, incoming: number, budget: number): boolean {
  const files: {name: string; stat: Stats}[] = [];
  let used = incoming;
  for (const entry of readdirSync(root, {withFileTypes:true})) {
    if (!entry.isFile() || !managed.test(entry.name)) continue;
    const stat = lstatSync(path.join(root, entry.name), {throwIfNoEntry:false});
    if (!stat?.isFile()) continue;
    used += stat.size;
    files.push({name:entry.name, stat});
  }
  const cutoff = Date.now() - retentionMs;
  if (used <= budget && files.every(file => file.stat.mtimeMs >= cutoff)) return true;
  files.sort((a, b) => a.stat.mtimeMs - b.stat.mtimeMs ||
    (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  for (const {name, stat} of files) {
    if (stat.mtimeMs >= cutoff && used <= budget) break;
    if (name === current || activeSession(name)) continue;
    if (removeUnchanged(path.join(root, name), stat)) used -= stat.size;
  }
  return used <= budget;
}

export function appendHostLog(file: string, line: string, budget: number): void {
  const root = path.dirname(file);
  const name = path.basename(file);
  const bytes = Buffer.from(line, 'utf8');
  if (!makeLogSpace(root, name, bytes.length, budget)) throw new Error('日志目录空间不足');
  const fd = openSync(file, 'a');
  try {
    const offset = fstatSync(fd).size;
    appendFileSync(fd, bytes);
    // A live sidecar can grow between the initial check and our append.
    try {
      if (!makeLogSpace(root, name, 0, budget)) throw new Error('日志目录空间不足');
    } catch (error) {
      undoOwnTail(file, fstatSync(fd), offset, bytes);
      throw error;
    }
  } finally {
    closeSync(fd);
  }
}

function undoOwnTail(file: string, original: Stats, offset: number, bytes: Buffer): void {
  const end = offset + bytes.length;
  if (original.size !== end) return;
  // Windows append-only handles cannot truncate. Verify that the writable
  // handle still refers to our inode and that our line is its entire tail.
  const fd = openSync(file, 'r+');
  try {
    const actual = fstatSync(fd);
    if (actual.dev !== original.dev || actual.ino !== original.ino || actual.size !== end) return;
    const tail = Buffer.alloc(bytes.length);
    if (readSync(fd, tail, 0, tail.length, offset) === tail.length && tail.equals(bytes)
        && fstatSync(fd).size === end) ftruncateSync(fd, offset);
  } finally {
    closeSync(fd);
  }
}
