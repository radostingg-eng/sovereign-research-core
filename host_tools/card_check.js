// CARD CHECK v1 (#948): runtime/decision_card_file.py card_problems before
// create_file, except private_words/privacy (ownership or account wording),
// which only the Mac checks. Returns the same problem codes; [] is a card the
// Mac will freeze unless its wording is private.
function cardCheck(card, fileName) {
  const KEYS = ['card_id', 'cycle_id', 'written_at', 'subject', 'action', 'contract',
    'target', 'instruction', 'quote', 'mac_verdict', 'rationale', 'deadline'];
  const ACTIONS = ['close', 'roll', 'keep', 'let_expire', 'sell', 'buy', 'delete_instruction', 'no_action'];
  const TRADING = ['close', 'roll', 'sell', 'buy'];
  const NUMBER_WORD = /\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fourty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?|trillions?|dozens?)\b/i;
  const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})$/;
  const CARD_ID = /^cycle-\d{8}T\d{6}Z-[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.c[1-8]$/;
  const LEG = '[1-9]\\d{0,11}(?:@[^@\\s/,;]{1,16})?';
  const ONE = new RegExp('^' + LEG + '$'), COMBO = new RegExp('^0;;;' + LEG + '/-?[1-9]\\d?(?:,' + LEG + '/-?[1-9]\\d?){1,3}$');
  const out = [], obj = v => v !== null && typeof v === 'object' && !Array.isArray(v);
  const num = (v, positive = true) => typeof v === 'number' && Number.isFinite(v) && (positive ? v > 0 : v >= 0);
  const iso = v => typeof v === 'string' && ISO.test(v) && Number.isFinite(Date.parse(v));
  const date = v => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v)
    && new Date(v + 'T00:00:00Z').toISOString().slice(0, 10) === v;
  const same = (v, keys) => obj(v) && Object.keys(v).length === keys.length && keys.every(k => Object.hasOwn(v, k));
  const canonical = s => {
    let t = String(s).toUpperCase().split(/\s+/).filter(Boolean).join(' ');
    if (t.endsWith('.OLD')) t = t.slice(0, -4);
    t = t.replace(/^([A-Z]{1,5})[.\-/]([A-Z])$/, '$1 $2');
    return /^[A-Z0-9](?:[A-Z0-9.\- ]{0,10}[A-Z0-9])?$/.test(t) && !/\d{5,}|\d+[CP]\d+/.test(t)
      && t.split(' ').length <= 2 ? t : null;
  };
  const words = (key, v, limit) => {
    if (typeof v !== 'string' || !v.trim() || v.length > limit) return [key];
    return [...(/\d/.test(v) ? ['digits:' + key] : []), ...(NUMBER_WORD.test(v) ? ['number_words:' + key] : [])];
  };
  const stem = String(fileName || (card && card.card_id + '.json')).replace(/\.json$/, '');
  if (!CARD_ID.test(stem)) return ['name'];
  if (JSON.stringify(card).length > 4096) return ['size'];
  if (!obj(card) || !same(card, KEYS)) return ['keys'];
  if (card.card_id !== stem) out.push('card_id');
  if (card.cycle_id !== stem.slice(0, stem.lastIndexOf('.'))) out.push('cycle_id');
  if (!iso(card.written_at)) out.push('written_at');
  if (typeof card.subject !== 'string' || canonical(card.subject) !== card.subject) out.push('subject');
  if (!ACTIONS.includes(card.action)) out.push('action');
  const c = card.contract;
  if (c !== null) {
    if (!same(c, ['right', 'strike', 'expiry'])) out.push('contract');
    else {
      if (!['P', 'C'].includes(c.right)) out.push('contract:right');
      if (!num(c.strike)) out.push('contract:strike');
      if (!date(c.expiry)) out.push('contract:expiry');
    }
  }
  const t = card.target;
  if (t !== null) {
    if (!same(t, ['instruction_id', 'creation_time'])) out.push('target');
    else {
      if (typeof t.instruction_id !== 'string' || !/^[1-9]\d{0,11}$/.test(t.instruction_id)) out.push('target:instruction_id');
      if (!iso(t.creation_time)) out.push('target:creation_time');
    }
  }
  const i = card.instruction;
  if (i !== null) {
    const required = ['action', 'quantity', 'order_type', 'time_in_force', 'contract_id_ex'];
    if (!obj(i) || required.some(k => !Object.hasOwn(i, k))
        || Object.keys(i).some(k => ![...required, 'limit_price'].includes(k))) out.push('instruction');
    else {
      if (!['BUY', 'SELL'].includes(i.action)) out.push('instruction:action');
      if (!num(i.quantity)) out.push('instruction:quantity');
      if (!['LMT', 'LIMIT', 'MKT', 'MARKET'].includes(i.order_type)) out.push('instruction:order_type');
      if (!['DAY', 'GTC'].includes(i.time_in_force)) out.push('instruction:time_in_force');
      const combo = typeof i.contract_id_ex === 'string' && COMBO.test(i.contract_id_ex);
      if (typeof i.contract_id_ex !== 'string' || !(combo || ONE.test(i.contract_id_ex))) out.push('instruction:contract_id_ex');
      const limit = i.limit_price;
      if (['LMT', 'LIMIT'].includes(i.order_type)) {
        if (typeof limit !== 'number' || !Number.isFinite(limit) || (limit < 0 && !combo)) out.push('instruction:limit_price');
      } else if (limit !== undefined && limit !== null) out.push('instruction:limit_price');
    }
  }
  const q = card.quote;
  if (q !== null) {
    if (!same(q, ['at', 'status', 'bid', 'ask'])) out.push('quote');
    else {
      if (!iso(q.at)) out.push('quote:at');
      if (!['REALTIME', 'DELAYED', 'FROZEN', 'NONE'].includes(q.status)) out.push('quote:status');
      for (const side of ['bid', 'ask']) if (q[side] !== null && !num(q[side], false)) out.push('quote:' + side);
    }
  }
  if (card.deadline !== null && !date(card.deadline)) out.push('deadline');
  out.push(...words('mac_verdict', card.mac_verdict, 160), ...words('rationale', card.rationale, 600));
  if (card.action === 'delete_instruction' && card.target === null) out.push('target_required');
  if (card.instruction !== null && !TRADING.includes(card.action)) out.push('instruction_not_allowed');
  return out;
}
