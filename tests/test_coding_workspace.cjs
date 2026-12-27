"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const dir = path.join(__dirname, "../package/resources/coding");
const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
const source = fs.readFileSync(path.join(dir, "coding.js"), "utf8");

function element() {
  return {
    value: "", disabled: false, children: [], handlers: {},
    classList: { add() {}, toggle() {} },
    querySelectorAll() { return []; },
    close() { this.closed = true; },
    append(...nodes) { this.children.push(...nodes); },
    set innerHTML(value) { this.children = []; },
    addEventListener(name, listener) { this.handlers[name] = listener; },
    dispatch(name) { return this.handlers[name]({ preventDefault() {} }); }
  };
}

// Execute the actual page event handlers against the IDs in its HTML. Record
// the selected value at the start of each GET, before the response can help.
function twoProjects() {
  return {
    active: "A", version: 1, reject: 0, requests: [],
    files: { A: { "note.txt": "original A" }, B: { "note.txt": "original B" } }
  };
}

async function page(server = { active: "A", version: 1, reject: 409, requests: [], files: {} }) {
  const nodes = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(m => [m[1], element()]));
  const select = nodes["workspace-select"];
  const submit = element();
  const document = Object.assign(element(), {
    getElementById: id => nodes[id],
    createElement: element,
    querySelectorAll: selector => selector === "#form-new-project [type=submit]" ? [submit] : []
  });
  const alerts = [], beforeGet = [];
  const reply = (data, status = 200) => ({ ok: status < 300, status, json: async () => data });
  async function fetch(url, options) {
    const [path, query] = url.split("?");
    const ref = { workspaceId: server.active, workspaceVersion: server.version };
    const args = options.body ? JSON.parse(options.body) : Object.fromEntries(new URLSearchParams(query));
    const files = server.files[server.active] || {};
    if (options.method === "POST" || ["file", "files", "checkpoints"].includes(path.slice("/api/coding/".length))) {
      server.requests.push({ path, args });
      if (args.workspaceId !== ref.workspaceId || Number(args.workspaceVersion) !== ref.workspaceVersion) {
        return reply({ ...ref, error: "workspace_mismatch", activeWorkspace: server.active }, 409);
      }
    }
    switch (path) {
      case "/api/coding/bootstrap": return reply({ token: "fixture" });
      case "/api/coding/status": return reply({});
      case "/api/coding/files": return reply({ ...ref, workspace: server.active, files: Object.keys(files) });
      case "/api/coding/checkpoints": return reply({ ...ref, items: server.checkpoints || [], damaged: server.damaged });
      case "/api/coding/checkpoints/restore": return reply({ ok: true });
      case "/api/coding/exec": return reply({ ok: true, output: "ok" });
      case "/api/coding/file": {
        const save = options.method === "POST";
        if (save) files[args.path] = args.content;
        const response = save ? reply({ ok: true }) : reply({ ...ref, path: args.path, content: files[args.path] });
        if (server.pause === (save ? "save" : "open")) {
          server.pause = "";
          return new Promise(resolve => { server.release = () => resolve(response); });
        }
        return response;
      }
      case "/api/coding/workspaces":
        beforeGet.push(select.value);
        if (server.offline) throw new Error("offline");
        return reply({ ...ref, active: server.active, workspaces: ["A", "B", "C"].map(id =>
          ({ name: id, path: id, active: id === server.active })) });
      case "/api/coding/workspaces/select":
      case "/api/coding/workspaces/template":
        if (server.reject) return reply({ error: server.reject === 409 ? "workspace_busy" : "forbidden" }, server.reject);
        server.active = args.path || args.name;
        ++server.version;
        return reply({ active: server.active, workspaceId: server.active, workspaceVersion: server.version });
      case "/api/coding/agent/cancel":
        if (!server.runId || args.runId !== server.runId)
          return reply({ ...ref, error: "workspace_mismatch" }, 409);
        server.cancelled = args.runId;
        server.finish();
        return reply({ ok: true });
      case "/api/coding/agent/run":
        if (server.runId) {
          const encode = event => new TextEncoder().encode("event: " + event + "\ndata: " +
            JSON.stringify({ runId: server.runId }) + "\n\n");
          return new Response(new ReadableStream({
            start(controller) {
              controller.enqueue(encode("run_started"));
              server.finish = () => { controller.enqueue(encode("done")); controller.close(); };
            }
          }));
        }
        return new Promise((resolve, reject) => {
          server.finish = event => resolve(new Response(event ? "event: " + event + "\ndata: {}\n\n" : ""));
          options.signal.addEventListener("abort", () => reject(options.signal.reason));
        });
      default: throw new Error(url);
    }
  }
  vm.runInNewContext(source, {
    document, fetch, confirm: () => true, alert: msg => alerts.push(msg), prompt: () => "B", location: { search: "" },
    addEventListener: (name, callback) => document.addEventListener(name, callback),
    URLSearchParams, URL, AbortController, TextDecoder
  });
  document.dispatch("DOMContentLoaded");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(select.value, server.active);
  return { document, server, nodes, select, alerts, beforeGet, submit };
}

