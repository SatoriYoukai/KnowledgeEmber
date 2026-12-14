"use strict";

const fileInput = document.querySelector("#image-file");
const language = document.querySelector("#language");
const recognizeButton = document.querySelector("#recognize");
const cancelButton = document.querySelector("#cancel");
const saveButton = document.querySelector("#save");
const result = document.querySelector("#result");
const preview = document.querySelector("#preview");
const fileInfo = document.querySelector("#file-info");
const status = document.querySelector("#status");
const progress = document.querySelector("#progress");
const baseUrl = new URL("./", window.location.href);
const statusNames = {
  "loading tesseract core": "正在加载识别引擎",
  "initializing tesseract": "正在准备识别引擎",
  "loading language traineddata": "正在读取盘内语言数据",
  "initializing api": "正在准备中英文识别",
  "recognizing text": "正在识别文字",
};
let selectedFile = null;
let previewUrl = null;
let activeRun = null;
let nextTaskId = 0;

function setBusy(busy) {
  fileInput.disabled = busy;
  language.disabled = busy;
  result.readOnly = busy;
  recognizeButton.disabled = busy || !selectedFile;
  cancelButton.disabled = !busy;
}

function finishRun(run, message, text) {
  if (activeRun !== run) return;
  activeRun = null;
  window.clearTimeout(run.readyTimeout);
  if (typeof text === "string") {
    result.value = text;
    saveButton.disabled = !text.trim();
  }
  status.textContent = message;
  setBusy(false);
  run.frame.remove();
}

function cancelRecognition() {
  if (!activeRun) return;
  finishRun(activeRun, "已取消识别，可以重试。");
  progress.value = 0;
}

fileInput.addEventListener("change", () => {
  selectedFile = null;
  result.value = "";
  saveButton.disabled = true;
  progress.value = 0;
  preview.hidden = true;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  const file = fileInput.files[0];
  if (!file) {
    fileInfo.textContent = "支持 PNG、JPG、JPEG，单个文件最大 50 MB。";
    status.textContent = "选择图片后即可开始。";
    setBusy(false);
    return;
  }
  if (!/\.(png|jpe?g)$/i.test(file.name) || (file.type && !["image/png", "image/jpeg"].includes(file.type))) {
    status.textContent = "请选择 PNG、JPG 或 JPEG 图片。";
    setBusy(false);
    return;
  }
  if (file.size > 50_000_000) {
    status.textContent = "这张图片超过 50 MB，请选择较小的图片。";
    setBusy(false);
    return;
  }
  selectedFile = file;
  previewUrl = URL.createObjectURL(file);
  preview.src = previewUrl;
  preview.hidden = false;
  fileInfo.textContent = `${file.name} · ${(file.size / 1_000_000).toFixed(2)} MB`;
  status.textContent = "正在读取图片…";
  setBusy(false);
  recognizeButton.disabled = true;
});

preview.addEventListener("load", () => {
  if (selectedFile && !activeRun) {
    status.textContent = "图片已选好，可以开始识别。";
    setBusy(false);
  }
});

preview.addEventListener("error", () => {
  selectedFile = null;
  preview.hidden = true;
  status.textContent = "浏览器无法读取这张图片，请换一张完整的 PNG 或 JPEG 图片。";
  setBusy(false);
});

recognizeButton.addEventListener("click", () => {
  if (activeRun || !selectedFile) return;
  if (!["http:", "https:"].includes(window.location.protocol)) {
    status.textContent = "请从 KE 启动器打开图片转文字，再选择图片。";
    return;
  }
  const frame = document.createElement("iframe");
  const run = { id: ++nextTaskId, frame, file: selectedFile, language: language.value, started: false, readyTimeout: null };
  frame.hidden = true;
  frame.title = "图片识别工作区";
  frame.src = new URL(`recognition.html?task=${run.id}`, baseUrl).href;
  activeRun = run;
  setBusy(true);
  progress.removeAttribute("value");
  status.textContent = "正在启动识别，首次读取盘内文件可能需要稍等。";
  frame.addEventListener("error", () => finishRun(run, "识别程序加载失败，请检查盘内 OCR 文件是否完整。"));
  run.readyTimeout = window.setTimeout(() => {
    finishRun(run, "识别程序加载超时，请检查移动盘连接后重试。");
  }, 60_000);
  document.body.append(frame);
});

window.addEventListener("message", event => {
  const run = activeRun;
  const message = event.data;
  if (!run || event.origin !== window.location.origin || event.source !== run.frame.contentWindow || message?.taskId !== run.id) return;
  if (message.type === "ready" && !run.started) {
    run.started = true;
    window.clearTimeout(run.readyTimeout);
    run.frame.contentWindow.postMessage({ type: "recognize", taskId: run.id, file: run.file, language: run.language }, window.location.origin);
  } else if (message.type === "progress") {
    const percent = Math.max(0, Math.min(1, Number(message.progress) || 0));
    progress.value = percent;
    status.textContent = `${statusNames[message.status] || "正在准备识别"} ${Math.round(percent * 100)}%`;
  } else if (message.type === "result" && typeof message.text === "string" && message.workerTerminated === true) {
    progress.value = 1;
    finishRun(run, message.text.trim() ? "识别完成，请核对文字后保存。" : "识别完成，图片中没有找到可识别的文字。", message.text);
  } else if (message.type === "error") {
    finishRun(run, "识别失败。请检查盘内 OCR 文件是否完整，或选择更清晰的图片后重试。");
  }
});

cancelButton.addEventListener("click", cancelRecognition);
result.addEventListener("input", () => { saveButton.disabled = !result.value.trim(); });

saveButton.addEventListener("click", () => {
  const name = selectedFile ? selectedFile.name.replace(/\.[^.]+$/, "") : "ocr-result";
  const url = URL.createObjectURL(new Blob([result.value], { type: "text/plain;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${name}-文字.txt`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
});

window.addEventListener("pagehide", cancelRecognition);
window.addEventListener("pageshow", () => {
  window.requestAnimationFrame(() => {
    if (!activeRun) {
      // History can restore the picker value after this document loses its File reference.
      if (!selectedFile) {
        fileInput.value = "";
      }
      setBusy(false);
      saveButton.disabled = !result.value.trim();
    }
  });
});
