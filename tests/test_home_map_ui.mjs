import assert from "node:assert/strict";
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
  return {textContent: "", href: "", hidden: true, dataset: {}, children: [], append(child) {this.children.push(child);}};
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
vm.runInContext(homeSource, home);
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
  URL, console, maplibregl, pmtiles, document: mapDocument,
  window: {maplibregl, pmtiles},
  location: {protocol: "http:", origin: "http://127.0.0.1:50001", href: "http://127.0.0.1:50001/maps/"},
  fetch: async () => ({ok: true, json: async () => ({version: 8, layers: [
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
console.log(`PASS ${assertions} home/map script assertions`);