test("409 restores A before resync, another tab's active ID wins on refresh", async () => {
  const { server, nodes, select, alerts, beforeGet } = await page();
  select.value = "B";
  await select.dispatch("change");
  assert.equal(select.value, "A");
  assert.match(alerts[0], /任务正在运行/);
  assert.deepEqual(beforeGet, ["", "A"]);
  server.active = "C";
  server.reject = 403;
  select.value = "B";
  await select.dispatch("change");
  assert.equal(beforeGet.at(-1), "A");
  assert.equal(select.value, "C");
  assert.equal(nodes["workspace-path-label"].textContent, "C");
  server.reject = 0;
  select.value = "B";
  await select.dispatch("change");
  assert.equal(select.value, "B");
  assert.equal(server.active, "B");
});

test("template and custom workspace conflicts refresh the same controls", async () => {
  const { nodes, select, alerts, beforeGet } = await page();
  await nodes["form-new-project"].dispatch("submit");
  await nodes["btn-custom-ws"].dispatch("click");
  assert.equal(select.value, "A");
  assert.equal(alerts.length, 2);
  assert.deepEqual(beforeGet, ["", "A", "A"]);
});

for (const end of ["done", "error", "abort", "disconnect"]) {
  test("lock workspace through task and resync on " + end, async () => {
    const { document, server, nodes, select, beforeGet, submit } = await page();
    nodes["task-input"].value = "test";
    const running = nodes["btn-run-agent"].dispatch("click");
    const controls = [select, submit, nodes["btn-custom-ws"], nodes["btn-new-project"],
                      nodes["new-proj-template"], nodes["new-proj-name"], nodes["btn-run-agent"]];
    for (const control of controls) assert.equal(control.disabled, true);
    server.active = "C";
    server.offline = end === "disconnect";
    if (end === "abort") await nodes["btn-stop-agent"].dispatch("click");
    else server.finish(server.offline ? "" : end);
    await running;
    assert.equal(beforeGet.length, 2);
    for (const control of controls) assert.equal(control.disabled, false);
    if (server.offline) {
      server.offline = false;
      await document.dispatch("online");
    }
    assert.equal(select.value, "C");
    assert.equal(nodes["workspace-path-label"].textContent, "C");
  });
}

test("two tabs reject stale save, keep A draft and dirty state even after B returns to A", async () => {
  const server = twoProjects();
  const { nodes, alerts, document } = await page(server);
  const second = await page(server);
  const editor = nodes["code-editor"];
  assert.equal(editor.value, "original A");
  editor.value = "draft from A";
  editor.dispatch("input");
  for (const target of ["B", "A"]) {
    second.select.value = target;
    await second.select.dispatch("change");
    await nodes["btn-save-file"].dispatch("click");
    const save = server.requests.at(-1);
    assert.equal(save.path, "/api/coding/file");
    assert.deepEqual(save.args, {
      workspaceId: "A", workspaceVersion: 1, path: "note.txt", content: "draft from A"
    });
    assert.match(alerts.at(-1), /工作区.*草稿/);
    await document.dispatch("online");
    assert.equal(editor.value, "draft from A");
    assert.equal(nodes["dirty-indicator"].hidden, false);
    assert.equal(nodes["btn-save-file"].disabled, false);
    assert.equal(server.files.A["note.txt"], "original A");
    assert.equal(server.files.B["note.txt"], "original B");
  }
});

for (const operation of ["open", "save"]) {
  test("late " + operation + " from A does not change B or clear its draft", async () => {
    const server = twoProjects();
    const { nodes, select } = await page(server);
    const editor = nodes["code-editor"];
    server.pause = operation;
    const pending = operation === "open"
      ? nodes["file-list"].children[0].children[0].dispatch("click")
      : nodes["btn-save-file"].dispatch("click");
    select.value = "B";
    await select.dispatch("change");
    assert.equal(editor.value, "original B");
    editor.value = "draft B";
    editor.dispatch("input");
    server.release();
    await pending;
    assert.equal(editor.value, "draft B");
    assert.equal(nodes["dirty-indicator"].hidden, false);
    await nodes["btn-save-file"].dispatch("click");
    assert.equal(server.files.B["note.txt"], "draft B");
    assert.equal(nodes["dirty-indicator"].hidden, true);
  });
}

test("all file, command and restore actions use the displayed workspace generation", async () => {
  const server = twoProjects();
  server.checkpoints = [{ id: "cp", fileCount: 1, files: [] }];
  const { nodes, alerts } = await page(server);
  await nodes["btn-new-file"].dispatch("click");
  assert.equal(server.files.A.B, "");
  nodes["exec-input"].value = "python -V";
  await nodes["btn-run-exec"].dispatch("click");
  await nodes["checkpoint-list"].children[0].children[2].children[1].dispatch("click");
  assert.deepEqual(alerts, []);
  for (const suffix of ["file", "exec", "checkpoints/restore"]) {
    const { args } = server.requests.find(row => row.path === "/api/coding/" + suffix && typeof row.args.workspaceVersion === "number");
    assert.equal(args.workspaceId, "A");
    assert.equal(args.workspaceVersion, 1);
  }
});

