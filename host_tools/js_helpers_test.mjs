// Node check for host_tools/host_helpers.js (the STRICT-CORE HELPERS the host
// pastes into its JS code runtime). Rebuilds the strict core of real accepted
// semantic sources using ONLY the helpers, then optionally runs the practice
// validator on each rebuilt candidate.
//
//   node host_tools/js_helpers_test.mjs [--out DIR] [--validate practice_validate.py] [--python PY]
//
// Without --out the rebuilt candidates stay in memory. Exit code 0 = all pass.
// Prints codes and counts only, never candidate content.
import { readFileSync, readdirSync, writeFileSync, mkdirSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, '..');
const arg = (name) => {
  const i = process.argv.indexOf(name);
  return i > 0 ? process.argv[i + 1] : undefined;
};
const outDir = arg('--out');
const validator = arg('--validate');
const python = arg('--python') || '/opt/homebrew/opt/python@3.12/bin/python3.12';

const source = readFileSync(join(here, 'host_helpers.js'), 'utf8');
const helpers = (Clock = Date) => new Function('Date',
  `${source}\nreturn {captureRead, buildAccountEvidence, buildMarketSessions, copyScheduleContext, assembleStrictCore, preflight};`,
)(Clock);
const H = helpers();
const expandFeedback = new Function(readFileSync(join(here, 'shared_input.js'), 'utf8')
  + '\nreturn expandFeedback;')();
{
  const feedback = {shared: {'0': {terms: ['synthetic']}},
    first: {$ref: '#/shared/0'}, second: {$ref: '#/shared/0'},
    external: {$ref: '#/elsewhere/0'}};
  const expanded = expandFeedback(feedback);
  assert.deepEqual(expanded.first, feedback.shared['0']);
  assert.deepEqual(expanded.second, feedback.shared['0']);
  assert.deepEqual(expanded.external, feedback.external);
  expanded.first.terms.push('changed');
  assert.deepEqual(expanded.second.terms, ['synthetic']);
  assert.deepEqual(feedback.shared['0'].terms, ['synthetic']);
  assert.deepEqual(expandFeedback(expanded), expanded);
  assert.throws(() => expandFeedback({shared: {}, missing: {$ref: '#/shared/0'}}),
    /Missing FEEDBACK shared value/);
  const grouped = {refused: [{
    guidance_format: 'details_v1',
    what_to_fix: [{code: 'synthetic', means: 'A source is missing.',
      fix: 'Do not transmit an unverified instruction.',
      recorded_deletion: {proof: ['synthetic']}, details: ['first', 'second', 'second']}],
  }]};
  const flat = expandFeedback(grouped);
  assert.deepEqual(flat.refused[0].what_to_fix.map(row => row.detail),
    ['first', 'second', 'second']);
  assert.equal(flat.refused[0].what_to_fix[1].fix,
    grouped.refused[0].what_to_fix[0].fix);
  flat.refused[0].what_to_fix[0].recorded_deletion.proof.push('changed');
  assert.deepEqual(flat.refused[0].what_to_fix[1].recorded_deletion.proof, ['synthetic']);
  assert.deepEqual(grouped.refused[0].what_to_fix[0].recorded_deletion.proof, ['synthetic']);
  assert.deepEqual(expandFeedback(flat), flat);
  for (const details of [[], ['one'], 'not a list', [1, 'two']])
    assert.throws(() => expandFeedback({refused: [{
      guidance_format: 'details_v1',
      what_to_fix: [{code: 'synthetic', means: 'm', fix: 'f', details}],
    }]}), /Invalid grouped refusal details/);
}
const thesisHelpers = new Function(
  readFileSync(join(here, 'thesis_outcome.js'), 'utf8')
  + '\nreturn {recordHostThesis, recordNoThesis};')();
{
  const scenarios = ['bear', 'base', 'bull'].map((name, index) => ({
    name, p: index === 1 ? 0.5 : 0.25, price: 40 + 20 * index,
    drivers: [{claim: 'Synthetic business driver', source: 'https://example.com/results',
      observed_at: '2026-10-29'}],
  }));
  const thesis = {symbol: 'QQQ', horizon: '2029-01-19', scenarios,
    provenance: {kind: 'panel', draft_ids: ['rejected-draft']},
    challenger: {by: 'host', points: ['Uncertain growth'], unresolved: []}};
  const result = thesisHelpers.recordHostThesis({}, thesis);
  assert.deepEqual(Object.keys(result.thesis_update.scenarios), ['bear', 'base', 'bull']);
  assert.deepEqual(result.thesis_update.provenance, {kind: 'host', draft_ids: []});
  assert.deepEqual(result.thesis_update.challenger, thesis.challenger);
  assert.ok(Array.isArray(thesis.scenarios));
  assert.throws(() => thesisHelpers.recordHostThesis({}, {
    ...thesis, scenarios: [scenarios[0], scenarios[0], scenarios[2]],
  }), /distinct named scenarios/);
  const candidate = {as_of: '2026-10-31T12:00:00Z'};
  const decision = {symbol: 'QQQ', verdict: 'no_thesis_yet',
    reason: 'Sources are insufficient.', revisit_at: '2026-11-02T12:00:00Z'};
  assert.equal(thesisHelpers.recordNoThesis(candidate, decision), candidate);
  assert.equal(candidate.thesis_decision.verdict, 'no_thesis_yet');
  assert.throws(() => thesisHelpers.recordNoThesis(result, decision), /no-thesis decision/);
}
const lifecycleSource = readFileSync(join(here, 'lifecycle_projection.js'), 'utf8');
const P = new Function(`${lifecycleSource}\nreturn {positionSha256, buildPositionPresence};`)();
const riskTarget = new Function(
  lifecycleSource + '\n' + readFileSync(join(here, 'risk_followthrough.js'), 'utf8')
  + '\nreturn riskTarget;')();
const riskReferences = new Function(
  readFileSync(join(here, 'risk_followthrough.js'), 'utf8')
  + '\nreturn riskReferences;')();
{
  const expected = createHash('sha256').update('contract:101').digest('hex').slice(0, 16)
    .replace(/[0-9a-f]/g, c => 'abcdefghijklmnop'['0123456789abcdef'.indexOf(c)]);
  assert.equal(riskTarget('101@SMART'), 'risk-' + expected);
  assert.throws(() => riskTarget('not a contract'), /conid required/);
  const bare = 'abcdefghijklmnop';
  const target = 'ponmlkjihgfedcba';
  assert.deepEqual(riskReferences(['shortfall|XYZ|USD|au|' + bare + ':' + target]), [{
    id: 'risk-' + bare, scope: 'shortfall', symbol: 'XYZ', currency: 'USD',
    status: 'accepted_unassessed', target_ref: 'risk-' + target,
  }]);
  assert.equal(riskReferences(['shortfall|XYZ|USD|open|risk-' + bare])[0].status, 'open');
  assert.throws(() => riskReferences(['shortfall|XYZ|USD|o|bad-id']), /id/);
  assert.throws(() => riskReferences(['shortfall|XYZ|USD|o|' + bare + ':' + target + ':extra']), /pair/);
}
const closeSource = readFileSync(join(here, 'close_check.js'), 'utf8');
const closeCheck = new Function(`${closeSource}\nreturn closeCheck;`)();

const ACCEPTED = [
  'cycle-20261013T215206Z-syn08',
  'cycle-20261014T065736Z-syn09',
  'cycle-20261014T055602Z-qwjjpre2',
];
const STRICT = ['portfolio', 'account_orders', 'account_trades', 'saved_instructions', 'market_sessions'];
const clone = (v) => JSON.parse(JSON.stringify(v));
const sorted = (v) => Array.isArray(v) ? v.map(sorted)
  : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sorted(v[k])])) : v;
