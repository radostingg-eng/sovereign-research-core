// RUN NOTE CHECK v1: runtime/run_notes.py note_problems before create_file,
// except private_words (ownership, position or account wording), which only
// the Mac checks. Returns the same problem codes; [] is a note the Mac keeps
// unless its wording is private. It never writes, retries or reroutes.
function runNoteCheck(note, fileName) {
  const KEYS = ['cycle_id', 'started_at', 'outcome', 'summary'];
  const OUTCOMES = ['write_blocked', 'unverified', 'preflight_failed', 'helper_error',
    'read_failed', 'code_error', 'other'];
  const ACCOUNT = ['price', 'avg', 'average', 'cost', 'pnl', 'market_value', 'marketvalue',
    'net_liquidation', 'nlv', 'equity', 'margin', 'buying_power', 'cash_value', 'total_cash',
    'commission', 'fee', 'realized', 'unrealized', 'account', 'balance', 'value'];
  const W = '[\\p{L}\\p{N}_]';
  const NUMBER_WORD = new RegExp('(?<!' + W + ')(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|'
    + 'eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|'
    + 'forty|fourty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?|'
    + 'trillions?|dozens?)(?!' + W + ')', 'iu');
  const CYCLE = /^cycle-\d{8}T\d{6}Z-[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
  const ISO = /^(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})$/;
  const name = String(fileName || (note && note.cycle_id) + '.json');
  if (name.includes('/') || !name.endsWith('.json')) return ['path'];
  const stem = name.slice(0, -5);
  if (!CYCLE.test(stem)) return ['name'];
  const text = JSON.stringify(note);
  if (text === undefined) return ['json'];
  if (new TextEncoder().encode(text).length > 4096) return ['size'];
  if (!note || typeof note !== 'object' || Array.isArray(note)) return ['json'];
  const keys = Object.keys(note), out = [];
  const account = key => ACCOUNT.some(token => key.toLowerCase().includes(token));
  for (const key of keys) if (!KEYS.includes(key) && account(key)) out.push('account_field:' + key);
  if (keys.some(key => !KEYS.includes(key) && !account(key)) || KEYS.some(key => !Object.hasOwn(note, key)))
    out.push('keys');
  for (const key of KEYS) if (Object.hasOwn(note, key) && typeof note[key] !== 'string') out.push('type:' + key);
  if (out.length) return out;
  if (note.cycle_id !== stem) out.push('cycle_id');
  const time = ISO.exec(note.started_at);
  if (!time || !Number.isFinite(Date.parse(note.started_at))
      || new Date(time[1] + 'T00:00:00Z').toISOString().slice(0, 10) !== time[1]) out.push('started_at');
  if (!OUTCOMES.includes(note.outcome)) out.push('outcome');
  if (/\p{Nd}/u.test(note.summary)) out.push('digits:summary');
  if (!note.summary.trim() || [...note.summary].length > 600) out.push('summary');
  for (const key of KEYS) if (NUMBER_WORD.test(note[key])) out.push('number_words:' + key);
  return out;
}
