// Non-transmitting BUY-to-close preflight. Paste before staging an instruction.
function closeCheck(put, positions, saved, orders, now, sessionOpen = false,
                    quotePolicy = 'auto_from_reads') {
  const fail = message => { throw Error('closeCheck: ' + message); };
  const upper = value => String(value ?? '').trim().toUpperCase();
  const rawId = row => String(row?.contract_id_ex ?? row?.contract_id ?? row?.conid ?? '').trim();
  const id = row => /^[1-9]\d*(?:@[^@\s]+)?$/.test(rawId(row))
    ? rawId(row).split('@')[0] : null;
  const legs = row => {
    if (id(row)) return [id(row)];
    const match = /^0;;;(.+)$/.exec(rawId(row));
    if (!match) return null;
    const found = match[1].split(',').map(value =>
      /^([1-9]\d*)(?:@[^@\s/]+)?\/-?[1-9]\d*$/.exec(value.trim())?.[1]);
    return found.every(Boolean) ? found : null;
  };
  const rows = (value, field) => {
    const observed = typeof value?.observed_at === 'string'
      && /T.*(Z|[+-]\d\d:\d\d)$/.test(value.observed_at)
      ? Date.parse(value.observed_at) : NaN;
    Number.isFinite(observed) && observed <= now && now - observed <= 9e5
      || fail(field + ': current captureRead required');
    let body = value.result;
    if (typeof body === 'string') {
      try { body = JSON.parse(body); } catch { fail(field + ': unreadable result'); }
    }
    const result = Array.isArray(body) ? body : body?.[field];
    Array.isArray(result) || fail(field + ': verified read required');
    return result;
  };
  sessionOpen === true && Number.isFinite(now) || fail('regular session required');
  upper(put.action) === 'BUY_TO_CLOSE' || fail('BUY_TO_CLOSE only');
  ['P', 'PUT'].includes(upper(put.right)) || fail('puts only');
  ['LMT', 'LIMIT'].includes(upper(put.order_type)) || fail('limit only');
  id(put) || fail('broker contract identity required');
  const held = rows(positions, 'positions').filter(row => id(row) === id(put));
  held.length === 1 || fail('one current held contract required');
  const position = held[0];
  const asset = upper(position.asset_class ?? position.asset_category ?? position.assetClass ?? position.secType);
  const right = upper(position.right ?? position.put_call);
  ['OPT', 'OPTION', 'FOP'].includes(asset) || fail('held option type required');
  right && !['P', 'PUT'].includes(right) && fail('held right differs');
  const rawQuantity = position.position ?? position.quantity ?? position.qty ?? position.contracts;
  typeof rawQuantity !== 'boolean' && rawQuantity != null
    && String(rawQuantity).trim() !== '' || fail('held quantity unverified');
  let quantity = Number(rawQuantity);
  Number.isFinite(quantity) || fail('held quantity unverified');
  if (position.position == null && upper(position.side) === 'SHORT') quantity = -Math.abs(quantity);
  Number.isInteger(quantity) && quantity < 0 || fail('not held short');
  Number.isInteger(put.quantity) && put.quantity === -quantity || fail('close quantity must match current short');
  const delayed = upper(put.quote_type) === 'DELAYED';
  if (quotePolicy === 'auto_from_reads') {
    quotePolicy = delayed ? 'delayed_ok_with_check' : 'live_only';
  }
  (quotePolicy === 'delayed_ok_with_check' ? /^(live|realtime|delayed)$/i
    : /^(live|realtime)$/i).test(String(put.quote_type)) || fail('usable option quotes required');
  const observed = typeof put.quote_time === 'string'
    && /T.*(Z|[+-]\d\d:\d\d)$/.test(put.quote_time) ? Date.parse(put.quote_time) : NaN;
  Number.isFinite(observed) && observed <= now && now - observed <= 9e5 || fail('quote time invalid or stale');
  const {bid, ask, limit_price: limit} = put;
  [bid, ask, limit].every(Number.isFinite) && bid >= 0 && ask > 0
    && ask >= bid && limit > 0 && limit >= bid && limit <= ask || fail('limit outside bid/ask');
  if (delayed) {
    ask - bid <= .1 * (bid + ask) / 2 + 1e-10 || fail('delayed spread exceeds 10% of mid');
    const conservative = bid + .25 * (ask - bid);
    const rounded = put.tick == null ? conservative : Math.ceil(
      (conservative - 1e-10) / put.tick) * put.tick;
    limit <= rounded + 1e-10 || fail('delayed BUY exceeds conservative limit');
  }
  if (put.tick != null) {
    Number.isFinite(put.tick) && put.tick > 0
      && Math.abs(limit / put.tick - Math.round(limit / put.tick)) < 1e-8 || fail('invalid option tick');
  }
  for (const instruction of rows(saved, 'instructions')) {
    instruction && typeof instruction === 'object' || fail('invalid saved instruction');
    const contract = legs(instruction);
    contract?.includes(id(put)) && fail('instruction already exists');
    !contract && (!instruction.symbol || upper(instruction.symbol) === upper(put.symbol))
      && fail('saved contract identity unresolved');
  }
  for (const order of rows(orders, 'orders')) {
    order && typeof order === 'object' || fail('invalid account order');
    if (/^((API_?)?CANCELL?ED|EXPIRED|REJECTED|REPLACED)$/.test(upper(order.status).replace(/[\s-]+/g, '_'))) continue;
    const contract = legs(order);
    contract?.includes(id(put)) && fail('account order already working or filled');
    !contract && (!order.symbol || upper(order.symbol) === upper(put.symbol))
      && fail('account order identity unresolved');
  }
  return {contract_id_ex: rawId(put), side: 'BUY', order_type: 'LIMIT',
    quantity: put.quantity, limit_price: limit, tif: 'DAY'};
}