let failures = 0;
const check = (label, fn) => {
  try {
    fn();
    console.log(`PASS ${label}`);
  } catch (error) {
    failures += 1;
    console.log(`FAIL ${label}: ${error.message.split('\n')[0]}`);
  }
};
check('stress close: live held-short BUY-to-close, never an opening buy', () => {
  const now = Date.parse('2026-11-02T15:00:00Z');
  const put = {symbol: 'XYZ', action: 'BUY_TO_CLOSE', right: 'PUT',
    contract_id_ex: '101@SMART', quantity: 2, order_type: 'LIMIT',
    bid: 1, ask: 1.2, limit_price: 1.1, tick: .05,
    quote_type: 'REALTIME', quote_time: '2026-11-02T14:59:00Z'};
  const held = [{conid: 101, asset_class: 'OPT', position: -2, put_call: 'P'}];
  const read = result => ({result, observed_at: '2026-11-02T14:59:00Z'});
  const run = (p = put, positions = held, saved = [], orders = [], open = true) =>
    closeCheck(p, read(positions), read(saved), read(orders), now, open);
  assert.deepEqual(run(), {contract_id_ex: '101@SMART', side: 'BUY',
    order_type: 'LIMIT', quantity: 2, limit_price: 1.1, tif: 'DAY'});
  for (const changed of [
    {action: 'BUY_TO_OPEN'}, {action: 'BUY'}, {right: 'CALL'}, {order_type: 'MARKET'},
    {quantity: 3}, {quantity: 1}, {quote_type: 'DELAYED'},
    {quote_time: '2026-11-02T14:00:00Z'}, {quote_time: '2026-11-02T15:01:00Z'},
    {limit_price: 1.3}, {tick: .2},
  ]) assert.throws(() => run({...put, ...changed}), /closeCheck/);
  assert.throws(() => run(put, []), /held contract/);
  assert.throws(() => run(put, [{...held[0], position: 2}]), /not held short/);
  assert.throws(() => run(put, [{...held[0], asset_class: 'STK'}]), /option type/);
  assert.throws(() => run(put, held, [], [], false), /regular session/);
  assert.throws(() => run(put, held, [{id: 'draft', contract_id_ex: '101@SMART'}]), /already exists/);
  assert.throws(() => run(put, held, [{id: 'combo', contract_id_ex: '0;;;101@SMART/1,102@SMART/-1'}]), /already exists/);
  assert.throws(() => run(put, held, [{id: 'unknown', symbol: 'XYZ'}]), /identity unresolved/);
  assert.throws(() => run(put, held, [], [{conid: 101, status: 'Filled'}]), /already working or filled/);
  assert.throws(() => run(put, held, [], [{symbol: 'XYZ', status: 'Submitted'}]), /identity unresolved/);
  assert.equal(run(put, held, [], [{conid: 102, status: 'Submitted'}]).side, 'BUY');
  assert.equal(run(put, held, [], [{conid: 101, status: 'Cancelled'}]).side, 'BUY');
  assert.equal(run(put, [{conid: 101, assetClass: 'OPT', qty: '-2'}]).side, 'BUY');
  assert.throws(() => closeCheck(put, held, read([]), read([]), now, true), /current captureRead/);
  assert.throws(() => closeCheck(put,
    {...read(held), observed_at: '2026-11-02T14:00:00Z'}, read([]), read([]), now, true),
    /current captureRead/);
  assert.throws(() => closeCheck(put, read(held), read([]),
    {...read([]), observed_at: '2026-11-02T14:00:00Z'}, now, true), /current captureRead/);
  assert.throws(() => run({...put, quote_time: '2026-11-02T14:59:00'}), /quote time/);
});
check('stress close: resolves each run independently and checks delayed pricing', () => {
  const now = Date.parse('2026-11-02T15:00:00Z');
  const read = result => ({result, observed_at: '2026-11-02T14:59:00Z'});
  const put = {symbol: 'XYZ', action: 'BUY_TO_CLOSE', right: 'PUT',
    conid: 101, quantity: 1, order_type: 'LIMIT', bid: 1, ask: 1.05,
    limit_price: 1.02, tick: .01, quote_type: 'DELAYED',
    quote_time: '2026-11-02T14:59:00Z'};
  const held = read([{conid: 101, asset_class: 'OPT', position: -1, put_call: 'P'}]);
  const run = (p = put, open = true, policy = 'auto_from_reads') =>
    closeCheck(p, held, read([]), read([]), now, open, policy);
  const delayed = run();
  assert.equal(delayed.side, 'BUY');
  assert.equal(delayed.limit_price, 1.02);
  assert.equal(run({...put, quote_type: 'REALTIME', limit_price: 1.04}).limit_price, 1.04);
  assert.throws(() => run(put, true, 'live_only'), /usable option quotes/);
  assert.throws(() => run({...put, ask: 1.2}), /spread/);
  assert.throws(() => run({...put, limit_price: 1.04}), /conservative limit/);
  assert.throws(() => run({...put, quote_time: '2026-11-02T14:00:00Z'}), /stale/);
  assert.throws(() => run(put, false), /regular session/);
  for (const quote_type of ['FROZEN', 'FROZEN_DELAYED', 'DELAYED_FROZEN', undefined]) {
    assert.throws(() => run({...put, quote_type}), /usable option quotes/);
  }
});
check('lifecycle projection hashes only the raw read and drops quantities', () => {
  assert.equal(P.positionSha256(''),
    createHash('sha256').update('').digest('hex'));
  for (const raw of [
    { positions: [{ conid: 111, position: -2 }, { conid: 222, position: 0 }] },
    { positions: [{ conid: 111, quantity: 3, symbol: 'Å' }] },
    { positions: [] },
    { positions: Array.from({ length: 20 }, (_, i) => ({ conid: i + 1, position: i })) },
  ]) {
    const text = JSON.stringify(raw);
    const expected = createHash('sha256').update(text).digest('hex');
    assert.equal(P.positionSha256(text), expected);
    const row = P.buildPositionPresence({
      contractId: 111, rawResponse: raw, observedAt: '2026-10-30T12:00:00Z',
    });
    assert.equal(row.tool, 'get_account_positions');
    assert.deepEqual(Object.keys(row.result).sort(),
      ['contract_id', 'observed_at', 'presence', 'raw_sha256']);
    assert.equal(row.result.raw_sha256, expected);
    assert.equal(row.result.presence, raw.positions.some(p => p.conid === 111 && p.position !== 0 && p.quantity !== 0)
      ? 'present' : 'absent');
    const formatted = JSON.stringify(raw, null, 2);
    assert.equal(P.buildPositionPresence({
      contractId: '111@SMART', rawResponse: formatted,
      observedAt: '2026-10-30T12:00:00Z',
    }).result.raw_sha256, createHash('sha256').update(formatted).digest('hex'));
  }
  assert.throws(() => P.buildPositionPresence({
    contractId: 111, rawResponse: { positions: [{ conid: 111 }] },
    observedAt: '2026-10-30T12:00:00Z',
  }), /missing quantity/);
  assert.throws(() => P.buildPositionPresence({
    contractId: 'invalid', rawResponse: [], observedAt: '2026-10-30T12:00:00Z',
  }), /contractId/);
  for (const observed_at of [undefined, 'invalid', '2026-10-30T12:00:00']) {
    assert.throws(() => P.buildPositionPresence({
      contractId: 111, read: {result: [], observed_at},
    }), /read\.observed_at/);
  }
});

check('helper source constraints', () => {
  // 9100 since #946 (the weight_pct 0-100 bound); the brief that embeds
  // these helpers keeps its own 25,000-byte cap.
  assert.ok(Buffer.byteLength(source) < 9100, `source is ${Buffer.byteLength(source)} bytes`);
  assert.ok(Buffer.byteLength(readFileSync(join(repo, 'prompts', 'host-task.md'))) <= 25000, 'brief exceeds the shared 25 KB cap');
  for (const banned of ['TextEncoder', 'TextDecoder', 'structuredClone', 'Buffer', 'crypto', 'fetch', 'require', 'import']) {
    assert.ok(!source.includes(banned), `uses ${banned}`);
  }
});

const schedule = JSON.parse(readFileSync(join(repo, 'runs', 'SCHEDULE.json'), 'utf8'));
const feedback = {
  schedule_contract: {
    task_id: schedule.task_id, timezone: schedule.timezone, anchor_at: schedule.anchor_at,
    cadence_minutes: schedule.cadence_minutes, grace_minutes: schedule.grace_minutes,
  },
  next_candidate_template: {
    schedule_context: {
      schema_version: 2, task_id: schedule.task_id, platform_run_id: null,
      platform_run_id_status: 'unavailable', expected_slot: '<FILL: expected slot>',
      started_at: '<FILL: start>', source_observed_at: '<FILL: observed>',
      trigger: '<FILL: trigger>', intervention: '<FILL: intervention>',
    },
  },
};

