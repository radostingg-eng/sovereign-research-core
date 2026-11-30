// Optional authoring helpers. Admission still checks the resulting candidate.
function recordHostThesis(candidate, thesis) {
  const fail = reason => { throw Error('thesis outcome: ' + reason); };
  const update = structuredClone(thesis);
  if (!update || typeof update !== 'object' || !update.symbol) fail('symbol');
  if (Array.isArray(update.scenarios)) {
    const rows = update.scenarios;
    if (rows.length !== 3 || new Set(rows.map(row => row.name)).size !== 3)
      fail('three distinct named scenarios');
    update.scenarios = Object.fromEntries(rows.map(({name, ...row}) => [name, row]));
  }
  let total = 0;
  const prices = [];
  for (const name of ['bear', 'base', 'bull']) {
    const row = update.scenarios?.[name];
    if (!row || !Number.isFinite(row.p) || row.p < 0 || row.p > 1
        || !Number.isFinite(row.price) || row.price <= 0) fail(name);
    if (!Array.isArray(row.drivers) || !row.drivers.length
        || row.drivers.some(d => !d.claim || !d.source || !d.observed_at))
      fail(name + ' sourced drivers');
    total += row.p;
    prices.push(row.price);
  }
  if (Math.abs(total - 1) > 0.010000001) fail('probability sum');
  if (!(prices[0] <= prices[1] && prices[1] <= prices[2] && prices[0] < prices[2]))
    fail('price order');
  if (!/^\d{4}-\d{2}-\d{2}$/.test(update.horizon || '')) fail('horizon');
  if (candidate.thesis_decision) fail('conflicting no-thesis decision');
  // Host authorship never accidentally re-adopts a rejected panel draft.
  update.provenance = {kind: 'host', draft_ids: []};
  candidate.thesis_update = update;
  return candidate;
}

function recordNoThesis(candidate, decision) {
  const at = Date.parse(candidate.snapshot?.as_of || candidate.as_of);
  const revisit = Date.parse(decision?.revisit_at);
  if (!decision?.symbol || decision.verdict !== 'no_thesis_yet'
      || typeof decision.reason !== 'string' || !decision.reason.trim()
      || !Number.isFinite(at) || !Number.isFinite(revisit) || revisit <= at
      || !/(Z|[+-]\d\d:\d\d)$/.test(decision.revisit_at)
      || candidate.thesis_update) throw Error('thesis outcome: no-thesis decision');
  candidate.thesis_decision = structuredClone(decision);
  return candidate;
}
