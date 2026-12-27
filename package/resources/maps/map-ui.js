import * as maplibregl from "../vendor/maplibre/maplibre-gl.mjs";

const mapStatus = document.getElementById("map-status");
const pmtiles = window.pmtiles;
const fontstack = "NotoSansCJKsc-Regular";
const WGS84_WARNING =
  "本离线底图使用国际标准 WGS-84，与手机原生 GPS 吻合；请勿直接叠加高德/腾讯 GCJ-02 坐标，否则会偏移 300–500 米。";

// Only disks with no region manifest may use the legacy, fixed Zhejiang map.
const DEFAULT_REGION = {
  region_id: "zhejiang",
  name: "浙江省",
  en_name: "Zhejiang",
  archive: "zhejiang.pmtiles",
  poi_index: null,
  poi_count: 0,
  snapshot_date: "2026-11-09",
  zooms: [0, 15],
  bbox: [118.022407, 27.0449372, 123.3936224, 31.1825784],
  center: [120.65, 29.25],
  default_zoom: 6.7,
  gcj02_warning: WGS84_WARNING,
  presets: [
    {id: "province", label: "浙江全省", aliases: ["浙江省", "全省", "Zhejiang"], center: [120.65, 29.25], zoom: 6.7, is_overview: true},
    {id: "hangzhou", label: "杭州", aliases: ["杭州市"], center: [120.155, 30.274], zoom: 11},
    {id: "jinhua", label: "金华", aliases: ["金华市"], center: [119.65, 29.079], zoom: 11},
    {id: "zhoushan", label: "舟山", aliases: ["舟山市"], center: [122.207, 29.985], zoom: 11},
    {id: "shengsi", label: "嵊泗", aliases: ["嵊泗县"], center: [122.45, 30.726], zoom: 11},
  ],
};

let activeRegion, overviewView;
let views = {};
let presets = {};
let poiItems = [];
let poiNotice = null;

function applyRegionConfig(region) {
  activeRegion = region;
  overviewView = {center: region.center, zoom: region.default_zoom};
  views = Object.create(null);
  presets = Object.create(null);
  let hasOverview = false;
  for (const item of region.presets) {
    const view = item.is_overview ? overviewView : {center: item.center, zoom: item.zoom ?? 11};
    if (item.is_overview) hasOverview = true;
    views[item.id] = view;
    const names = [item.label, ...(Array.isArray(item.aliases) ? item.aliases : [])]
      .filter(name => typeof name === "string" && name.trim());
    presets[item.id] = names.length ? names : [item.id];
  }
  if (!hasOverview) {
    views.overview = overviewView;
    presets.overview = [region.name + "全区", region.name, "全区"];
  }
}

const byId = id => document.getElementById(id);

const nonempty = value => typeof value === "string" && value.trim() !== "";
const isId = value => typeof value === "string" && /^[a-z0-9][a-z0-9_-]{0,47}$/.test(value);
const validZoom = value => Number.isFinite(value) && value >= 0 && value <= 24;
const validDate = date => typeof date === "string" && /^\d{4}-\d\d-\d\d$/.test(date) &&
  Number.isFinite(Date.parse(date)) && new Date(date).toISOString().slice(0, 10) === date;
const inBounds = ([west, south, east, north], point) =>
  Array.isArray(point) && point.length === 2 && point.every(Number.isFinite) &&
  west <= point[0] && point[0] <= east && south <= point[1] && point[1] <= north;
const validLabels = item =>
  (item.aliases === undefined || (Array.isArray(item.aliases) && item.aliases.every(nonempty))) &&
  (item.zoom === undefined || validZoom(item.zoom)) &&
  (item.note === undefined || typeof item.note === "string") &&
  (item.coord_precision === undefined || nonempty(item.coord_precision));

function isSafeLocalFile(name) {
  return typeof name === "string" && !name.includes("..") && !name.endsWith(".") &&
    /^(?:batches\/[a-z0-9][a-z0-9_-]{0,63}\/)?[a-z0-9][a-z0-9._-]{0,127}$/.test(name);
}

function localMapURL(name) {
  if (!isSafeLocalFile(name)) throw new Error("Invalid map file");
  const url = new URL(name, location.href);
  if (!["http:", "https:"].includes(url.protocol) || url.origin !== location.origin ||
      url.username || url.password || url.pathname !== new URL(".", location.href).pathname + name) {
    throw new Error("Map file must be in the current map directory");
  }
  return url;
}

