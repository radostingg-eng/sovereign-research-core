/*
Risk follow-through procedure. Read before every risk review, including holds.
All word-only links are in FEEDBACK.next_run_guide.risk_recommendations.
Call riskReferences on that list before using it. Packed rows omit the risk-
prefix and use short status codes; the decoder restores the full words and ids.
Links are id:target_ref pairs, or id for whole-book work.
Paste with host_tools/lifecycle_projection.js;
riskTarget(conid) matches target_ref without publishing the conid.

At the target venue's regular-session start, recheck live holdings, saved
instructions, orders and quotes. Link every addressed recommendation in
decision.rationale as "risk-link <id>". Compare combined concentration,
simultaneous assignment and each currency's funding, not just the largest
holding. Stage the justified close, credit roll or eligible coverage/collateral
instruction, never transmit or ask for approval.

Use the existing close or roll preflight, live leg price and IV, account
attestation and later saved read-back. One instruction may address several
linked risks. A justified put close includes:
"rule rule-short-put-no-outright-buy-back <this cycle_id>: <SYM> close is best
per risk_followthrough after live joint-risk review".
Never create duplicates or restage deleted drafts. An unassessed saved draft
needs evidence reconciliation, never another create. Its broker verdict is real.

Hold needs computed common-horizon keep, close, feasible roll and currency-funding
alternatives. Missing prices or margin remain open, not an infeasibility claim.
The Mac's private numerical comparison, not a hold keyword, determines completion.
Rejected or untouched drafts never mean risk was reduced. Stock funding needs
its own quantified thesis and lot case. Account figures stay private.
At most one new instruction per run.
*/
function riskReferences(lines) {
  const states = {o: 'open', s: 'staged', h: 'hold', a: 'accepted',
    r: 'rejected', w: 'withdrawn', su: 'staged_unassessed',
    au: 'accepted_unassessed', ru: 'rejected_unassessed', wu: 'withdrawn_unassessed'};
  const identifier = value => {
    const id = value.startsWith('risk-') ? value : 'risk-' + value;
    /^risk-[a-p]{16}$/.test(id) || (() => { throw Error('riskReferences: id'); })();
    return id;
  };
  Array.isArray(lines) || (() => { throw Error('riskReferences: list'); })();
  return lines.flatMap(line => {
    typeof line === 'string' || (() => { throw Error('riskReferences: row'); })();
    const parts = line.split('|');
    parts.length === 5 || (() => { throw Error('riskReferences: row'); })();
    const [scope, symbol, currency, state, refs] = parts;
    ['shortfall', 'concentration', 'coverage', 'collateral', 'stress'].includes(scope)
      && /^(?:[A-Z][A-Z. -]*|book)$/.test(symbol) && /^[A-Z]{3}$/.test(currency)
      || (() => { throw Error('riskReferences: words'); })();
    const status = states[state] || state;
    Object.values(states).includes(status)
      || (() => { throw Error('riskReferences: status'); })();
    return refs.split(',').map(ref => {
      const pair = ref.split(':');
      pair.length <= 2 || (() => { throw Error('riskReferences: pair'); })();
      const [id, target] = pair;
      return {id: identifier(id), scope, symbol, currency, status,
        target_ref: target && target !== 'book' ? identifier(target) : 'book'};
    }).map((row, index, rows) => {
      rows.findIndex(other => other.id === row.id) === index
        || (() => { throw Error('riskReferences: duplicate'); })();
      return row;
    });
  });
}
function riskTarget(conid) {
  const value = String(conid).split('@')[0];
  /^[1-9]\d*$/.test(value) || (() => { throw Error('riskTarget: conid required'); })();
  return 'risk-' + positionSha256('contract:' + value).slice(0, 16)
    .replace(/[0-9a-f]/g, c => 'abcdefghijklmnop'['0123456789abcdef'.indexOf(c)]);
}
