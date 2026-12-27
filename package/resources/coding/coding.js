"use strict";

(() => {
  let token = "";
  let currentFilePath = "";
  let savedFileContent = "";
  let lastDiffText = "";
  let activeWorkspace = "";
  let activeWorkspaceVersion = 0;
  let currentFileWorkspace = "";
  let currentFileWorkspaceVersion = 0;
  let openRequest = 0;
  let saveRequest = 0;
  let editorRevision = 0;
  let activeRun = null;
  let activeAbortController = null;

  const $ = id => document.getElementById(id);

  function headers(extra = {}) {
    return Object.assign({ "X-KE-Coding-Token": token }, extra);
  }

  function workspaceRef() {
    return { workspaceId: activeWorkspace, workspaceVersion: activeWorkspaceVersion };
  }

  function isCurrent(ref) {
    return ref.workspaceId === activeWorkspace && ref.workspaceVersion === activeWorkspaceVersion;
  }

  async function api(path, options = {}) {
    const resp = await fetch(path, {
      cache: "no-store",
      ...options,
      headers: headers(options.headers || {})
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      if (resp.status === 409 && data.error === "workspace_mismatch") {
        throw new Error("工作区、版本或运行任务已变化，操作未执行。请先复制未保存的草稿，再刷新并核对工作区。");
      }
      if (data.error === "workspace_busy" || (resp.status === 409 && !data.error && path.startsWith("/api/coding/workspaces/"))) {
        throw new Error("任务正在运行，请结束任务后再切换工作区或创建模板项目。");
      }
      throw new Error(data.message || data.error || `请求失败 (${resp.status})`);
    }
    return data;
  }

  function detectChatEndpoint() {
    const query = new URLSearchParams(location.search);
    let candidate = query.get("chat") || "";
    if (!candidate) {
      try { candidate = sessionStorage.getItem("ke-chat") || ""; } catch {}
    }
    try {
      const u = new URL(candidate);
      if (u.protocol === "http:" && u.hostname === "127.0.0.1" && u.port) {
        sessionStorage.setItem("ke-chat", u.href);
        return u.origin;
      }
    } catch {}
    return $("endpoint-input").value.trim();
  }

  async function bootstrap() {
    const resp = await fetch("/api/coding/bootstrap", {
      cache: "no-store",
      headers: { "X-KE-Bootstrap": "1" }
    });
    if (!resp.ok) throw new Error("无法初始化编程工作台会话。");
    const info = await resp.json();
    token = info.token;
    if (info.hasCodex) $("codex-badge").hidden = false;

    const detected = detectChatEndpoint();
    if (detected) $("endpoint-input").value = detected;

    await Promise.all([refreshWorkspace(), probeModel()]);
  }

  async function probeModel() {
    const pill = $("llm-status");
    const ep = $("endpoint-input").value.trim();
    pill.textContent = "检测中...";
    pill.className = "pill muted";
    try {
      const info = await api(`/api/coding/status?endpoint=${encodeURIComponent(ep)}`);
      if (info.reachable) {
        pill.textContent = info.detail;
        pill.className = "pill ok";
      } else {
        pill.textContent = info.detail || "未连接";
        pill.className = "pill warn";
      }
    } catch (err) {
      pill.textContent = err.message;
      pill.className = "pill warn";
    }
  }

  function lockWorkspace(locked) {
    for (const id of ["workspace-select", "btn-custom-ws", "btn-new-project", "new-proj-name",
                      "new-proj-template", "btn-run-agent"]) {
      $(id).disabled = locked;
    }
    for (const button of document.querySelectorAll("#form-new-project [type=submit]")) {
      button.disabled = locked;
    }
  }

  async function refreshWorkspace(onlyIfChanged = false, discardRevision = null) {
    const data = await api("/api/coding/workspaces");
    if (data.workspaceVersion < activeWorkspaceVersion) return;
    const changed = !isCurrent(data);
    const select = $("workspace-select");
    if (changed && $("dirty-indicator").hidden === false && discardRevision !== editorRevision) {
      select.value = activeWorkspace;
      throw new Error("工作区已切换。草稿仍在原工作区，请先复制草稿，再切换工作区。");
    }
    activeWorkspace = data.workspaceId;
    activeWorkspaceVersion = data.workspaceVersion;
    select.innerHTML = "";
    for (const ws of data.workspaces) {
      const opt = document.createElement("option");
      opt.value = ws.active ? activeWorkspace : ws.path;
      opt.textContent = ws.name;
      opt.selected = Boolean(ws.active);
      select.append(opt);
    }
    select.value = activeWorkspace;
    $("workspace-path-label").textContent = activeWorkspace;
    if (!changed && onlyIfChanged) return;
    if (changed) {
      ++openRequest;
      ++editorRevision;
      currentFilePath = "";
      currentFileWorkspace = "";
      currentFileWorkspaceVersion = 0;
      savedFileContent = "";
      $("active-file-name").textContent = "未打开文件";
      $("code-editor").value = "";
      $("dirty-indicator").hidden = true;
      $("btn-save-file").disabled = true;
      showDiff("");
    }
    await Promise.all([loadFiles(), loadCheckpoints()]);
  }

  async function changeWorkspace(action, body) {
    const select = $("workspace-select");
    if (select.disabled || ($("dirty-indicator").hidden === false &&
        !confirm("切换工作区会放弃未保存的草稿，确定继续吗？"))) {
      select.value = activeWorkspace;
      return;
    }
    const discardRevision = editorRevision;
    lockWorkspace(true);
    try {
      await api("/api/coding/workspaces/" + action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, ...workspaceRef() })
      });
      if (action === "template") $("modal-new-project").close();
      await refreshWorkspace(false, discardRevision);
    } catch (err) {
      // Revert before the round trip. Another tab might also have switched.
      select.value = activeWorkspace;
      try { await refreshWorkspace(true); }
      catch { appendMessage("error", "工作区状态同步失败，请在连接恢复后刷新。"); }
      alert(err.message);
    } finally {
      lockWorkspace(false);
    }
  }

  async function loadFiles() {
    const data = await api("/api/coding/files?" + new URLSearchParams(workspaceRef()));
    if (!isCurrent(data)) return;
    const ul = $("file-list");
    ul.innerHTML = "";
    if (!data.files.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = "（工作区暂无文件）";
      ul.append(li);
      return;
    }
    for (const rel of data.files) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = rel;
      if (rel === currentFilePath) btn.classList.add("active");
      btn.addEventListener("click", () => {
        if (isCurrent(data)) return openFile(rel).catch(err => alert(err.message));
      });
      li.append(btn);
      ul.append(li);
    }
    if (!currentFilePath && $("dirty-indicator").hidden && data.files.length > 0) {
      await openFile(data.files[0]);
    }
  }

  async function openFile(rel) {
    if ($("dirty-indicator").hidden === false &&
        !confirm("打开文件会放弃未保存的草稿，确定继续吗？")) return;
    const request = ++openRequest;
    const revision = editorRevision;
    const data = await api("/api/coding/file?" + new URLSearchParams({ path: rel, ...workspaceRef() }));
    if (!isCurrent(data) || request !== openRequest || revision !== editorRevision) return;
    ++editorRevision;
    ++saveRequest;
    currentFilePath = data.path;
    currentFileWorkspace = data.workspaceId;
    currentFileWorkspaceVersion = data.workspaceVersion;
    savedFileContent = data.content;
    $("active-file-name").textContent = data.path;
    $("code-editor").value = data.content;
    $("dirty-indicator").hidden = true;
    $("btn-save-file").disabled = false;
    setViewMode("code");
    for (const b of $("file-list").querySelectorAll("button")) {
      b.classList.toggle("active", b.textContent === currentFilePath);
    }
  }

  async function saveCurrentFile() {
    if (!currentFilePath) return;
    const content = $("code-editor").value;
    const file = { path: currentFilePath, workspaceId: currentFileWorkspace, workspaceVersion: currentFileWorkspaceVersion };
    const request = ++saveRequest;
    const res = await api("/api/coding/file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...file, content })
    });
    if (!res.ok) throw new Error(res.message || "保存失败。");
    if (!isCurrent(file) || currentFilePath !== file.path || request !== saveRequest) return;
    savedFileContent = content;
    $("dirty-indicator").hidden = $("code-editor").value === content;
    if (res.diff) showDiff(res.diff);
    await loadCheckpoints();
  }

  async function loadCheckpoints() {
    const ref = workspaceRef();
    const data = await api("/api/coding/checkpoints?" + new URLSearchParams(ref));
    if (!isCurrent(data)) return;
    const ul = $("checkpoint-list");
    ul.innerHTML = "";
    for (const id of data.damaged || []) {
      const li = document.createElement("li");
      li.className = "cp-item warn";
      li.textContent = `检查点 ${id} 损坏或无法读取，已禁止恢复。请保留原件并检查备份。`;
      ul.append(li);
    }
    if (!data.items || !data.items.length) {
      if (data.damaged?.length) return;
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = "改码后将自动生成检查点。";
      ul.append(li);
      return;
    }
    for (const cp of data.items) {
      const li = document.createElement("li");
      li.className = "cp-item";
      const meta = document.createElement("div");
      meta.className = "cp-meta";
      meta.textContent = `${cp.id} · ${cp.fileCount} 文件`;
      const sum = document.createElement("div");
      sum.className = "cp-summary";
      sum.textContent = cp.promptSummary;
      const acts = document.createElement("div");
      acts.className = "cp-actions";

      const btnDiff = document.createElement("button");
      btnDiff.type = "button";
      btnDiff.className = "btn small";
      btnDiff.textContent = "看 Diff";
      btnDiff.addEventListener("click", () => {
        if (!isCurrent(ref)) return;
        const joined = (cp.files || []).map(f => f.unifiedDiff || f.UnifiedDiff || "").filter(Boolean).join("\n\n");
        showDiff(joined || "（该检查点没有行级文本差异）");
        setViewMode("diff");
      });

      const btnUndo = document.createElement("button");
      btnUndo.type = "button";
      btnUndo.className = "btn small";
      btnUndo.textContent = "回滚到此版前";
      btnUndo.addEventListener("click", async () => {
        if (!confirm(`确认回滚检查点 ${cp.id} 吗？该次改动涉及的 ${cp.fileCount} 个文件将恢复原状。`)) return;
        try {
          await api("/api/coding/checkpoints/restore", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: cp.id, ...ref })
          });
          if (!isCurrent(ref)) return;
          await loadFiles();
          if (!isCurrent(ref)) return;
          if (currentFilePath && $("dirty-indicator").hidden) await openFile(currentFilePath);
          appendMessage("system", `已回滚检查点 ${cp.id}`);
        } catch (err) { alert(err.message); }
      });

      acts.append(btnDiff, btnUndo);
      li.append(meta, sum, acts);
      ul.append(li);
    }
  }

  function showDiff(diffText) {
    lastDiffText = diffText;
    const box = $("diff-view");
    box.innerHTML = "";
    for (const line of (diffText || "").split("\n")) {
      const span = document.createElement("span");
      span.className = "diff-line";
      if (line.startsWith("+") && !line.startsWith("+++")) span.classList.add("add");
      else if (line.startsWith("-") && !line.startsWith("---")) span.classList.add("del");
      else if (line.startsWith("@@")) span.classList.add("hunk");
      span.textContent = line;
      box.append(span);
    }
  }

  function setViewMode(mode) {
    const isDiff = mode === "diff";
    $("code-editor").hidden = isDiff;
    $("diff-view").hidden = !isDiff;
    $("btn-view-code").classList.toggle("secondary", isDiff);
    $("btn-view-diff").classList.toggle("secondary", !isDiff);
  }

  function appendMessage(kind, text) {
    const div = document.createElement("div");
    div.className = `msg ${kind}`;
    div.textContent = text;
    $("agent-log").append(div);
    $("agent-log").scrollTop = $("agent-log").scrollHeight;
    return div;
  }

  function createStepCard(step, maxSteps) {
    const card = document.createElement("div");
    card.className = "msg step";
    const title = document.createElement("strong");
    title.textContent = `步骤 ${step} / ${maxSteps}`;
    card.append(title);

    const thinkDetails = document.createElement("details");
    thinkDetails.hidden = true;
    const sum = document.createElement("summary");
    sum.textContent = "思考过程";
    const thinkPre = document.createElement("pre");
    thinkDetails.append(sum, thinkPre);
    card.append(thinkDetails);

    const textDiv = document.createElement("div");
    textDiv.style.marginTop = ".3rem";
    textDiv.style.whiteSpace = "pre-wrap";
    card.append(textDiv);

    const toolsDiv = document.createElement("div");
    toolsDiv.style.marginTop = ".35rem";
    card.append(toolsDiv);

    $("agent-log").append(card);
    $("agent-log").scrollTop = $("agent-log").scrollHeight;
    return { card, thinkDetails, thinkPre, textDiv, toolsDiv };
  }

  async function runAgentTask() {
    const task = $("task-input").value.trim();
    if (!task) return;
    const endpoint = $("endpoint-input").value.trim();
    const mode = $("mode-select").value;
    const verifyCommand = $("verify-cmd-input").value.trim();

    appendMessage("user", task);
    $("task-input").value = "";
    lockWorkspace(true);
    $("btn-stop-agent").disabled = false;
    $("agent-run-state").textContent = "运行中...";

    const ref = workspaceRef();
    activeAbortController = new AbortController();
    let currentCard = null;
    let combinedDiffs = [];
    let receivedTerminal = false;

    try {
      const resp = await fetch("/api/coding/agent/run", {
        method: "POST",
        headers: headers({ "Content-Type": "application/json" }),
        body: JSON.stringify({ ...ref, endpoint, task, mode, verifyCommand, maxSteps: 10, autoVerify: true }),
        signal: activeAbortController.signal
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.message || err.error || `启动失败 (${resp.status})`);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let currentEvent = "message";

      const handleEvent = (ev, rawData) => {
        let data = {};
        try { data = JSON.parse(rawData); } catch {}
        if (ev === "run_started") {
          if (data.runId) activeRun = { ...ref, runId: data.runId };
        } else if (ev === "status") {
          $("llm-status").textContent = `${data.model} (n_ctx=${data.contextLength})`;
          $("llm-status").className = "pill ok";
        } else if (ev === "step_start") {
          currentCard = createStepCard(data.step, data.maxSteps);
        } else if (ev === "reasoning_delta" && currentCard) {
          currentCard.thinkDetails.hidden = false;
          currentCard.thinkPre.textContent += data.delta || "";
        } else if (ev === "text_delta" && currentCard) {
          currentCard.textDiv.textContent += data.delta || "";
          $("agent-log").scrollTop = $("agent-log").scrollHeight;
        } else if (ev === "tool_call" && currentCard) {
          const badge = document.createElement("div");
          badge.innerHTML = `<span class="tool-pill">${escapeHtml(data.name)}</span>`;
          badge.dataset.callId = data.id;
          const argPre = document.createElement("pre");
          argPre.textContent = typeof data.arguments === "string" ? data.arguments : JSON.stringify(data.arguments, null, 2);
          badge.append(argPre);
          currentCard.toolsDiv.append(badge);
        } else if (ev === "tool_result" && currentCard) {
          const pill = document.createElement("span");
          pill.className = data.ok ? "tool-pill" : "tool-pill fail";
          pill.textContent = `${data.name}: ${data.ok ? "成功" : "失败"}`;
          const resPre = document.createElement("pre");
          resPre.textContent = data.output || "";
          currentCard.toolsDiv.append(pill, resPre);
          if (data.diff) combinedDiffs.push(data.diff);
          $("agent-log").scrollTop = $("agent-log").scrollHeight;
        } else if (ev === "exec_output") {
          $("exec-output").textContent += (data.line || "") + "\n";
          $("exec-output").scrollTop = $("exec-output").scrollHeight;
        } else if (ev === "verify_result") {
          appendMessage(data.passed ? "system" : "error",
            `自动测试验证：${data.passed ? "通过" : "未通过"}\n${data.output || ""}`);
        } else if (ev === "checkpoint") {
          appendMessage("system", `已保存回滚检查点：${data.Id || data.id}（${data.FileCount ?? data.fileCount} 个文件）`);
        } else if (ev === "done") {
          receivedTerminal = true;
          if (combinedDiffs.length) showDiff(combinedDiffs.join("\n\n"));
          $("agent-run-state").textContent = "已完成";
        } else if (ev === "error") {
          receivedTerminal = true;
          appendMessage("error", data.message || "执行出错");
          $("agent-run-state").textContent = "已中断";
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          let evName = "message";
          let dataLines = [];
          for (const line of block.split("\n")) {
            if (line.startsWith("event:")) evName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          if (dataLines.length) handleEvent(evName, dataLines.join("\n"));
        }
      }
      if (!receivedTerminal) throw new Error("任务连接中断，请核对工作区和检查点。");
    } catch (err) {
      if (err.name !== "AbortError") appendMessage("error", err.message);
      $("agent-run-state").textContent = "已停止";
    } finally {
      activeRun = null;
      activeAbortController = null;
      $("btn-stop-agent").disabled = true;
      try {
        const previous = currentFilePath;
        await refreshWorkspace();
        if (previous && currentFilePath === previous && $("dirty-indicator").hidden) await openFile(previous);
      } catch (err) {
        appendMessage("error", "请刷新工作区状态。" + err.message);
      } finally {
        lockWorkspace(false);
      }
    }
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
  }

  document.addEventListener("DOMContentLoaded", () => {
    bootstrap().catch(err => appendMessage("error", err.message));

    $("btn-probe").addEventListener("click", probeModel);
    const resync = () => {
      if (!$("workspace-select").disabled) return refreshWorkspace().catch(err => appendMessage("error", err.message));
    };
    $("btn-refresh-files").addEventListener("click", resync);
    globalThis.addEventListener?.("online", resync);
    $("btn-refresh-cp").addEventListener("click", () => loadCheckpoints().catch(err => alert(err.message)));
    $("btn-view-code").addEventListener("click", () => setViewMode("code"));
    $("btn-view-diff").addEventListener("click", () => setViewMode("diff"));
    $("btn-save-file").addEventListener("click", () => saveCurrentFile().catch(e => alert(e.message)));

    $("code-editor").addEventListener("input", () => {
      ++editorRevision;
      $("dirty-indicator").hidden = ($("code-editor").value === savedFileContent);
    });
    $("code-editor").addEventListener("keydown", e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveCurrentFile().catch(err => alert(err.message));
      }
    });

    $("workspace-select").addEventListener("change", () =>
      changeWorkspace("select", { path: $("workspace-select").value }));

    $("btn-custom-ws").addEventListener("click", () => {
      const target = prompt("输入本地已有项目文件夹的完整路径：");
      if (target) return changeWorkspace("select", { path: target });
    });

    $("btn-new-file").addEventListener("click", async () => {
      const rel = prompt("输入新文件相对路径（如 src/helper.py）：");
      if (!rel) return;
      const ref = workspaceRef();
      try {
        const res = await api("/api/coding/file", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...ref, path: rel, content: "" })
        });
        if (!isCurrent(ref)) return;
        if (!res.ok) throw new Error(res.message || "新建失败。");
        await loadFiles();
        if (isCurrent(ref)) await openFile(rel);
      } catch (err) { alert(err.message); }
    });

    $("btn-new-project").addEventListener("click", () => $("modal-new-project").showModal());
    $("btn-cancel-proj").addEventListener("click", () => $("modal-new-project").close());
    $("form-new-project").addEventListener("submit", e => {
      e.preventDefault();
      return changeWorkspace("template", {
        name: $("new-proj-name").value.trim(),
        template: $("new-proj-template").value
      });
    });

    $("btn-run-exec").addEventListener("click", async () => {
      const command = $("exec-input").value.trim();
      if (!command) return;
      const ref = workspaceRef();
      $("exec-output").textContent = `$ ${command}\n运行中...\n`;
      try {
        const res = await api("/api/coding/exec", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...ref, command })
        });
        if (!isCurrent(ref)) return;
        $("exec-output").textContent = `$ ${command}\n${res.output}`;
      } catch (err) {
        if (isCurrent(ref)) $("exec-output").textContent = `错误：${err.message}`;
      }
    });

    $("btn-run-agent").addEventListener("click", runAgentTask);
    $("btn-stop-agent").addEventListener("click", async () => {
      // Before run_started we can only disconnect our own pending request.
      if (!activeRun) {
        activeAbortController?.abort();
        return;
      }
      await api("/api/coding/agent/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(activeRun)
      }).catch(err => alert(err.message));
    });

    $("task-input").addEventListener("keydown", e => {
      if (e.ctrlKey && e.key === "Enter") {
        e.preventDefault();
        if (!$("btn-run-agent").disabled) runAgentTask();
      }
    });

    for (const chip of document.querySelectorAll(".chip")) {
      chip.addEventListener("click", () => {
        $("task-input").value = chip.dataset.prompt || "";
        $("task-input").focus();
      });
    }
  });
})();
