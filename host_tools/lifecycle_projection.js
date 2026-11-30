// Paste alongside STRICT-CORE HELPERS when a lifecycle row cites positions.
function positionSha256(text) {
  const bytes = [];
  for (const char of text) {
    const code = char.codePointAt(0);
    if (code < 128) bytes.push(code);
    else if (code < 2048) bytes.push(192 | code >> 6, 128 | code & 63);
    else if (code < 65536) bytes.push(224 | code >> 12, 128 | code >> 6 & 63, 128 | code & 63);
    else bytes.push(240 | code >> 18, 128 | code >> 12 & 63, 128 | code >> 6 & 63, 128 | code & 63);
  }
  const K = [
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
  ];
  const h = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
  const length = bytes.length;
  bytes.push(128);
  while (bytes.length % 64 !== 56) bytes.push(0);
  for (let i = 7; i >= 0; i--) bytes.push(Math.floor(length * 8 / 2 ** (i * 8)) & 255);
  const rotate = (value, n) => value >>> n | value << (32 - n);
  for (let offset = 0; offset < bytes.length; offset += 64) {
    const w = [];
    for (let i = 0; i < 16; i++) {
      w[i] = bytes[offset + i * 4] << 24 | bytes[offset + i * 4 + 1] << 16
        | bytes[offset + i * 4 + 2] << 8 | bytes[offset + i * 4 + 3];
    }
    for (let i = 16; i < 64; i++) {
      const x = w[i - 15], y = w[i - 2];
      w[i] = (w[i - 16] + (rotate(x, 7) ^ rotate(x, 18) ^ x >>> 3)
        + w[i - 7] + (rotate(y, 17) ^ rotate(y, 19) ^ y >>> 10)) | 0;
    }
    let [a,b,c,d,e,f,g,j] = h;
    for (let i = 0; i < 64; i++) {
      const t1 = (j + (rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25))
        + (e & f ^ ~e & g) + K[i] + w[i]) | 0;
      const t2 = ((rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22))
        + (a & b ^ a & c ^ b & c)) | 0;
      j=g;g=f;f=e;e=d+t1|0;d=c;c=b;b=a;a=t1+t2|0;
    }
    [a,b,c,d,e,f,g,j].forEach((value, i) => { h[i] = h[i] + value | 0; });
  }
  return h.map(value => (value >>> 0).toString(16).padStart(8, '0')).join('');
}

function buildPositionPresence({contractId, rawResponse, observedAt, read}) {
  if (read) {
    rawResponse = read.result;
    observedAt = read.observed_at;
  }
  const id = String(contractId).split('@')[0];
  if (!/^[1-9]\d*$/.test(id)) throw Error('position projection: contractId');
  if (!Number.isFinite(Date.parse(observedAt)) || !/(Z|[+-]\d\d:\d\d)$/.test(observedAt)) {
    throw Error('position projection: ' + (read ? 'read.observed_at' : 'observedAt') + ': ISO time+offset');
  }
  const raw = typeof rawResponse === 'string' ? JSON.parse(rawResponse) : rawResponse;
  const rows = Array.isArray(raw) ? raw : raw?.positions;
  if (!Array.isArray(rows)) throw Error('position projection: positions list required');
  const found = rows.filter(row => row && String(row.conid ?? row.contract_id).split('@')[0] === id);
  if (found.some(row => {
    const quantity = row.position ?? row.quantity ?? row.qty ?? row.contracts;
    return quantity == null || typeof quantity === 'boolean'
      || String(quantity).trim() === '' || !Number.isFinite(Number(quantity));
  })) {
    throw Error('position projection: missing quantity');
  }
  return {tool: 'get_account_positions', result: {
    contract_id: id,
    presence: found.some(row => Number(row.position ?? row.quantity ?? row.qty ?? row.contracts) !== 0)
      ? 'present' : 'absent',
    observed_at: observedAt,
    raw_sha256: positionSha256(typeof rawResponse === 'string' ? rawResponse : JSON.stringify(rawResponse)),
  }};
}
