// Zero-dependency ISO/IEC 18004 QR Code SVG generator (byte mode, error correction level M,
// versions 1–10, up to 213 UTF-8 bytes). Pure JS so it works offline and in Node tests.

const EC_M_TABLES = [
  null,
  {size: 21, total: 26, blocks: [[1, 16, 10]], align: []},
  {size: 25, total: 44, blocks: [[1, 28, 16]], align: [6, 18]},
  {size: 29, total: 70, blocks: [[1, 44, 26]], align: [6, 22]},
  {size: 33, total: 100, blocks: [[2, 32, 18]], align: [6, 26]},
  {size: 37, total: 134, blocks: [[2, 43, 24]], align: [6, 30]},
  {size: 41, total: 172, blocks: [[4, 27, 16]], align: [6, 34]},
  {size: 45, total: 196, blocks: [[4, 31, 18]], align: [6, 22, 38]},
  {size: 49, total: 242, blocks: [[2, 38, 22], [2, 39, 22]], align: [6, 24, 42]},
  {size: 53, total: 292, blocks: [[3, 36, 22], [2, 37, 22]], align: [6, 26, 46]},
  {size: 57, total: 346, blocks: [[4, 43, 26], [1, 44, 26]], align: [6, 28, 50]},
];

const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);
(() => {
  let x = 1;
  for (let i = 0; i < 255; i++) {
    GF_EXP[i] = x;
    GF_LOG[x] = i;
    x = (x << 1) ^ (x & 0x80 ? 0x11d : 0);
  }
  for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
})();

function gfMul(a, b) {
  return a === 0 || b === 0 ? 0 : GF_EXP[GF_LOG[a] + GF_LOG[b]];
}

function rsGeneratorPoly(degree) {
  let poly = new Uint8Array([1]);
  for (let i = 0; i < degree; i++) {
    const next = new Uint8Array(poly.length + 1);
    const root = GF_EXP[i];
    for (let j = 0; j < poly.length; j++) {
      next[j] ^= poly[j];
      next[j + 1] ^= gfMul(poly[j], root);
    }
    poly = next;
  }
  return poly;
}

function rsComputeEc(data, ecLen) {
  const gen = rsGeneratorPoly(ecLen);
  const rem = new Uint8Array(ecLen);
  for (let i = 0; i < data.length; i++) {
    const factor = data[i] ^ rem[0];
    rem.copyWithin(0, 1);
    rem[ecLen - 1] = 0;
    if (factor !== 0) {
      for (let j = 0; j < ecLen; j++) rem[j] ^= gfMul(gen[j + 1], factor);
    }
  }
  return rem;
}

function dataCodewordCount(spec) {
  return spec.blocks.reduce((sum, [count, data]) => sum + count * data, 0);
}

function pickVersion(byteLen) {
  for (let v = 1; v < EC_M_TABLES.length; v++) {
    const countBits = v <= 9 ? 8 : 16;
    const totalBits = dataCodewordCount(EC_M_TABLES[v]) * 8;
    if (4 + countBits + byteLen * 8 <= totalBits) return v;
  }
  throw new RangeError('URL is too long for QR version 10 (max 213 UTF-8 bytes).');
}

function encodeData(bytes, version, spec) {
  const bits = [];
  const push = (val, len) => {
    for (let i = len - 1; i >= 0; i--) bits.push((val >>> i) & 1);
  };
  push(0b0100, 4); // byte mode
  push(bytes.length, version <= 9 ? 8 : 16);
  for (const b of bytes) push(b, 8);
  const capacity = dataCodewordCount(spec) * 8;
  push(0, Math.min(4, capacity - bits.length));
  while (bits.length % 8 !== 0) bits.push(0);
  const codewords = [];
  for (let i = 0; i < bits.length; i += 8) {
    let byte = 0;
    for (let j = 0; j < 8; j++) byte = (byte << 1) | bits[i + j];
    codewords.push(byte);
  }
  const pads = [0xec, 0x11];
  for (let p = 0; codewords.length < capacity / 8; p++) codewords.push(pads[p & 1]);

  const dataBlocks = [];
  const ecBlocks = [];
  let offset = 0;
  for (const [count, dataLen, ecLen] of spec.blocks) {
    for (let i = 0; i < count; i++) {
      const slice = Uint8Array.from(codewords.slice(offset, offset + dataLen));
      offset += dataLen;
      dataBlocks.push(slice);
      ecBlocks.push(rsComputeEc(slice, ecLen));
    }
  }
  const out = [];
  const maxData = Math.max(...dataBlocks.map(b => b.length));
  for (let i = 0; i < maxData; i++) {
    for (const b of dataBlocks) if (i < b.length) out.push(b[i]);
  }
  const maxEc = Math.max(...ecBlocks.map(b => b.length));
  for (let i = 0; i < maxEc; i++) {
    for (const b of ecBlocks) if (i < b.length) out.push(b[i]);
  }
  return out;
}

