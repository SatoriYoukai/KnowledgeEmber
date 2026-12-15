import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { constants as osConstants, setPriority } from 'node:os';
import path from 'node:path';
import { promises as fs } from 'node:fs';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const FONTSTACK = 'NotoSansCJKsc-Regular';
const FONT_COPYRIGHT = '© 2014-2021 Adobe (http://www.adobe.com/).';
const FONT_COMMIT = 'f8d157532fbfaeda587e826d4cd5b21a49186f7c';
const GENERATOR_COMMIT = '714ccaea67d384717890a3c2c27143dfdd4189b7';
const WASM_COMMIT = 'bab9b243413cb17b66b158d629a4bac2d7299786';
const FONT_BASE = `https://raw.githubusercontent.com/notofonts/noto-cjk/${FONT_COMMIT}/`;
const WASM_BASE = `https://raw.githubusercontent.com/maplibre/font-maker/${WASM_COMMIT}/`;
const PROJECT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const BMP_STARTS = Array.from({ length: 256 }, (_, index) => index * 256);
const SUPPLEMENTARY = {
  start: 181248, end: 181503, ids: [181384, 181396, 181399],
  bytes: 2453, sha256: '246532718ef287d3ba6f5ecda112d28130fc6bdafe6cccb9c3a32c0bfad887fe',
};
const EVIDENCE = [
  { name: 'glyph-nonbmp-browser-qa.json', bytes: 2965, sha256: '16bbacdcb42cebee48b95d528ceb70400a393be20140ab8125276a0f59518a4a' },
  { name: 'glyph-nonbmp-probe-evidence.json', bytes: 1754, sha256: 'fcd20b5a619841abef8c1fcbe9f27566422ff6cd472872d0628aa89d8b19512c' },
  { name: 'glyph-nonbmp-probe.png', bytes: 36100, sha256: '540a0c93f19c18ce511a13baadd1d0851197edd6f91ea661a640e0d902fcd936' },
  { name: 'map-ganlan-nonbmp.png', bytes: 77065, sha256: '57757c0a138f54f0d000c6388359153a69bba3052c8df0a08847f2a2b8cea7d3' },
];
const REQUIRED_STARTS = [...BMP_STARTS, SUPPLEMENTARY.start];
const ASSETS = [
  {
    name: 'NotoSansCJKsc-Regular.otf',
    url: `${FONT_BASE}Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf`,
    bytes: 16437364,
    sha256: '2c76254f6fc379fddfce0a7e84fb5385bb135d3e399294f6eeb6680d0365b74b',
  },
  {
    name: 'sdfglyph.js',
    url: `${WASM_BASE}sdfglyph.js`,
    bytes: 220444,
    sha256: '2d5cce9e20511e3e1798a696b496cfb4fb9c55cd9cceaa73fd77849e1c3d7a64',
  },
  {
    name: 'sdfglyph.wasm',
    url: `${WASM_BASE}sdfglyph.wasm`,
    bytes: 893164,
    sha256: 'de2986e66201499de76f21bb3a649e1f27d7d68af21cb2616dc3a7b25bade691',
  },
  {
    name: 'OFL-1.1.txt',
    url: `${FONT_BASE}Sans/LICENSE`,
    bytes: 4301,
    sha256: '6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2',
  },
  {
    name: 'font-maker-LICENSE.txt',
    url: `https://raw.githubusercontent.com/maplibre/font-maker/${GENERATOR_COMMIT}/LICENSE.txt`,
    bytes: 1552,
    sha256: 'faa89d5c4a6f17829fbd8be4e21a384ba18aeec795f2a6a2b1ceda7a1bf487ef',
  },
];

