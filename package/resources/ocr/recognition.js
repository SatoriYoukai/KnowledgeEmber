"use strict";

const taskId = Number(new URL(window.location.href).searchParams.get("task"));
const baseUrl = new URL("./", window.location.href);
let started = false;
let worker = null;

function post(type, fields = {}) {
  window.parent.postMessage({ type, taskId, ...fields }, window.location.origin);
}

window.addEventListener("message", async event => {
  const message = event.data;
  if (started || event.source !== window.parent || event.origin !== window.location.origin || message?.taskId !== taskId || message.type !== "recognize") return;
  started = true;
  let text = null;
  let failed = false;
  try {
    if (!(message.file instanceof File) || !["chi_sim+eng", "eng"].includes(message.language)) {
      throw new Error("Invalid OCR input.");
    }
    worker = await Tesseract.createWorker(message.language.split("+"), 1, {
      workerPath: new URL("vendor/worker.min.js", baseUrl).href,
      corePath: new URL("vendor/core/", baseUrl).href,
      langPath: new URL("lang", baseUrl).href,
      workerBlobURL: false,
      gzip: true,
      cacheMethod: "none",
      logger: status => post("progress", { status: status.status, progress: status.progress }),
    });
    text = (await worker.recognize(message.file)).data.text;
  } catch (error) {
    failed = true;
    console.error("KE OCR recognition failed", error);
  } finally {
    if (worker) await worker.terminate();
    worker = null;
  }
  if (failed) post("error");
  else post("result", { text, workerTerminated: true });
});

window.addEventListener("pagehide", () => { if (worker) worker.terminate(); });

if (Number.isSafeInteger(taskId) && taskId > 0 && window.parent !== window) post("ready");
