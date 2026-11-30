// Load after the inline STRICT-CORE helpers. stageWrite requires this gate.
const structuralPreflight = preflight;

// Keep object order from the written JSON, including integer-like keys.
function canonicalSourceTree(text) {
  let at = 0;
  const space = () => { while (/\s/.test(text[at] || '')) at++; };
  const string = () => {
    const start = at++;
    while (at < text.length) {
      if (text[at] === '\\') at += 2;
      else if (text[at++] === '"') return JSON.parse(text.slice(start, at));
    }
    throw Error('preflight: invalid final JSON string');
  };
  const value = () => {
    space();
    if (text[at] === '"') return {kind: 'string', value: string()};
    if (text[at] === '{') {
      at++; space();
      const entries = [], keys = new Set();
      while (text[at] !== '}') {
        const key = string();
        if (keys.has(key)) throw Error('preflight: duplicate final JSON key');
        keys.add(key); space();
        if (text[at++] !== ':') throw Error('preflight: invalid final JSON object');
        entries.push([key, value()]); space();
        if (text[at] !== ',') break;
        at++; space();
      }
      if (text[at++] !== '}') throw Error('preflight: invalid final JSON object');
      return {kind: 'object', entries};
    }
    if (text[at] === '[') {
      at++; space();
      const items = [];
      while (text[at] !== ']') {
        items.push(value()); space();
        if (text[at] !== ',') break;
        at++; space();
      }
      if (text[at++] !== ']') throw Error('preflight: invalid final JSON array');
      return {kind: 'array', items};
    }
    const start = at;
    while (at < text.length && !/[\s,\]}]/.test(text[at])) at++;
    if (at === start) throw Error('preflight: invalid final JSON scalar');
    JSON.parse(text.slice(start, at));
    return {kind: 'scalar'};
  };
  const root = value();
  space();
  if (at !== text.length) throw Error('preflight: trailing final JSON data');
  return root;
}

function canonicalResultStringLines(tree, path, scope, connectorString, policy) {
  let node = tree;
  for (const key of path) {
    node = typeof key === 'number' ? node?.items?.[key]
      : node?.entries?.find(([name]) => name === key)?.[1];
  }
  if (!node) throw Error('preflight: missing serialized tool result');
  if (connectorString && node.kind === 'string')
    node = {kind: 'object', entries: [[policy.connector_text_key, node]]};
  const quote = value => {
    const text = JSON.stringify(value);
    return policy.ensure_ascii ? text.replace(/[\u007f-\uffff]/g,
      char => '\\u' + char.charCodeAt(0).toString(16).padStart(4, '0')) : text;
  };
  const visit = (item, depth, key, comma) => {
    if (item.kind === 'string') {
      const length = policy.indent * depth + (key == null ? 0 : quote(key).length + 2)
        + quote(item.value).length + Number(comma);
      if (length > policy.max_chars)
        throw Error('preflight: canonical tool-result string line too long: '
          + scope + ':' + length + '>' + policy.max_chars);
    } else if (item.kind === 'object') {
      item.entries.forEach(([name, child], index) =>
        visit(child, depth + 1, name, index < item.entries.length - 1));
    } else if (item.kind === 'array') {
      item.items.forEach((child, index) =>
        visit(child, depth + 1, null, index < item.items.length - 1));
    }
  };
  visit(node, policy.depths[scope], 'result', true);
}

