"use strict";

(() => {
  let token = "";
  let currentFilePath = "";
  let savedFileContent = "";
  let lastDiffText = "";
  let activeRunId = "";
  let activeAbortController = null;

  const $ = id => document.getElementById(id);

  function headers(extra = {}) {
    return Object.assign({ "X-KE-Coding-Token": token }, extra);
  }

  async function api(path, options = {}) {
    const resp = await fetch(path, {
      cache: "no-store",
      ...options,
      headers: headers(options.headers || {})
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `请求失败 (${resp.status})`);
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

    await Promise.all([loadWorkspaces(), loadFiles(), loadCheckpoints(), probeModel()]);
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

  async function loadWorkspaces() {
    const data = await api("/api/coding/workspaces");
    const select = $("workspace-select");
    select.innerHTML = "";
    for (const ws of data.workspaces) {
      const opt = document.createElement("option");
      opt.value = ws.path;
      opt.textContent = ws.name;
      opt.selected = Boolean(ws.active);
      select.append(opt);
    }
    $("workspace-path-label").textContent = data.active;
  }

  async function loadFiles() {
    const data = await api("/api/coding/files");
    $("workspace-path-label").textContent = data.workspace;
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
      btn.addEventListener("click", () => openFile(rel));
      li.append(btn);
      ul.append(li);
    }
    if (!currentFilePath && data.files.length > 0) {
      await openFile(data.files[0]);
    }
  }

  async function openFile(rel) {
    const data = await api(`/api/coding/file?path=${encodeURIComponent(rel)}`);
    currentFilePath = data.path;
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
    const res = await api("/api/coding/file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: currentFilePath, content })
    });
    savedFileContent = content;
    $("dirty-indicator").hidden = true;
    if (res.diff) showDiff(res.diff);
    await loadCheckpoints();
  }

  async function loadCheckpoints() {
    const data = await api("/api/coding/checkpoints");
    const ul = $("checkpoint-list");
    ul.innerHTML = "";
    if (!data.items || !data.items.length) {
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
        await api("/api/coding/checkpoints/restore", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: cp.id })
        });
        await loadFiles();
        if (currentFilePath) {
          try { await openFile(currentFilePath); } catch { currentFilePath = ""; }
        }
        appendMessage("system", `已回滚检查点 ${cp.id}`);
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
    $("btn-run-agent").disabled = true;
    $("btn-stop-agent").disabled = false;
    $("agent-run-state").textContent = "运行中...";

    activeAbortController = new AbortController();
    let currentCard = null;
    let combinedDiffs = [];

    try {
      const resp = await fetch("/api/coding/agent/run", {
        method: "POST",
        headers: headers({ "Content-Type": "application/json" }),
        body: JSON.stringify({ endpoint, task, mode, verifyCommand, maxSteps: 10, autoVerify: true }),
        signal: activeAbortController.signal
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.error || `启动失败 (${resp.status})`);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let currentEvent = "message";

      const handleEvent = (ev, rawData) => {
        let data = {};
        try { data = JSON.parse(rawData); } catch {}
        if (ev === "run_started") {
          activeRunId = data.runId || "";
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
          if (combinedDiffs.length) showDiff(combinedDiffs.join("\n\n"));
          $("agent-run-state").textContent = "已完成";
        } else if (ev === "error") {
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
      await Promise.all([loadFiles(), loadCheckpoints()]);
      if (currentFilePath) {
        try { await openFile(currentFilePath); } catch {}
      }
    } catch (err) {
      if (err.name !== "AbortError") appendMessage("error", err.message);
      $("agent-run-state").textContent = "已停止";
    } finally {
      activeRunId = "";
      activeAbortController = null;
      $("btn-run-agent").disabled = false;
      $("btn-stop-agent").disabled = true;
    }
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
  }

  document.addEventListener("DOMContentLoaded", () => {
    bootstrap().catch(err => appendMessage("error", err.message));

    $("btn-probe").addEventListener("click", probeModel);
    $("btn-refresh-files").addEventListener("click", loadFiles);
    $("btn-refresh-cp").addEventListener("click", loadCheckpoints);
    $("btn-view-code").addEventListener("click", () => setViewMode("code"));
    $("btn-view-diff").addEventListener("click", () => setViewMode("diff"));
    $("btn-save-file").addEventListener("click", () => saveCurrentFile().catch(e => alert(e.message)));

    $("code-editor").addEventListener("input", () => {
      $("dirty-indicator").hidden = ($("code-editor").value === savedFileContent);
    });
    $("code-editor").addEventListener("keydown", e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveCurrentFile().catch(err => alert(err.message));
      }
    });

    $("workspace-select").addEventListener("change", async () => {
      try {
        await api("/api/coding/workspaces/select", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: $("workspace-select").value })
        });
        currentFilePath = "";
        await Promise.all([loadFiles(), loadCheckpoints()]);
      } catch (err) { alert(err.message); }
    });

    $("btn-custom-ws").addEventListener("click", async () => {
      const target = prompt("输入本地已有项目文件夹的完整路径：", $("workspace-path-label").textContent);
      if (!target) return;
      try {
        await api("/api/coding/workspaces/select", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: target })
        });
        currentFilePath = "";
        await Promise.all([loadWorkspaces(), loadFiles(), loadCheckpoints()]);
      } catch (err) { alert(err.message); }
    });

    $("btn-new-file").addEventListener("click", async () => {
      const rel = prompt("输入新文件相对路径（如 src/helper.py）：");
      if (!rel) return;
      try {
        await api("/api/coding/file", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: rel, content: "" })
        });
        await loadFiles();
        await openFile(rel);
      } catch (err) { alert(err.message); }
    });

    $("btn-new-project").addEventListener("click", () => $("modal-new-project").showModal());
    $("btn-cancel-proj").addEventListener("click", () => $("modal-new-project").close());
    $("form-new-project").addEventListener("submit", async e => {
      e.preventDefault();
      try {
        await api("/api/coding/workspaces/template", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: $("new-proj-name").value.trim(),
            template: $("new-proj-template").value
          })
        });
        $("modal-new-project").close();
        currentFilePath = "";
        await Promise.all([loadWorkspaces(), loadFiles(), loadCheckpoints()]);
      } catch (err) { alert(err.message); }
    });

    $("btn-run-exec").addEventListener("click", async () => {
      const command = $("exec-input").value.trim();
      if (!command) return;
      $("exec-output").textContent = `$ ${command}\n运行中...\n`;
      try {
        const res = await api("/api/coding/exec", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ command })
        });
        $("exec-output").textContent = `$ ${command}\n${res.output}`;
      } catch (err) {
        $("exec-output").textContent = `错误：${err.message}`;
      }
    });

    $("btn-run-agent").addEventListener("click", runAgentTask);
    $("btn-stop-agent").addEventListener("click", async () => {
      if (activeAbortController) activeAbortController.abort();
      if (activeRunId) {
        await api("/api/coding/agent/cancel", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ runId: activeRunId })
        }).catch(() => {});
      }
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
