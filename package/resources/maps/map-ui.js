import * as maplibregl from "../vendor/maplibre/maplibre-gl.mjs";

const mapStatus = document.getElementById("map-status");
const pmtiles = window.pmtiles;
const fontstack = "NotoSansCJKsc-Regular";
const provinceView = {center: [120.65, 29.25], zoom: 6.7};
const views = {
  province: provinceView,
  hangzhou: {center: [120.155, 30.274], zoom: 11},
  jinhua: {center: [119.65, 29.079], zoom: 11},
  zhoushan: {center: [122.207, 29.985], zoom: 11},
  shengsi: {center: [122.45, 30.726], zoom: 11},
};

const byId = id => document.getElementById(id);
// Use the outer limits of the locked zhejiang-region.geojson. MapLibre's
// Mercator world is 512 CSS pixels wide at zoom 0. Keep the preset center
// and leave a margin on all sides, including on tall phone screens.
function overview(element) {
  const w = element.clientWidth, h = element.clientHeight;
  if (!(w > 0 && h > 0)) return provinceView;
  const [lng, lat] = provinceView.center;
  const y = degrees => Math.asinh(Math.tan(degrees * Math.PI / 180)) / (2 * Math.PI);
  const dx = Math.max(lng - 118.022407, 123.3936224 - lng) / 360;
  const dy = Math.max(y(lat) - y(27.0449372), y(31.1825784) - y(lat));
  const z = Math.log2(0.93 * Math.min(w / dx, h / dy) / 1024);
  return {center: provinceView.center, zoom: Math.max(0, z), bearing: 0, pitch: 0, roll: 0};
}

function jump(map, view) {
  map.jumpTo(view === provinceView ? overview(map.getCanvas()) : view);
}

const presets = {
  province: ["浙江全省", "浙江省", "全省", "Zhejiang"],
  hangzhou: ["杭州", "杭州市"],
  jinhua: ["金华", "金华市"],
  zhoushan: ["舟山", "舟山市"],
  shengsi: ["嵊泗", "嵊泗县"],
};
const simplified = Object.fromEntries(
  "華华 縣县 鄉乡 鎮镇 區区 東东 門门 臺台 溫温 寧宁 興兴 夢梦 橋桥 龍龙 陽阳 廣广 義义 烏乌 諸诸 紹绍 麗丽 餘余 蘭兰 樂乐 雲云 遠远 灣湾 嶺岭 莊庄 鹽盐 頭头".split(" ").map(pair => [...pair])
);

function placeKey(text) {
  return [...text.normalize("NFKC").toLowerCase().replace(/\s/g, "")]
    .map(ch => simplified[ch] ?? ch).join("");
}

function findPlaces(map, layers, key) {
  const hits = [];
  for (const [id, names] of Object.entries(presets)) {
    if ([...names, id].some(name => placeKey(name).includes(key))) {
      hits.push({label: names[0] + " · 预设", view: views[id]});
    }
  }
  if (!layers.length) return hits;
  const {clientWidth, clientHeight} = map.getCanvas();
  const seen = new Set();
  for (const feature of map.queryRenderedFeatures({layers})) {
    const p = feature.properties;
    if (!layers.includes(feature.layer?.id) || feature.geometry?.type !== "Point" ||
        !["locality", "neighbourhood", "macrohood"].includes(p?.kind)) continue;
    const names = [p["name:zh-Hans"], p["name:zh"], p.name, p["name:zh-Hant"], p.name2, p.name3, p["name:en"]]
      .filter(name => typeof name === "string" && name.trim());
    if (!names.some(name => placeKey(name).includes(key))) continue;
    const [lng, lat] = feature.geometry.coordinates;
    if (!Number.isFinite(lng) || !Number.isFinite(lat) || Math.abs(lng) > 180 || Math.abs(lat) > 90) continue;
    const point = map.project([lng, lat]);
    if (!(point.x >= 0 && point.x < clientWidth && point.y >= 0 && point.y < clientHeight)) continue;
    const label = names[0] + " · 本屏 " + lng.toFixed(4) + ", " + lat.toFixed(4);
    if (seen.has(label)) continue;
    seen.add(label);
    hits.push({label, view: {center: [lng, lat]}});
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
  byId("paper-view").textContent = label + "上北下南 · 图心经度 " + lng.toFixed(5) + "°，纬度 " + lat.toFixed(5) +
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
      info.textContent = matches.length ? (matches.length > 10 ? "仅列前 10 项。" : "") +
        "点选一项移到图心。本屏结果标出标签点的经度、纬度。" :
        "这 5 个预设和当前画面中未找到，其他区域或缩放级别仍可能有。";
      if (!layers.length) info.textContent += " 当前样式只支持预设。";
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
    const archiveUrl = new URL("zhejiang.pmtiles", location.href).href;
    const archive = new pmtiles.PMTiles(archiveUrl);
    const header = await archive.getHeader();
    const response = await fetch(new URL("../vendor/basemaps/style-light-zh.json", location.href));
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
      center: provinceView.center,
      zoom: overview(byId("map")).zoom,
      maxZoom: 18,
      localIdeographFontFamily: false,
      attributionControl: true,
      transformRequest(url) {
        if (url.startsWith(`pmtiles://${location.origin}/`)) return {url};
        const target = new URL(url, location.href);
        if (target.origin !== location.origin) throw new Error("Map resource must use the local server.");
        return {url: target.href};
      },
    });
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
      mapStatus.textContent = `已载入盘内地图 · 当前缩放 ${map.getZoom().toFixed(1)} · 资料瓦片 z${header.minZoom}–${header.maxZoom}`;
      mapStatus.dataset.state = "ready";
      document.body.dataset.mapReady = "true";
      tools?.ready();
    });
    for (const button of document.querySelectorAll("[data-view]")) {
      button.addEventListener("click", () => {
        const view = views[button.dataset.view];
        jump(map, view);
      });
    }
  } catch (error) {
    if (error instanceof maplibregl.GPUInitializationError) {
      mapFailure("当前浏览器无法启用 WebGL2 地图渲染。请使用具备 WebGL2 图形支持的浏览器或电脑重试。", error);
      return;
    }
    mapFailure("地图尚未载入。请确认盘内浙江地图与配套资源齐全，并通过启动器的本机网页重试。", error);
  }
}

startMap();