function checkSavedInstructionCopies(candidate, results) {
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  const same = (left, right) => {
    if (left === right) return true;
    if (Array.isArray(left))
      return Array.isArray(right) && left.length === right.length
        && left.every((item, index) => same(item, right[index]));
    return object(left) && object(right) && Object.keys(left).length === Object.keys(right).length
      && Object.keys(left).every(key => Object.hasOwn(right, key) && same(left[key], right[key]));
  };
  const snapshot = candidate.snapshot || {}, copies = [];
  if (Object.hasOwn(candidate, 'order_instructions')) copies.push(candidate.order_instructions);
  for (const key of ['order_instructions', 'saved_order_instructions'])
    if (Object.hasOwn(snapshot, key)) copies.push(snapshot[key]);
  // Mirror the Mac's absent-target derivation without changing submitted copies.
  const derived = [];
  for (let result of results) {
    if (Array.isArray(result) && result.every(object)) result = {instructions: result};
    if (!object(result)) continue;
    const key = ['instructions', 'order_instructions'].find(key => Object.hasOwn(result, key));
    if (key) derived.push(result[key]);
  }
  if ((!Object.hasOwn(candidate, 'order_instructions')
      || !Object.hasOwn(snapshot, 'order_instructions')) && derived.length) {
    if (derived.some(value => !same(value, derived[0])))
      throw Error('preflight: semantic_snapshot_derivation_ambiguous: saved_instructions');
    copies.push(derived[0]);
  }
  if (copies.some(value => !same(value, copies[0])))
    throw Error('preflight: order_instruction_projection_conflict: rebuild copies from this run\'s saved listing');
}

