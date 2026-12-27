import assert from "node:assert/strict";
import {createHash, webcrypto} from "node:crypto";
import fs from "node:fs/promises";
import vm from "node:vm";
import path from "node:path";
import {fileURLToPath} from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const homeSource = await fs.readFile(path.join(root, "package/resources/vendor/ke-home.js"), "utf8");
const mapSource = await fs.readFile(path.join(root, "package/resources/maps/map-ui.js"), "utf8");
const mapImport = 'import * as maplibregl from "../vendor/maplibre/maplibre-gl.mjs";';
assert.ok(mapSource.startsWith(mapImport), "map imports the pinned local ESM dependency");
let assertions = 0;

function check(condition, label) {
  assert.ok(condition, label);
  assertions += 1;
  console.log(`PASS ${label}`);
}

function element() {
  return {textContent: "", href: "", hidden: true, dataset: {}, children: [], removeAttribute(key) {delete this[key];}, append(child) {this.children.push(child);}};
}

function documentStub() {
  const elements = new Map();
  return {
    body: {dataset: {}},
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, element());
      return elements.get(id);
    },
    createElement: element,
    querySelectorAll: () => [],
  };
}

const stored = new Map();
const home = vm.createContext({
  URL, URLSearchParams, console,
  location: {protocol: "file:", search: "", href: new URL("../package/resources/index.html", import.meta.url).href},
  document: documentStub(),
  sessionStorage: {
    getItem: key => stored.get(key) ?? null,
    setItem: (key, value) => stored.set(key, value),
    removeItem: key => stored.delete(key),
  },
});
const homeMarkup = await fs.readFile(path.join(root, "package/resources/index.html"), "utf8");
const mapAnchor = homeMarkup.match(/<a\b[^>]*id="map-link"[^>]*>/)?.[0];
check(mapAnchor && /\bhidden\b/.test(mapAnchor) && !/\bhref\s*=/.test(mapAnchor),
  "map starts inactive before scripts or an API response");
vm.runInContext(homeSource, home);
const mapLink = home.document.getElementById("map-link");
const mapHint = home.document.getElementById("map-status");
check(mapLink.hidden && !mapLink.href && /本地静态预览.+Start-KE\.exe.+ke-web/.test(mapHint.textContent),
  "file preview explains how to open an interactive map without offering a broken link");
check(home.loopbackUrl("http://127.0.0.1:50001/")?.port === "50001", "loopback runtime link accepted");
for (const bad of ["https://127.0.0.1:50001/", "http://localhost:50001/", "http://example.com:50001/", "http://a:b@127.0.0.1:50001/", "javascript:alert(1)"]) {
  check(home.loopbackUrl(bad) === null, `runtime link rejected ${bad}`);
}
const manualBase = new URL("http://127.0.0.1:50001/manuals/");
check(home.manualUrl("中文 手册.pdf#page=2", manualBase)?.hash === "#page=2", "local manual and page fragment accepted");
for (const bad of ["../models/model.gguf", "https://example.com/manual.pdf", "%zz.pdf", "%2e%2e/models/model.gguf"]) {
  check(home.manualUrl(bad, manualBase) === null, `manual path rejected ${bad}`);
}
home.location.search = "?chat=http%3A%2F%2F127.0.0.1%3A50002%2F";
check(home.serviceUrl("chat")?.port === "50002", "launcher query stored for internal navigation");
home.location.search = "";
check(home.serviceUrl("chat")?.port === "50002", "service link survives a same-origin navigation");
home.location.search = "?chat=";
check(home.serviceUrl("chat") === null && !stored.has("ke-chat"), "explicit stopped assistant clears its stored URL");
home.location.search = "";
check(home.serviceUrl("chat") === null, "internal navigation does not revive a stopped assistant");
home.location.search = "?wiki=http%3A%2F%2F127.0.0.1%3A50003%2F";
check(home.serviceUrl("wiki")?.port === "50003", "encyclopedia runtime URL is stored separately");
home.location.search = "?chat=&wiki=http%3A%2F%2F127.0.0.1%3A50004%2F";
check(home.serviceUrl("wiki")?.port === "50004" && stored.get("ke-wiki") === "http://127.0.0.1:50004/", "explicit current service URL overrides its prior port");
home.location.search = "";
check(home.serviceUrl("wiki")?.port === "50004", "missing query retains the current encyclopedia URL");
home.location.search = "?chat=";
check(home.serviceUrl("wiki")?.port === "50004", "another service parameter does not invalidate the missing service parameter");
home.location.search = "?wiki=https%3A%2F%2F127.0.0.1%3A50004%2F";
check(home.serviceUrl("wiki") === null && !stored.has("ke-wiki"), "explicit invalid service URL clears its stored port");
home.location.search = "";
check(home.serviceUrl("wiki") === null, "internal navigation does not revive an invalidated service URL");

