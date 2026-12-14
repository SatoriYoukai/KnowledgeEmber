"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const appPath = path.join(__dirname, "..", "package", "resources", "ocr", "app.js");
const appSource = fs.readFileSync(appPath, "utf8");

function makeElement(value = "") {
  return {
    value,
    disabled: false,
    handlers: Object.create(null),
    addEventListener(name, listener) {
      this.handlers[name] = listener;
    },
    removeAttribute(name) {
      delete this[name];
    },
  };
}

function dispatch(element, name) {
  const listener = element.handlers[name];
  if (listener) listener({ type: name, target: element });
}

function imageFile(name = "vision-notice.png", type = "image/png", size = 37_796) {
  // One fixture object represents one native chooser file path.
  return Object.freeze({ name, type, size, lastModified: 1_700_000_000_000 });
}

function createPage() {
  const elements = Object.create(null);
  const ids = [
    "image-file", "language", "recognize", "cancel", "save", "result",
    "preview", "file-info", "status", "progress",
  ];
  for (const id of ids) elements[id] = makeElement();
  elements.language.value = "chi_sim+eng";
  elements.recognize.disabled = true;
  elements.cancel.disabled = true;
  elements.save.disabled = true;
  elements.preview.hidden = true;

  const fileInput = elements["image-file"];
  const windowEvents = Object.create(null);
  const frames = [];
  const timeouts = new Map();
  let nativeFiles = [];
  let nativeValue = "";
  let changeCount = 0;
  let nextTimeout = 0;
  let nextObjectUrl = 0;
  let context;

  Object.defineProperty(fileInput, "files", {
    get() { return nativeFiles; },
  });
  Object.defineProperty(fileInput, "value", {
    get() { return nativeValue; },
    set(value) {
      assert.equal(value, "", "app code may only clear a native file input");
      nativeValue = "";
      nativeFiles = [];
    },
  });

  class PageURL extends URL {
    static createObjectURL() {
      return `blob:history-test-${++nextObjectUrl}`;
    }
    static revokeObjectURL() {}
  }

  function createFrame(tag) {
    assert.equal(tag, "iframe");
    const frame = makeElement();
    frame.contentWindow = { postMessage() {} };
    frame.removed = false;
    frame.remove = () => {
      frame.activeWhenRemoved = vm.runInContext("activeRun", context);
      frame.removed = true;
    };
    frames.push(frame);
    return frame;
  }

  const window = {
    location: new URL("http://127.0.0.1:8888/ocr/"),
    addEventListener(name, listener) {
      windowEvents[name] = listener;
    },
    requestAnimationFrame(callback) {
      callback();
    },
    setTimeout(callback) {
      const id = ++nextTimeout;
      timeouts.set(id, callback);
      return id;
    },
    clearTimeout(id) {
      timeouts.delete(id);
    },
  };
  const document = {
    querySelector(selector) { return elements[selector.slice(1)]; },
    createElement: createFrame,
    body: { append() {} },
  };
  context = vm.createContext({ window, document, URL: PageURL, Blob, console });
  vm.runInContext(appSource, context, { filename: appPath });

  return {
    elements,
    fileInput,
    frames,
    get nativeFiles() { return nativeFiles; },
    get selectedFile() { return vm.runInContext("selectedFile", context); },
    get activeRun() { return vm.runInContext("activeRun", context); },
    get changeCount() { return changeCount; },
    restoreNativeSelection(file) {
      // Browser history restoration changes the native control without a change event.
      nativeFiles = [file];
      nativeValue = `C:\\fakepath\\${file.name}`;
    },
    show(persisted = false) {
      windowEvents.pageshow({ type: "pageshow", persisted });
    },
    hide() {
      windowEvents.pagehide({ type: "pagehide", persisted: true });
    },
    chooseFile(file) {
      const unchanged = nativeFiles.length === 1 && nativeFiles[0] === file;
      nativeFiles = [file];
      nativeValue = `C:\\fakepath\\${file.name}`;
      if (unchanged) {
        dispatch(fileInput, "cancel");
        return false;
      }
      changeCount++;
      dispatch(fileInput, "change");
      return true;
    },
    cancelChooser() {
      dispatch(fileInput, "cancel");
    },
    loadPreview() {
      dispatch(elements.preview, "load");
    },
    start() {
      if (elements.recognize.disabled) return false;
      dispatch(elements.recognize, "click");
      return true;
    },
    editResult(text) {
      elements.result.value = text;
      dispatch(elements.result, "input");
    },
    send(run, data) {
      windowEvents.message({
        origin: window.location.origin,
        source: run.frame.contentWindow,
        data: { taskId: run.id, ...data },
      });
    },
  };
}