function rebuild(original, cycleId) {
  const rows = original.evidence_calls;
  const one = (producer) => {
    const found = rows.filter((w) => w.producer === producer);
    assert.equal(found.length, 1, `${producer} rows`);
    return found[0].call;
  };
  const portfolio = one('portfolio');
  const orders = one('account_orders');
  const trades = one('account_trades');
  const saved = one('saved_instructions');
  const callOf = (c) => ({ action: c.call.action, arguments: c.call.arguments,
    read: {observed_at: c.provenance.observed_at} });
  const accountEvidence = H.buildAccountEvidence({
    cycleId,
    observedAt: portfolio.provenance.observed_at,
    portfolio: {
      positionCount: portfolio.result.position_count,
      cashPct: portfolio.result.cash_pct,
      positions: clone(portfolio.result.positions),
    },
    orders: clone(orders.result.orders),
    trades: clone(trades.result.trades),
    savedInstructionsResult: clone(saved.result),
    calls: {
      portfolio: callOf(portfolio), orders: callOf(orders),
      trades: callOf(trades), savedInstructions: callOf(saved),
    },
  });
  const sessions = original.market_sessions;
  const marketSessions = H.buildMarketSessions({
    cycleId,
    observedAt: sessions.observed_at,
    markets: sessions.markets.map((m) => ({
      region: m.region, venue: m.venue, timezone: m.timezone, isOpen: m.is_open,
      status: m.status, nextOpen: m.next_open, nextClose: m.next_close,
      evidence: rows.filter((w) => w.producer === 'market_sessions' && w.market_region === m.region).map(({ call: c }) => {
        const url = c.provenance.source_refs.find((r) => r.kind === 'url');
        return {
          tool: c.tool, action: c.call.action, arguments: c.call.arguments, result: c.result,
          read: {observed_at: c.provenance.observed_at},
          captureOrigin: c.provenance.capture.capture_origin,
          ...(url ? { sourceUrl: url.value, title: c.provenance.web_sources[0].title } : {}),
        };
      }),
    })),
  });
  const ctx = original.schedule_context;
  const scheduleContext = H.copyScheduleContext(feedback, {
    started_at: ctx.started_at, source_observed_at: ctx.source_observed_at,
    trigger: ctx.trigger, intervention: ctx.intervention,
  });
  assert.equal(Date.parse(scheduleContext.expected_slot), Date.parse(ctx.expected_slot), 'expected_slot derivation');

  const candidate = clone(original);
  delete candidate.evidence_calls;
  delete candidate.market_sessions;
  delete candidate.schedule_context;
  // Host habit the helper must undo: raw-value snapshot fields.
  candidate.snapshot = { ...(candidate.snapshot || {}), net_liquidation_value: 1, cash: 1, positions: [] };
  H.assembleStrictCore(candidate, { accountEvidence, marketSessions, scheduleContext });

  for (const [producer, before] of [['portfolio', portfolio], ['account_orders', orders], ['account_trades', trades], ['saved_instructions', saved]]) {
    const after = candidate.evidence_calls.find((w) => w.producer === producer).call;
    assert.deepEqual(sorted(after.result), sorted(before.result), `${producer} result`);
    const captureOrigin = after.provenance.capture.capture_origin;
    assert.equal(after.provenance.result_origin
      ?? (captureOrigin === 'direct_connector_response' ? 'connector_response' : captureOrigin),
    before.provenance.result_origin, `${producer} result_origin`);
    assert.equal(after.provenance.capture.capture_origin, before.provenance.capture.capture_origin, `${producer} capture_origin`);
  }
  for (const market of candidate.market_sessions.markets) {
    assert.equal('evidence' in market, false, 'clock result lives in its captured call');
    for (const id of market.evidence_tool_call_ids) {
      const row = candidate.evidence_calls.find((w) => w.call.tool_call_id === id);
      assert.equal(row.market_region, market.region, `link ${market.region}`);
      if (row.call.provenance.web_sources.length) {
        assert.deepEqual(row.call.provenance.source_refs, [], 'Mac derives the web URL ref');
      }
    }
  }
  assert.equal(candidate.market_sessions.overlap, sessions.overlap, 'overlap');
  assert.equal(candidate.snapshot.net_liquidation_value, undefined, 'snapshot NLV stripped');
  assert.ok(STRICT.every((p) => candidate.evidence_calls.some((w) => w.producer === p)), 'all strict producers present');
  return candidate;
}