export function optionsFrom(arguments_) {
  const options = {
    staging: path.join(PROJECT, '.ke', 'staging', 'glyphs'),
    output: path.join(PROJECT, '.ke', 'assets-derived', 'glyphs'),
    plan: false,
    probe: false,
    downloadOnly: false,
    resume: false,
    delaySeconds: 0,
  };
  for (let index = 0; index < arguments_.length; index++) {
    const argument = arguments_[index];
    if (argument === '--plan') options.plan = true;
    else if (argument === '--probe') options.probe = true;
    else if (argument === '--download-only') options.downloadOnly = true;
    else if (argument === '--resume') options.resume = true;
    else if (argument === '--staging') options.staging = arguments_[++index];
    else if (argument === '--output') options.output = arguments_[++index];
    else if (argument === '--delay-seconds') options.delaySeconds = Number(arguments_[++index]);
    else throw new Error(`无法识别参数 ${argument}`);
  }
  for (const directory of [options.staging, options.output]) {
    if (typeof directory !== 'string' || !path.isAbsolute(directory)) {
      throw new Error('暂存和输出目录必须是绝对路径。');
    }
    if (path.resolve(directory) === path.parse(path.resolve(directory)).root) {
      throw new Error('请选用专用目录，不能使用盘根目录。');
    }
  }
  if (options.resume && (options.probe || options.downloadOnly)) {
    throw new Error('续制只适用于正式生成。');
  }
  if (!Number.isFinite(options.delaySeconds) || options.delaySeconds < 0) {
    throw new Error('等待秒数必须是非负数。');
  }
  options.staging = path.resolve(options.staging);
  options.output = path.resolve(options.output);
  const contains = (parent, child) => {
    const rel = path.relative(parent, child);
    return !path.isAbsolute(rel) && rel !== '..' && !rel.startsWith('..' + path.sep);
  };
  if (contains(options.staging, options.output) || contains(options.output, options.staging)) {
    throw new Error('暂存和输出目录不能相同或互相嵌套。');
  }
  return options;
}