function isValidRegionManifest(data) {
  if (!data || data.crs !== "WGS-84" || (data.dry_run !== undefined && data.dry_run !== false) ||
      !isId(data.region_id) || !nonempty(data.name) || !nonempty(data.batch_id) ||
      !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(data.batch_id) ||
      !Number.isSafeInteger(data.poi_count) || data.poi_count < 0 ||
      (data.snapshot_date != null && !validDate(data.snapshot_date))) return false;
  if (!Array.isArray(data.bbox) || data.bbox.length !== 4 || !data.bbox.every(Number.isFinite)) return false;
  const [west, south, east, north] = data.bbox;
  if (!(west >= -180 && west < east && east <= 180 &&
        south >= -85.0511 && south < north && north <= 85.0511) ||
      !inBounds(data.bbox, data.center) ||
      [data.default_zoom, data.zoom, data.minzoom, data.maxzoom].some(z => z !== undefined && !validZoom(z)) ||
      data.minzoom > data.maxzoom) return false;
  if (data.zooms !== undefined && !(Array.isArray(data.zooms) && data.zooms.length === 2 &&
      data.zooms.every(z => validZoom(z) && Number.isInteger(z)) && data.zooms[0] <= data.zooms[1])) return false;

  // Never mix flat files with a batch or follow a path into a different batch.
  if (!isSafeLocalFile(data.archive)) return false;
  const prefix = data.archive.includes("/") ? `batches/${data.batch_id}/` : "";
  const inBatch = (name, extension) => isSafeLocalFile(name) &&
    name.slice(0, name.lastIndexOf("/") + 1) === prefix && name.endsWith(extension);
  if (!inBatch(data.archive, ".pmtiles") ||
      (data.poi_index === null ? data.poi_count !== 0 : !inBatch(data.poi_index, ".json")) ||
      (data.boundary_file !== undefined && !inBatch(data.boundary_file, ".geojson"))) return false;
  // Published batches always have an integrity record for each artifact.
  // Dropping the records must not turn a batch into a legacy flat-file set.
  if (prefix && (!data.delivery_unit || data.archive !== prefix + data.region_id + ".pmtiles" ||
      data.boundary_file !== prefix + data.region_id + "-region.geojson" ||
      (data.poi_index !== null && data.poi_index !== prefix + "poi-index.json"))) return false;
  if (data.poi_index !== null && !data.delivery_unit) return false;
  if (data.delivery_unit !== undefined) {
    const files = {archive: data.archive, boundary: data.boundary_file, poi_index: data.poi_index};
    for (const [key, file] of Object.entries(files)) {
      const meta = data.delivery_unit?.[key];
      if (file === null && meta === undefined) continue;
      if (!file || !meta || meta.file !== file || meta.batch_id !== data.batch_id ||
          meta.region_id !== data.region_id || !Number.isSafeInteger(meta.bytes) || meta.bytes < 1 ||
          typeof meta.sha256 !== "string" || !/^[a-f0-9]{64}$/.test(meta.sha256) ||
          (key === "poi_index" && meta.count !== undefined && meta.count !== data.poi_count)) return false;
    }
  }

  if (!Array.isArray(data.presets) || !data.presets.length) return false;
  const ids = new Set();
  let overviews = 0;
  for (const item of data.presets) {
    if (!item || !isId(item.id) || ids.has(item.id) || !nonempty(item.label) ||
        !validLabels(item) || !inBounds(data.bbox, item.center) ||
        (item.is_overview !== undefined && typeof item.is_overview !== "boolean")) return false;
    ids.add(item.id);
    if (item.is_overview) overviews++;
  }
  return overviews <= 1;
}

const localRequest = {cache: "no-store", mode: "same-origin", redirect: "error"};
const styleURL = new URL("../vendor/basemaps/style-light-zh.json", location.href);

// FIPS 180-4 SHA-256 for non-secure HTTP origins with no SubtleCrypto.
// POI files are capped at 16 MiB, so the high word of the bit length is zero.
function sha256Fallback(bytes) {
  const k = [
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
  ];
  const state = new Uint32Array([
    0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19,
  ]);
  const w = new Uint32Array(64);
  const rotate = (x, n) => (x >>> n) | (x << (32 - n));
  const padded = new Uint8Array(Math.ceil((bytes.byteLength + 9) / 64) * 64);
  const view = new DataView(padded.buffer);
  padded.set(new Uint8Array(bytes));
  padded[bytes.byteLength] = 0x80;
  view.setUint32(padded.length - 4, bytes.byteLength * 8);
  for (let offset = 0; offset < padded.length; offset += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4);
    for (let i = 16; i < 64; i++) {
      const x = w[i-15], y = w[i-2];
      const s0 = rotate(x, 7) ^ rotate(x, 18) ^ (x >>> 3);
      const s1 = rotate(y, 17) ^ rotate(y, 19) ^ (y >>> 10);
      w[i] = w[i-16] + s0 + w[i-7] + s1;
    }
    let [a,b,c,d,e,f,g,h] = state;
    for (let i = 0; i < 64; i++) {
      const t1 = h + (rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25)) + ((e & f) ^ (~e & g)) + k[i] + w[i];
      const t2 = (rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
      h = g; g = f; f = e; e = (d + t1) | 0;
      d = c; c = b; b = a; a = (t1 + t2) | 0;
    }
    state[0] += a; state[1] += b; state[2] += c; state[3] += d;
    state[4] += e; state[5] += f; state[6] += g; state[7] += h;
  }
  state.forEach((word, i) => view.setUint32(i * 4, word));
  return padded.slice(0, 32);
}