test("edits made during a save stay dirty against the saved content", async () => {
  const server = twoProjects();
  const { nodes } = await page(server);
  const editor = nodes["code-editor"];
  editor.value = "saved from A";
  editor.dispatch("input");
  server.pause = "save";
  const pending = nodes["btn-save-file"].dispatch("click");
  editor.value = "original A";
  editor.dispatch("input");
  server.release();
  await pending;
  assert.equal(server.files.A["note.txt"], "saved from A");
  assert.equal(editor.value, "original A");
  assert.equal(nodes["dirty-indicator"].hidden, false);
});

for (const action of ["select", "template"]) {
  test(action + " conflicts leave stale A draft and version intact through A → B → A", async () => {
    const server = twoProjects();
    const { nodes, alerts, select } = await page(server);
    const second = await page(server);
    const editor = nodes["code-editor"];
    editor.value = "keep draft";
    editor.dispatch("input");
    for (const target of ["B", "A"]) {
      second.select.value = target;
      await second.select.dispatch("change");
      const version = server.version;
      if (action === "template") {
        nodes["new-proj-name"].value = "C";
        await nodes["form-new-project"].dispatch("submit");
        assert.ok(!nodes["modal-new-project"].closed);
      } else {
        select.value = "C";
        await select.dispatch("change");
      }
      const { path, args } = server.requests.at(-1);
      assert.equal(path, "/api/coding/workspaces/" + action);
      assert.equal(args.workspaceId, "A");
      assert.equal(args.workspaceVersion, 1);
      assert.equal(server.active, target);
      assert.equal(server.version, version);
      assert.equal(editor.value, "keep draft");
      assert.equal(nodes["dirty-indicator"].hidden, false);
      assert.equal(select.value, "A");
      assert.match(alerts.at(-1), /工作区.*草稿/);
    }
  });
}

test("current template binds displayed identity and closes after success", async () => {
  const server = twoProjects();
  const { nodes, alerts, select } = await page(server);
  nodes["new-proj-name"].value = "C";
  await nodes["form-new-project"].dispatch("submit");
  const { args } = server.requests.find(row => row.path.endsWith("/template"));
  assert.deepEqual(args, { name: "C", template: "", workspaceId: "A", workspaceVersion: 1 });
  assert.equal(select.value, "C");
  assert.ok(nodes["modal-new-project"].closed);
  assert.deepEqual(alerts, []);
});

for (const drift of ["none", "workspace", "version", "run"]) {
  test("cancel binds the SSE run and its workspace, drift=" + drift, async () => {
    const server = twoProjects();
    server.runId = "original";
    const { nodes, alerts } = await page(server);
    const editor = nodes["code-editor"];
    editor.value = "keep draft";
    editor.dispatch("input");
    nodes["task-input"].value = "task";
    const running = nodes["btn-run-agent"].dispatch("click");
    await new Promise(resolve => setImmediate(resolve));
    if (drift === "workspace") server.active = "B";
    if (drift === "version") server.version += 2;
    if (drift === "run") server.runId = "new";
    await nodes["btn-stop-agent"].dispatch("click");
    const { args } = server.requests.find(row => row.path.endsWith("/cancel"));
    assert.deepEqual(args, { runId: "original", workspaceId: "A", workspaceVersion: 1 });
    if (drift === "none") {
      assert.equal(server.cancelled, "original");
      assert.deepEqual(alerts, []);
    } else {
      assert.equal(server.cancelled, undefined);
      assert.match(alerts.at(-1), /工作区.*草稿/);
      server.finish();
    }
    await running;
    assert.equal(editor.value, "keep draft");
    assert.equal(nodes["dirty-indicator"].hidden, false);
  });
}

test("damaged checkpoint IDs remain visible without a restore button", async () => {
  const server = twoProjects();
  server.damaged = ["broken-entry"];
  const { nodes } = await page(server);
  const items = nodes["checkpoint-list"].children;
  assert.equal(items.length, 1);
  assert.match(items[0].textContent, /broken-entry.*损坏.*禁止恢复/);
  assert.equal(items[0].children.length, 0);
});

test("conflict keeps a draft typed in an empty workspace", async () => {
  const server = twoProjects();
  server.files.A = {};
  const { nodes, select, alerts } = await page(server);
  nodes["code-editor"].value = "scratch";
  nodes["code-editor"].dispatch("input");
  server.active = "B";
  ++server.version;
  select.value = "C";
  await select.dispatch("change");
  assert.match(alerts.at(-1), /工作区.*草稿/);
  assert.equal(nodes["code-editor"].value, "scratch");
  assert.equal(nodes["dirty-indicator"].hidden, false);
});