home.location = {protocol: "http:", search: "", href: "http://127.0.0.1:50001/resources/index.html"};
home.fetch = async () => ({ok: true, json: async () => ({region_map: true})});
await home.loadCapabilities();
check(!mapLink.hidden && mapLink.href === "maps/", "confirmed local service enables the map");
for (const unknown of [
  async () => {throw new Error("offline");},
  async () => ({ok: false}),
  async () => ({ok: true, json: async () => ({})}),
  async () => ({ok: true, json: async () => ({region_map: "true"})}),
]) {
  home.fetch = unknown;
  await home.loadCapabilities();
  check(mapLink.hidden && !mapLink.href && /尚未确认/.test(mapHint.textContent),
    "unknown capabilities never activate a map");
}
home.fetch = async () => ({ok: true, json: async () => ({region_map: false})});
await home.loadCapabilities();
check(mapLink.hidden && !mapLink.href && /本盘未包含/.test(mapHint.textContent),
  "missing or incomplete map stays disabled");
home.fetch = async () => ({ok: true, json: async () => ({items: [
  {status: "permission_pending", title: "待许可", href: "pending.pdf"},
  {status: "available", title: "无效路径", href: "%zz.pdf"},
  {status: "available", title: "已收录原文", href: "source.pdf", issuer: "发布机构", date: "2020-08-18"},
  {status: "available", title: "NEMA 原文", href: "nema.html", issuer: "NEMA", date_kind: "retrieved", published_date: null, date: "2026-11-10"},
]})});
await home.loadManuals();
const manuals = home.document.getElementById("manual-list");
check(manuals.children.length === 2, "only available valid offline manuals are rendered");
check(manuals.children[0].children[0].href === "http://127.0.0.1:50001/resources/manuals/source.pdf", "resource alias retains manual-relative path");
check(manuals.children[0].children[1].textContent === "发布机构 · 2020-08-18", "existing publication date display is preserved");
check(manuals.children[1].children[1].textContent === "NEMA · 获取日 2026-11-10", "retrieved date is explicitly labeled and never shown as a publication date");

const styles = [];
const events = new Map();
const mapDocument = documentStub();
class FakeMap {
  constructor(options) {styles.push(options);}
  addControl() {}
  on(event, handler) {events.set(event, handler);}
  getZoom() {return 6.7;}
}
const maplibregl = {
  Map: FakeMap,
  GPUInitializationError: class GPUInitializationError extends Error {},
  NavigationControl: class {}, ScaleControl: class {},
  setWorkerCount(value) {check(value === 1, "one map worker configured");},
  setWorkerUrl(value) {check(value === "http://127.0.0.1:50001/vendor/maplibre/maplibre-gl-worker.mjs", "worker uses local ESM file");},
  addProtocol(name) {check(name === "pmtiles", "local PMTiles protocol installed");},
};
const pmtiles = {
  PMTiles: class {async getHeader() {return {minZoom: 0, maxZoom: 15};}},
  Protocol: class {add() {} tile() {}},
};
const maps = vm.createContext({
  URL, console, TextDecoder, maplibregl, pmtiles, document: mapDocument,
  window: {maplibregl, pmtiles},
  location: {protocol: "http:", origin: "http://127.0.0.1:50001", href: "http://127.0.0.1:50001/maps/"},
  fetch: async url => url.pathname.endsWith("/region-manifest.json") ? {ok: false, status: 404} :
    ({ok: true, json: async () => ({version: 8, layers: [
      {id: "labels", type: "symbol", layout: {"text-font": ["Noto Sans Regular"]}},
    ]})}),
});
// The script logic is tested with an injected module dependency. Browser module loading is checked separately.
vm.runInContext(mapSource.slice(mapImport.length), maps);
await new Promise(resolve => setImmediate(resolve));
check(styles.length === 1, "one map initialized");
const options = styles[0];
check(options.localIdeographFontFamily === false, "browser system CJK fallback disabled");
check(options.style.glyphs === "http://127.0.0.1:50001/glyphs/{fontstack}/{range}.pbf", "glyph template uses absolute local origin");
check(options.style.layers[0].layout["text-font"][0] === "NotoSansCJKsc-Regular", "style uses packaged CJK font stack");
check(options.style.sources.protomaps.url === "pmtiles://http://127.0.0.1:50001/maps/zhejiang.pmtiles", "map uses packaged province archive");
check(options.style.sprite === "http://127.0.0.1:50001/vendor/sprites/light", "sprite uses local server");
assert.throws(() => options.transformRequest("https://example.com/tile.pbf"));
check(true, "external map requests rejected");
events.get("idle")();
check(mapDocument.body.dataset.mapReady === "true", "ready state exposed after successful idle");
events.get("error")({error: new Error("fixture missing")});
events.get("idle")();
check(mapDocument.body.dataset.mapReady === "false", "resource failure remains visible after idle");