// Match BundleCapabilities.ReadJson. JSON.parse validates the grammar but
// discards duplicate properties, so check object keys before parsing the tree.
function parseMapJson(bytes) {
  const text = new TextDecoder("utf-8", {fatal: true}).decode(bytes);
  const stack = [];
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === "{" || ch === "[") {
      if (stack.length === 32) throw new Error("Map JSON depth exceeds 32");
      stack.push(ch === "{" ? new Set() : null);
    } else if (ch === "}" || ch === "]") {
      if (!stack.length || (stack.pop() === null) !== (ch === "]")) throw new Error("Invalid map JSON");
    } else if (ch === '"') {
      const start = i;
      while (++i < text.length && text[i] !== '"') {
        if (text[i] === "\\") i++;
      }
      if (i >= text.length) throw new Error("Unterminated map JSON string");
      let next = i + 1;
      while (next < text.length && " \t\n\r".includes(text[next])) next++;
      if (text[next] === ":") {
        const keys = stack[stack.length - 1];
        const key = JSON.parse(text.slice(start, i + 1)); // compare decoded escapes
        if (!keys || keys.has(key)) throw new Error("Duplicate or invalid map JSON key");
        keys.add(key);
      }
    }
  }
  return JSON.parse(text);
}

async function loadRegionManifest() {
  const url = localMapURL("region-manifest.json");
  let response;
  try {
    response = await fetch(url, localRequest);
  } catch (error) {
    // The legacy style-only adapter has no HTTP Response and rejects any
    // address other than its one style URL. Browser fetch errors must propagate.
    if (typeof Response === "undefined" && error?.actual === url.href && error.expected === styleURL.href) {
      return DEFAULT_REGION;
    }
    throw error;
  }
  if (response.status === 404) return DEFAULT_REGION;
  if (!response.ok || (response.status !== undefined && response.status !== 200)) {
    throw new Error(`Manifest HTTP ${response.status}`);
  }
  const bytes = await response.arrayBuffer();
  if (bytes.byteLength < 2 || bytes.byteLength > 256 * 1024) throw new Error("Manifest byte length mismatch");
  const data = parseMapJson(bytes);
  if (data?.dry_run === true) throw new Error("dry_run");
  if (!isValidRegionManifest(data)) throw new Error("Invalid region-manifest.json");
  return {
    ...data,
    en_name: nonempty(data.en_name) ? data.en_name : data.region_id,
    zooms: data.zooms ?? [0, 14],
    default_zoom: data.default_zoom ?? 7,
  };
}

function validPoi(item, bbox) {
  if (!item || !nonempty(item.name) || !validLabels(item) || !inBounds(bbox, [item.lng, item.lat])) return false;
  if ((item.category !== undefined && !nonempty(item.category)) ||
      (item.category_label !== undefined && !nonempty(item.category_label))) return false;
  const emergency = String(item.osm_tags?.emergency || "").toLowerCase().split(";").map(tag => tag.trim());
  if (emergency.includes("water_tank") && item.category !== "fire_water_tank") return false;
  if (item.category !== "emergency_shelter") return true;
  const v = item.verification;
  const evidence = value => nonempty(value) && !/^(?:待核|待核验|未核验|不详|未知|unknown|pending|n\/a|-)$/i.test(value.trim());
  return v?.status === "verified" && evidence(v.authority) && evidence(v.record_id) && validDate(v.verified_date);
}

async function loadPoiIndex(region) {
  if (region.poi_index === null) return [];
  const response = await fetch(localMapURL(region.poi_index), localRequest);
  if (!response.ok || (response.status !== undefined && response.status !== 200)) {
    throw new Error(`POI HTTP ${response.status}`);
  }
  const meta = region.delivery_unit?.poi_index;
  if (!meta) throw new Error("Missing POI integrity record");
  const bytes = await response.arrayBuffer();
  if (bytes.byteLength < 2 || bytes.byteLength > 16 * 1024 * 1024 ||
      bytes.byteLength !== meta.bytes) {
    throw new Error("POI byte length mismatch");
  }
  const subtle = globalThis.crypto?.subtle;
  const digest = subtle?.digest
    ? new Uint8Array(await subtle.digest("SHA-256", bytes))
    : sha256Fallback(bytes);
  const hex = Array.from(digest, n => n.toString(16).padStart(2, "0")).join("");
  if (hex !== meta.sha256) throw new Error("POI SHA-256 mismatch");
  const data = parseMapJson(bytes);
  if (!data || data.crs !== "WGS-84" || data.region_id !== region.region_id ||
      data.batch_id !== region.batch_id || data.count !== region.poi_count || !Array.isArray(data.items) ||
      data.items.length !== data.count || !data.items.every(item => validPoi(item, region.bbox))) {
    throw new Error("Invalid or mismatched poi-index.json");
  }
  return data.items;
}

