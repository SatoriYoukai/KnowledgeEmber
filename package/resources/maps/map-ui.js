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

function mapFailure(message, error) {
  mapStatus.textContent = message;
  mapStatus.dataset.state = "error";
  document.body.dataset.mapReady = "false";
  if (error) console.error("KE offline map", error);
}

async function startMap() {
  if (location.protocol === "file:") {
    mapFailure("请在盘内启动器点击「查应急资料」，再从本机网页打开地图。地图文件需要本机服务按区间读取。");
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
      zoom: provinceView.zoom,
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
    let failed = false;
    map.on("error", event => {
      failed = true;
      mapFailure("部分地图资源读取失败。请核对地图、字体和图标是否齐全，再重新打开本页。", event.error);
    });
    map.on("idle", () => {
      if (failed) return;
      mapStatus.textContent = `已载入盘内地图 · 当前缩放 ${map.getZoom().toFixed(1)} · 资料瓦片 z${header.minZoom}–${header.maxZoom}`;
      mapStatus.dataset.state = "ready";
      document.body.dataset.mapReady = "true";
    });
    for (const button of document.querySelectorAll("[data-view]")) {
      button.addEventListener("click", () => {
        const view = views[button.dataset.view];
        map.jumpTo(view);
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