for (const cycle of ACCEPTED) {
  const dir = join(repo, 'host_staging', 'accepted_sources');
  const name = readdirSync(dir).find((f) => f.startsWith(`${cycle}.semantic-`) && f.endsWith('.json') && !f.endsWith('.build.json'));
  check(`${cycle} rebuild`, () => {
    assert.ok(name, 'accepted source missing');
    const suffix = cycle.split('-').slice(2).join('-');
    const stamp = cycle.split('-')[1];
    // Rename the cycle consistently (suffix -> suffix+"h", timestamp kept) so
    // the practice run never collides with the already-persisted cycle.
    const renamed = JSON.parse(
      readFileSync(join(dir, name), 'utf8').split(`${stamp}-${suffix}`).join(`${stamp}-${suffix}h`),
    );
    const newCycle = `cycle-${stamp}-${suffix}h`;
    assert.equal(renamed.cycle_id, newCycle);
    const candidate = rebuild(renamed, newCycle);
    if (!outDir) return;
    mkdirSync(outDir, { recursive: true });
    const file = join(outDir, `${newCycle}.semantic.json`);
    writeFileSync(file, `${JSON.stringify(candidate, null, 1)}\n`);
    if (!validator) return;
    const added = spawnSync('git', ['log', '--diff-filter=A', '--format=%ct', '--', join(dir, name)], { cwd: repo, encoding: 'utf8' });
    const cutoff = new Date(Number(added.stdout.trim().split('\n').pop()) * 1000).toISOString().replace('.000Z', '+00:00');
    const run = spawnSync(python, [validator, repo, file, cutoff], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
    const result = JSON.parse(run.stdout);
    const integrity = (result.integrity_failures || []).filter((f) => !/^causal:dangling.*missing caused_by cycle-receipt:/.test(f));
    console.log(`  validator cutoff=${cutoff} outcome=${result.outcome} stage=${result.stage} status=${result.status} `
      + `decision_status=${result.decision_status} warnings=${(result.warnings || []).length} `
      + `quarantined=${(result.quarantined || []).length} integrity_other=${integrity.length} `
      + `integrity_harness=${(result.integrity_failures || []).length - integrity.length} errors=${JSON.stringify(result.errors || [])}`);
    assert.equal(result.outcome, 'accepted_complete');
    assert.deepEqual(integrity, []);
  });
}

const base = {
  cycleId: 'cycle-20261014T065736Z-neg', observedAt: '2026-10-14T07:03:11Z',
  portfolio: { positionCount: 30, cashPct: 1, positions: [{ symbol: 'X', asset_class: 'STK', side: 'long', weight_pct: 1 }] },
  orders: [], trades: [], savedInstructionsResult: { instructions: [] },
  calls: { portfolio: { action: 'get_portfolio' }, orders: { action: 'get_account_orders' }, trades: { action: 'get_account_trades' }, savedInstructions: { action: 'get_order_instructions' } },
};
for (const call of Object.values(base.calls)) call.read = {observed_at: base.observedAt};
const throwsWith = (label, mutate, pattern) => check(`negative: ${label}`, () => {
  const input = clone(base);
  mutate(input);
  assert.throws(() => H.buildAccountEvidence(input), pattern);
});
check('negative baseline builds', () => assert.equal(H.buildAccountEvidence(clone(base)).length, 4));
// #946 (qqkvreview1): a market value in weight_pct; the percent bounds are inclusive.
throwsWith('weight_pct above 100 is a market value',
  input => { input.portfolio.positions[0].weight_pct = 2157000; }, /0-100% of NLV/);
for (const weight of [0, 0.37, 100]) check(`weight_pct ${weight} builds`, () => {
  const input = clone(base);
  input.portfolio.positions[0].weight_pct = weight;
  assert.equal(H.buildAccountEvidence(input).length, 4);
});
check('orders and trades keep their contract identity (conid)', () => {
  // L22 (desk round 3): a combo order carries the instruction's exact
  // contract_id_ex, each leg fill its leg conid; a null conid is dropped.
  const combo = '0;;;536354950@EUREX/1,938803586@EUREX/-1';
  const input = clone(base);
  input.orders = [
    { order_id: 9001, symbol: 'QWK', side: 'BUY', order_type: 'LIMIT', status: 'NEW', quantity: 1, conid: combo },
    { order_id: 9002, symbol: 'QKVQ', side: 'SELL', order_type: 'LIMIT', status: 'NEW', quantity: 1, conid: null },
  ];
  input.trades = [
    { trade_id: 7001, symbol: 'QWK', side: 'BUY', quantity: 1, trade_time: '2026-10-28T09:01:00Z', conid: 536354950 },
    { trade_id: 7002, symbol: 'QWK', side: 'SELL', quantity: 1, trade_time: '2026-10-28T09:01:00Z', conid: 938803586 },
  ];
  const rows = H.buildAccountEvidence(input);
  const result = (producer) => rows.find((r) => r.producer === producer).call.result;
  assert.deepEqual(result('account_orders').orders, [
    { order_id: '9001', symbol: 'QWK', side: 'BUY', order_type: 'LIMIT', status: 'NEW', quantity: 1, conid: combo },
    { order_id: '9002', symbol: 'QKVQ', side: 'SELL', order_type: 'LIMIT', status: 'NEW', quantity: 1 },
  ]);
  assert.deepEqual(result('account_trades').trades.map((t) => t.conid), [536354950, 938803586]);
});
throwsWith('order row with a description instead of a conid', (i) => {
  i.orders = [{ order_id: '1', symbol: 'QWK', side: 'BUY', order_type: 'LIMIT', status: 'NEW', quantity: 1, primary_description: 'Buy 1 QWK Dec18 48/Jun27 47 Diagonal' }];
}, /bad key primary_description/);
throwsWith('position row with market_value', (i) => { i.portfolio.positions[0].market_value = 10; }, /bad key market_value/);
throwsWith('more than 25 positions', (i) => {
  i.portfolio.positions = Array.from({ length: 26 }, (_, n) => ({ symbol: `S${n}`, asset_class: 'STK', side: 'long', weight_pct: 0.1 }));
}, /max 25/);
throwsWith('missing positionCount', (i) => { delete i.portfolio.positionCount; }, /positionCount/);
check("IBKR's uppercase sides and statuses are normalized, not refused", () => {
  // cycle-20261028T205523Z-syn17 (PR #716): positions came back
  // LONG/SHORT, the helper threw, and the host hand-wrote evidence rows.
  const input = clone(base);
  input.portfolio.positions = [
    { symbol: 'X', asset_class: 'STK', side: 'LONG', weight_pct: 1 },
    { symbol: 'Y', asset_class: 'OPT', side: ' Short ', weight_pct: 0.5 },
  ];
  input.orders = [{ order_id: 1, symbol: 'X', side: 'Buy', order_type: 'LMT', status: 'Submitted', quantity: 1 }];
  input.trades = [{ trade_id: 2, symbol: 'Y', side: 'sell', quantity: 1, trade_time: '2026-10-14T07:00:00Z' }];
  const rows = H.buildAccountEvidence(input);
  const result = (producer) => rows.find((r) => r.producer === producer).call.result;
  assert.deepEqual(result('portfolio').positions.map((p) => p.side), ['long', 'short']);
  assert.equal(result('account_orders').orders[0].side, 'BUY');
  assert.equal(result('account_trades').trades[0].side, 'SELL');
  const candidate = { decision: { status: 'WAIT' } };
  H.assembleStrictCore(candidate, {
    accountEvidence: rows, marketSessions: { market_sessions: {}, evidence_calls: [] }, scheduleContext: {},
  });
  assert.equal(candidate.decision.status, 'wait');
});
throwsWith('position side that is no side', (i) => { i.portfolio.positions[0].side = 'flat'; }, /side: long\|short/);
check('negative: invalid decision status', () => {
  const parts = {
    accountEvidence: H.buildAccountEvidence(clone(base)),
    marketSessions: { market_sessions: {}, evidence_calls: [] },
    scheduleContext: {},
  };
  assert.throws(() => H.assembleStrictCore({ decision: { status: 'hold' } }, parts), /decision.status/);
});
check('negative: unfilled schedule_context', () => assert.throws(() => H.copyScheduleContext(feedback, {}), /started_at/));
const scheduleFill = {
  started_at: '2026-10-30T14:57:00Z', source_observed_at: '2026-10-30T15:00:00Z',
  trigger: 'scheduled', intervention: 'none',
};
check('schedule: anchor_at derives the 14:57Z slot without mutating FEEDBACK', () => {
  const before = clone(feedback);
  assert.equal(H.copyScheduleContext(feedback, scheduleFill).expected_slot, '2026-10-30T14:57:00.000Z');
  assert.deepEqual(feedback, before);
  assert.equal(H.copyScheduleContext(feedback, {...scheduleFill, started_at: '2026-10-30T15:57:00+01:00'}).expected_slot, '2026-10-30T14:57:00.000Z');
});
check('schedule: every invalid contract field is named, not hidden by Invalid time value', () => {
  for (const [field, values] of Object.entries({
    anchor_at: [undefined, '2026-10-30T14:57:00', 'invalid'],
    cadence_minutes: [undefined, 0, -1, '60', 1.5],
    grace_minutes: [undefined, 0, -1, '30'],
  })) {
    for (const value of values) {
      const fb = clone(feedback);
      fb.schedule_contract[field] = value;
      assert.throws(() => H.copyScheduleContext(fb, scheduleFill), new RegExp(`schedule_contract\\.${field}:`));
    }
  }
  const wrongName = clone(feedback);
  wrongName.schedule_contract.anchor_utc = wrongName.schedule_contract.anchor_at;
  delete wrongName.schedule_contract.anchor_at;
  assert.throws(() => H.copyScheduleContext(wrongName, scheduleFill), /schedule_contract\.anchor_at:/);
  assert.throws(() => H.copyScheduleContext({next_candidate_template: feedback.next_candidate_template}, scheduleFill), /FEEDBACK\.schedule_contract:/);
  assert.throws(() => H.copyScheduleContext({schedule_contract: feedback.schedule_contract}, scheduleFill), /FEEDBACK\.next_candidate_template\.schedule_context:/);
});
check('schedule: each bad timestamp names its exact field', () => {
  for (const field of ['started_at', 'source_observed_at', 'expected_slot']) {
    for (const value of ['invalid', '2026-10-30T14:57:00']) {
      assert.throws(() => H.copyScheduleContext(feedback, {...scheduleFill, [field]: value}),
        new RegExp(`schedule_context[. ]${field}|schedule_context needs ${field}`));
    }
  }
  assert.throws(() => H.copyScheduleContext(feedback, {...scheduleFill, expected_slot: '2026-10-30T13:57:00Z'}),
    /schedule_context\.expected_slot: differs/);
});
check('schedule: grace boundary and pre-anchor start match the Mac rule', () => {
  for (const [started_at, expected] of [
    ['2026-10-30T14:26:59Z', '2026-10-30T13:57:00.000Z'],
    ['2026-10-30T14:27:00Z', '2026-10-30T14:57:00.000Z'],
    ['2026-09-20T12:27:00Z', '2026-09-20T12:57:00.000Z'],
  ]) {
    assert.equal(H.copyScheduleContext(feedback, {...scheduleFill, started_at}).expected_slot, expected);
  }
  assert.throws(() => H.copyScheduleContext(feedback, {...scheduleFill, started_at: '2026-09-20T12:26:59Z'}),
    /schedule_context\.started_at: before anchor_at/);
});
throwsWith('trade timestamp names trade_time', (i) => {
  i.trades = [{trade_id: 1, symbol: 'XYZ', side: 'BUY', quantity: 1, trade_time: 'invalid'}];
}, /trades0\.trade_time: ISO/);
check('timestamps: the Unix epoch is valid, not a missing time', () => {
  const input = clone(base);
  for (const call of Object.values(input.calls)) call.read.observed_at = '1970-01-01T00:00:00Z';
  const rows = H.buildAccountEvidence(input);
  assert.equal(rows[0].call.provenance.observed_at, '1970-01-01T00:00:00Z');
});
check('market sessions: nextOpen and nextClose errors name the field and region', () => {
  const market = {
    region: 'EU', venue: 'X', timezone: 'Europe/Prague', isOpen: false, status: 'closed',
    nextOpen: '2026-10-31T09:00:00Z', nextClose: '2026-10-31T16:00:00Z',
    evidence: [{tool: 'web.search', action: 'search', result: 'Synthetic closed session',
      captureOrigin: 'host_summary', sourceUrl: 'https://example.test/session',
      read: {observed_at: base.observedAt}}],
  };
  for (const field of ['nextOpen', 'nextClose']) {
    for (const value of ['invalid', '2026-10-13T09:00:00Z']) {
      assert.throws(() => H.buildMarketSessions({
        cycleId: base.cycleId, observedAt: base.observedAt,
        markets: [{...market, [field]: value}],
      }), new RegExp(`EU ${field}:`));
    }
  }
});
let clock = '2026-10-30T21:56:47Z';
class ReadClock extends Date {
  constructor(...args) { super(...(args.length ? args : [clock])); }
}
const timed = helpers(ReadClock);
let finishRead;
const pendingRead = timed.captureRead(() => new Promise((resolve) => { finishRead = resolve; }));
clock = '2026-10-30T22:08:56Z';
clock = '2026-10-30T22:13:46Z';
const syntheticResult = {source: 'synthetic read'};
finishRead(syntheticResult);
const captured = await pendingRead;
check('read capture: stamps completion after NEXT_RUN, never invocation or cycle start', () => {
  assert.equal(captured.result, syntheticResult);
  assert.equal(captured.observed_at, '2026-10-30T22:13:46.000Z');
});
let failedRead;
try {
  await timed.captureRead(async () => { throw Error('synthetic read unavailable'); });
} catch (error) {
  failedRead = error;
}
check('read capture: a failed read propagates, with no fabricated capture', () => {
  assert.equal(failedRead.message, 'synthetic read unavailable');
});
const timedInput = clone(base);
timedInput.cycleId = 'cycle-20261030T215647Z-readclock';
timedInput.observedAt = '2026-10-30T21:56:47Z';
const accountTimes = ['22:13:46', '22:13:47', '22:13:48', '22:13:49'];
for (const [i, call] of Object.values(timedInput.calls).entries()) {
  clock = `2026-10-30T${accountTimes[i]}Z`;
  call.read = await timed.captureRead(async () => ({source: 'synthetic account read'}));
}
const timedAccount = timed.buildAccountEvidence(timedInput);
const timedMarkets = [];
for (const [i, region] of ['EU', 'US'].entries()) {
  clock = `2026-10-30T22:13:${50 + i}Z`;
  const read = await timed.captureRead(async () => 'Synthetic closed session');
  timedMarkets.push({
    region, venue: 'X', timezone: 'UTC', status: 'closed', isOpen: false,
    nextOpen: '2026-11-02T09:00:00Z', nextClose: '2026-11-02T16:00:00Z',
    evidence: [{tool: 'web.search', action: 'search', result: read.result, read,
      captureOrigin: 'host_summary', sourceUrl: `https://example.test/${region}`}],
  });
}
clock = '2026-10-30T22:20:00Z';
const timedSessions = timed.buildMarketSessions({
  cycleId: timedInput.cycleId, observedAt: timedInput.observedAt, markets: timedMarkets,
});
check('read capture: evidence keeps each read time and assembly derives honest cycle clocks', () => {
  assert.deepEqual(timedAccount.map((row) => row.call.provenance.observed_at),
    accountTimes.map((time) => `2026-10-30T${time}.000Z`));
  assert.deepEqual(timedSessions.evidence_calls.map((row) => row.call.provenance.observed_at),
    ['2026-10-30T22:13:50.000Z', '2026-10-30T22:13:51.000Z']);
  const started = '2026-10-30T21:56:47Z';
  const scheduleContext = H.copyScheduleContext(feedback, {...scheduleFill,
    started_at: started, source_observed_at: started});
  const candidate = {as_of: started, snapshot: {as_of: started}, decision: {status: 'WAIT'}};
  timed.assembleStrictCore(candidate, {
    accountEvidence: timedAccount, marketSessions: timedSessions, scheduleContext,
  });
  assert.equal(candidate.as_of, '2026-10-30T22:13:51.000Z');
  assert.equal(candidate.snapshot.as_of, candidate.as_of);
  assert.equal(candidate.market_sessions.observed_at, candidate.as_of);
  assert.equal(candidate.schedule_context.started_at, started);
  assert.equal(candidate.schedule_context.source_observed_at, '2026-10-30T22:13:46.000Z');
  assert.equal(scheduleContext.source_observed_at, started);
  assert.ok(!JSON.stringify(candidate).includes('synthetic account read'));
});
check('read capture: legacy shared observedAt cannot replace missing per-read provenance', () => {
  const input = clone(base);
  delete input.calls.orders.read;
  assert.throws(() => timed.buildAccountEvidence(input), /orders\.read\.observed_at/);
  const markets = clone(timedMarkets);
  delete markets[0].evidence[0].read;
  assert.throws(() => timed.buildMarketSessions({
    cycleId: timedInput.cycleId, observedAt: timedInput.observedAt, markets,
  }), /EU read\.observed_at/);
});
clock = '2026-10-30T22:30:00Z';
const positionRead = await timed.captureRead(async () => ({positions: [{conid: 111, qty: 1}]}));
check('lifecycle projection takes the matching read time, not a legacy cycle-start value', () => {
  const row = P.buildPositionPresence({
    contractId: 111, read: positionRead, observedAt: '2026-10-30T21:56:47Z',
  });
  assert.equal(row.result.observed_at, '2026-10-30T22:30:00.000Z');
  assert.equal(row.result.presence, 'present');
  assert.deepEqual(Object.keys(row.result).sort(),
    ['contract_id', 'observed_at', 'presence', 'raw_sha256']);
});

const taskPrompt = readFileSync(join(repo, 'prompts', 'host-task.md'), 'utf8');
const rollSource = taskPrompt.split('function rollCheck(')[1]?.split('\n\nROLL FORMAT')[0];
assert.ok(rollSource, 'rollCheck missing from host task');
const rollCheckRaw = new Function(`return function rollCheck(${rollSource}`)();
// Earlier cases pass this run's account orders as an empty read.
const rollCheck = (btc, sto, saved, now, replacing = [], policy = 'live_only', orders = [], comparison = false) =>
  rollCheckRaw(btc, sto, saved, now, replacing, policy, orders, comparison);
const rollNow = Date.parse('2026-10-26T14:30:00Z');
const closeLeg = {
  symbol: 'XYZ', contract_id_ex: '536354951@EUREX', right: 'P',
  strike: 50, expiry: '2026-12-18', quantity: 1, action: 'BUY',
  order_type: 'LMT', limit_price: 6, quote_type: 'REALTIME',
  quote_time: '2026-10-26T14:29:00Z',
};
const openLeg = {
  ...closeLeg, contract_id_ex: '938803587@EUREX', strike: 49,
  expiry: '2027-06-18', action: 'SELL', limit_price: 7,
};
check('roll: unrelated contract ID containing strike digits is not duplicate', () => {
  const saved = [{symbol: 'XYZ', contract_id_ex: '536354950@EUREX', id: '100'}];
  assert.equal(rollCheck(closeLeg, openLeg, saved, rollNow).net_per_share, 1);
});
check('roll: exact contract identity blocks both legs, including exchange aliases', () => {
  for (const saved of [
    [{contract_id_ex: closeLeg.contract_id_ex}],
    [{contract_id: 536354951}],
    [{conid: 938803587}],
    {instructions: [{contract_id_ex: '536354951@SMART'}]},
  ]) {
    assert.throws(() => rollCheck(closeLeg, openLeg, saved, rollNow), /already exists/);
  }
});
check('roll: a saved combo blocks a roll on any of its legs', () => {
  for (const contract of [
    '0;;;536354951@EUREX/1,938803586@EUREX/-1',
    '0;;;111111111/1,938803587/-1',
  ]) {
    assert.throws(
      () => rollCheck(closeLeg, openLeg, [{symbol: 'XYZ', contract_id_ex: contract}], rollNow),
      /already exists/);
  }
  assert.equal(rollCheck(closeLeg, openLeg,
    [{symbol: 'XYZ', contract_id_ex: '0;;;536354950@EUREX/1,938803586@EUREX/-1'}],
    rollNow).net_per_share, 1);
  assert.throws(() => rollCheck(closeLeg, openLeg,
    [{symbol: 'XYZ', contract_id_ex: '0;;;garbage'}], rollNow), /unresolved/);
});
check('roll: legs being replaced are skipped, other duplicates still block', () => {
  const saved = [
    {id: '100', symbol: 'XYZ', contract_id_ex: '536354951@EUREX'},
    {id: '101', symbol: 'XYZ', contract_id_ex: '938803587@EUREX'},
  ];
  assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, saved, rollNow), /already exists/);
  assert.equal(rollCheck({...closeLeg}, {...openLeg}, saved, rollNow, ['100', 101]).net_per_share, 1);
  assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, saved, rollNow, ['100']), /already exists/);
});
check('roll: BUY_TO_CLOSE/SELL_TO_OPEN and LIMIT spellings are accepted', () => {
  const out = rollCheck(
    {...closeLeg, action: 'BUY_TO_CLOSE', order_type: 'LIMIT'},
    {...openLeg, action: 'SELL_TO_OPEN', order_type: 'LIMIT'}, [], rollNow);
  assert.equal(out.net_per_share, 1);
});
check('roll: returns one combo request with the credit as a negative limit', () => {
  assert.deepEqual(rollCheck(closeLeg, openLeg, [], rollNow).combo, {
    contract_id_ex: '0;;;536354951@EUREX/1,938803587@EUREX/-1',
    side: 'BUY', quantity: 1, limit_price: -1,
  });
});
check('roll: missing or malformed evidence is not a verified empty listing', () => {
  for (const saved of [undefined, {}, [null], [{symbol: 'XYZ'}]]) {
    assert.throws(() => rollCheck(closeLeg, openLeg, saved, rollNow));
  }
});
check('roll: quote times, debit and quantity guards remain fail-closed', () => {
  for (const changes of [
    {quote_time: 'invalid'}, {quote_time: '2026-10-26T14:31:00Z'},
    {quote_time: '2026-10-26T14:00:00Z'}, {quote_type: 'FROZEN'},
    {limit_price: 5}, {limit_price: Infinity}, {quantity: 2},
    {strike: 51}, {expiry: '2026-11-01'}, {contract_id_ex: ''},
  ]) {
    assert.throws(() => rollCheck(closeLeg, {...openLeg, ...changes}, [], rollNow));
  }
});
check('roll: a zero net passes; its 2026-10-30 start (round 7, L44) is past for every roll run', () => {
  const even = {...openLeg, limit_price: closeLeg.limit_price};
  assert.equal(rollCheck({...closeLeg}, {...even}, [], rollNow).net_per_share, 0);
  const later = Date.parse('2026-10-30T14:30:00Z');
  const fresh = {quote_time: '2026-10-30T14:25:00Z'};
  assert.equal(rollCheck({...closeLeg, ...fresh}, {...even, ...fresh}, [], later).net_per_share, 0);
});
check('roll: strike preference relaxes only after eligibility and activation, never net debit', () => {
  const now = Date.parse('2026-11-05T14:30:00Z');
  const fresh = {quote_time: '2026-11-05T14:25:00Z'};
  const close = {...closeLeg, ...fresh};
  const open = {...openLeg, ...fresh, strike: 51};
  assert.throws(() => rollCheck(close, open, [], now), /strike not improved/);
  assert.equal(rollCheck(close, open, [], now, [], 'live_only', [], true).net_per_share, 1);
  assert.throws(() => rollCheck(close, {...open, limit_price: 5}, [], now, [], 'live_only', [], true), /net debit/);
  assert.throws(() => rollCheck(closeLeg, {...openLeg, strike: 51}, [], rollNow, [], 'live_only', [], true), /strike not improved/);
});
check('roll: DELAYED quotes pass only under the delayed_ok_with_check policy', () => {
  const close = {...closeLeg, quote_type: 'DELAYED'};
  const open = {...openLeg, quote_type: 'DELAYED'};
  assert.throws(() => rollCheck({...close}, {...open}, [], rollNow), /not live/);
  assert.throws(() => rollCheck({...close}, {...open}, [], rollNow, [], 'live_only'), /not live/);
  const out = rollCheck({...close}, {...open}, [], rollNow, [], 'delayed_ok_with_check');
  assert.equal(out.net_per_share, 1);
  assert.equal(out.priced_from_delayed, true);
  assert.equal(rollCheck(closeLeg, openLeg, [], rollNow, [], 'delayed_ok_with_check').priced_from_delayed, false);
  assert.throws(() => rollCheck({...close, quote_type: 'FROZEN'}, {...open}, [], rollNow, [],
    'delayed_ok_with_check'), /not live/);
  assert.throws(() => rollCheck({...close}, {...open, limit_price: 5}, [], rollNow, [],
    'delayed_ok_with_check'), /net debit/);
});
check('roll: automatic policy uses both current option legs, never a past tier', () => {
  const run = (close, open) => rollCheckRaw(
    {...close}, {...open}, [], rollNow, [], 'auto_from_reads', []);
  assert.equal(run(closeLeg, openLeg).quote_policy, 'live_only');
  for (const [close, open] of [
    [{...closeLeg, quote_type: 'DELAYED'}, openLeg],
    [closeLeg, {...openLeg, quote_type: 'DELAYED'}],
  ]) {
    const result = run(close, open);
    assert.equal(result.quote_policy, 'delayed_ok_with_check');
    assert.equal(result.priced_from_delayed, true);
    assert.ok(result.combo.limit_price <= 0);
  }
  assert.equal(run(closeLeg, openLeg).priced_from_delayed, false);
  for (const quote_type of ['FROZEN', 'FROZEN_DELAYED', 'DELAYED_FROZEN', undefined]) {
    assert.throws(() => run(closeLeg, {...openLeg, quote_type}), /not live/);
  }
});

