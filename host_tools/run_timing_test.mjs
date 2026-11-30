import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

let now = Date.parse('2026-10-31T01:00:00Z');
class Clock extends Date {
  constructor() { super(now); }
}
const helpers = new Function('Date',
  readFileSync(new URL('./run_timing.js', import.meta.url), 'utf8')
  + '\nreturn {beginRunPhase,endRunPhase,timedRunStep,timedStrictCore};')(Clock);
const candidate = {};
const result = await helpers.timedRunStep(candidate, 'read', async () => {
  now += 2000;
  return {public_source: 'Synthetic filing'};
});
assert.equal(result.public_source, 'Synthetic filing');
helpers.beginRunPhase(candidate, 'reason');
now += 5000;
helpers.endRunPhase(candidate, 'reason');
await assert.rejects(helpers.timedStrictCore(candidate, {}, {}, {
  assembleStrictCore: () => { now += 1000; },
  preflight: () => { throw Error('construction error'); },
}), /construction error/);
await helpers.timedRunStep(candidate, 'repair', () => { now += 3000; });
assert.deepEqual(candidate.run_timing.spans.map(span => span.phase),
  ['read', 'reason', 'assemble', 'repair']);
assert.deepEqual(candidate.run_timing.spans.map(span =>
  Date.parse(span.completed_at)-Date.parse(span.started_at)), [2000, 5000, 1000, 3000]);
assert.equal(candidate.run_timing.spans[2].outcome, 'failed');
helpers.beginRunPhase(candidate, 'publication');
assert.throws(() => helpers.beginRunPhase(candidate, 'read'), /open phase/);
assert.throws(() => helpers.endRunPhase(candidate, 'read'), /matching/);
assert.throws(() => helpers.beginRunPhase({}, 'guess'), /phase/);
assert.equal(candidate.run_timing.spans.at(-1).completed_at, null);
console.log('PASS run timing: actual phase clocks, failures, repair and open publication');