// Exercise the production loader with raw HTTP bytes. Recompute the manifest
// digest for every structural negative so a hash mismatch cannot mask a parse bug.
const poi = JSON.stringify({
  crs: "WGS-84", region_id: "beijing", batch_id: "test-batch", count: 1,
  items: [{name: "StationA", lng: 116.4074, lat: 39.9042, note: '地标 \\"x": } ] ['}],
});
const region = {
  poi_index: "poi-index.json", poi_count: 1, region_id: "beijing", batch_id: "test-batch",
  bbox: [116, 39, 117, 40],
};
function load(raw, declared = raw, legacy = false) {
  const body = new TextEncoder().encode(raw);
  const pin = {bytes: Buffer.byteLength(declared), sha256: createHash("sha256").update(declared).digest("hex")};
  maps.fetch = async () => ({ok: true, status: 200, arrayBuffer: async () => body.buffer});
  return maps.loadPoiIndex(legacy ? region : {...region, delivery_unit: {poi_index: pin}});
}
const nested = n => poi.replace("{", '{"extra":' + "[".repeat(n) + "0" + "]".repeat(n) + ",");
const escapedKey = poi.replace('"name":', '"n\\u0061me" \t: "first", "name":');
for (const [label, crypto] of [["WebCrypto", webcrypto], ["JS", undefined]]) {
  maps.crypto = crypto;
  for (const good of [poi, "\ufeff" + poi, nested(31), poi.replace("{", '{"extra":[{"x":1},{"x":2}],')]) {
    const items = await load(good);
    assert.equal(items.length, 1);
    assert.equal(items[0].name, "StationA");
  }
  check(true, label + " accepts valid POI bytes, BOM, depth 32 and sibling keys");
  await assert.rejects(load(poi.replace("StationA", "StationB"), poi), /SHA-256 mismatch/);
  check(true, label + " rejects same-length single-byte edits");
  for (const duplicate of [
    poi.replace("{", '{"count":1,'),
    escapedKey,
    poi.replace("{", '{"extra":[{"a\\"b":1,"a\\u0022b":2}],'),
    poi.replace("{", '{"extra":{"😀":1,"\\uD83D\\uDE00":2},'),
  ]) await assert.rejects(load(duplicate), /Duplicate/);
  check(true, label + " rejects duplicate keys including escaped and nested names");
  await assert.rejects(load(nested(32)), /depth exceeds 32/);
  check(true, label + " rejects depth 33");
}
await assert.rejects(load(poi, poi, true), /Missing POI integrity/);
check(true, "legacy flat POI cannot bypass the integrity check");
maps.fetch = async () => ({ok: true, status: 200, json: async () => JSON.parse(poi)});
await assert.rejects(maps.loadPoiIndex({...region, delivery_unit: {poi_index: {}}}), /arrayBuffer/);
check(true, "no parsed-object shortcut around the integrity check");
for (const length of [0, 1, 55, 56, 63, 64, 65, 119, 120, 1024, 65537]) {
  const bytes = Uint8Array.from({length}, (_, i) => i & 255);
  const expected = createHash("sha256").update(bytes).digest("hex");
  assert.equal(Buffer.from(maps.sha256Fallback(bytes.buffer)).toString("hex"), expected);
}
check(true, "pure JS SHA-256 agrees with Node at padding and multi-block boundaries");
console.log(`PASS ${assertions} home/map script assertions`);