check('Monday delayed roll: captured bid/ask time passes, old trade time does not', () => {
  const now = Date.parse('2026-11-02T15:00:00Z');
  const observed = '2026-11-02T14:59:00Z';
  const quote = {bid: 9.8, ask: 10.2, status: 'DELAYED',
    last_trade_time: '2026-11-02T14:43:00Z'};
  const newQuote = {...quote, bid: 10.8, ask: 11.2};
  const legs = [
    {...closeLeg, limit_price: quote.ask},
    {...openLeg, limit_price: newQuote.bid},
  ].map(l => ({...l, quote_type: quote.status, quote_time: observed}));
  const out = rollCheck(...legs, [], now, [], 'delayed_ok_with_check', []);
  assert.equal(out.priced_from_delayed, true);
  assert.equal(out.net_per_share, 0.6);
  assert.throws(() => rollCheck(...legs, [], now), /not live/);
  assert.throws(() => rollCheck({...legs[0], quote_time: quote.last_trade_time},
    legs[1], [], now, [], 'delayed_ok_with_check', []), /older than 15 minutes/);
  assert.throws(() => rollCheck(legs[0], {...legs[1], limit_price: quote.ask - 0.1},
    [], now, [], 'delayed_ok_with_check', []), /net debit/);
});

check('roll: this run\'s account orders are required', () => {
  for (const orders of [undefined, null, {}, 'none']) {
    assert.throws(() => rollCheckRaw({...closeLeg}, {...openLeg}, [], rollNow, [], 'live_only', orders),
      /account orders must be this run's read/);
  }
  assert.equal(rollCheckRaw({...closeLeg}, {...openLeg}, [], rollNow, [], 'live_only',
    {orders: []}).net_per_share, 1);
});
check('roll: a working or filled order on the underlying blocks a second roll', () => {
  // Desk validation round 3, L24: once 102 was transmitted the saved list was
  // empty and rollCheck returned 102's combo again.
  const working = {order_id: '1', symbol: 'XYZ', side: 'BUY', order_type: 'LIMIT', quantity: 1};
  for (const status of ['NEW', 'PENDING_NEW', 'PreSubmitted', 'Submitted', 'PARTIALLY_FILLED', '']) {
    assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [], 'live_only',
      [{...working, status}]), /an order for this contract is already working/);
  }
  assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [], 'live_only',
    [{...working, status: 'FILLED'}]), /an order for this contract already filled/);
  assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [], 'live_only',
    [{...working, symbol: 'OTHER', status: 'NEW', conid: 938803587}]), /already working/);
  assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [], 'live_only',
    [{order_id: '2', side: 'BUY', status: 'NEW'}]), /account order contract identity unresolved/);
});
check('roll: ended orders, other names and sells do not block', () => {
  const row = {order_id: '1', symbol: 'XYZ', side: 'BUY', order_type: 'LIMIT', quantity: 1};
  const orders = [
    ...['CANCELLED', 'Canceled', 'API_CANCELLED', 'EXPIRED', 'REJECTED', 'REPLACED'].map(
      (status) => ({...row, status})),
    {...row, symbol: 'ABC', status: 'NEW'},
    {...row, side: 'SELL', status: 'NEW'},
  ];
  assert.equal(rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [], 'live_only', orders)
    .net_per_share, 1);
});