function formatBits(mask) {
  // EC level M = 0b00
  const data = (0b00 << 3) | mask;
  let rem = data << 10;
  for (let i = 4; i >= 0; i--) {
    if (rem & (1 << (i + 10))) rem ^= 0x537 << i;
  }
  return ((data << 10) | rem) ^ 0x5412;
}

function versionBits(version) {
  let rem = version << 12;
  for (let i = 5; i >= 0; i--) {
    if (rem & (1 << (i + 12))) rem ^= 0x1f25 << i;
  }
  return (version << 12) | rem;
}

function buildBaseMatrix(version, spec) {
  const n = spec.size;
  const grid = Array.from({length: n}, () => new Int8Array(n).fill(-1));
  const reserved = Array.from({length: n}, () => new Uint8Array(n));
  const set = (r, c, v) => { grid[r][c] = v ? 1 : 0; reserved[r][c] = 1; };

  const finder = (tr, tc) => {
    for (let dr = -1; dr <= 7; dr++) {
      for (let dc = -1; dc <= 7; dc++) {
        const r = tr + dr, c = tc + dc;
        if (r < 0 || r >= n || c < 0 || c >= n) continue;
        const on = (dr >= 0 && dr <= 6 && (dc === 0 || dc === 6))
          || (dc >= 0 && dc <= 6 && (dr === 0 || dr === 6))
          || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4);
        set(r, c, on);
      }
    }
  };
  finder(0, 0);
  finder(0, n - 7);
  finder(n - 7, 0);

  for (let i = 8; i < n - 8; i++) {
    set(6, i, i % 2 === 0);
    set(i, 6, i % 2 === 0);
  }
  set(4 * version + 9, 8, 1); // dark module

  // Alignment patterns
  for (const cr of spec.align) {
    for (const cc of spec.align) {
      if ((cr === 6 && cc === 6) || (cr === 6 && cc === n - 7) || (cr === n - 7 && cc === 6)) continue;
      for (let dr = -2; dr <= 2; dr++) {
        for (let dc = -2; dc <= 2; dc++) {
          const on = Math.max(Math.abs(dr), Math.abs(dc)) !== 1;
          set(cr + dr, cc + dc, on);
        }
      }
    }
  }

  // Reserve format info cells
  for (let i = 0; i <= 8; i++) {
    if (i !== 6) {
      reserved[8][i] = 1;
      reserved[i][8] = 1;
    }
  }
  for (let i = 0; i < 8; i++) reserved[8][n - 1 - i] = 1;
  for (let i = 0; i < 7; i++) reserved[n - 1 - i][8] = 1;

  // Version info for v >= 7
  if (version >= 7) {
    const bits = versionBits(version);
    for (let i = 0; i < 18; i++) {
      const bit = (bits >>> i) & 1;
      const a = Math.floor(i / 3), b = (i % 3) + n - 11;
      set(a, b, bit);
      set(b, a, bit);
    }
  }
  return {grid, reserved};
}

function maskFn(mask, r, c) {
  switch (mask) {
    case 0: return (r + c) % 2 === 0;
    case 1: return r % 2 === 0;
    case 2: return c % 3 === 0;
    case 3: return (r + c) % 3 === 0;
    case 4: return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
    case 5: return ((r * c) % 2) + ((r * c) % 3) === 0;
    case 6: return (((r * c) % 2) + ((r * c) % 3)) % 2 === 0;
    case 7: return (((r + c) % 2) + ((r * c) % 3)) % 2 === 0;
    default: return false;
  }
}

