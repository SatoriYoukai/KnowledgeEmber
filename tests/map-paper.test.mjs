import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const read = name => readFile(new URL("../package/resources/maps/" + name, import.meta.url), "utf8");
const [source, html, css] = await Promise.all(["map-ui.js","index.html","map-ui.css"].map(read));
const script = source.replace(/^import .*?;\r?\n/, "");
const origin = "http://127.0.0.1:50001";
const styleLayer = id => ({id, source: "protomaps", "source-layer": "places", type: "symbol", layout: {"text-field": ["get","name"]}});
const place = (name, lng, lat, props = {}, id = "places_locality") => ({
  layer: {id}, properties: {kind: "locality", name, ...props}, geometry: {type: "Point", coordinates: [lng,lat]},
});

class Events {
  listeners = new Map();
  on(event, fn) {
    if (!this.listeners.has(event)) this.listeners.set(event, new Set());
    this.listeners.get(event).add(fn);
  }
  off(event, fn) { this.listeners.get(event)?.delete(fn); }
  emit(event, data = {}) { for (const fn of [...this.listeners.get(event) ?? []]) fn(data); }
}

class Element extends Events {
  children = [];
  dataset = {};
  textContent = "";
  value = "";
  hidden = false;
  disabled = false;
  addEventListener(event, fn) { this.on(event, fn); }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
}

async function fixture() {
  const elements = new Map(), timers = new Map(), prints = [], fills = [], draws = [];
  const el = id => elements.get(id);
  for (const [tag,id] of html.matchAll(/<[^>]+?\sid="([^"]+)"[^>]*>/g)) {
    const element = new Element();
    element.hidden = tag.includes(" hidden");
    element.disabled = tag.includes(" disabled");
    elements.set(id,element);
  }
  el("map-date").textContent = "2026-11-09";
  const flags = {loaded:true, style:true, tiles:true, source:true, moving:false};
  const frame = {width:2000,height:1000,clientWidth:1000,clientHeight:500};
  const canvas = el("paper-image");
  canvas.width = canvas.height = 1;
  canvas.getContext = () => ({
    drawImage(...args) { draws.push(args); },
    fillRect(...args) { fills.push(args); },
  });
  const state = {pixels:"map", printing:true};
  const probe = {
    getContext: () => ({
      drawImage(...args) { draws.push(args); },
      getImageData() {
        if (state.pixels === "unreadable") throw new Error("Readback blocked");
        const alpha = state.pixels === "transparent" ? 0 : 255;
        const last = state.pixels === "blank" ? 250 : 90;
        return {data:[250,250,250,alpha, last,last,last,255]};
      },
    }),
  };
  const document = {
    body: new Element(),
    getElementById: el,
    querySelectorAll: key => key === "[data-map-tools]" ? [{}] : [],
    createElement: tag => tag === "canvas" ? probe : new Element(),
  };
  let map, serial = 0;
  class MapStub extends Events {
    constructor(options) { super(); map = this; this.options = options; }
    bearing = 0; pitch = 0; roll = 0; zoom = 6.7;
    features = []; jumps = []; repaints = 0;
    getCenter() { return {wrap: () => ({lng:120.65, lat:29.25})}; }
    getBearing() { return this.bearing; }
    getPitch() { return this.pitch; }
    getRoll() { return this.roll; }
    getZoom() { return this.zoom; }
    loaded() { return flags.loaded; }
    isStyleLoaded() { return flags.style; }
    isMoving() { return flags.moving; }
    isSourceLoaded(id) { assert.equal(id, "protomaps"); return flags.source; }
    areTilesLoaded() { return flags.tiles; }
    getCanvas() { return frame; }
    addControl() {}
    triggerRepaint() { this.repaints++; }
    jumpTo(view) { this.jumps.push(view); this.emit("movestart"); }
    unproject([x, y]) {
      assert.equal(y, frame.clientHeight / 2);
      return {x, distanceTo: other => (other.x - x) * 10};
    }
    queryRenderedFeatures({layers}) { this.queried = [...layers]; return this.features; }
    project([lng,lat]) { return {x:(lng - 119) * 500, y:(31 - lat) * 250}; }
  }
  const window = {
    pmtiles: {
      PMTiles: class {async getHeader() {return {minZoom:0,maxZoom:15};}},
      Protocol: class {add() {}},
    },
    setTimeout(fn, delay) { timers.set(++serial,{fn, delay}); return serial; },
    clearTimeout(id) { timers.delete(id); },
    print() {
      if (!state.printing) throw new Error("No print support");
      if (state.resizeDuringPrint) map.emit("resize");
      prints.push({
        date: el("paper-date").textContent, view: el("paper-view").textContent, scale: el("paper-scale").textContent,
        sheet: !el("paper-sheet").hidden, blocked: !el("paper-blocked").hidden, width: canvas.width, height: canvas.height,
      });
    },
  };
  const context = {
    URL, window, document, location: {protocol:"http:", origin, href:origin + "/maps/"},
    maplibregl: {
      Map: MapStub, addProtocol() {}, setWorkerUrl() {}, setWorkerCount() {},
      GPUInitializationError: class extends Error {}, ScaleControl: class {}, NavigationControl: class {},
    },
    fetch: async url => {
      assert.equal(url.href, origin + "/vendor/basemaps/style-light-zh.json");
      return {ok: true, json: async () => ({layers:[
        styleLayer("places_locality"), styleLayer("places_subplace"), styleLayer("places_region"), styleLayer("places_country"),
      ]})};
    },
  };
  vm.runInNewContext(script, context);
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(map);
  const tick = delay => {
    for (const [id,task] of [...timers]) {
      if (task.delay <= delay) { timers.delete(id); task.fn(); }
    }
  };
  const find = text => {
    el("place-name").value = text;
    el("place-form").emit("submit", {preventDefault() {}});
    return el("place-results").children;
  };
  const click = () => el("map-print").emit("click");
  return {el, flags, map, frame, state, timers, prints, fills, draws, canvas, document, tick, find, click};
}