check('roll: a verified disjoint BUY on the same name never blocks another contract', () => {
  for (const status of ['NEW', 'FILLED']) {
    const order = {order_id: '1', symbol: 'XYZ', side: 'BUY', status,
      conid: '111111111'};
    assert.equal(rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [],
      'live_only', [order]).net_per_share, 1);
    assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [],
      'live_only', [{...order, conid: closeLeg.contract_id_ex}]), /already/);
    const {conid, ...unknownContract} = order;
    assert.throws(() => rollCheck({...closeLeg}, {...openLeg}, [], rollNow, [],
      'live_only', [unknownContract]), /already/);
  }
});

check('saved instructions: a redacted count is refused before staging', () => {
  const base = {
    cycleId: 'cycle-20261026T225442Z-x', observedAt: '2026-10-26T22:55:00Z',
    portfolio: {positionCount: 0, cashPct: 0, positions: []},
    orders: [], trades: [],
    calls: {portfolio: {action: 'a'}, orders: {action: 'a'}, trades: {action: 'a'},
            savedInstructions: {action: 'get order instructions'}},
  };
  for (const call of Object.values(base.calls)) call.read = {observed_at: base.observedAt};
  for (const savedInstructionsResult of [
    {attestation_schema_version: 1, status: 'present', instruction_count: 2, details_redacted: true},
    {status: 'present'},
  ]) {
    assert.throws(() => H.buildAccountEvidence({...base, savedInstructionsResult}), /raw listing/);
  }
});
// preflight (host-task.md STAGE CHECK step 1) checks a candidate against
// FEEDBACK next_candidate_template.preflight, the contract the Mac derives
// from admission (runtime/semantic_candidate.host_preflight; the fixture is
// pinned to it by runtime/test_host_preflight_contract.py).
const contracts = JSON.parse(readFileSync(join(repo, 'runtime', 'fixtures', 'host_preflight', 'contracts.json'), 'utf8'));
const fb = (at) => ({next_candidate_template: {preflight: contracts[at]}});
const OCT29 = fb('2026-10-29T12:00:00+00:00');
const NOV4 = fb('2026-11-04T00:00:00+00:00');
const COMPACT = fb('2026-11-04T00:00:00+00:00 compact_stage_status');
const example = JSON.parse(readFileSync(join(repo, 'schemas', 'host_semantic_v1.example.json'), 'utf8'));
const staged = (sub, pattern) => {
  const dir = join(repo, 'host_staging', sub);
  return readdirSync(dir).filter((f) => pattern.test(f) && !f.endsWith('.build.json')).sort()
    .map((f) => [f.split('.semantic-')[0], JSON.parse(readFileSync(join(dir, f), 'utf8'))]);
};
const preflightThrows = (candidate, feedback, message) => assert.throws(() => H.preflight(candidate, feedback), (error) => {
  assert.equal(error.message, `strict-core: preflight: missing or wrong ${message}`);
  return true;
});
check('preflight: the schema example passes unchanged', () => {
  const candidate = clone(example);
  assert.equal(H.preflight(candidate, OCT29), candidate);
  assert.deepEqual(candidate, example);
});
check('preflight: the two refused shapes of 2026-10-29 throw before the write', () => {
  const refused = Object.fromEntries(staged('rejected', /^cycle-20261029T(125804Z-qresults1|135256Z-bookreconcile1)\.semantic-/));
  // semantic_top_level_missing /market_scout_report and /research_agenda,
  // semantic_evidence_producer_invalid /evidence_calls/6/producer ads_snapshot.
  preflightThrows(refused['cycle-20261029T125804Z-qresults1'], OCT29,
    'top-level market_scout_report, top-level research_agenda, producer ads_snapshot');
  // semantic_stage_output_missing /stage_outputs/portfolio-risk-review.
  preflightThrows(refused['cycle-20261029T135256Z-syn18'], OCT29, 'stage output portfolio-risk-review');
});
check("preflight: 2026-10-29's accepted candidates pass", () => {
  const accepted = staged('accepted_sources', /^cycle-20261029T\d{6}Z-[^.]+\.semantic-/);
  assert.ok(accepted.length >= 12, `${accepted.length} accepted`);
  for (const [cycle, candidate] of accepted) {
    assert.doesNotThrow(() => H.preflight(candidate, OCT29), cycle);
  }
});
check('preflight: each missing key, wrong type or value is named in one error', () => {
  for (const keys of [['as_of'], ['decision'], ['as_of', 'decision']]) {
    const candidate = clone(example);
    for (const key of keys) delete candidate[key];
    preflightThrows(candidate, OCT29, keys.map((k) => `top-level ${k}`).join(', '));
  }
  const wrong = {...clone(example), as_of: '2026-09-17T16:00:00', cycle_id: '<FILL: cycle id>', decision: [],
    research: {}, source: 'IBKR run', order_submission_used: 'false', snapshot: null, semantic_input_schema_version: '1'};
  delete wrong.order_instructions;
  preflightThrows(wrong, OCT29, ['semantic_input_schema_version', 'cycle_id', 'as_of', 'source', 'order_submission_used',
    'snapshot', 'research', 'decision', 'order_instructions'].map((k) => `top-level ${k}`).join(', '));
});
check('preflight: a focused run skips the full-review keys and stage outputs', () => {
  const focused = {...clone(example), host_work: {focus: 'x', evidence: ['stage:portfolio']}};
  for (const key of contracts['2026-10-29T12:00:00+00:00'].full_review_only) delete focused[key];
  assert.equal(H.preflight(focused, OCT29), focused);
});
check('preflight: carried fields, retired agenda, compact stage_status and anchors as admission allows', () => {
  const carried = {...clone(example), unchanged_from_prior: ['research_agenda', 'market_scout_report']};
  delete carried.research_agenda;
  delete carried.market_scout_report;
  assert.equal(H.preflight(carried, OCT29), carried);
  const late = clone(example);
  delete late.research_agenda;
  delete late.market_scout_report;
  delete late.learning_stage_dispositions;
  preflightThrows(clone(late), OCT29, 'top-level market_scout_report, top-level research_agenda, top-level learning_stage_dispositions');
  assert.equal(H.preflight(late, NOV4), late);
  // The template asks for stage_status rows (slice 3 switch): they stand in
  // for stage_outputs and name the stages present.
  late.stage_status = Object.keys(late.stage_outputs).map((stage_id) => ({stage_id, status: 'completed'}));
  delete late.stage_outputs;
  assert.equal(H.preflight(late, COMPACT), late);
  preflightThrows(clone(late), NOV4, 'top-level stage_outputs');
  late.stage_status = late.stage_status.filter((row) => row.stage_id !== 'counterfactual');
  preflightThrows(late, COMPACT, 'stage output counterfactual');
  const anchored = clone(example);
  anchored.research[0].specialist_stage_id = 'host_work';
  delete anchored.research_agenda.candidates.find((c) => c.selected).selected;
  delete anchored.stage_outputs.macro_specialist;
  assert.equal(H.preflight(anchored, OCT29), anchored);
});
check('preflight: unbacked research and selection, producers and core stages are named', () => {
  const candidate = clone(example);
  delete candidate.stage_outputs.macro_specialist;
  delete candidate.stage_outputs.governance_review;
  candidate.research.push({...candidate.research[0], specialist_stage_id: 'agenda-x'});
  candidate.evidence_calls.push({...candidate.evidence_calls[0], producer: 'ads_snapshot'});
  preflightThrows(candidate, OCT29, 'producer ads_snapshot, stage output governance_review, stage output macro_specialist, stage output macro_specialist, stage output agenda-x');
});
check('preflight: a focused run cites stage:portfolio|host_work|decision or its own findings', () => {
  const focused = (evidence, findings = [{id: 'verified-finding'}]) => {
    const candidate = {...clone(example), findings, host_work: {focus: 'x', evidence}};
    for (const key of contracts['2026-10-29T12:00:00+00:00'].full_review_only) delete candidate[key];
    return candidate;
  };
  const valid = focused(['stage:portfolio', 'stage:host_work', 'stage:decision', ' finding:verified-finding ']);
  const before = clone(valid);
  assert.equal(H.preflight(valid, OCT29), valid);
  assert.deepEqual(valid, before);
  preflightThrows(focused(['stage:portfolio', 'stage:msft_ai_credit_transmission_20261016t175205z_aicredit9']), OCT29,
    'host_work.evidence stage:msft_ai_credit_transmission_20261016t175205z_aicredit9');
  preflightThrows(focused(['finding:not-current']), OCT29, 'host_work.evidence finding:not-current');
  for (const evidence of [null, [], 'stage:portfolio']) {
    preflightThrows(focused(evidence), OCT29, 'host_work.evidence');
  }
  for (const evidence of [[null], [42], [''], ['finding:undefined'], ['finding:42']]) {
    assert.throws(() => H.preflight(focused(evidence, [{}, {id: 42}]), OCT29), /host_work\.evidence/);
  }
  const notWork = {...clone(example), host_work: false};
  assert.throws(() => H.preflight(notWork, OCT29), /host_work\.evidence$/);
});
check('preflight: needs FEEDBACK and its contract', () => {
  assert.throws(() => H.preflight(clone(example)), /strict-core: preflight\(candidate,FEEDBACK\)/);
  assert.throws(() => H.preflight({}, {next_candidate_template: {}}), /read host_input\/FEEDBACK\.json/);
});
check('preflight: flattened call_id rows fail before publication', () => {
  const candidate = clone(example);
  candidate.evidence_calls = candidate.evidence_calls.map(w => ({
    producer: w.producer, call_id: 'synthetic-read', action: 'read', result: {},
  }));
  assert.throws(() => H.preflight(candidate, OCT29), /evidence_calls\[0\]: tool_call_id missing/);
});
check('preflight: supported flat tool_call_id rows still pass unchanged', () => {
  const candidate = clone(example);
  candidate.evidence_calls = candidate.evidence_calls.map(({call, ...wrapper}) => ({
    ...wrapper, ...call,
  }));
  const before = clone(candidate);
  assert.equal(H.preflight(candidate, OCT29), candidate);
  assert.deepEqual(candidate, before);
});
check('preflight: stale expected_slot and the staging receipt name the repair', () => {
  const contract = {...OCT29, ...feedback, next_candidate_template: {
    ...OCT29.next_candidate_template, ...feedback.next_candidate_template,
  }};
  const candidate = clone(example);
  candidate.schedule_context = H.copyScheduleContext(contract, scheduleFill);
  const before = clone(candidate);
  assert.equal(H.preflight(candidate, contract), candidate);
  assert.deepEqual(candidate, before);
  candidate.schedule_context.expected_slot = contract.schedule_contract.anchor_at;
  assert.throws(() => H.preflight(candidate, contract), /expected_slot: differs from derived slot/);
  delete candidate.schedule_context;
  assert.throws(() => H.preflight(candidate, contract), /schedule_context\.expected_slot/);
  assert.throws(() => H.preflight(candidate, {last_validation: {checked: []}}), /read host_input\/FEEDBACK\.json/);
  const staleTemplate = clone(contract);
  staleTemplate.next_candidate_template.schedule_context.expected_slot = contract.schedule_contract.anchor_at;
  assert.equal(H.copyScheduleContext(staleTemplate, scheduleFill).expected_slot,
    H.copyScheduleContext(contract, scheduleFill).expected_slot);
});
check('preflight: stage dependencies refuse skipped work, never fabricate completion', () => {
  for (const compact of [false, true]) {
    const candidate = clone(example);
    const contract = compact ? COMPACT : NOV4;
    if (compact) {
      candidate.stage_status = Object.entries(candidate.stage_outputs).map(
        ([stage_id, row]) => ({stage_id, status: row.status}));
      delete candidate.stage_outputs;
    }
    const scout = compact ? candidate.stage_status.find(r => r.stage_id === 'market_scout')
      : candidate.stage_outputs.market_scout;
    scout.status = 'skipped';
    const before = clone(candidate);
    assert.throws(() => H.preflight(candidate, contract),
      /stage research_director: dependency market_scout not completed/);
    assert.deepEqual(candidate, before);
    scout.status = 'completed';
    scout.evidence_status = 'partial';
    scout.blockers = ['Synthetic source gap'];
    assert.equal(H.preflight(candidate, contract), candidate);
  }
});
check('preflight: a selected specialist cannot reuse a reserved core stage ID', () => {
  for (const id of ['decision', 'research_director', ' memory_retrieval ']) {
    const candidate = clone(example);
    const selected = candidate.research_agenda.candidates.find((c) => c.selected);
    selected.candidate_id = id;
    candidate.research[0].specialist_stage_id = id.trim();
    assert.throws(() => H.preflight(candidate, OCT29), /candidate_id: reserved core stage/);
  }
  const candidate = clone(example);
  candidate.research_agenda.candidates.push({candidate_id: 'decision', selected: false});
  assert.equal(H.preflight(candidate, OCT29), candidate);
});
check('preflight: dense learning rows are required individually until FEEDBACK retires them', () => {
  const candidate = clone(example);
  candidate.learning_stage_dispositions = [];
  preflightThrows(candidate, OCT29, ['learning_audit', 'meta_research', 'self_improvement'].map(
    (id) => `learning_stage_dispositions: missing ${id}`).join(', '));
  assert.equal(H.preflight(candidate, NOV4), candidate);
  candidate.learning_stage_dispositions = clone(example.learning_stage_dispositions).slice(1);
  preflightThrows(candidate, OCT29, 'learning_stage_dispositions: missing learning_audit');
});
check('preflight: malformed projection bindings name the exact path before staging', () => {
  const candidate = clone(example);
  const saved = candidate.evidence_calls.find((w) => w.producer === 'saved_instructions');
  saved.projection = {extractor: 'json_pointer_v1', bindings: [
    {source_pointer: '/instructions', target_pointer: '/order_instructions'},
  ]};
  assert.throws(() => H.preflight(candidate, OCT29), /projection\.bindings\[0\]: source_path and target_path only/);
  saved.projection.bindings = [{source_path: '/order_instructions', target_path: '/order_instructions'}];
  assert.equal(H.preflight(candidate, OCT29), candidate);
  saved.projection.bindings = [{from: '/order_instructions', to: '/order_instructions'}];
  assert.equal(H.preflight(candidate, OCT29), candidate);
});
check('host-task embeds the same STRICT-CORE helpers as host_helpers.js', () => {
  const embedded = taskPrompt.split('// STRICT-CORE v1')[1];
  assert.ok(embedded, 'STRICT-CORE v1 block missing from host task');
  for (const line of source.split('\n').filter((l) => l.trim() && !l.startsWith('//'))) {
    assert.ok(embedded.includes(line), `host-task.md helper differs: ${line.slice(0, 60)}`);
  }
});

