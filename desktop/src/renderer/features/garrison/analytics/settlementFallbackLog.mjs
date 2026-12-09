import {reportDiagnostic} from '../../../shared/api/diagnostics.mjs';

const roundsPerBatch = 24;
const retryDelay = () => new Promise(resolve => setTimeout(resolve, 750));

export function createSettlementFallbackLog(session, send = fetch, pause = retryDelay, report = reportDiagnostic) {
  const seen = new Set(), pending = new Map();
  let running = false;

  async function write(field, rounds) {
    const event = field === 'count' || field === 'pair'
      ? 'garrison.assist.display_fallback' : 'garrison.settlement.display_fallback';
    const body = JSON.stringify({event, field, rounds, session});
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const response = await send('/api/diagnostics/event', {
          method:'POST', mode:'same-origin', redirect:'error', referrerPolicy:'no-referrer',
          headers:{'Content-Type':'application/json', 'X-Breeze-Event-Scope':'garrison'},
          body, signal:AbortSignal.timeout(5000),
        });
        if (response.ok || (response.status < 500 && ![408, 429].includes(response.status))) return;
      } catch (error) {
        if (attempt === 1) void report('ui.request_failed', error, 'garrison');
      }
      if (attempt === 0) await pause();
    }
  }

  async function flush() {
    while (pending.size) {
      const batch = [...pending];
      pending.clear();
      for (const [field, rounds] of batch) {
        const entries = Object.entries(rounds);
        for (let offset = 0; offset < entries.length; offset += roundsPerBatch) {
          await write(field, Object.fromEntries(entries.slice(offset, offset + roundsPerBatch)));
        }
      }
    }
    running = false;
  }

  return (round, seat, field, owner) => {
    const value = field === 'pair' ? seat * 10 + owner : seat;
    const key = field + '/' + round + '/' + value;
    if (seen.has(key)) return;
    seen.add(key);
    if (!pending.has(field)) pending.set(field, {});
    const rounds = pending.get(field);
    (rounds[round] ??= []).push(value);
    if (!running) {
      running = true;
      queueMicrotask(flush);
    }
  };
}