test("在宽屏和窄屏按全省预设定位，锁定边界的全部坐标都留在画面内", async () => {
  const region = JSON.parse(await readFile(new URL("../config/maps/zhejiang-region.geojson", import.meta.url)));
  const points = region.coordinates.flat(2);
  assert.ok(points.length > 100);
  for (const [clientWidth,clientHeight] of [[274,390],[1310,620],[780,780]]) {
    const {map, frame, find} = await fixture();
    Object.assign(frame, {clientWidth,clientHeight});
    map.emit("idle");
    find("浙江全省")[0].emit("click");
    const {center:[lng,lat],zoom,bearing,pitch} = map.jumps[0];
    assert.equal(pitch,0); assert.equal(bearing,0);
    const scale = 512 * (2 ** zoom);
    const y = a => Math.log(Math.tan(Math.PI / 4 + a * Math.PI / 360)) / (2 * Math.PI);
    assert.ok(points.every(([x,z]) => Math.abs(x-lng) / 360 * scale < clientWidth / 2 &&
      Math.abs(y(z)-y(lat)) * scale < clientHeight / 2));
  }
});

test("直接打印默认显示拦截说明，纸图保留资料版本、署名与手写空位", () => {
  assert.match(html, /id="paper-blocked">未生成可交接的地图/);
  assert.match(html, /id="paper-sheet" hidden/);
  assert.match(html, /核对日期 _+.*核对位置 _+/);
  assert.match(html, /© OpenStreetMap contributors · Protomaps Basemap · ODbL 1\.0 · www.openstreetmap.org\/copyright/);
  assert.match(css, /@media print[\s\S]*?\.map-page \{ display: none; \}[\s\S]*?#map-paper \{ display: block/);
  assert.doesNotMatch(source, /preserveDrawingBuffer|toDataURL|localStorage|sessionStorage|innerHTML|geolocation/);
});

test("打印样式隐藏交互画面引起的尺寸变化不清空本次纸图", async () => {
  const {state, map, click, tick, prints, canvas} = await fixture();
  state.resizeDuringPrint = true;
  map.emit("idle");
  click();
  map.emit("render");
  tick(0);
  assert.equal(prints.length, 1);
  assert.ok(prints[0].sheet && prints[0].width === 2000 && !prints[0].blocked);
  assert.equal(canvas.width, 1);
  assert.match(html, /「百科与工具」/);
  assert.match(source, /「百科与工具」/);
});

test("只在按键后的下一次 render 取图，打印时在同一位图保留比例线，返回后释放", async () => {
  const {el, map, prints, draws, fills, timers, canvas, tick, click, frame} = await fixture();
  click();
  assert.equal(map.repaints, 0);
  map.zoom = 16.4;
  map.emit("idle");
  assert.equal(el("map-print").disabled, false);
  click(); click();
  assert.equal(map.repaints, 1);
  assert.equal(draws.length, 0);
  map.emit("render");
  map.emit("render");
  assert.equal(draws.length, 2);
  assert.deepEqual(draws[0], [frame, 0, 0, 2000, 1000]);
  assert.equal(draws[1][4], 1000);
  assert.equal(fills[1][0], 800);
  assert.equal(fills[1][2], 400);
  assert.equal(prints.length, 0);
  tick(0);
  assert.equal(prints.length, 1);
  const sheet = prints[0];
  assert.equal(sheet.date, "2026-11-09");
  assert.match(sheet.view, /浙江全省预设中心/);
  assert.ok(sheet.sheet && !sheet.blocked && sheet.width === 2000 && sheet.height > 1000);
  assert.match(sheet.view, /上北下南.*120\.65000.*29\.25000.*z16\.40.*z0–15.*已放大/);
  assert.match(sheet.scale, /约 2 公里.*图心附近/);
  assert.equal(timers.size, 0);
  assert.equal(canvas.width, 1);
  assert.ok(el("paper-sheet").hidden && !el("paper-blocked").hidden);
  assert.equal(el("map-print").disabled, false);
});

test("缺瓦片、未稳、旋转、倾斜或翻滚时不能打印，可回正", async () => {
  const {map, flags, click, el} = await fixture();
  for (const key of Object.keys(flags)) {
    flags[key] = !flags[key];
    map.emit("idle"); click();
    assert.ok(el("map-print").disabled && el("place-find").disabled);
    flags[key] = !flags[key];
  }
  for (const key of ["bearing", "pitch", "roll"]) {
    map[key] = 20;
    map.emit("idle"); click();
    assert.ok(el("map-print").disabled && !el("map-north").hidden);
    el("map-north").emit("click");
    assert.equal(map.jumps.at(-1)[key], 0);
    map[key] = 0;
  }
  assert.equal(map.repaints, 0);
});

test("空图、透明、读回失败、窗口无尺寸、打印异常和无下一帧都要中止并释放", async () => {
  const {map, click, frame, state, el, prints, tick, canvas, timers} = await fixture();
  map.emit("idle");
  for (const mode of ["blank","transparent","unreadable","tiny","unsupported","timeout"]) {
    state.pixels = mode;
    state.printing = mode !== "unsupported";
    frame.width = mode === "tiny" ? 0 : 2000;
    click();
    if (mode !== "timeout") map.emit("render");
    tick(7000);
    map.emit("idle");
    assert.equal(el("print-status").dataset.state,"error",mode);
    assert.equal(prints.length, 0);
    assert.equal(timers.size, 0);
    assert.equal(canvas.width, 1);
    assert.ok(el("paper-sheet").hidden && !el("paper-blocked").hidden);
  }
});

test("移图、重排、载入和资源错误都会使已截画面失效，错误后 idle 不再放行", async () => {
  for (const event of ["movestart","resize","dataloading","error","webglcontextlost"]) {
    const {map, click, el, tick, prints, document, timers} = await fixture();
    map.emit("idle"); click(); map.emit("render"); map.emit(event); tick(7000);
    assert.equal(prints.length, 0);
    assert.equal(timers.size, 0);
    assert.equal(document.body.dataset.mapReady, "false");
    assert.ok(el("map-print").disabled && el("place-find").disabled);
    map.emit("idle");
    assert.equal(el("map-print").disabled, ["error","webglcontextlost"].includes(event));
  }
});

test("5 个预设支持常用别名。仅查询本屏已绘制的居民地，重名按坐标区分，点选后清除", async () => {
  const {map, find, el} = await fixture();
  assert.equal(find("金華").length, 0);
  map.emit("idle");
  for (const key of ["浙江省","杭州市"," 金 華 ","舟山","嵊泗縣"]) {
    assert.equal(find(key).length, 1);
    assert.match(find(key)[0].textContent, /预设/);
  }
  const village = place("東橋",120,30,{"name:zh-Hans":"东桥"});
  map.features = [
    village, village, place("東橋",120.3,30.1,{kind:"neighbourhood"}, "places_subplace"),
    place("東橋",122,30), place("東橋",120,30.2,{kind:"region"}),
    place("東橋",120,30.3,{}, "roads"), place("東橋",120,30.4,{}, "places_country"),
    {...village, geometry:{type:"LineString", coordinates:[[120,30],[121,31]]}},
  ];
  const choices = find("東橋");
  assert.deepEqual(map.queried, ["places_locality","places_subplace"]);
  assert.equal(choices.length, 2);
  assert.match(choices[0].textContent, /东桥 · 本屏 120\.0000/);
  choices[1].emit("click");
  assert.deepEqual([...map.jumps.at(-1).center],[120.3,30.1]);
  assert.equal(el("place-results").children.length, 0);
  assert.equal(find("东桥").length, 0);
  map.emit("idle");
  assert.equal(find("找不到的门牌").length, 0);
  assert.match(el("place-status").textContent, /其他区域/);
  assert.equal(map.jumps.length, 1);
});