// STAGE CHECK (host-task.md section 7): verify a staging write by the git
// blob SHA of the bytes written, never by reading content back.
const stageSource = taskPrompt.split('// STAGE CHECK v1\n')[1]?.split(/\n(?=- )/)[0];
assert.ok(stageSource, 'STAGE CHECK missing from host task');
const SC = new Function(`${stageSource}\nreturn {blobSha, shaSeen};`)();
const gitBlob = (text) => spawnSync('git', ['hash-object', '--stdin'], {
  cwd: repo, input: Buffer.from(text, 'utf8'),
}).stdout.toString().trim();
check('stage check: blobSha is the git blob id of the UTF-8 bytes', () => {
  assert.equal(SC.blobSha(''), 'e69de29bb2d1d6434b8b29ae775ad8c2e48c5391');
  const big = JSON.stringify({rows: Array.from({length: 4000}, (_, i) => ({i, s: 'Börse € 😀'}))});
  for (const text of ['{"x":1}', 'Xetra Börse € 😀 ü \u2028', 'x'.repeat(55),
    'x'.repeat(56), 'x'.repeat(64), big]) {
    assert.equal(SC.blobSha(text), gitBlob(text), `${text.length} chars`);
  }
});
check('stage check: landed only when a result carries the blob SHA', () => {
  const text = JSON.stringify({cycle_id: 'cycle-20261028T065700Z-x', note: 'Börse'});
  const sha = SC.blobSha(text);
  const circular = {};
  circular.self = circular;
  // Write results: REST shape, wrapped JSON text, plain text.
  assert.ok(SC.shaSeen({content: {path: 'host_staging/x', sha}, commit: {sha: 'f'.repeat(40)}}, sha));
  assert.ok(SC.shaSeen({result: JSON.stringify({content: {sha}})}, sha));
  assert.ok(SC.shaSeen(`created ${sha}`, sha));
  // A read-back with the blob SHA but empty content verifies.
  assert.ok(SC.shaSeen({sha, size: text.length, content: ''}, sha));
  // 404, missing result, another blob, unserializable: never landed, never throws.
  for (const miss of [undefined, null, {status: 404, message: 'Not Found'},
    {content: {sha: SC.blobSha(`${text} `)}}, circular, new Error('boom')]) {
    assert.equal(SC.shaSeen(miss, sha), false);
  }
});