function updateRegionChrome(region, map) {
  const noticeEl = byId("wgs84-notice");
  if (noticeEl) noticeEl.textContent = "坐标系提示（WGS-84）：" + WGS84_WARNING;
  const displayTitle = region.name.endsWith("离线地图") ? region.name : region.name + "离线地图";
  if (typeof document.title === "string") document.title = displayTitle + " · 智识火种 KE";
  const titleEl = byId("map-title");
  if (titleEl) titleEl.textContent = displayTitle;
  const paperTitleEl = byId("paper-title");
  if (paperTitleEl) paperTitleEl.textContent = displayTitle;
  const eyebrowEl = byId("map-eyebrow");
  if (eyebrowEl) eyebrowEl.textContent = `${region.en_name.toUpperCase()} / OFFLINE MAP · WGS-84`;
  const dateEl = byId("map-date");
  if (dateEl) {
    if (region.snapshot_date) {
      dateEl.textContent = region.snapshot_date;
      if (typeof dateEl.setAttribute === "function") dateEl.setAttribute("datetime", region.snapshot_date);
    } else {
      dateEl.textContent = "来源日期待核对";
      if (typeof dateEl.removeAttribute === "function") dateEl.removeAttribute("datetime");
    }
  }
  const detailEl = byId("map-meta-detail");
  if (detailEl) detailEl.textContent = `${region.name}范围裁切 · 瓦片 z${region.zooms[0]}–${region.zooms[1]} · WGS-84`;
  const toolbar = byId("preset-toolbar");
  if (toolbar && typeof toolbar.replaceChildren === "function") {
    const label = document.createElement("span");
    label.textContent = "快速定位";
    toolbar.replaceChildren();
    toolbar.append(label);
    for (const item of region.presets) {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.view = item.id;
      button.textContent = item.label;
      button.addEventListener("click", () => {
        const view = views[item.id];
        if (view) jump(map, view);
      });
      toolbar.append(button);
    }
  }
}

// Compute an overview zoom that keeps all corners of the active region's WGS-84 bbox
// inside the viewport, with margin on all sides including on tall phone screens.
function overview(element) {
  const w = element.clientWidth, h = element.clientHeight;
  if (!(w > 0 && h > 0)) return overviewView;
  const [lng, lat] = overviewView.center;
  const [minLng, minLat, maxLng, maxLat] = activeRegion.bbox;
  const y = degrees => Math.asinh(Math.tan(degrees * Math.PI / 180)) / (2 * Math.PI);
  const dx = Math.max(lng - minLng, maxLng - lng) / 360;
  const dy = Math.max(y(lat) - y(minLat), y(maxLat) - y(lat));
  if (!(dx > 0 && dy > 0)) return overviewView;
  const z = Math.log2(0.93 * Math.min(w / dx, h / dy) / 1024);
  return {center: overviewView.center, zoom: Math.max(0, z), bearing: 0, pitch: 0, roll: 0};
}

function jump(map, view) {
  map.jumpTo(view === overviewView ? overview(map.getCanvas()) : view);
}

// Strict single-character Traditional -> Simplified lookup table.
const simplified = Object.fromEntries(
  [
    "華华", "縣县", "鄉乡", "鎮镇", "區区", "東东", "門门", "臺台", "溫温", "寧宁",
    "興兴", "夢梦", "橋桥", "龍龙", "陽阳", "廣广", "義义", "烏乌", "諸诸", "紹绍",
    "麗丽", "餘余", "蘭兰", "樂乐", "雲云", "遠远", "灣湾", "嶺岭", "莊庄", "鹽盐",
    "頭头", "醫医", "場场", "難难", "處处", "鐵铁", "機机", "園园", "館馆", "樞枢",
    "紐纽", "護护", "慶庆", "漢汉", "滬沪", "蘇苏", "陝陕", "粵粤", "閩闽", "廈厦",
    "體体", "車车", "網网", "點点", "儲储", "應应", "緊紧",
    "匯汇", "閔闵", "陸陆", "庫库", "黃黄", "無无", "錫锡", "瀘泸", "綿绵", "雞鸡", "樓楼", "藥药",
  ]
    .filter(pair => [...pair].length === 2)
    .map(pair => [...pair])
);

function placeKey(text) {
  return [...String(text || "").normalize("NFKC").toLowerCase().replace(/\s/g, "")]
    .map(ch => simplified[ch] ?? ch).join("");
}

function placeBaseKey(text) {
  const normalized = placeKey(text);
  const stripped = normalized.replace(/(特别行政区|自治区|自治州|市|县|区|省)$/, "");
  return stripped.length >= 2 ? stripped : normalized;
}

