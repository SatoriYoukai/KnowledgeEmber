import { createHash } from 'node:crypto';
import { promises as fs } from 'node:fs';
import { createRequire } from 'node:module';
import { constants as osConstants, setPriority } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(SCRIPT_DIR, '..');

function resolveArg(flag) {
  const args = process.argv.slice(2);
  let found = null;
  const prefix = `${flag}=`;
  for (let i = 0; i < args.length; i++) {
    const token = args[i];
    if (token === flag) {
      const next = args[i + 1];
      if (next === undefined || next === '' || next.startsWith('--')) {
        throw new Error(`Missing value for option ${flag}`);
      }
      if (found !== null) throw new Error(`Duplicate option ${flag}`);
      found = next;
      i++;
    }
    if (token.startsWith(prefix)) {
      const value = token.slice(prefix.length);
      if (!value) {
        throw new Error(`Missing value for option ${flag}`);
      }
      if (found !== null) throw new Error(`Duplicate option ${flag}`);
      found = value;
    }
  }
  return found;
}

const WORK_ROOT = process.env.KE_WORK_DIR
  ? path.resolve(process.env.KE_WORK_DIR)
  : path.join(REPO_ROOT, '.ke');
let INPUT;
let OUTPUT;
try {
  INPUT = path.resolve(
    resolveArg('--input') ?? process.env.KE_GLYPH_INPUT ?? path.join(WORK_ROOT, 'staging', 'glyphs', 'inputs')
  );
  OUTPUT = path.resolve(
    resolveArg('--output') ?? process.env.KE_GLYPH_OUTPUT ?? path.join(WORK_ROOT, 'staging', 'glyphs-nonbmp')
  );
} catch (error) {
  console.error(error.message);
  process.exit(2);
}
const FONTSTACK = 'NotoSansCJKsc-Regular';
const START = 181248;
const EXPECTED_IDS = [181384, 181396, 181399];
const PINNED = [
  ['NotoSansCJKsc-Regular.otf', 16437364, '2c76254f6fc379fddfce0a7e84fb5385bb135d3e399294f6eeb6680d0365b74b'],
  ['sdfglyph.js', 220444, '2d5cce9e20511e3e1798a696b496cfb4fb9c55cd9cceaa73fd77849e1c3d7a64'],
  ['sdfglyph.wasm', 893164, 'de2986e66201499de76f21bb3a649e1f27d7d68af21cb2616dc3a7b25bade691'],
];

const digest = bytes => createHash('sha256').update(bytes).digest('hex');

function fields(bytes) {
  let offset = 0;
  const result = new Map();
  function varint() {
    let value = 0;
    let multiplier = 1;
    for (let index = 0; index < 10; index++) {
      if (offset >= bytes.length) throw new Error('Truncated PBF varint');
      const byte = bytes[offset++];
      value += (byte & 127) * multiplier;
      if (!Number.isSafeInteger(value)) throw new Error('Invalid PBF integer');
      if (byte < 128) return value;
      multiplier *= 128;
    }
    throw new Error('Invalid PBF varint');
  }
  while (offset < bytes.length) {
    const tag = varint();
    const field = Math.floor(tag / 8);
    const wire = tag % 8;
    if (field === 0) throw new Error('Invalid PBF field');
    let value;
    if (wire === 0) value = varint();
    else if (wire === 2) {
      const length = varint();
      if (offset + length > bytes.length) throw new Error('Truncated PBF field');
      value = bytes.subarray(offset, offset + length);
      offset += length;
    } else throw new Error(`Unexpected PBF wire type ${wire}`);
    if (!result.has(field)) result.set(field, []);
    result.get(field).push(value);
  }
  return result;
}

function one(message, field, type) {
  const values = message.get(field);
  if (values?.length !== 1 || typeof values[0] !== type) throw new Error(`Invalid PBF field ${field}`);
  return values[0];
}

function inspectPbf(bytes) {
  const font = fields(one(fields(bytes), 1, 'object'));
  if (one(font, 1, 'object').toString('utf8') !== FONTSTACK ||
      one(font, 2, 'object').toString('utf8') !== `${START}-${START + 255}`) {
    throw new Error('Unexpected fontstack or range');
  }
  const glyphs = (font.get(3) ?? []).map(encoded => {
    const glyph = fields(encoded);
    const id = one(glyph, 1, 'number');
    const width = one(glyph, 3, 'number');
    const height = one(glyph, 4, 'number');
    const bitmap = one(glyph, 2, 'object');
    if (width === 0 || height === 0 || bitmap.length !== (width + 6) * (height + 6)) {
      throw new Error(`Invalid bitmap for U+${id.toString(16)}`);
    }
    const minimum = Math.min(...bitmap);
    const maximum = Math.max(...bitmap);
    if (minimum >= maximum || maximum <= 128) throw new Error(`Empty glyph bitmap U+${id.toString(16)}`);
    return {
      id, codepoint: `U+${id.toString(16).toUpperCase()}`, width, height,
      leftZigzag: one(glyph, 5, 'number'), topZigzag: one(glyph, 6, 'number'),
      advance: one(glyph, 7, 'number'), bitmapBytes: bitmap.length,
      bitmapMinimum: minimum, bitmapMaximum: maximum, bitmapSha256: digest(bitmap),
    };
  });
  if (JSON.stringify(glyphs.map(glyph => glyph.id).sort((a, b) => a - b)) !== JSON.stringify(EXPECTED_IDS)) {
    throw new Error('PBF glyph IDs do not match the verified cmap');
  }
  return glyphs;
}

