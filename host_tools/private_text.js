// PRIVATE TEXT v1 (#950): runtime/held_quantities.py private_spans without
// the private book (held and account wording) and contract_spans, over every
// string a public file carries. Returns the JSON pointers that hold one.
function privateTextPointers(value) {
  const W = '[\\p{L}\\p{N}_]', B = '(?<!' + W + ')', E = '(?!' + W + ')', D = '\\p{Nd}';
  const ci = words => words.split('|').map(word => word.replace(/[a-z]/g,
    c => '[' + c + c.toUpperCase() + ']')).join('|');
  const re = (source, flags = 'u') => new RegExp(source, flags);
  // A fresh global copy per scan: a shared lastIndex would skip matches.
  const all = (regex, text, from = 0) => {
    const copy = new RegExp(regex.source, regex.flags + 'g');
    copy.lastIndex = from;
    return text.matchAll(copy);
  };
  const TICKER = '[A-Z][A-Z0-9]{0,5}(?:\\.[A-Z])?';
  const NUM = '(?<![\\p{L}\\p{N}_.,$\\u20ac\\u00a3#/])(?<num>' + D + '{1,3}(?:,' + D + '{3})+|'
    + D + '+)(?:\\.(?<dec>' + D + '+))?(?<k>\\s?[kK](?![A-Za-z]))?';
  const GAP = '(?:' + ci('held|existing|owned|long|short|common|stock|underlying|option|options|call|put') + '|' + TICKER + ')';
  const AFTER = re(NUM + '(?<gap>(?:[\\s-]+' + GAP + '){0,2})[\\s-]*(?<unit>' + ci('share') + '[sS]?(?!\\s+' + ci('price') + '[sS]?' + E + ')|'
    + ci('contract') + '[sS]?|' + ci('lot') + '[sS]?)' + E, 'u');
  const BEFORE = re(B + '(?<unit>' + ci('share') + '[sS]?|' + ci('contract') + '[sS]?)(?:\\s+(?:'
    + ci('held|owned') + '|' + ci('of') + '\\s+' + TICKER + '))?\\s*[:=]\\s*[~\\u2248]?\\s*' + NUM, 'u');
  const HOLDER = re(B + "(?:our|my|his|your|(?:the\\s+)?(?:operator|account)['\\u2019]s|held|holds?|holding|"
    + 'own(?:s|ed)?|existing|long(?!-)|short(?!-)|we\\s+(?:hold|own|are)|'
    + 'in\\s+(?:the|our|my|his)\\s+(?:account|portfolio|book))' + E, 'iu');
  const READ = re(B + '(?:IBKR(?!\\s+(?:last(?=\\s*[,.;)]|\\s+(?:price|trade|of|at|was)' + E + ')|quotes?|bid|ask|mid|chains?|prices?)' + E + ')|the\\s+account)' + E, 'iu');
  const QUOTE = re(B + '(?:bid|ask|last|strike|(?:limit|quoted?)\\s+price)\\s+(?:price\\s+)?'
    + '(?:(?:at\\s+or\\s+)?(?:below|above|under|over)\\s+|of\\s+|at\\s+|near\\s+)?$', 'iu');
  const CLAUSE = re('[.;!?\\n]\\s');
  const MONEY = re('(?<![\\p{L}\\p{N}_.,#/])(?<sign>[-\\u2212+]\\s?)?(?<cur>[$\\u20ac\\u00a3]|(?:USD|EUR|GBP|CHF|CZK)\\s?)?'
    + '(?<num>' + D + '{1,3}(?:,' + D + '{3})+|' + D + '+)(?:\\.(?<dec>' + D + '+))?'
    + '(?:\\s?(?<mult>[kKmM](?![A-Za-z])|thousand|million|mn|bn|billion))?(?:\\s?(?<code>USD|EUR|GBP|CHF|CZK)' + E + ')?');
  const TERMS = re(B + '(?:NLV|net\\s+liquidation(?:\\s+value)?|excess\\s+liquidity|buying\\s+power|available\\s+funds|'
    + 'maintenance\\s+margin|initial\\s+margin|margin\\s+requirements?|account\\s+(?:value|equity|balance)|'
    + 'equity\\s+with\\s+loan|gross\\s+position\\s+value|settled\\s+cash)' + E, 'iu');
  const VALUES = re(B + '(?:(?<!free\\s)(?<!operating\\s)(?<!discounted\\s)cash(?![-\\s]+flows?\\s+(?:valuation|model|yield)' + E + ')(?:\\s+balance)?|market\\s+value(?!\\s*(?:/\\s*|per\\s+)share)|position\\s+value|worth|valued\\s+at|cost\\s+basis|'
    + 'average\\s+(?:share\\s+)?cost|avg\\s+cost|p&l|pnl|unreali[sz]ed|reali[sz]ed|gains?|loss(?:es)?|'
    + 'premiums?\\s+(?:received|collected|paid))' + E, 'iu');
  const LABEL = re("(?:^|\\n)\\s*(?:[-*]\\s*)?(?:[\\p{L}\\p{N}_'&]+\\s+){0,3}?(?:cash(?:\\s+balance)?|market\\s+value|"
    + 'position\\s+value|cost\\s+basis|average\\s+(?:share\\s+)?cost|avg\\s+cost|(?:(?:un)?reali[sz]ed\\s+)?(?:share\\s+)?'
    + '(?:p&l|pnl|gain|loss)|nlv|net\\s+liquidation(?:\\s+value)?|buying\\s+power|excess\\s+liquidity|available\\s+funds|'
    + 'margin(?:\\s+requirement)?|account\\s+value)\\s*:\\s*(?:approximately\\s+|about\\s+|approx\\.?\\s+|around\\s+)?[~\\u2248]?\\s*$', 'iu');
  const LOANS = re(B + 'loans?\\s+held\\s+for\\s+(?:investment|sale)' + E, 'iu');
  const SUBJECT = re(B + '(?!(?:I|We|You|He|She|They|It|The|This|That|Operator|Account|IBKR)' + E + ")[A-Z][A-Za-z&'.-]*\\s+$");
  const TIER = re(B + '(?:above|over|below|under|beyond|exceeding|up\\s+to|first|in\\s+excess\\s+of)\\s*$', 'iu');
  const OWNER = re(B + "(?:our|my|his|your|(?:the\\s+)?(?:operator|account)['\\u2019]s|held|existing|we\\s+(?:hold|own)|"
    + 'in\\s+(?:the|our|my|his)\\s+(?:account|portfolio|book))' + E, 'iu');
  const CONTRACT = re('(?<![\\p{L}\\p{N}_.])\\$?' + D + '+(?:\\.' + D + '+)?(?:[\\s-]' + ci('strike') + ')?\\s+(?:'
    + ci('put') + '|' + ci('call') + ')[sS]?' + E + '|' + B + '[A-Z]{1,6}\\s?' + D + '{6}[CP]' + D + '{8}' + E);
  const SKIP = /(?:^|_)(?:id|ids|sha256|hash|digest|url|path)$|^(?:record_id|cycle_id|candidate_id)$/i;
  const zero = (num, dec) => Number(num.replace(/,/g, '') + (dec ? '.' + dec : '')) === 0;
  const clause = (text, start, end) => {
    let left = 0;
    for (const hit of all(CLAUSE, text.slice(0, start))) left = hit.index + hit[0].length;
    const next = all(CLAUSE, text, end).next().value;
    return [left, next ? next.index + 1 : text.length];
  };
  const window = (text, left, right, start, end, size) =>
    text.slice(Math.max(left, start - size), Math.min(right, end + size));
  const heldStarts = text => {
    const rows = new Map();
    for (const m of all(AFTER, text))
      rows.set(m.index + ',' + (m.index + m.groups.num.length), [m.index, m.index + m[0].length, m]);
    for (const m of all(BEFORE, text)) {
      const end = m.index + m[0].length, start = end - (m.groups.num.length
        + (m.groups.dec == null ? 0 : m.groups.dec.length + 1) + (m.groups.k || '').length);
      rows.set(start + ',' + (start + m.groups.num.length), [start, end, m]);
    }
    const starts = [];
    for (const [start, end, m] of rows.values()) {
      if (zero(m.groups.num, m.groups.dec) || /\p{Nd}:$/u.test(text.slice(Math.max(0, start - 2), start))) continue;
      const [left, right] = clause(text, start, start + m.groups.num.length);
      const near = window(text, left, right, start, end, 48);
      if (HOLDER.test(near) || READ.test(near)) starts.push(start);
    }
    return starts;
  };
  const account = (text, quantities) => {
    for (const m of all(MONEY, text)) {
      const g = m.groups, start = m.index, end = start + m[0].length;
      if (!g.cur && !g.mult && !g.code && !TERMS.test(text.slice(Math.max(0, start - 32), start))) continue;
      if (/^\s?%/u.test(text.slice(end, end + 2)) || /[\u00d7*]\s*$/u.test(text.slice(Math.max(0, start - 3), start))
          || /^\s*[\u00d7*]/u.test(text.slice(end, end + 3)) || zero(g.num, g.dec)) continue;
      const [left, right] = clause(text, start, end), near = window(text, left, right, start, end, 60);
      const context = LOANS.test(near) ? text.slice(left, right) : near;
      const loans = [...all(LOANS, context)].map(l => [l.index, l.index + l[0].length]);
      const named = [...all(HOLDER, context)].some(h =>
        !loans.some(([a, b]) => a <= h.index && h.index + h[0].length <= b)
        && !(/^(?:held|holds)$/i.test(h[0]) && SUBJECT.test(context.slice(Math.max(0, h.index - 40), h.index))))
        || quantities.some(a => left <= a && a < right);
      const tier = !named && TIER.test(text.slice(Math.max(0, start - 20), start)) && /\p{Nd}\s?%/u.test(text.slice(left, right));
      if (TERMS.test(near) || LABEL.test(text.slice(Math.max(0, start - 64), start))
          || ((named || READ.test(context)) && !tier
              && !QUOTE.test(text.slice(Math.max(0, start - 32), start)) && VALUES.test(near))) return true;
    }
    return false;
  };
  const contract = text => [...all(CONTRACT, text)].some(m => {
    const [left, right] = clause(text, m.index, m.index + m[0].length);
    return OWNER.test(window(text, left, right, m.index, m.index + m[0].length, 48));
  });
  const found = [];
  const walk = (node, pointer) => {
    if (Array.isArray(node)) node.forEach((child, index) => walk(child, pointer + '/' + index));
    else if (node && typeof node === 'object') {
      for (const [key, child] of Object.entries(node))
        if (!(typeof child === 'string' && SKIP.test(key))) walk(child, pointer + '/' + key);
    } else if (typeof node === 'string' && node) {
      const quantities = heldStarts(node);
      if (quantities.length || account(node, quantities) || contract(node)) found.push(pointer || '/');
    }
  };
  walk(value, '');
  return found;
}
// END PRIVATE TEXT