// Rank by positive names only. Notes may explicitly *deny* a location or
// function, so they are shown to readers but never used as search keys.
function placeRank(key, names, categories = []) {
  const normalized = names.map(placeKey);
  if (normalized.includes(key)) return 0;
  if (normalized.some(name => name.includes(key))) return 1;
  if (categories.some(name => placeKey(name).includes(key))) return 2;
  return -1;
}

function referenceDetails(item, fallbackPrecision, verification = null) {
  const precision = item.coord_precision || fallbackPrecision;
  const check = verification
    ? `场所身份已核验（${verification.authority}，${verification.record_id}，${verification.verified_date}），开放情况待查`
    : "现场状态未核验";
  const kind = precision === "viewport_center" ? "视图中心" : precision === "landmark_reference" ? "参考点" : "坐标精度";
  return [check, `${kind}（${precision}）`, item.note].filter(Boolean).join(" · ");
}

function findPlaces(map, layers, key) {
  const candidates = [];
  function add(rank, priority, names, label, view) {
    const keys = new Set(names.map(placeBaseKey));
    candidates.push({rank, priority, keys, primary: placeBaseKey(names[0]), label, view});
  }
  for (const [id, names] of Object.entries(presets)) {
    const rank = placeRank(key, names);
    if (rank < 0) continue;
    const view = views[id];
    const item = activeRegion.presets.find(p => p.id === id) || {};
    const detail = referenceDetails(item, view === overviewView ? "viewport_center" : "landmark_reference");
    const coords = view.center.map(n => n.toFixed(4)).join(", ");
    add(rank, view === overviewView ? 3 : 2, names, `${names[0]} · 预设 ${coords} · ${detail}`, view);
  }
  for (const poi of poiItems) {
    const names = [poi.name, ...(poi.aliases || [])];
    const category = poi.category === "fire_water_tank" ? "消防储水设施" :
      poi.category_label || poi.category || "参考地标";
    const rank = placeRank(key, names, [category, poi.category]);
    if (rank < 0) continue;
    const verification = poi.category === "emergency_shelter" ? poi.verification : null;
    const label = `${poi.name} · ${category} · 参考索引 ${poi.lng.toFixed(4)}, ${poi.lat.toFixed(4)}`;
    add(rank, 0, names, label + " · " + referenceDetails(poi, "未标明", verification),
        {center: [poi.lng, poi.lat], zoom: poi.zoom ?? 13});
  }
  if (layers.length) {
    const {clientWidth, clientHeight} = map.getCanvas();
    for (const feature of map.queryRenderedFeatures({layers})) {
      const p = feature.properties;
      if (!layers.includes(feature.layer?.id) || feature.geometry?.type !== "Point" ||
          !["locality", "neighbourhood", "macrohood"].includes(p?.kind)) continue;
      const names = [p["name:zh-Hans"], p["name:zh"], p.name, p["name:zh-Hant"], p.name2, p.name3, p["name:en"]]
        .filter(nonempty);
      const rank = placeRank(key, names);
      if (rank < 0) continue;
      const [lng, lat] = feature.geometry.coordinates;
      if (!Number.isFinite(lng) || !Number.isFinite(lat) || Math.abs(lng) > 180 || Math.abs(lat) > 90) continue;
      const point = map.project([lng, lat]);
      if (!(point.x >= 0 && point.x < clientWidth && point.y >= 0 && point.y < clientHeight)) continue;
      const label = names[0] + " · 本屏 " + lng.toFixed(4) + ", " + lat.toFixed(4);
      add(rank, 1, names, label, {center: [lng, lat]});
    }
  }

  // Rank the entire candidate set before deduplicating or limiting the list.
  candidates.sort((a, b) => a.rank - b.rank || a.priority - b.priority);
  const hits = [];
  for (const candidate of candidates) {
    const [lng, lat] = candidate.view.center;
    const duplicate = hits.some(hit => {
      if (!hit.keys.has(candidate.primary) && !candidate.keys.has(hit.primary)) return false;
      // Administrative presets are coarser than distinct on-screen labels.
      const tolerance = hit.priority >= 2 || candidate.priority >= 2 ? 0.01 : 0.00005;
      return Math.abs(hit.view.center[0] - lng) <= tolerance && Math.abs(hit.view.center[1] - lat) <= tolerance;
    });
    if (!duplicate) hits.push(candidate);
    if (hits.length > 10) break;
  }
  return hits;
}

function northUp(map) {
  return [map.getBearing(), map.getPitch(), map.getRoll?.() ?? 0].every(n => Math.abs(n) < 0.0001);
}

function loaded(map) {
  return !map.isMoving() && map.loaded() && map.isStyleLoaded() &&
    map.isSourceLoaded("protomaps") && map.areTilesLoaded();
}