test("history-restored native file can be reselected without losing restored edits", () => {
  const page = createPage();
  const file = imageFile();
  page.restoreNativeSelection(file);
  page.editResult("此前已经人工核对的文字");

  assert.equal(page.chooseFile(file), false, "unchanged chooser selection emits no change");
  assert.equal(page.changeCount, 0);
  assert.equal(page.selectedFile, null);

  page.show();
  assert.equal(page.nativeFiles.length, 0);
  assert.equal(page.selectedFile, null);
  assert.equal(page.elements.result.value, "此前已经人工核对的文字");
  assert.equal(page.elements.save.disabled, false);

  assert.equal(page.chooseFile(file), true);
  assert.equal(page.changeCount, 1);
  assert.equal(page.selectedFile, file);
  assert.equal(page.elements.recognize.disabled, true, "preview decoding completes before OCR is enabled");
  page.loadPreview();
  assert.equal(page.elements.recognize.disabled, false);
  assert.equal(page.start(), true);
  assert.equal(page.frames.length, 1);
  assert.equal(page.activeRun.file, file);
});

test("BFCache return preserves a File already held by JavaScript", () => {
  const page = createPage();
  const file = imageFile();
  page.chooseFile(file);
  page.loadPreview();
  page.editResult("返回前的人工修改");
  page.hide();
  page.show(true);

  assert.equal(page.selectedFile, file);
  assert.equal(page.nativeFiles[0], file);
  assert.equal(page.changeCount, 1);
  assert.equal(page.elements.result.value, "返回前的人工修改");
  assert.equal(page.elements.save.disabled, false);
  assert.equal(page.elements.recognize.disabled, false);
});

test("cancelling a chooser after history restoration keeps the page idle", () => {
  const page = createPage();
  page.restoreNativeSelection(imageFile());
  page.editResult("保留的结果");
  page.show();
  page.cancelChooser();

  assert.equal(page.nativeFiles.length, 0);
  assert.equal(page.selectedFile, null);
  assert.equal(page.elements.recognize.disabled, true);
  assert.equal(page.elements.result.value, "保留的结果");
  assert.equal(page.start(), false);
  assert.equal(page.frames.length, 0);
});

test("cancelling a chooser preserves an existing valid selection", () => {
  const page = createPage();
  const file = imageFile();
  page.chooseFile(file);
  page.loadPreview();
  page.editResult("已有人工修改");
  page.cancelChooser();

  assert.equal(page.nativeFiles[0], file);
  assert.equal(page.selectedFile, file);
  assert.equal(page.elements.recognize.disabled, false);
  assert.equal(page.elements.result.value, "已有人工修改");
  assert.equal(page.changeCount, 1);
});

test("empty history-restored file input does not start recognition", () => {
  const page = createPage();
  page.show();

  assert.equal(page.nativeFiles.length, 0);
  assert.equal(page.selectedFile, null);
  assert.equal(page.elements.recognize.disabled, true);
  assert.equal(page.start(), false);
  assert.equal(page.frames.length, 0);
});

test("invalid restored file is cleared and still goes through selection validation", () => {
  const page = createPage();
  const invalid = imageFile("animation.gif", "image/gif");
  page.restoreNativeSelection(invalid);
  page.show();

  assert.equal(page.nativeFiles.length, 0);
  assert.equal(page.selectedFile, null);
  assert.equal(page.chooseFile(invalid), true);
  assert.equal(page.selectedFile, null);
  assert.equal(page.elements.preview.hidden, true);
  assert.equal(page.elements.recognize.disabled, true);
  assert.equal(page.start(), false);
  assert.equal(page.frames.length, 0);
});

test("pageshow preserves an active task and its locked controls", () => {
  const page = createPage();
  const file = imageFile();
  page.chooseFile(file);
  page.loadPreview();
  page.start();
  const run = page.activeRun;
  page.show(true);

  assert.equal(page.activeRun, run);
  assert.equal(page.nativeFiles[0], file);
  assert.equal(page.fileInput.disabled, true);
  assert.equal(page.elements.result.readOnly, true);
  assert.equal(page.elements.recognize.disabled, true);
  assert.equal(page.elements.cancel.disabled, false);
  assert.equal(run.frame.removed, false);
  assert.equal(page.frames.length, 1);
});

test("old task messages cannot overwrite edits after pagehide or a retry", () => {
  const page = createPage();
  page.chooseFile(imageFile());
  page.loadPreview();
  page.start();
  const oldRun = page.activeRun;
  page.hide();

  assert.equal(page.activeRun, null);
  assert.equal(oldRun.frame.removed, true);
  assert.equal(oldRun.frame.activeWhenRemoved, null);
  page.editResult("页面返回后保留的人工修改");
  page.show(true);
  page.send(oldRun, { type: "result", text: "旧任务迟到结果", workerTerminated: true });
  assert.equal(page.elements.result.value, "页面返回后保留的人工修改");

  page.start();
  const newRun = page.activeRun;
  assert.ok(newRun.id > oldRun.id);
  page.send(oldRun, { type: "result", text: "旧任务再次迟到", workerTerminated: true });
  page.send(oldRun, { type: "result", taskId: newRun.id, text: "旧窗口冒用新任务", workerTerminated: true });
  assert.equal(page.activeRun, newRun);
  assert.equal(page.elements.result.value, "页面返回后保留的人工修改");
  assert.equal(page.elements.result.readOnly, true);
});