async function main() {
  if (Number(process.versions.node.split('.')[0]) < 24) throw new Error('Node.js 24 is required');
  setPriority(process.pid, osConstants.priority.PRIORITY_LOW);
  const inputs = new Map();
  for (const [name, length, sha256] of PINNED) {
    const bytes = await fs.readFile(path.join(INPUT, name));
    if (bytes.length !== length || digest(bytes) !== sha256) throw new Error(`Input verification failed ${name}`);
    inputs.set(name, bytes);
  }
  let ready;
  let failed;
  const initialized = new Promise((resolve, reject) => { ready = resolve; failed = reject; });
  const context = {
    require: createRequire(import.meta.url), process, Buffer, console, WebAssembly,
    TextDecoder, TextEncoder, setTimeout, clearTimeout,
    __dirname: INPUT, __filename: 'sdfglyph.js',
  };
  context.Module = {
    wasmBinary: Uint8Array.from(inputs.get('sdfglyph.wasm')),
    onRuntimeInitialized: () => ready(context.Module),
    onAbort: reason => failed(new Error(`WASM aborted ${reason}`)),
  };
  vm.runInNewContext(inputs.get('sdfglyph.js').toString('utf8'), context, { filename: 'sdfglyph.js', timeout: 10000 });
  const module = await initialized;
  const font = inputs.get('NotoSansCJKsc-Regular.otf');
  const fontPointer = module._malloc(font.length);
  if (!fontPointer) throw new Error('Unable to allocate font memory');
  module.HEAPU8.set(font, fontPointer);
  const stack = module.ccall('create_fontstack', 'number', ['string'], [FONTSTACK]);
  const started = performance.now();
  let bytes;
  try {
    module.ccall('fontstack_add_face', null, ['number', 'number', 'number'], [stack, fontPointer, font.length]);
    const encoded = module.ccall('generate_glyph_buffer', 'number', ['number', 'number'], [stack, START]);
    try {
      const pointer = module.ccall('glyph_buffer_data', 'number', ['number'], [encoded]);
      const length = module.ccall('glyph_buffer_size', 'number', ['number'], [encoded]);
      bytes = Buffer.from(module.HEAPU8.subarray(pointer, pointer + length));
    } finally { module.ccall('free_glyph_buffer', null, ['number'], [encoded]); }
  } finally {
    module.ccall('free_fontstack', null, ['number'], [stack]);
    module._free(fontPointer);
  }
  const glyphs = inspectPbf(bytes);
  const filename = path.join(OUTPUT, FONTSTACK, `${START}-${START + 255}.pbf`);
  await fs.mkdir(path.dirname(filename), { recursive: true });
  try {
    const existing = await fs.readFile(filename);
    if (!existing.equals(bytes)) throw new Error(`Existing probe differs ${filename}`);
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    const temporary = `${filename}.part-${process.pid}`;
    await fs.writeFile(temporary, bytes);
    await fs.rename(temporary, filename);
  }
  const manifest = {
    schema: 1, status: 'generated-probe-browser-pending', fontstack: FONTSTACK,
    range: `${START}-${START + 255}`, requiredCodepoint: 'U+2C497',
    inputs: PINNED.map(([name, bytes, sha256]) => ({ name, bytes, sha256 })),
    fontCommit: 'f8d157532fbfaeda587e826d4cd5b21a49186f7c',
    wasmCommit: 'bab9b243413cb17b66b158d629a4bac2d7299786',
    file: { path: `${FONTSTACK}/${START}-${START + 255}.pbf`, bytes: bytes.length, sha256: digest(bytes) },
    glyphs, generationMs: Math.round(performance.now() - started), node: process.version,
    generatedAt: new Date().toISOString(),
  };
  const pending = path.join(OUTPUT, `probe-manifest.json.part-${process.pid}`);
  await fs.writeFile(pending, `${JSON.stringify(manifest, null, 2)}\n`);
  await fs.rename(pending, path.join(OUTPUT, 'probe-manifest.json'));
  console.log(JSON.stringify(manifest, null, 2));
}

main().catch(error => { console.error(error); process.exitCode = 1; });