// Check the copied frame, not the cleared WebGL back buffer. Reject uniform
// frames (including empty areas outside the extracted tiles) rather than guessing.
function checkPixels(image, height) {
  const probe = document.createElement("canvas");
  probe.width = 160;
  probe.height = 100;
  const context = probe.getContext("2d", {willReadFrequently: true});
  context.drawImage(image, 0, 0, image.width, height, 0, 0, probe.width, probe.height);
  const pixels = context.getImageData(0, 0, probe.width, probe.height).data;
  let dark = 255, light = 0;
  for (let i = 0; i < pixels.length; i += 4) {
    if (pixels[i + 3] < 250) throw new Error("Incomplete map");
    const tone = (pixels[i] + pixels[i+1] + pixels[i+2]) / 3;
    light = Math.max(light, tone);
    dark = Math.min(dark, tone);
  }
  if (light - dark < 10) throw new Error("Empty map");
}

// The 20% bar is part of the same bitmap as the map. Printer scaling therefore
// changes both together. Its distance only describes the horizontal center line.
function drawSheet(map, header) {
  const source = map.getCanvas();
  const {clientWidth: w, clientHeight: h, width, height} = source;
  const {lng, lat} = map.getCenter().wrap();
  const zoom = map.getZoom();
  if (!(w > 1 && h > 1 && width > 1 && height > 1) ||
      ![lng, lat, zoom].every(Number.isFinite)) throw new Error("Invalid map view");
  // Measure locally, even when 20% of the view spans the antimeridian.
  const sample = Math.min(20, w * .2);
  const a = map.unproject([(w - sample) / 2, h / 2]);
  const b = map.unproject([(w + sample) / 2, h / 2]);
  const inMeters = a.distanceTo(b) * (w * .2 / sample);
  if (!(Number.isFinite(inMeters) && inMeters >= 1)) throw new Error("Invalid scale");
  const target = byId("paper-image");
  const factor = Math.min(1, 2600 / Math.max(width, height));
  target.width = Math.round(width * factor);
  const imageHeight = Math.round(height * factor);
  const margin = Math.max(14, Math.round(target.width * .018));
  target.height = imageHeight + margin;
  const ctx = target.getContext("2d");
  ctx.drawImage(source, 0, 0, target.width, imageHeight);
  // Probe only the map, before drawing any legend or background.
  checkPixels(target, imageHeight);
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, imageHeight, target.width, margin);
  ctx.fillStyle = "#000";
  const weight = Math.max(2, Math.round(margin / 10));
  ctx.fillRect(target.width * .4, imageHeight + margin / 2, target.width * .2, weight);
  for (const x of [.4, .6]) {
    ctx.fillRect(target.width * x - weight / 2, imageHeight + margin / 4, weight, margin / 2 + weight);
  }
  const distance = inMeters >= 1000 ? +(inMeters / 1000).toPrecision(3) + " 公里" : Math.round(inMeters) + " 米";
  byId("paper-date").textContent = byId("map-date").textContent;
  const viewId = Object.keys(views).find(id => Math.abs(views[id].center[0] - lng) < 0.00001 &&
    Math.abs(views[id].center[1] - lat) < 0.00001);
  const label = viewId ? presets[viewId][0] + "预设中心 · " : "";
  byId("paper-view").textContent = label + "上北下南 · WGS-84 图心经度 " + lng.toFixed(5) + "°，纬度 " + lat.toFixed(5) +
    "° · 画面缩放 z" + zoom.toFixed(2) + " · 原始瓦片 z" + header.minZoom + "–" + header.maxZoom +
    (zoom > header.maxZoom ? "（已放大，未增加原始细节）" : "");
  byId("paper-scale").textContent = "图下短线约 " + distance + "，仅供图心附近东西方向参考。纸张缩放会改变图幅，勿据此估算路线长度。";
}