async function checkDirectDirectory(directory) {
  let cursor = directory;
  while (path.dirname(cursor) !== cursor) {
    try {
      const stat = await fs.lstat(cursor);
      if (stat.isSymbolicLink() || !stat.isDirectory()) throw new Error('请使用无链接的专用目录。');
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
    cursor = path.dirname(cursor);
  }
}

function sha256(bytes) {
  return createHash('sha256').update(bytes).digest('hex');
}

async function readIfPresent(filename) {
  try { return await fs.readFile(filename); }
  catch (error) {
    if (error.code === 'ENOENT') return null;
    throw error;
  }
}

async function runCurl(arguments_) {
  const command = process.platform === 'win32' ? 'curl.exe' : 'curl';
  return await new Promise((resolve, reject) => {
    const child = spawn(command, arguments_, { stdio: 'inherit', windowsHide: true });
    child.once('error', reject);
    child.once('exit', (code, signal) => {
      if (signal) reject(new Error(`下载被信号 ${signal} 中止。`));
      else resolve(code);
    });
  });
}

async function prepareAsset(asset, directory) {
  const filename = path.join(directory, asset.name);
  const existing = await readIfPresent(filename);
  if (existing) {
    if (existing.length !== asset.bytes || sha256(existing) !== asset.sha256) {
      throw new Error(`已有资产校验失败，请检查 ${filename}`);
    }
    console.log(`已校验 ${asset.name}`);
    return existing;
  }
  const partial = `${filename}.part`;
  const arguments_ = [
    '--disable', '--fail', '--location', '--proto', '=https', '--proto-redir', '=https',
    '--connect-timeout', '20', '--max-time', '900', '--retry', '2',
    '--output', partial,
  ];
  let result = await runCurl([...arguments_, '--continue-at', '-', asset.url]);
  if (result === 33) {
    await fs.rm(partial, { force: true });
    result = await runCurl([...arguments_, asset.url]);
  }
  if (result !== 0) throw new Error(`下载 ${asset.name} 失败，curl 退出码 ${result}。`);
  const bytes = await fs.readFile(partial);
  if (bytes.length !== asset.bytes || sha256(bytes) !== asset.sha256) {
    throw new Error(`下载资产的字节数或 SHA-256 不符 ${partial}`);
  }
  await fs.rename(partial, filename);
  return bytes;
}

function protobufFields(bytes) {
  const fields = new Map();
  let offset = 0;
  function varint() {
    let value = 0;
    let factor = 1;
    for (let count = 0; count < 10; count++) {
      if (offset >= bytes.length) throw new Error('PBF varint 被截断。');
      const byte = bytes[offset++];
      value += (byte & 127) * factor;
      if (!Number.isSafeInteger(value)) throw new Error('PBF 数值超出安全范围。');
      if (byte < 128) return value;
      factor *= 128;
    }
    throw new Error('PBF varint 无效。');
  }
  while (offset < bytes.length) {
    const tag = varint();
    const field = Math.floor(tag / 8);
    const wire = tag % 8;
    if (field === 0) throw new Error('PBF 字段编号无效。');
    let value;
    if (wire === 0) value = varint();
    else if (wire === 2) {
      const length = varint();
      const end = offset + length;
      if (end > bytes.length) throw new Error('PBF 字段被截断。');
      value = bytes.subarray(offset, end);
      offset = end;
    } else throw new Error(`字形 PBF 出现不支持的 wire type ${wire}。`);
    if (!fields.has(field)) fields.set(field, []);
    fields.get(field).push(value);
  }
  return fields;
}

function oneField(fields, key, kind) {
  const values = fields.get(key);
  if (!values || values.length !== 1 || typeof values[0] !== kind) {
    throw new Error(`字形 PBF 字段 ${key} 缺失或无效。`);
  }
  return values[0];
}

function validateGlyphs(bytes, start) {
  const root = protobufFields(bytes);
  const font = protobufFields(oneField(root, 1, 'object'));
  const range = `${start}-${start + 255}`;
  if (oneField(font, 1, 'object').toString('utf8') !== FONTSTACK ||
      oneField(font, 2, 'object').toString('utf8') !== range) {
    throw new Error(`PBF 字体栈或范围不符 ${range}`);
  }
  const ids = new Set();
  for (const encoded of font.get(3) ?? []) {
    const glyph = protobufFields(encoded);
    const id = oneField(glyph, 1, 'number');
    if (id < start || id >= start + 256 || ids.has(id)) {
      throw new Error(`PBF 字形编号无效 ${id}`);
    }
    ids.add(id);
    const width = oneField(glyph, 3, 'number');
    const height = oneField(glyph, 4, 'number');
    for (const field of [5, 6, 7]) oneField(glyph, field, 'number');
    if (width > 0) {
      const bitmap = oneField(glyph, 2, 'object');
      if (bitmap.length !== (width + 6) * (height + 6)) {
        throw new Error(`PBF 位图大小不符 U+${id.toString(16)}`);
      }
    }
  }
  return ids;
}

async function loadGenerator(js, wasm) {
  let ready;
  let failed;
  const initialized = new Promise((resolve, reject) => { ready = resolve; failed = reject; });
  const context = {
    require: createRequire(import.meta.url), process, Buffer, console,
    __dirname: process.cwd(), __filename: 'sdfglyph.js',
    WebAssembly, TextDecoder, TextEncoder, setTimeout, clearTimeout,
  };
  context.Module = {
    wasmBinary: Uint8Array.from(wasm),
    onRuntimeInitialized: () => ready(context.Module),
    onAbort: reason => failed(new Error(`font-maker WASM 中止 ${reason}`)),
  };
  vm.runInNewContext(js.toString('utf8'), context, { filename: 'sdfglyph.js', timeout: 10000 });
  return await initialized;
}

async function writeChecked(filename, bytes) {
  const existing = await readIfPresent(filename);
  if (existing) {
    if (!existing.equals(bytes)) throw new Error(`已有不同内容的生成物 ${filename}`);
    return;
  }
  const temporary = `${filename}.part`;
  await fs.writeFile(temporary, bytes);
  await fs.rename(temporary, filename);
}

async function acquireLock(filename) {
  try { return await fs.open(filename, 'wx'); }
  catch (error) {
    if (error.code !== 'EEXIST') throw error;
    throw new Error(`已有制备锁 ${filename}。请确认旧进程已退出后清理该锁再重试。`);
  }
}

async function verifyPublished(output, assets) {
  const bytes = await readIfPresent(path.join(output, 'glyph-manifest.json'));
  if (!bytes) return null;
  const manifest = JSON.parse(bytes);
  if (manifest.schema !== 1 || manifest.rangeSize !== 256 ||
      manifest.generator?.sourceCommit !== GENERATOR_COMMIT || manifest.generator?.wasmCommit !== WASM_COMMIT ||
      manifest.generator?.license !== 'BSD-3-Clause' || manifest.font?.commit !== FONT_COMMIT ||
      manifest.font?.license !== 'OFL-1.1' ||
      JSON.stringify(manifest.inputs) !== JSON.stringify(ASSETS) || manifest.fontstack !== FONTSTACK ||
      manifest.completeBmp !== true || ![256, 257].includes(manifest.files?.length)) {
    throw new Error(`已有字形清单的版本或固定输入不符 ${output}`);
  }
  let totalBytes = 0;
  let totalGlyphs = 0;
  let emptyRanges = 0;
  for (const [index, record] of manifest.files.entries()) {
    const start = REQUIRED_STARTS[index];
    if (record.path !== `${FONTSTACK}/${start}-${start + 255}.pbf`) throw new Error('已有清单的区段集合不符。');
    const data = await fs.readFile(path.join(output, ...record.path.split('/')));
    const ids = validateGlyphs(data, start);
    if (record.bytes !== data.length || record.sha256 !== sha256(data) ||
        record.glyphs !== ids.size || record.empty !== (ids.size === 0)) {
      throw new Error(`已有字形或清单校验失败 ${record.path}`);
    }
    if (start === SUPPLEMENTARY.start) verifySupplementary(data, ids);
    totalBytes += data.length;
    totalGlyphs += ids.size;
    emptyRanges += ids.size === 0 ? 1 : 0;
  }
  if (totalBytes !== manifest.totalPbfBytes || totalGlyphs !== manifest.totalGlyphs || emptyRanges !== manifest.emptyRanges) {
    throw new Error('已有字形清单汇总值不符。');
  }
  const allowedNames = new Set(REQUIRED_STARTS.map(start => `${start}-${start + 255}.pbf`));
  for (const name of await fs.readdir(path.join(output, FONTSTACK))) {
    if (!allowedNames.has(name)) throw new Error(`已有未知字形文件 ${name}`);
  }
  // A retry may encounter the verified supplementary file before its manifest was committed.
  if (manifest.files.length === 256) {
    const pending = await readIfPresent(path.join(output, FONTSTACK, `${SUPPLEMENTARY.start}-${SUPPLEMENTARY.end}.pbf`));
    if (pending) verifySupplementary(pending, validateGlyphs(pending, SUPPLEMENTARY.start));
  }
  for (const name of ['OFL-1.1.txt', 'font-maker-LICENSE.txt']) {
    const data = await fs.readFile(path.join(output, 'licenses', name));
    if (!data.equals(assets.get(name))) throw new Error(`已有许可校验失败 ${name}`);
  }
  if ((await fs.readFile(path.join(output, 'licenses', 'FONT-COPYRIGHT.txt'), 'utf8')) !== `${FONT_COPYRIGHT}\n`) {
    throw new Error('已有字体版权声明不符。');
  }
  if (manifest.files.length === 257) {
    const batch = manifest.supplementaryBatch;
    const expected = 'batches/nonbmp-181248-181503/batch.json';
    if (batch?.path !== expected) throw new Error('缺少固定非 BMP 批次记录。');
    const data = await fs.readFile(path.join(output, ...expected.split('/')));
    if (data.length !== batch.bytes || sha256(data) !== batch.sha256) throw new Error('非 BMP 批次记录校验失败。');
    const receipt = JSON.parse(data);
    if (receipt.schema !== 1 || receipt.range !== `${SUPPLEMENTARY.start}-${SUPPLEMENTARY.end}` ||
        receipt.requiredCodepoint !== 'U+2C497' || JSON.stringify(receipt.cmapCodepoints) !== JSON.stringify(SUPPLEMENTARY.ids) ||
        receipt.file?.bytes !== SUPPLEMENTARY.bytes || receipt.file?.sha256 !== SUPPLEMENTARY.sha256 || receipt.file?.glyphs !== 3) {
      throw new Error('非 BMP 批次内容与已批准区段不符。');
    }
    if (receipt.previousManifest) {
      const old = receipt.previousManifest;
      const oldPath = 'batches/nonbmp-181248-181503/previous-glyph-manifest.json';
      if (old.path !== oldPath) throw new Error('旧字形清单归档路径不符。');
      const oldBytes = await fs.readFile(path.join(output, ...oldPath.split('/')));
      if (oldBytes.length !== old.bytes || sha256(oldBytes) !== old.sha256) throw new Error('旧字形清单归档校验失败。');
      const oldManifest = JSON.parse(oldBytes);
      if (oldManifest.files?.length !== 256) throw new Error('旧字形清单区段数不符。');
      for (const [index, oldFile] of oldManifest.files.entries()) {
        for (const key of ['path', 'bytes', 'sha256', 'glyphs', 'empty']) {
          if (oldFile[key] !== manifest.files[index][key]) throw new Error('BMP 记录与旧清单归档不符。');
        }
      }
    }
    if (receipt.browserReview === 'pending') {
      if (manifest.browserReview !== 'pending' || receipt.acceptanceScope !== null ||
          !Array.isArray(receipt.browserEvidence) || receipt.browserEvidence.length !== 0) {
        throw new Error('未验收字形批次的状态记录不一致。');
      }
      for (const record of EVIDENCE) {
        if (await readIfPresent(path.join(output, 'batches', 'nonbmp-181248-181503', record.name))) {
          throw new Error('未验收批次中混入历史浏览器证据。');
        }
      }
      console.warn('字形内容已校验，浏览器验收仍待完成。');
    } else for (const record of EVIDENCE) {
      const evidence = await fs.readFile(path.join(output, 'batches', 'nonbmp-181248-181503', record.name));
      if (evidence.length !== record.bytes || sha256(evidence) !== record.sha256) throw new Error(`浏览器证据校验失败 ${record.name}`);
    }
  }
  console.log(`已逐件校验 ${manifest.files.length} 个正式区段，共 ${totalBytes} 字节。`);
  return { manifest, bytes };
}

function verifySupplementary(bytes, ids) {
  if (bytes.length !== SUPPLEMENTARY.bytes || sha256(bytes) !== SUPPLEMENTARY.sha256 ||
      JSON.stringify([...ids]) !== JSON.stringify(SUPPLEMENTARY.ids)) {
    throw new Error('非 BMP 区段与已通过浏览器验收的固定内容不符。');
  }
}

export async function archiveSupplementaryBatch(working, previous, reports = path.join(PROJECT, 'reports', '20261110')) {
  const relative = 'batches/nonbmp-181248-181503';
  const directory = path.join(working, ...relative.split('/'));
  await fs.mkdir(directory, { recursive: true });
  const records = [];
  let browser;
  const inputs = await Promise.all(EVIDENCE.map(record => readIfPresent(path.join(reports, record.name))));
  const pending = inputs.every(data => data === null);
  if (!pending && inputs.some(data => data === null)) throw new Error('历史浏览器证据不完整，已停止归档。');
  if (pending) console.warn('未提供历史浏览器证据，本次生成的字形需要独立浏览器验收。');
  for (const [index, record] of EVIDENCE.entries()) {
    const bytes = inputs[index];
    if (pending) {
      if (await readIfPresent(path.join(directory, record.name))) throw new Error('暂存区有旧版浏览器证据，请另选目录。');
      continue;
    }
    if (bytes.length !== record.bytes || sha256(bytes) !== record.sha256) throw new Error(`固定浏览器证据不符 ${record.name}`);
    if (record.name === 'glyph-nonbmp-browser-qa.json') browser = JSON.parse(bytes);
    await writeChecked(path.join(directory, record.name), bytes);
    records.push({ path: `${relative}/${record.name}`, bytes: bytes.length, sha256: record.sha256 });
  }
  if (!pending && (browser?.probe?.state !== 'ready' || browser.probe.sourceIdentityCount < 1 ||
      !browser.manualProbeGlyphVisible || !browser.originalMap?.visualGlyphVisible ||
      browser.probe.warnings?.length !== 0 || browser.originalMap.warnings?.length !== 0 ||
      browser.sha256 !== SUPPLEMENTARY.sha256)) throw new Error('浏览器条件证据不完整。');
  let previousManifest = null;
  if (previous) {
    await writeChecked(path.join(directory, 'previous-glyph-manifest.json'), previous.bytes);
    previousManifest = { path: `${relative}/previous-glyph-manifest.json`, bytes: previous.bytes.length, sha256: sha256(previous.bytes) };
  }
  const probeScript = await fs.readFile(path.join(PROJECT, 'scripts', 'probe-nonbmp-glyph.mjs'));
  const batch = {
    schema: 1, range: `${SUPPLEMENTARY.start}-${SUPPLEMENTARY.end}`,
    requiredCodepoint: 'U+2C497', need: pending ? null : { label: browser.originalMap.label, coordinate: browser.originalMap.sourceCoordinate },
    cmapCodepoints: SUPPLEMENTARY.ids, file: { bytes: SUPPLEMENTARY.bytes, sha256: SUPPLEMENTARY.sha256, glyphs: 3 },
    browserEvidence: records, acceptanceScope: pending ? null : browser.scope,
    browserReview: pending ? 'pending' : 'historical',
    queriedLabelMismatch: pending ? null : { input: browser.probe.inputLabelCodepoints, queried: browser.probe.queriedLabelCodepoints, matches: browser.probe.queriedLabelMatchesInput },
    producer: { path: 'scripts/prepare-map-glyphs.mjs', sha256: sha256(await fs.readFile(fileURLToPath(import.meta.url))) },
    probeProducer: { path: 'scripts/probe-nonbmp-glyph.mjs', sha256: sha256(probeScript) },
    previousManifest,
  };
  const bytes = Buffer.from(`${JSON.stringify(batch, null, 2)}\n`);
  await writeChecked(path.join(directory, 'batch.json'), bytes);
  return { browserReview: batch.browserReview, path: `${relative}/batch.json`, bytes: bytes.length, sha256: sha256(bytes) };
}

// A partial batch has no trusted manifest yet. Compare a finished range to the
// checkout's locked output before parsing it. Do not adopt .part files or a
// local inventory supplied with the unfinished build.
export async function resumeRange(filename, pin) {
  if (!Array.isArray(pin) || !Number.isSafeInteger(pin[0]) || pin[0] <= 0 ||
      !/^[a-f0-9]{64}$/.test(pin[1])) throw new Error('字形段缺少固定摘要。');
  await checkDirectDirectory(path.dirname(filename));
  let stat;
  try { stat = await fs.lstat(filename); }
  catch (e) {
    if (e.code === 'ENOENT') return null;
    throw e;
  }
  if (!stat.isFile() || stat.isSymbolicLink() || stat.nlink !== 1 || stat.size !== pin[0]) {
    throw new Error('已有字形段类型或长度不符 ' + filename);
  }
  const bytes = await fs.readFile(filename);
  if (sha256(bytes) !== pin[1]) throw new Error('已有字形段摘要不符 ' + filename);
  return bytes;
}

async function generate(options, assets, previous = null) {
  const working = previous ? options.output : path.join(options.staging, options.probe ? 'probe' : 'generated-bmp');
  const fontDirectory = path.join(working, FONTSTACK);
  await fs.mkdir(fontDirectory, { recursive: true });
  await fs.mkdir(path.join(working, 'licenses'), { recursive: true });
  const module = await loadGenerator(assets.get('sdfglyph.js'), assets.get('sdfglyph.wasm'));
  const font = assets.get('NotoSansCJKsc-Regular.otf');
  const fontPointer = module._malloc(font.length);
  if (!fontPointer) throw new Error('font-maker 无法分配字体内存。');
  module.HEAPU8.set(font, fontPointer);
  const stack = module.ccall('create_fontstack', 'number', ['string'], [FONTSTACK]);
  const started = performance.now();
  const files = previous ? [...previous.manifest.files] : [];
  try {
    const locked = options.resume && !previous
      ? JSON.parse(await fs.readFile(path.join(PROJECT, 'config', 'components.json'), 'utf8'))
        .components.find(item => item.id === 'glyphs').fixed
      : null;
    module.ccall('fontstack_add_face', null, ['number', 'number', 'number'], [stack, fontPointer, font.length]);
    const starts = options.probe ? [19968] : previous ? [SUPPLEMENTARY.start] : REQUIRED_STARTS;
    for (const start of starts) {
      const rangeStarted = performance.now();
      const relative = `${FONTSTACK}/${start}-${start + 255}.pbf`;
      const filename = path.join(working, ...relative.split('/'));
      const cached = locked ? await resumeRange(filename, locked[relative]) : null;
      let bytes = cached;
      if (!cached) {
        const encoded = module.ccall('generate_glyph_buffer', 'number', ['number', 'number'], [stack, start]);
        try {
          const pointer = module.ccall('glyph_buffer_data', 'number', ['number'], [encoded]);
          const length = module.ccall('glyph_buffer_size', 'number', ['number'], [encoded]);
          bytes = Buffer.from(module.HEAPU8.subarray(pointer, pointer + length));
        } finally {
          module.ccall('free_glyph_buffer', null, ['number'], [encoded]);
        }
      }
      const ids = validateGlyphs(bytes, start);
      if (start === SUPPLEMENTARY.start) verifySupplementary(bytes, ids);
      if (start === 19968 && (!ids.has('中'.codePointAt(0)) || !ids.has('人'.codePointAt(0)))) {
        throw new Error('中文探针缺少“中”或“人”的实际字形。');
      }
      if (locked && (bytes.length !== locked[relative][0] || sha256(bytes) !== locked[relative][1])) {
        throw new Error('生成的字形段与固定输出不符 ' + relative);
      }
      await writeChecked(filename, bytes);
      files.push({
        path: relative, bytes: bytes.length, sha256: sha256(bytes),
        glyphs: ids.size, empty: ids.size === 0,
        ...(cached ? { reusedVerifiedRange: true } : {}),
        generationMs: Math.round(performance.now() - rangeStarted),
      });
      console.log(`${start}-${start + 255}  ${ids.size} glyphs  ${bytes.length} bytes`);
      await new Promise(resolve => setImmediate(resolve));
    }
  } finally {
    module.ccall('free_fontstack', null, ['number'], [stack]);
    module._free(fontPointer);
  }
  for (const name of ['OFL-1.1.txt', 'font-maker-LICENSE.txt']) {
    await writeChecked(path.join(working, 'licenses', name), assets.get(name));
  }
  await writeChecked(path.join(working, 'licenses', 'FONT-COPYRIGHT.txt'), Buffer.from(`${FONT_COPYRIGHT}\n`));
  const supplementaryBatch = options.probe ? null : await archiveSupplementaryBatch(working, previous);
  const currentGenerationMs = Math.round(performance.now() - started);
  const manifest = {
    schema: 1, fontstack: FONTSTACK, coverage: options.probe ? 'U+4E00-U+4EFF probe' : 'BMP U+0000-U+FFFF and approved U+2C400-U+2C4FF',
    completeBmp: !options.probe, rangeSize: 256, workers: 1,
    generatedAt: new Date().toISOString(), node: process.version,
    generationMs: (previous?.manifest.generationMs ?? 0) + currentGenerationMs,
    latestBatchGenerationMs: currentGenerationMs,
    generator: { sourceCommit: GENERATOR_COMMIT, wasmCommit: WASM_COMMIT, license: 'BSD-3-Clause' },
    font: {
      commit: FONT_COMMIT, license: 'OFL-1.1',
      copyright: FONT_COPYRIGHT,
      checksumSource: `https://github.com/notofonts/noto-cjk/blob/${FONT_COMMIT}/_manifest/spdx_2.2/manifest.spdx.json`,
    },
    inputs: ASSETS,
    totalPbfBytes: files.reduce((total, file) => total + file.bytes, 0),
    totalGlyphs: files.reduce((total, file) => total + file.glyphs, 0),
    emptyRanges: files.filter(file => file.empty).length,
    probe: { range: '19968-20223', requiredCharacters: ['中', '人'], passed: true },
    supplementaryBatch,
    browserReview: supplementaryBatch?.browserReview ?? "pending",
    files,
  };
  const manifestBytes = Buffer.from(`${JSON.stringify(manifest, null, 2)}\n`);
  await fs.writeFile(path.join(working, 'glyph-manifest.json.part'), manifestBytes);
  await fs.rename(path.join(working, 'glyph-manifest.json.part'), path.join(working, 'glyph-manifest.json'));
  console.log(JSON.stringify({ working, totalPbfBytes: manifest.totalPbfBytes, totalGlyphs: manifest.totalGlyphs, generationMs: manifest.generationMs }));
  if (options.probe) return;
  if (previous) {
    console.log(`已追加已批准的非 BMP 区段，原有 ${previous.manifest.files.length} 个区段沿用已校验字节。`);
    return;
  }
  const published = await readIfPresent(path.join(options.output, 'glyph-manifest.json'));
  if (published) {
    const old = JSON.parse(published);
    if (JSON.stringify(old.inputs) !== JSON.stringify(ASSETS) || old.files?.length !== files.length ||
        old.fontstack !== FONTSTACK || old.completeBmp !== true ||
        old.totalPbfBytes !== manifest.totalPbfBytes || old.totalGlyphs !== manifest.totalGlyphs ||
        old.emptyRanges !== manifest.emptyRanges) {
      throw new Error(`已有不同批次的正式字形目录 ${options.output}`);
    }
    for (const [index, file] of files.entries()) {
      const oldFile = old.files[index];
      for (const key of ['path', 'bytes', 'sha256', 'glyphs', 'empty']) {
        if (oldFile[key] !== file[key]) throw new Error(`已有正式字形清单内容不符 ${file.path}`);
      }
      const bytes = await fs.readFile(path.join(options.output, ...file.path.split('/')));
      if (bytes.length !== file.bytes || sha256(bytes) !== file.sha256) {
        throw new Error(`已有正式字形内容不符 ${file.path}`);
      }
    }
    for (const name of ['OFL-1.1.txt', 'font-maker-LICENSE.txt', 'FONT-COPYRIGHT.txt']) {
      const source = await fs.readFile(path.join(working, 'licenses', name));
      const destination = await fs.readFile(path.join(options.output, 'licenses', name));
      if (!source.equals(destination)) throw new Error(`已有正式字形声明内容不符 ${name}`);
    }
    console.log(`正式字形已存在且内容一致 ${options.output}`);
    return;
  }
  try { await fs.access(options.output); throw new Error(`输出目录已存在且无清单 ${options.output}`); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
  await fs.mkdir(path.dirname(options.output), { recursive: true });
  const pending = `${options.output}.pending-${process.pid}`;
  await fs.cp(working, pending, { recursive: true, errorOnExist: true, force: false });
  await fs.rename(pending, options.output);
  console.log(`正式字形准备完成 ${options.output}`);
}

async function main() {
  if (Number(process.versions.node.split('.')[0]) < 24) throw new Error('制作端需要 Node.js 24 或更新版本。');
  const options = optionsFrom(process.argv.slice(2));
  await checkDirectDirectory(options.staging);
  await checkDirectDirectory(options.output);
  if (options.plan) {
    console.log(JSON.stringify({ ...options, inputs: ASSETS }, null, 2));
    return;
  }
  try { setPriority(process.pid, osConstants.priority.PRIORITY_LOW); }
  catch (error) { throw new Error(`无法设置低优先级 ${error.message}`); }
  await fs.mkdir(options.staging, { recursive: true });
  const lockPath = path.join(options.staging, 'prepare-glyphs.lock');
  const lock = await acquireLock(lockPath);
  try {
    await lock.writeFile(`${process.pid}\n`);
    const directory = path.join(options.staging, 'inputs');
    await fs.mkdir(directory, { recursive: true });
    const assets = new Map();
    for (const asset of ASSETS) assets.set(asset.name, await prepareAsset(asset, directory));
    if (options.downloadOnly) return;
    const previous = options.probe ? null : await verifyPublished(options.output, assets);
    if (previous?.manifest.files.length === REQUIRED_STARTS.length) return;
    if (options.delaySeconds > 0) {
      console.log(`资产已校验，等待 ${options.delaySeconds} 秒后以单 worker 生成。`);
      await new Promise(resolve => setTimeout(resolve, options.delaySeconds * 1000));
    }
    await generate(options, assets, previous);
  } finally {
    await lock.close();
    await fs.unlink(lockPath);
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main().catch(error => { console.error(`KE 字形制备失败 ${error.stack ?? error.message}`); process.exitCode = 1; });
