"use strict";

function loopbackUrl(value, service) {
  // Inspect the original text before URL normalizes dot paths, IPv4 or :80.
  if (typeof value !== "string") return null;
  const match = /^http:\/\/(localhost|127(?:\.(?:0|[1-9]\d{0,2})){3}):(\d{1,5})\/?$/i.exec(value);
  if (!match) return null;
  let host = match[1].toLowerCase();
  const port = Number(match[2]);
  if (host === "localhost" && service === "chat") host = "127.0.0.1";
  if (!host.startsWith("127.") || host.split(".").some(x => Number(x) > 255) ||
      port < 1 || port > 65535) return null;
  return new URL(`http://${host}:${port}/`);
}

function serviceHref(url) {
  // URL.href omits an explicit :80. Keep the port on every handoff.
  return `http://${url.hostname}:${url.port || "80"}/`;
}

function connectService(name, description) {
  const url = serviceUrl(name);
  if (!url) return;
  const endpoint = serviceHref(url);
  const link = document.getElementById(`${name}-link`);
  if (link) {
    link.href = endpoint;
    if (name === "wiki") link.textContent = "打开中文维基";
  }
  if (name === "chat") {
    const encodedChat = encodeURIComponent(endpoint);
    const coding = document.getElementById("coding-link");
    if (coding) coding.href = `coding/?chat=${encodedChat}`;
    for (const askLink of document.querySelectorAll('a[href="/ask/"], a[href="/ask"], a[href^="/ask/?"]')) {
      askLink.href = `/ask/?chat=${encodedChat}`;
    }
  }
  const descEl = document.getElementById(`${name}-description`);
  if (descEl) descEl.textContent = description;
  const address = document.getElementById(`${name}-address`);
  if (address) {
    address.textContent = `本机地址 ${endpoint}`;
    address.hidden = false;
  }
}

function serviceUrl(name) {
  const query = new URLSearchParams(location.search);
  const supplied = query.has(name);
  const key = `ke-${name}`;
  let value = query.get(name);
  try {
    if (!supplied) value = sessionStorage.getItem(key);
  } catch { /* Static file views can disable browser storage. */ }
  const url = loopbackUrl(value, name);
  try {
    if (url) sessionStorage.setItem(key, serviceHref(url));
    else if (supplied || value) sessionStorage.removeItem(key);
  } catch { /* The current query remains authoritative when storage is unavailable. */ }
  return url;
}

async function loadManuals() {
  if (location.protocol === "file:") return;
  const base = new URL("manuals/", location.href);
  try {
    const response = await fetch(new URL("catalog.json", base), {cache: "no-store"});
    if (!response.ok) return;
    const catalog = await response.json();
    const items = Array.isArray(catalog.items) ? catalog.items : [];
    const list = document.getElementById("manual-list");
    let included = 0;
    for (const item of items) {
      if (item.status !== "available" || typeof item.title !== "string") continue;
      const url = manualUrl(item.href, base);
      if (!url) continue;
      const entry = document.createElement("li");
      const link = document.createElement("a");
      link.href = url.href;
      link.textContent = item.title;
      entry.append(link);
      const details = document.createElement("small");
      const dateLabel = item.date_kind === "retrieved" && typeof item.date === "string" && item.date
        ? `获取日 ${item.date}` : item.date;
      details.textContent = [item.issuer, dateLabel, item.scope]
        .filter(value => typeof value === "string" && value).join(" · ");
      entry.append(details);
      list.append(entry);
      included += 1;
    }
    if (included) document.getElementById("manual-status").textContent = `本盘目录列有 ${included} 份已收录原文。`;
  } catch (error) {
    console.warn("KE manual catalog could not be read.", error);
  }
}

function manualUrl(value, base) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value, base);
    if (url.origin !== base.origin || !decodeURIComponent(url.pathname).startsWith(base.pathname) ||
        url.username || url.password) return null;
    return url;
  } catch {
    return null;
  }
}

function disableEntry(name, text, section) {
  const link = document.getElementById(name + "-link");
  const status = document.getElementById(name + "-status");
  if (status) status.textContent = text;
  if (link) {
    link.removeAttribute("href");
    link.hidden = true;
  }
  if (section) {
    const details = document.getElementById(section);
    if (details) details.hidden = true;
  }
}

async function loadCapabilities() {
  disableEntry("map", (location.protocol === "file:" ? "当前为本地静态预览。" : "") +
    "地图可用性尚未确认。请通过 Start-KE.exe 或 ke-web 打开本机离线服务，确认地图已安装后即可使用。");
  if (location.protocol !== "http:" && location.protocol !== "https:") return;
  try {
    const response = await fetch("/api/capabilities", {cache: "no-store", mode: "same-origin", redirect: "error"});
    if (!response.ok) return;
    const caps = await response.json();
    if (caps.transcription === false)
      disableEntry("speech", "本盘未包含普通话转写可选包（需 whisper-cli.exe 与 ggml-small.bin）。", "speech");
    if (caps.region_map === true) {
      const map = document.getElementById("map-link");
      if (map) {
        map.href = "maps/";
        map.hidden = false;
      }
      const status = document.getElementById("map-status");
      if (status) status.textContent = "通过离线地区地图查地名、查看范围和打印带比例尺的纸图。";
    } else if (caps.region_map === false) {
      disableEntry("map", "本盘未包含完整可用的离线地区地图。请检查地图文件和批次清单。");
    }
    if (caps.ocr === false) disableEntry("ocr", "本盘未包含完整的离线 OCR 组件。");
    if (caps.kiwix === false) disableEntry("wiki", "本盘未包含 Kiwix 阅读器。", "encyclopedia");
    if (caps.reader_only === true) disableEntry("coding", "只读模式下无法使用编程工作台。");
    if (caps.chat_bound === false || caps.lan_readonly === true) {
      const chat = document.getElementById("chat-link");
      if (chat) chat.href = caps.lan_readonly ? "/ask/" : "#assistant";
      const address = document.getElementById("chat-address");
      if (address) address.hidden = true;
      const description = document.getElementById("chat-description");
      if (description) description.textContent = caps.lan_readonly
        ? "通过盘内引用问答使用共享主机的检索与问答服务。" : "当前未绑定模型，请在本机启动器中启动助手。";
    }
  } catch {
    // Leave the map disabled if a static HTTP server lacks the capability API.
  }
}

connectService("chat", "打开由启动器提供的本机聊天地址，继续提问或添加图片。");
connectService("wiki", "百科入口使用启动器提供的本机 Kiwix 地址。");
loadManuals();
loadCapabilities();