function connectTools(map, style, header) {
  const layers = style.layers.filter(layer => layer.type === "symbol" && layer.source === "protomaps" &&
    layer["source-layer"] === "places" && ["places_locality", "places_subplace"].includes(layer.id) &&
    layer.layout?.["text-field"]).map(layer => layer.id);
  const results = byId("place-results"), name = byId("place-name"), find = byId("place-find");
  const status = byId("print-status"), print = byId("map-print"), reset = byId("map-north");
  const scopeEl = byId("place-scope");
  if (scopeEl) {
    scopeEl.textContent = (poiNotice || `已载入${activeRegion.name}参考地标 ${poiItems.length} 处。`) +
      "可查预设和本屏居民地。优先显示名称或别名完全匹配的结果。坐标为 WGS-84，参考点并非精确入口。通行和开放状态请向当地机构核实。";
  }
  let pending = null;

  function note(message, error = false) {
    status.textContent = message;
    status.dataset.state = error ? "error" : "";
  }
  function clearResults() {
    results.replaceChildren();
    byId("place-status").textContent = "";
  }
  name.addEventListener("input", clearResults);
  byId("place-form").addEventListener("submit", event => {
    event.preventDefault();
    clearResults();
    if (find.disabled || !loaded(map)) return;
    const key = placeKey(name.value);
    const info = byId("place-status");
    if (!key) {
      info.textContent = "请输入地名。";
      return;
    }
    try {
      const matches = findPlaces(map, layers, key);
      for (const {label, view} of matches.slice(0, 10)) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        button.addEventListener("click", () => {
          if (find.disabled || !loaded(map)) return;
          clearResults();
          jump(map, view);
        });
        results.append(button);
      }
      const presetCount = Object.keys(presets).length;
      info.textContent = matches.length ? (matches.length > 10 ? "仅列前 10 项。" : "") +
        "点选一项移到图心。结果标出 WGS-84 经度、纬度。" :
        (poiItems.length > 0
          ? `在这 ${presetCount} 个预设、离线参考地标索引及当前画面中未找到，其他区域或缩放级别仍可能有。`
          : `这 ${presetCount} 个预设和当前画面中未找到，其他区域或缩放级别仍可能有。`);
      if (!layers.length && !poiItems.length) info.textContent += " 当前样式只支持预设。";
    } catch {
      info.textContent = "本屏标签暂时无法读取，请使用上方的快速定位。";
    }
  });
  reset.addEventListener("click", () => map.jumpTo({bearing: 0, pitch: 0, roll: 0}));

  function canPrint() {
    return document.body.dataset.mapReady === "true" && loaded(map) && northUp(map);
  }
  function release() {
    if (!pending) return;
    map.off("render", pending.capture);
    window.clearTimeout(pending.timer);
    pending = null;
    byId("paper-sheet").hidden = true;
    byId("paper-blocked").hidden = false;
    byId("paper-image").width = byId("paper-image").height = 1;
  }
  function stop(message) {
    release();
    print.disabled = !canPrint();
    note(message, true);
  }
  print.addEventListener("click", () => {
    if (pending || print.disabled) return;
    if (!canPrint()) return note("画面正在变化或尚未完整载入。请等正北俯视图稳定后再试。", true);
    print.disabled = true;
    note("正在提取当前画面，请暂时不要移动地图。");
    const failed = () => stop("没有生成纸图。画面未完整载入、空白或无法读取。请移到有地物的范围，等载入后重试。");
    const job = {capture, timer: window.setTimeout(failed, 6000)};
    pending = job;
    function capture() {
      if (pending !== job) return;
      map.off("render", capture);
      if (!canPrint()) return failed();
      try {
        drawSheet(map, header);
        // Return from MapLibre's render event before entering the print dialog.
        window.clearTimeout(job.timer);
        job.timer = window.setTimeout(() => {
          if (pending !== job) return;
          if (!canPrint()) return failed();
          byId("paper-blocked").hidden = true;
          byId("paper-sheet").hidden = false;
          try {
            job.printing = true;
            window.print();
            release();
            print.disabled = !canPrint();
            note("请核对纸图是否完整清晰，再手写日期和位置。浏览器不会告知是否实际印出。");
          } catch {
            stop("无法打开打印窗口，请检查浏览器的打印设置。");
          }
        }, 0);
      } catch { failed(); }
    }
    try {
      map.on("render", capture);
      map.triggerRepaint();
    } catch { failed(); }
  });
  return {
    unavailable(failed) {
      // Print CSS hides the interactive map. A resize while the dialog is
      // open must not erase the already validated bitmap under the reader.
      if (pending?.printing && !failed) return;
      clearResults();
      release();
      find.disabled = print.disabled = true;
      reset.hidden = true;
      note(failed ? "资源读取失败，已停止查找与打印。" : "画面正在更新。载入后可查找和打印。", failed);
    },
    ready() {
      if (pending) return;
      find.disabled = false;
      reset.hidden = northUp(map);
      print.disabled = !reset.hidden;
      // MapLibre may send idle immediately after a failed render readback.
      if (reset.hidden && status.dataset.state === "error") return;
      note(reset.hidden ? "请用「打印当前地图」，在预览中核对图面与署名。建议使用 A4 横向。" :
        "画面有旋转或倾斜。请先恢复正北俯视，再打印。");
    },
  };
}

function mapFailure(message, error) {
  mapStatus.textContent = message;
  mapStatus.dataset.state = "error";
  document.body.dataset.mapReady = "false";
  if (error) console.error("KE offline map", error);
}