// Different serialization is a different blob even for equivalent JSON.
check('stage check: only identical serialization has the same blob digest', () => {
  const accepted = staged('accepted_sources', /^cycle-20261029T\d{6}Z-[^.]+\.semantic-/);
  assert.ok(accepted.length >= 12, `${accepted.length} accepted`);
  for (const [cycle, candidate] of accepted) {
    const text = JSON.stringify(candidate);
    const sha = SC.blobSha(text);
    assert.equal(sha, gitBlob(text), cycle);
    const printed = `${text}`;
    const rebuilt = JSON.stringify(JSON.parse(printed));
    assert.equal(SC.blobSha(rebuilt), sha, `${cycle} rebuilt`);
    assert.notEqual(SC.blobSha(JSON.stringify(JSON.parse(printed), null, 1)), sha, `${cycle} re-encoded`);
    assert.notEqual(SC.blobSha(JSON.stringify({...JSON.parse(printed), cycle_id: `${candidate.cycle_id}r`})), sha, `${cycle} edited`);
  }
});

const stagedCode = readFileSync(join(here, 'stage_check.js'), 'utf8');
check('the brief embeds the canonical coupled staging helper', () => {
  assert.equal(stageSource.trim(), stagedCode.split('// STAGE CHECK v1\n')[1].trim());
});
// Transport tests isolate SHA/retry behavior; the production-preflight integration
// is exercised with synthetic refusal shapes by test_repair_preflight.py.
const transport = new Function('preflightV2', `${stagedCode}\nreturn {blobSha,shaSeen,stageWrite};`)(() => {});
const SW = {...transport, stageWrite: (...args) => transport.stageWrite(...args.slice(0, 5), {})};
const asyncCheck = async (label, fn) => {
  try { await fn(); console.log(`PASS ${label}`); }
  catch (error) { failures++; console.log(`FAIL ${label}: ${error.message}`); }
};
await asyncCheck('stage write derives the digest from the exact bytes it sends', async () => {
  const text = JSON.stringify({cycle_id: 'cycle-synthetic', note: 'Börse'});
  const writes = [];
  const result = await SW.stageWrite('host_staging/cycle-synthetic.semantic.json', text,
    async (path, content) => { writes.push([path, content]); return {commit: {sha: 'f'.repeat(40)}}; },
    async () => ({sha: gitBlob(writes[0][1])}),
    undefined, '0'.repeat(40));
  assert.equal(result.status, 'landed');
  assert.equal(result.sha, gitBlob(text));
  assert.deepEqual(writes, [[result.path, text]]);
});
await asyncCheck('zero digest fails the helper self-check before any write', async () => {
  const body = stagedCode.slice(stagedCode.indexOf('async function stageWrite'));
  for (const hash of [
    () => '0'.repeat(40),
    (text) => text === '' ? SW.blobSha(text) : '0'.repeat(40),
  ]) {
    const broken = new Function('blobSha','shaSeen',`${body}\nreturn stageWrite;`)(hash, SW.shaSeen);
    let writes = 0;
    await assert.rejects(broken('host_staging/x.semantic.json', '{}',
      async () => { writes++; }, async () => ({})), /self-check failed/);
    assert.equal(writes, 0);
  }
});
await asyncCheck('missing or failed pause disables the internal-error retry', async () => {
  for (const pause of [undefined, async () => { throw Error('pause unavailable'); }]) {
    let writes = 0, reads = 0;
    const result = await SW.stageWrite('host_staging/x.semantic.json', '{}',
      async () => { writes++; return {error: 'The tool failed internally'}; },
      async () => { reads++; return {status: 404}; }, pause);
    assert.equal(result.status, 'unverified');
    assert.equal(writes, 1);
    assert.equal(reads, 1);
    if (pause) assert.equal(result.attempts.at(-1).pause_result.error, 'pause unavailable');
  }
});
await asyncCheck('stage write reads back after a blocked write but never resends', async () => {
  let writes = 0, reads = 0;
  const result = await SW.stageWrite('host_staging/x.semantic.json', '{}',
    async () => { writes++; throw Error('Safety blocked repository write'); },
    async () => { reads++; return {status: 404}; }, async () => {});
  assert.equal(result.status, 'unverified');
  assert.equal(result.attempts[0].write_result.error, 'Safety blocked repository write');
  assert.equal(writes, 1);
  assert.equal(reads, 1);
});
await asyncCheck('internal failure retries identical bytes only after two not-found reads', async () => {
  const writes = [], waits = [];
  let reads = 0;
  const result = await SW.stageWrite('host_staging/x.semantic.json', '{}',
    async (path, text) => { writes.push([path,text]); if(writes.length===1)throw Error('The tool failed internally'); return {}; },
    async () => ++reads < 3 ? {status:404} : {sha:gitBlob('{}')},
    async milliseconds => waits.push(milliseconds));
  assert.equal(result.status, 'landed');
  assert.deepEqual(writes, [[result.path,'{}'],[result.path,'{}']]);
  assert.deepEqual(waits, [30000]);
  assert.equal(reads, 3);
});
await asyncCheck('a read found after the wait forbids the internal-error retry', async () => {
  let writes=0, reads=0;
  const result=await SW.stageWrite('host_staging/x.semantic.json','{}',
    async()=>{writes++;throw Error('The tool failed internally');},
    async()=>++reads===1?{status:404}:{sha:gitBlob('{}')},async()=>{});
  assert.equal(result.status,'landed');
  assert.equal(writes,1);
});
check('a later empty trade read never forces dropping a successful bounded attestation', () => {
  const first={observed_at:base.observedAt,result:[
    {trade_id:'synthetic-trade',symbol:'XYZ',side:'BUY',quantity:1,trade_time:'2026-10-14T06:00:00Z'}]};
  const later={observed_at:'2026-10-14T07:04:00Z',result:[]};
  const input=clone(base);
  input.trades=first.result;
  input.calls.trades={action:'get_account_trades',arguments:{scope:'earlier window'},read:first};
  const evidence=H.buildAccountEvidence(input).find(row=>row.producer==='account_trades');
  assert.deepEqual(evidence.call.result.trades,first.result);
  assert.equal(evidence.call.provenance.observed_at,first.observed_at);
  assert.notEqual(evidence.call.provenance.observed_at,later.observed_at);
  input.trades=later.result;
  input.calls.trades.read=later;
  assert.deepEqual(H.buildAccountEvidence(input).find(row=>row.producer==='account_trades').call.result.trades,[]);
});

console.log(failures ? `FAILED ${failures}` : 'ALL PASS');
process.exit(failures ? 1 : 0);
