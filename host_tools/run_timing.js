// Optional observed phase spans. They measure declared work, never model internals.
function beginRunPhase(candidate, phase) {
  if (!['read', 'reason', 'assemble', 'repair', 'publication'].includes(phase))
    throw Error('run timing: phase');
  const timing = candidate.run_timing ??= {schema_version: 1, spans: []};
  if (timing.schema_version !== 1 || !Array.isArray(timing.spans))
    throw Error('run timing: shape');
  if (timing.spans.some(span => span.completed_at == null))
    throw Error('run timing: finish the open phase first');
  timing.spans.push({phase, started_at: new Date().toISOString(),
    completed_at: null, outcome: 'open'});
  return candidate;
}

function endRunPhase(candidate, phase, outcome = 'completed') {
  const span = candidate.run_timing?.spans?.at(-1);
  if (!span || span.phase !== phase || span.completed_at != null
      || !['completed', 'failed'].includes(outcome))
    throw Error('run timing: no matching open phase');
  span.completed_at = new Date().toISOString();
  span.outcome = outcome;
  return candidate;
}

async function timedRunStep(candidate, phase, operation) {
  beginRunPhase(candidate, phase);
  try {
    const result = await operation();
    endRunPhase(candidate, phase);
    return result;
  } catch (error) {
    endRunPhase(candidate, phase, 'failed');
    throw error;
  }
}

async function timedStrictCore(candidate, context, feedback, helpers) {
  return timedRunStep(candidate, 'assemble', () => {
    helpers.assembleStrictCore(candidate, context);
    return helpers.preflight(candidate, feedback);
  });
}