async function startMap() {
  if (location.protocol === "file:") {
    mapFailure("请在盘内启动器点击「百科与工具」，再从本机网页打开地图。地图文件需要本机服务按区间读取。");
    return;
  }
  if (!pmtiles) {
    mapFailure("缺少地图运行文件。请核对本盘地图前端资源是否复制完整。");
    return;
  }
  try {
    let region;
    try {
      region = await loadRegionManifest();
    } catch (error) {
      mapFailure(error?.message === "dry_run"
        ? "地区清单仅为预估（dry_run=true）。请先完成正式地图提取与核验。"
        : "地区地图清单读取失败或内容无效，已停止载入。请核对 region-manifest.json、批次、文件路径和 WGS-84 坐标系。", error);
      return;
    }
    try {
      poiItems = await loadPoiIndex(region);
    } catch (error) {
      mapFailure("地标索引读取失败或与地区清单不一致，已停止载入。请核对 poi-index.json 的地区、批次、坐标、条目数和摘要。", error);
      return;
    }
    applyRegionConfig(region);
    if (region === DEFAULT_REGION) poiNotice = "未找到地区清单，按旧版浙江地图载入。";
    const archiveUrl = localMapURL(region.archive).href;
    const archive = new pmtiles.PMTiles(archiveUrl);
    const header = await archive.getHeader();
    const response = await fetch(styleURL, localRequest);
    if (!response.ok) throw new Error(`Style HTTP ${response.status}`);
    const style = await response.json();
    style.glyphs = `${location.origin}/glyphs/{fontstack}/{range}.pbf`;
    style.sprite = new URL("../vendor/sprites/light", location.href).href;
    style.sources = {
      protomaps: {
        type: "vector",
        url: `pmtiles://${archiveUrl}`,
        attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a> · <a href="https://protomaps.com">Protomaps</a>',
      },
    };
    for (const layer of style.layers) {
      if (layer.layout && layer.layout["text-font"]) layer.layout["text-font"] = [fontstack];
    }
    const protocol = new pmtiles.Protocol();
    protocol.add(archive);
    maplibregl.addProtocol("pmtiles", protocol.tile);
    maplibregl.setWorkerUrl(new URL("../vendor/maplibre/maplibre-gl-worker.mjs", location.href).href);
    maplibregl.setWorkerCount(1);
    const map = new maplibregl.Map({
      container: "map",
      style,
      center: overviewView.center,
      zoom: overview(byId("map")).zoom,
      maxZoom: 18,
      localIdeographFontFamily: false,
      attributionControl: true,
      transformRequest(url) {
        if (url.startsWith("pmtiles://")) {
          const archivePrefix = `pmtiles://${archiveUrl}`;
          if (url === archivePrefix || (url.startsWith(archivePrefix) &&
              /^\/\d+\/\d+\/\d+(?:\.[a-z0-9]+)?$/.test(url.slice(archivePrefix.length)))) return {url};
          throw new Error("Unexpected PMTiles source");
        }
        const target = new URL(url, location.href);
        if (target.origin !== location.origin || target.protocol !== location.protocol ||
            target.username || target.password) throw new Error("Map resource must use the local server.");
        return {url: target.href};
      },
    });
    updateRegionChrome(activeRegion, map);
    map.addControl(new maplibregl.NavigationControl({showCompass: false}), "top-right");
    map.addControl(new maplibregl.ScaleControl({unit: "metric"}), "bottom-left");
    const tools = document.querySelectorAll("[data-map-tools]").length ? connectTools(map, style, header) : null;
    let failed = false;
    function failedMap(event) {
      failed = true;
      tools?.unavailable(true);
      mapFailure("部分地图资源读取失败。请核对地图、字体和图标是否齐全，再重新打开本页。", event.error);
    }
    map.on("error", failedMap);
    map.on("webglcontextlost", failedMap);
    function waitForView() {
      if (failed) return;
      document.body.dataset.mapReady = "false";
      mapStatus.dataset.state = "waiting";
      mapStatus.textContent = "正在更新当前画面。请等地图与地名完整载入。";
      tools?.unavailable(false);
    }
    for (const event of ["movestart", "resize", "dataloading"]) map.on(event, waitForView);
    map.on("idle", () => {
      if (failed) return;
      if (tools && !loaded(map)) return waitForView();
      const poiNote = poiNotice
        ? ` · ${poiNotice}`
        : (poiItems.length > 0 ? ` · 参考地标索引 ${poiItems.length} 处` : "");
      mapStatus.textContent = `已载入${activeRegion.name}盘内地图（WGS-84） · 当前缩放 ${map.getZoom().toFixed(1)} · 资料瓦片 z${header.minZoom}–${header.maxZoom}${poiNote}`;
      mapStatus.dataset.state = "ready";
      document.body.dataset.mapReady = "true";
      tools?.ready();
    });
  } catch (error) {
    if (error instanceof maplibregl.GPUInitializationError) {
      mapFailure("当前浏览器无法启用 WebGL2 地图渲染。请使用具备 WebGL2 图形支持的浏览器或电脑重试。", error);
      return;
    }
    mapFailure("地图尚未载入。请确认盘内区域地图与配套资源齐全，并通过启动器的本机网页重试。", error);
  }
}

startMap();
