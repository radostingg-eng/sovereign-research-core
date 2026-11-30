// Retain actual public work; fresh identity and strict reads are assembled separately.
function beginRepair(source, plan, cycleId) {
  if (!plan?.cycle_id || cycleId === plan.cycle_id || plan.erased)
    throw Error('repair: fresh identity and retained non-erased source required');
  const candidate = structuredClone(source);
  candidate.cycle_id = cycleId;
  candidate.corrects_candidate_id = plan.corrects_candidate_id ?? null;
  candidate.snapshot = {};
  delete candidate.as_of;
  delete candidate.schedule_context;
  delete candidate.market_sessions;
  delete candidate.evidence_calls;
  candidate.repair_of = {cycle_id: plan.cycle_id, research_as_of: plan.research_as_of,
    fixed_codes: []};
  return candidate;
}

function repairReadPlan(evidence, failedReads, now, maxAgeMinutes, quoteCheck) {
  if (!Array.isArray(evidence) || !Array.isArray(failedReads)
      || !Number.isFinite(Date.parse(now)) || !(maxAgeMinutes > 0))
    throw Error('repair: observed reads, known failures and freshness policy required');
  const refresh = new Set(failedReads), reusable = [];
  for (const row of evidence) {
    const observed = Date.parse(row?.call?.provenance?.observed_at);
    const age = Date.parse(now) - observed;
    const request = row?.call?.call || row?.call || {};
    const quote = /quote|price_snapshot|option_chain/i.test(request.action || '');
    let usableQuote = !quote;
    if (quote && typeof quoteCheck === 'function') {
      try { usableQuote = quoteCheck(row, now) === true; } catch { usableQuote = false; }
    }
    if (!Number.isFinite(age) || age < 0 || age > maxAgeMinutes * 60000
        || !usableQuote || refresh.has(row.producer)) refresh.add(row.producer);
    else reusable.push(structuredClone(row));
  }
  return {refresh: [...refresh], reusable};
}

function makeResearchCheckpoint({cycle_id, symbol, research_as_of, findings, failed_reads}) {
  const observed = value => typeof value === 'string'
    && /^\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):[0-5]\d.*(?:Z|[+-]\d{2}:\d{2})$/.test(value)
    && !value.startsWith('0000-') && Number.isFinite(Date.parse(value))
    && new Date(value.slice(0, 10) + 'T00:00:00Z').toISOString().slice(0, 10) === value.slice(0, 10);
  if (!/^cycle-\d{8}T\d{6}Z-[A-Za-z0-9._-]+$/.test(cycle_id)
      || !/^[A-Z][A-Z0-9.:-]{0,15}$/.test(symbol)
      || !observed(research_as_of)
      || !Array.isArray(findings) || findings.length > 6 || !Array.isArray(failed_reads)
      || failed_reads.some(read => !['portfolio', 'balances', 'account_orders',
        'account_trades', 'saved_instructions', 'market_sessions'].includes(read)))
    throw Error('repair: public checkpoint shape');
  return {schema_version: 1, cycle_id, symbol, research_as_of,
    findings: findings.map(row => {
      if (typeof row?.statement !== 'string' || !row.statement.trim() || row.statement.length > 600
          || !/^https:\/\//.test(row.source)
          || !observed(row.observed_at)
          || /\b(?:our|my)\s+(?:account|position|cash|balance|holding|lot)|account.?id|api.?key|password|secret|token/i.test(
            JSON.stringify(row)))
        throw Error('repair: dated public findings only');
      return {statement: row.statement, source: row.source, observed_at: row.observed_at};
    }), failed_reads: [...failed_reads]};
}

function preflightResearchCheckpoint(checkpoint, path) {
  if (!checkpoint || typeof checkpoint !== 'object' || Array.isArray(checkpoint)
      || Object.keys(checkpoint).sort().join() !==
        'cycle_id,failed_reads,findings,research_as_of,schema_version,symbol'
      || checkpoint.schema_version !== 1)
    throw Error('repair: checkpoint JSON schema required');
  makeResearchCheckpoint(checkpoint);
  for (const row of checkpoint.findings)
    if (Object.keys(row).sort().join() !== 'observed_at,source,statement')
      throw Error('repair: checkpoint finding fields');
  if (path !== `reports/research/checkpoints/${checkpoint.cycle_id}.md`)
    throw Error('repair: checkpoint path must match cycle_id');
  return checkpoint;
}

function repairReport(plan, {fixedCodes = [], changedFacts = [], thesisChanged = false,
  recommendationChanged = false} = {}) {
  if (thesisChanged || recommendationChanged) return {mode: 'full', changedFacts};
  return {mode: 'delta', text: `${plan.symbol}: repair of ${plan.cycle_id}, fixed ${
    fixedCodes.length ? fixedCodes.join(', ') : 'none yet'}; research unchanged since ${
    plan.research_as_of ?? 'unverified'}`, changedFacts};
}