function applyFormat(grid, n, mask) {
  const bits = formatBits(mask);
  const coords1 = [
    [8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8],
    [7, 8], [5, 8], [4, 8], [3, 8], [2, 8], [1, 8], [0, 8],
  ];
  const coords2 = [
    [n - 1, 8], [n - 2, 8], [n - 3, 8], [n - 4, 8], [n - 5, 8], [n - 6, 8], [n - 7, 8],
    [8, n - 8], [8, n - 7], [8, n - 6], [8, n - 5], [8, n - 4], [8, n - 3], [8, n - 2], [8, n - 1],
  ];
  for (let i = 0; i < 15; i++) {
    const bit = (bits >>> i) & 1;
    const [r1, c1] = coords1[i];
    const [r2, c2] = coords2[i];
    grid[r1][c1] = bit;
    grid[r2][c2] = bit;
  }
}

function penalty(grid, n) {
  let score = 0;
  // Run lengths
  for (let i = 0; i < n; i++) {
    for (let dir = 0; dir < 2; dir++) {
      let runColor = -1, runLen = 0;
      for (let j = 0; j < n; j++) {
        const v = dir === 0 ? grid[i][j] : grid[j][i];
        if (v === runColor) runLen++;
        else {
          if (runLen >= 5) score += runLen - 2;
          runColor = v;
          runLen = 1;
        }
      }
      if (runLen >= 5) score += runLen - 2;
    }
  }
  // 2x2 blocks
  for (let r = 0; r < n - 1; r++) {
    for (let c = 0; c < n - 1; c++) {
      const v = grid[r][c];
      if (v === grid[r][c + 1] && v === grid[r + 1][c] && v === grid[r + 1][c + 1]) score += 3;
    }
  }
  return score;
}

/** Encode `text` into a QR code matrix ({version, size, modules}). */
export function encodeQR(text) {
  const bytes = new TextEncoder().encode(String(text));
  const version = pickVersion(bytes.length);
  const spec = EC_M_TABLES[version];
  const n = spec.size;
  const codewords = encodeData(bytes, version, spec);
  const bitStream = [];
  for (const cw of codewords) {
    for (let i = 7; i >= 0; i--) bitStream.push((cw >>> i) & 1);
  }
  const {grid: base, reserved} = buildBaseMatrix(version, spec);

  let best = null;
  let bestScore = Infinity;
  for (let mask = 0; mask < 8; mask++) {
    const grid = base.map(row => Int8Array.from(row));
    let bi = 0;
    for (let right = n - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < n; vert++) {
        const r = ((Math.floor((n - 1 - right) / 2) + (right < 6 ? 1 : 0)) % 2 === 0) ? n - 1 - vert : vert;
        for (let dx = 0; dx < 2; dx++) {
          const c = right - dx;
          if (reserved[r][c]) continue;
          const bit = bi < bitStream.length ? bitStream[bi++] : 0;
          grid[r][c] = bit ^ (maskFn(mask, r, c) ? 1 : 0);
        }
      }
    }
    applyFormat(grid, n, mask);
    const s = penalty(grid, n);
    if (s < bestScore) { bestScore = s; best = grid; }
  }
  return {version, size: n, modules: best};
}

/** Render a crisp, accessible QR code SVG with a 4-module quiet zone. */
export function renderQrSvg(text, {label = 'QR code linking to the public verification receipt', px = 196} = {}) {
  const {size, modules} = encodeQR(text);
  const quiet = 4;
  const total = size + quiet * 2;
  let path = '';
  for (let r = 0; r < size; r++) {
    for (let c = 0; c < size; c++) {
      if (modules[r][c]) path += `M${c + quiet},${r + quiet}h1v1h-1z`;
    }
  }
  const safeLabel = String(label).replace(/[&<>"']/g, ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" width="${px}" height="${px}" role="img" aria-label="${safeLabel}" shape-rendering="crispEdges"><rect width="${total}" height="${total}" fill="#ffffff"/><path d="${path}" fill="#18324A"/></svg>`;
}

