"use strict";

function loopbackUrl(value) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || !url.port ||
        url.username || url.password) return null;
    return url;
  } catch {
    return null;
  }
}

function connectService(name, description) {
  const url = serviceUrl(name);
  if (!url) return;
  const link = document.getElementById(`${name}-link`);
  link.href = url.href;
  if (name === "wiki") link.textContent = "打开中文维基";
  if (name === "chat") {
    const coding = document.getElementById("coding-link");
    if (coding) coding.href = `coding/?chat=${encodeURIComponent(url.href)}`;
  }
  document.getElementById(`${name}-description`).textContent = description;
  const address = document.getElementById(`${name}-address`);
  address.textContent = `本机地址 ${url.href}`;
  address.hidden = false;
}

function serviceUrl(name) {
  const query = new URLSearchParams(location.search);
  const supplied = query.has(name);
  const key = `ke-${name}`;
  let value = query.get(name);
  try {
    if (!supplied) value = sessionStorage.getItem(key);
  } catch { /* Static file views can disable browser storage. */ }
  const url = loopbackUrl(value);
  try {
    if (url) sessionStorage.setItem(key, url.href);
    else if (supplied) sessionStorage.removeItem(key);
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

connectService("chat", "打开由启动器提供的本机聊天地址，继续提问或添加图片。");
connectService("wiki", "百科入口使用启动器提供的本机 Kiwix 地址。");
loadManuals();
