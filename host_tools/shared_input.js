// FEEDBACK's shared entries are literal values, never reference chains.
function expandFeedback(feedback) {
  const copy = value => JSON.parse(JSON.stringify(value));
  const visit = value => {
    if (Array.isArray(value)) return value.map(visit);
    if (!value || typeof value !== 'object') return value;
    if (Object.keys(value).length === 1 &&
        typeof value.$ref === 'string' && value.$ref.startsWith('#/shared/')) {
      const id = value.$ref.slice(9);
      if (!Object.hasOwn(feedback.shared, id)) throw Error('Missing FEEDBACK shared value');
      return copy(feedback.shared[id]);
    }
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, visit(item)]));
  };
  const result = feedback.shared
    ? Object.fromEntries(Object.entries(feedback).filter(([key]) => key !== 'shared')
      .map(([key, value]) => [key, visit(value)])) : feedback;
  if (!Array.isArray(result.refused)) return result;
  return {...result, refused: result.refused.map(row => {
    if (!row || typeof row !== 'object' || row.guidance_format !== 'details_v1') return row;
    if (!Array.isArray(row.what_to_fix)) throw Error('Invalid grouped refusal guidance');
    const restored = [];
    for (const entry of row.what_to_fix) {
      if (entry && typeof entry === 'object' && Object.hasOwn(entry, 'details')) {
        if (Object.hasOwn(entry, 'detail') || !Array.isArray(entry.details)
            || entry.details.length < 2 || !entry.details.every(value => typeof value === 'string')
            || !['code', 'means', 'fix'].every(key => typeof entry[key] === 'string'))
          throw Error('Invalid grouped refusal details');
        const {details, ...base} = entry;
        restored.push(...details.map(detail => ({...copy(base), detail})));
      } else restored.push(copy(entry));
    }
    const {guidance_format, ...base} = row;
    return {...base, what_to_fix: restored};
  })};
}