function preflightV2(candidate, feedback, sourceText) {
  const contract = feedback?.next_candidate_template?.preflight;
  const list = value => Array.isArray(value) ? value : [];
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  // Match Python JSON-value equality in the Mac's legacy conflict check.
  const equal = (left, right) => {
    if (left === right) return true;
    if (['boolean', 'number'].includes(typeof left)
        && ['boolean', 'number'].includes(typeof right)) return Number(left) === Number(right);
    if (Array.isArray(left))
      return Array.isArray(right) && left.length === right.length
        && left.every((item, index) => equal(item, right[index]));
    return object(left) && object(right) && Object.keys(left).length === Object.keys(right).length
      && Object.keys(left).every(key => Object.hasOwn(right, key) && equal(left[key], right[key]));
  };
  const fail = message => { throw Error('preflight: ' + message); };
  if (!contract) fail('read FEEDBACK.next_candidate_template.preflight');
  if (Object.hasOwn(candidate, 'base_candidate_id') && Object.hasOwn(candidate, 'operations'))
    fail('unsupported semantic patch in full-candidate preflight; no write attempted');
  T(candidate.as_of, 'as_of');
  if (!contract.call_fields) fail('refresh FEEDBACK contract');
  if (candidate.schedule_context) {
    if (!feedback.schedule_contract) fail('refresh schedule_contract');
    if (candidate.schedule_context.task_id !== feedback.schedule_contract.task_id)
      fail('schedule_context_task_id');
  }
  for (const field of ['last_price', 'last_price_timestamp']) {
    if (candidate.snapshot?.[field] != null)
      fail('snapshot/' + field + ': keep a public quote in its sourced research call, never an account snapshot');
  }
  // runtime/learning_dispositions.py, before the write (#943, garp3).
  list(candidate.learning_stage_dispositions).forEach((row, index) => {
    const refs = row?.artifact_refs, at = 'learning_stage_dispositions[' + index + ']: ';
    if (row?.disposition === 'no_change' && list(refs).length)
      fail(at + 'no_change cites artifact_refs; a recorded lesson or artifact is disposition artifact');
    if (row?.disposition === 'artifact' && !list(refs).length)
      fail(at + 'artifact needs artifact_refs');
  });
  let checkedCandidate = candidate, checkedFeedback = feedback;
  if (!candidate.host_work) {
    const formats = contract.stage_formats;
    if (!formats) fail('refresh FEEDBACK stage_formats');
    const asOf = object(candidate.snapshot) && Object.hasOwn(candidate.snapshot, 'as_of')
      ? candidate.snapshot.as_of : candidate.as_of;
    const compact = candidate.stage_outputs == null && Object.hasOwn(candidate, 'stage_status')
      && Date.parse(asOf) > Date.parse(formats.stage_status.allowed_after);
    const field = compact ? 'stage_status' : 'stage_outputs', policy = formats[field];
    let stages;
    if (compact) {
      if (!Array.isArray(candidate.stage_status)) fail('stage_status list');
      stages = {};
      for (const row of candidate.stage_status) {
        const id = typeof row?.stage_id === 'string' ? row.stage_id.trim() : '';
        if (!object(row) || !id || Object.hasOwn(stages, id)) fail('stage_status duplicate or missing id');
        stages[id] = row;
      }
    } else {
      if (!object(candidate.stage_outputs)) fail('stage_outputs object');
      stages = candidate.stage_outputs;
    }
    const agenda = candidate.research_agenda;
    const specialists = object(agenda) && Object.keys(agenda).length
      ? list(agenda.candidates).filter(row => row?.selected === true)
        .map(row => typeof row.candidate_id === 'string' ? row.candidate_id.trim() : '').filter(Boolean)
      : list(candidate.unchanged_from_prior).includes('research_agenda') ? []
        : [...new Set(list(candidate.research).map(row => row?.specialist_stage_id)
          .filter(id => typeof id === 'string' && !contract.stages.includes(id) && object(stages[id])))];
    const required = new Set([...contract.stages, ...specialists]);
    const normalized = {...stages};
    for (const id of required) {
      const stage = stages[id];
      if (!object(stage)) fail('stage ' + id + ': object required');
      for (const key of compact ? ['status'] : contract.stage_fields)
        if (!(key in stage)) fail('stage ' + id + ': missing ' + key);
      const raw = stage.status;
      const status = compact ? policy.aliases[raw] || raw
        : typeof raw === 'string' && policy.completed_aliases.includes(raw.trim().toLowerCase())
          ? 'completed' : raw;
      if (!policy.statuses.includes(status)) fail(field + '/' + id + ': invalid status ' + String(raw));
      normalized[id] = {...stage, status};
    }
    const graph = {...contract.stage_dependencies};
    for (const id of specialists) graph[id] = contract.specialist_dependencies;
    graph.evidence_arbitration = specialists.length ? specialists : contract.stage_dependencies.evidence_arbitration;
    const top = {...contract.top_level};
    delete top.stage_outputs; delete top.stage_status;
    top[field] = compact ? 'array' : 'object';
    const fullOnly = [...new Set([...contract.full_review_only, 'stage_outputs', 'stage_status'])];
    checkedCandidate = {...candidate, [field]: compact
      ? candidate.stage_status.map(row => ({...row, stage_id: row.stage_id.trim(),
          status: normalized[row.stage_id.trim()]?.status ?? row.status}))
      : normalized};
    checkedFeedback = {...feedback, next_candidate_template: {...feedback.next_candidate_template,
      preflight: {...contract, top_level: top, full_review_only: fullOnly, stage_dependencies: graph}}};
  }
  structuralPreflight(checkedCandidate, checkedFeedback);
  const serialization = sourceText ?? JSON.stringify(candidate);
  if (JSON.stringify(JSON.parse(serialization)) !== JSON.stringify(candidate))
    fail('final serialization does not match candidate');
  const tree = canonicalSourceTree(serialization);
  const linePolicy = contract.canonical_result_lines;
  if (!linePolicy) fail('refresh FEEDBACK canonical_result_lines');
  const calls = list(candidate.evidence_calls).map((row, index) => {
    const call = row.call?.tool_call_id ? row.call : row;
    const normalized = call !== row && Object.hasOwn(row, 'provenance')
      && !Object.hasOwn(call, 'provenance') ? {...call, provenance: row.provenance} : call;
    return [normalized, 'evidence', ['evidence_calls', index, ...(call === row ? [] : ['call']), 'result'], row.producer];
  });
  for (const [index, row] of list(candidate.research).entries()) {
    if (!Array.isArray(row.tool_calls)) fail('research.tool_calls list');
    calls.push(...row.tool_calls.map((call, callIndex) =>
      [call, 'research', ['research', index, 'tool_calls', callIndex, 'result']]));
  }
  const scout = candidate.market_scout_report;
  if (scout?.tool_calls != null) {
    if (!Array.isArray(scout.tool_calls)) fail('market_scout.tool_calls list');
    calls.push(...scout.tool_calls.map((call, index) =>
      [call, 'scout', ['market_scout_report', 'tool_calls', index, 'result']]));
  }
  const savedResults = [];
  for (const [source, scope, resultPath, producer] of calls) {
    let call = source;
    if (!call || typeof call !== 'object') fail(scope + ': call object');
    // Mac lifts legacy research/scout requests before compact-call normalization.
    const legacy = call.call;
    if ((scope === 'research' || scope === 'scout') && !Object.hasOwn(call, 'provenance')
        && object(legacy) && Object.keys(legacy).length
        && Object.keys(legacy).every(key => ['action', 'arguments'].includes(key))
        && Object.keys(legacy).every(key => call[key] == null || equal(call[key], legacy[key]))) {
      call = {...call, ...legacy};
      delete call.call;
    }
    const request = object(call.call) ? call.call
      : object(call.action)
        && ('action' in call.action || 'arguments' in call.action) ? call.action : null;
    const nested = object(call.provenance) && request;
    const flat = nested ? {
      tool_call_id: call.tool_call_id, kind: call.kind, tool: call.tool,
      action: request.action, arguments: request.arguments, result: call.result,
    } : {...call};
    for (const field of ['observed_at', 'result_origin'])
      if (!Object.hasOwn(flat, field) && call.provenance?.[field] != null)
        flat[field] = call.provenance[field];
    if (object(flat.action) && typeof flat.action.name === 'string'
        && flat.action.name.trim() && !Object.hasOwn(flat, 'arguments')) {
      const {name, ...arguments_} = flat.action;
      flat.action = name.trim();
      flat.arguments = arguments_;
    }
    for (const field of contract.call_fields) {
      if (!(field in flat)) fail(scope + ': missing ' + field);
    }
    if (typeof call.tool_call_id !== 'string' || !call.tool_call_id.trim())
      fail(scope + ': tool_call_id');
    if (typeof flat.action !== 'string' || !flat.action.trim())
      fail(scope + ': call_action_required; use the observed request action string');
    if (flat.arguments != null && !object(flat.arguments))
      fail(scope + ': call_arguments_invalid');
    // Match _compact_call_values: nested requests rebuild the compact call;
    // otherwise an explicit flat field wins over provenance, including null.
    const origin = !nested && Object.hasOwn(call, 'capture_origin')
      ? call.capture_origin : call.provenance?.capture?.capture_origin;
    if (origin != null && !contract.capture_origins.includes(contract.capture_aliases[origin] || origin))
      fail(scope + ': capture_origin');
    const capture = contract.capture_aliases[origin] || origin
      || (typeof flat.action === 'string' && (object(flat.result) || Array.isArray(flat.result))
        ? 'direct_connector_response' : 'host_summary');
    const declaredResultOrigin = flat.result_origin
      ?? (capture === 'host_summary' ? 'host_summary'
        : capture === 'host_attestation' ? 'host_attestation' : 'connector_response');
    // Python str.strip includes C0 separators/NEL and excludes the BOM.
    const resultOriginText = typeof declaredResultOrigin === 'string'
      ? declaredResultOrigin.replace(/^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/g, '') : '';
    const resultOrigin = contract.result_origin_aliases[resultOriginText] ?? resultOriginText;
    if (!['connector_response', 'host_summary', 'host_attestation'].includes(resultOrigin))
      fail(scope + ': result_origin');
    if (producer === 'saved_instructions' && resultOrigin === 'connector_response')
      savedResults.push(flat.result);
    if (flat.result != null && (scope !== 'scout' || !candidate.host_work))
      canonicalResultStringLines(tree, resultPath, scope,
        resultOrigin === 'connector_response', linePolicy);
  }
  checkSavedInstructionCopies(candidate, savedResults);
  const reference = candidate.corrects_candidate_id;
  if (reference != null) {
    const known = [feedback.retry_contract?.corrects_candidate_id,
      ...list(feedback.refused).map(row => row.candidate_id),
      ...Object.values(feedback.repair || {}).map(row => row?.corrects_candidate_id)];
    if (!known.includes(reference)) fail('retry_lineage_reference_missing');
  }
  return candidate;
}
// The documented pre-stage call and final-byte check must use the same view.
preflight = preflightV2;
