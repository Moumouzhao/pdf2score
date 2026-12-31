(function () {
  "use strict";

  const MAX_BYTES = 50 * 1024 * 1024;
  const state = {
    engines: [],
    files: [],
    jobs: [],
    jobsSyncAt: 0,
    lastCompletedId: null,
    pollTimer: null,
    tickTimer: null,
    history: [],
    lastResult: null,
    settings: null,
    forceShowAudiveris: false,
    forceShowHomr: false
  };

  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  function fmtBytes(n) {
    if (n == null || isNaN(n)) return "—";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / 1024 / 1024).toFixed(2) + " MB";
  }
  function fmtSec(n) {
    if (n == null || isNaN(n)) return "—";
    return Number(n).toFixed(1) + " s";
  }
  function fmtDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    const p = (x) => String(x).padStart(2, "0");
    return (d.getMonth() + 1) + "/" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function engineLabel(name) {
    return name === "audiveris" ? "Audiveris" : (name === "homr" ? "homr" : (name || "—"));
  }

  async function readError(resp) {
    try {
      const data = await resp.json();
      const d = data.detail;
      if (d && typeof d === "object") return d.message || d.code || JSON.stringify(d);
      if (typeof d === "string") return d;
      return data.message || ("HTTP " + resp.status);
    } catch (e) { return "HTTP " + resp.status; }
  }

  // ---- engines ---------------------------------------------------------
  function renderEngines() {
    const badges = $("engineBadges");
    badges.innerHTML = state.engines.map((e) => {
      const ok = e.installed && e.available;
      const ver = e.version ? " " + e.version : "";
      let text;
      if (ok) {
        text = engineLabel(e.name) + ver + " 已就绪";
      } else if (e.name === "audiveris") {
        text = "Audiveris 未检测到";
      } else {
        text = engineLabel(e.name) + " 未安装";
      }
      return '<span class="badge ' + (ok ? "ok" : "") + '"><span class="dot"></span>' + esc(text) + "</span>";
    }).join("");

    const select = $("engineSelect");
    const prevValue = select.value;
    const options = [];
    state.engines.forEach((e) => {
      if (e.name !== "audiveris" && e.name !== "homr") return;
      const ok = e.installed && e.available;
      options.push('<option value="' + esc(e.name) + '">' + esc(engineLabel(e.name)) + (ok ? (e.version ? " " + esc(e.version) : "") : "（未安装）") + "</option>");
    });
    if (!options.length) options.push('<option value="audiveris">Audiveris</option>');
    select.innerHTML = options.join("");
    if (prevValue && state.engines.some((e) => e.name === prevValue)) {
      select.value = prevValue;
    } else {
      select.value = state.engines.some((e) => e.name === "audiveris") ? "audiveris" : (state.engines[0] ? state.engines[0].name : "audiveris");
    }
    updateEngineNote();
    select.onchange = () => { updateEngineNote(); updateHomrUI(); renderSelectedFiles(); };
    updateAudiverisUI();
    updateHomrUI();
  }

  function renderSettings() {
    if (state.settings) {
      const s = state.settings;
      if ($("dataDirText")) $("dataDirText").textContent = s.dataDir || "—";
      if ($("audiverisPath") && document.activeElement !== $("audiverisPath")) {
        $("audiverisPath").value = s.audiverisPath || s.audiverisSaved || "";
      }
      if ($("homrPath") && document.activeElement !== $("homrPath")) {
        $("homrPath").value = s.homrPath || s.homrSaved || "";
      }
    }
    updateAudiverisUI();
    updateHomrUI();
  }

  async function loadEngines() {
    try {
      const resp = await fetch("/api/engines");
      const data = await resp.json();
      state.engines = data.engines || [];
    } catch (e) {
      state.engines = [];
    }
    renderEngines();
  }

  async function loadSettings() {
    try {
      const resp = await fetch("/api/settings");
      if (resp.ok) state.settings = await resp.json();
    } catch (e) { /* keep previous */ }
    renderSettings();
  }

  function audiverisReady() {
    const eng = state.engines.find((e) => e.name === "audiveris");
    return !!(eng && eng.installed && eng.available);
  }

  function homrReady() {
    const eng = state.engines.find((e) => e.name === "homr");
    return !!(eng && eng.installed && eng.available);
  }

  function updateHomrUI() {
    const box = $("homrBox");
    const msg = $("homrMsg");
    if (!box || !msg) return;
    const ready = homrReady();
    const selected = ($("engineSelect") && $("engineSelect").value === "homr");
    if (!ready && (selected || state.forceShowHomr)) {
      box.classList.remove("hidden");
      box.classList.add("amber");
      msg.innerHTML = "<strong>未检测到 homr</strong>：请先在独立环境中安装（例如 <span class=\"mono\">uv tool install \"homr[cpu]\"</span> 或 <span class=\"mono\">pip install \"homr[cpu]\"</span>），再在下方指定 <span class=\"mono\">homr.exe</span> 路径；首次运行会自动下载约 150 MB ONNX 模型权重。";
    } else if (state.forceShowHomr) {
      box.classList.remove("hidden");
      box.classList.remove("amber");
      const s = state.settings || {};
      msg.innerHTML = "当前已检测到 homr：<span class=\"mono\">" + esc(s.homrPath || "") + "</span>（来源：" + esc(s.homrSource || "auto") + "）。如需更换可修改下方路径。";
    } else {
      box.classList.add("hidden");
      box.classList.remove("amber");
    }
  }

  async function saveHomrPath() {
    const input = $("homrPath");
    const fb = $("homrFeedback");
    const path = (input.value || "").trim();
    fb.textContent = "";
    fb.className = "path-feedback";
    if (!path) { fb.textContent = "请输入 homr.exe 的完整路径。"; fb.classList.add("err"); return; }
    const btn = $("saveHomrBtn");
    btn.disabled = true;
    try {
      const resp = await fetch("/api/settings/homr", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: path })
      });
      if (!resp.ok) {
        fb.textContent = await readError(resp);
        fb.classList.add("err");
        return;
      }
      const data = await resp.json();
      state.settings = data.settings || state.settings;
      if (Array.isArray(data.engines)) state.engines = data.engines;
      state.forceShowHomr = true;
      renderEngines();
      renderSettings();
      if (homrReady()) {
        fb.textContent = "已保存，homr 检测通过。";
        fb.classList.add("ok");
      } else {
        const eng = state.engines.find((e) => e.name === "homr");
        const reason = (eng && eng.message) ? eng.message : "无法探测";
        fb.textContent = "路径已保存，但 homr 检测未通过：" + reason;
        fb.classList.add("err");
      }
    } catch (e) {
      fb.textContent = "无法连接本地服务。";
      fb.classList.add("err");
    } finally {
      btn.disabled = false;
    }
  }

  async function pickHomrPath() {
    const input = $("homrPath");
    const api = (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
    if (api && typeof api.choose_homr === "function") {
      try {
        const picked = await api.choose_homr();
        if (picked) {
          input.value = picked;
          await saveHomrPath();
        }
        return;
      } catch (e) { /* fall through to manual input */ }
    }
    input.focus();
    input.select();
    const fb = $("homrFeedback");
    fb.textContent = "浏览器模式下请直接粘贴 homr.exe 的完整路径，然后点击「保存并检测」。";
    fb.className = "path-feedback";
  }

  function updateAudiverisUI() {
    const box = $("audiverisBox");
    const msg = $("audiverisMsg");
    if (!box || !msg) return;
    const ready = audiverisReady();
    if (!ready) {
      box.classList.remove("hidden");
      box.classList.add("amber");
      msg.innerHTML = "<strong>未检测到 Audiveris</strong>：本程序不内置 OMR 引擎，也不联网静默安装。请先独立安装 Audiveris（GitHub Releases 的 Windows 安装包，如 Audiveris-x.y.z.msi），再在下方选择 <span class=\"mono\">Audiveris.exe</span> 路径；也可点击右下角「设置 Audiveris 路径」。";
    } else if (state.forceShowAudiveris) {
      box.classList.remove("hidden");
      box.classList.remove("amber");
      const s = state.settings || {};
      msg.innerHTML = "当前已检测到 Audiveris：<span class=\"mono\">" + esc(s.audiverisPath || "") + "</span>（来源：" + esc(s.audiverisSource || "auto") + "）。如需更换可修改下方路径。";
    } else {
      box.classList.add("hidden");
      box.classList.remove("amber");
    }
  }

  async function saveAudiverisPath() {
    const input = $("audiverisPath");
    const fb = $("audiverisFeedback");
    const path = (input.value || "").trim();
    fb.textContent = "";
    fb.className = "path-feedback";
    if (!path) { fb.textContent = "请输入 Audiveris.exe 的完整路径。"; fb.classList.add("err"); return; }
    const btn = $("saveAudiverisBtn");
    btn.disabled = true;
    try {
      const resp = await fetch("/api/settings/audiveris", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: path })
      });
      if (!resp.ok) {
        fb.textContent = await readError(resp);
        fb.classList.add("err");
        return;
      }
      const data = await resp.json();
      state.settings = data.settings || state.settings;
      if (Array.isArray(data.engines)) state.engines = data.engines;
      state.forceShowAudiveris = true;
      renderEngines();
      renderSettings();
      if (audiverisReady()) {
        fb.textContent = "已保存，Audiveris 检测通过。";
        fb.classList.add("ok");
      } else {
        const aud = state.engines.find((e) => e.name === "audiveris");
        const reason = (aud && aud.message) ? aud.message : "无法读取版本";
        fb.textContent = "路径已保存，但 Audiveris 检测未通过：" + reason;
        fb.classList.add("err");
      }
    } catch (e) {
      fb.textContent = "无法连接本地服务。";
      fb.classList.add("err");
    } finally {
      btn.disabled = false;
    }
  }

  async function pickAudiverisPath() {
    const input = $("audiverisPath");
    const api = (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
    if (api && typeof api.choose_audiveris === "function") {
      try {
        const picked = await api.choose_audiveris();
        if (picked) {
          input.value = picked;
          await saveAudiverisPath();
        }
        return;
      } catch (e) { /* fall through to manual input */ }
    }
    input.focus();
    input.select();
    const fb = $("audiverisFeedback");
    fb.textContent = "浏览器模式下请直接粘贴 Audiveris.exe 的完整路径，然后点击「保存并检测」。";
    fb.className = "path-feedback";
  }

  function showToast(text, kind) {
    const wrap = $("toastWrap");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = text;
    wrap.appendChild(el);
    setTimeout(() => { el.remove(); }, 3200);
  }

  let modalResolver = null;
  function closeModal(result) {
    $("modalBackdrop").classList.add("hidden");
    const r = modalResolver;
    modalResolver = null;
    if (r) r(result);
  }

  function openRenameModal(currentTitle) {
    return new Promise((resolve) => {
      modalResolver = resolve;
      $("modalTitle").textContent = "修改显示名";
      $("modalDesc").textContent = "仅影响对照清单中的展示标题，不会修改磁盘上的产物文件名。";
      $("modalDesc").classList.remove("hidden");
      const input = $("modalInput");
      input.value = currentTitle || "";
      input.classList.remove("hidden");
      $("modalCheckWrap").classList.add("hidden");
      const ok = $("modalConfirmBtn");
      ok.textContent = "保存";
      ok.className = "btn small primary";
      $("modalBackdrop").classList.remove("hidden");
      setTimeout(() => { input.focus(); input.select(); }, 20);
    });
  }

  function openDeleteModal(title, outputFile, exists) {
    return new Promise((resolve) => {
      modalResolver = resolve;
      $("modalTitle").textContent = "删除记录";
      $("modalDesc").textContent = "确定移除「" + (title || outputFile) + "」的记录？\n文件：" + outputFile;
      $("modalDesc").classList.remove("hidden");
      $("modalInput").classList.add("hidden");
      const checkWrap = $("modalCheckWrap");
      const check = $("modalCheck");
      check.checked = false;
      if (exists) {
        $("modalCheckLabel").textContent = "同时删除磁盘上的产物文件（不可恢复）";
        checkWrap.classList.remove("hidden");
      } else {
        checkWrap.classList.add("hidden");
      }
      const ok = $("modalConfirmBtn");
      ok.textContent = "确认删除";
      ok.className = "btn small danger";
      $("modalBackdrop").classList.remove("hidden");
      setTimeout(() => ok.focus(), 20);
    });
  }

  async function revealDataDir() {
    try {
      const resp = await fetch("/api/settings/reveal-data", { method: "POST" });
      if (!resp.ok) showToast("无法打开数据目录：" + await readError(resp), "err");
    } catch (e) { showToast("无法连接本地服务。", "err"); }
  }

  async function cleanupWorkCache() {
    try {
      const resp = await fetch("/api/maintenance/cleanup-work", { method: "POST" });
      if (!resp.ok) { showToast("清理失败：" + await readError(resp), "err"); return; }
      const data = await resp.json();
      if (data.removedDirs > 0) {
        showToast("已清理 " + data.removedDirs + " 个临时目录，释放 " + fmtBytes(data.freedBytes) + "。", "ok");
      } else {
        showToast("没有需要清理的临时目录。", "");
      }
    } catch (e) { showToast("无法连接本地服务。", "err"); }
  }

  function updateEngineNote() {
    const note = $("engineNote");
    const name = $("engineSelect").value;
    const isHomr = name === "homr";
    const fi = $("fileInput");
    if (fi) {
      fi.setAttribute(
        "accept",
        isHomr
          ? ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg"
          : ".pdf,application/pdf"
      );
    }
    const sheetsEl = $("sheetsInput");
    if (sheetsEl) {
      sheetsEl.disabled = isHomr;
      sheetsEl.placeholder = isHomr ? "homr 暂不支持" : "全部，如 1-3,5";
      if (isHomr) sheetsEl.value = "";
    }
    if (isHomr) {
      note.textContent = homrReady()
        ? "homr 已就绪：适合扫描/拍照谱，支持 PDF 与 PNG / JPG / JPEG 图片；首次识别会自动下载 ONNX 模型权重（CPU 推理，每页约数十秒）。"
        : "homr 尚未安装：可点击下方「设置 homr 路径」查看安装方式。";
      note.classList.remove("hidden");
    } else {
      note.classList.add("hidden");
    }
    updateHomrUI();
  }

  // ---- upload ----------------------------------------------------------
  const dropzone = $("dropzone");
  const fileInput = $("fileInput");
  const startBtn = $("startBtn");

  function renderSelectedFiles() {
    const list = $("selectedList");
    const isHomr = ($("engineSelect") && $("engineSelect").value === "homr");
    if (!state.files.length) {
      dropzone.classList.remove("has-file");
      $("dzTitle").textContent = isHomr
        ? "把 PDF 或图片乐谱拖到这里，或点击选择文件"
        : "把 PDF 乐谱拖到这里，或点击选择文件";
      $("dzMeta").textContent = isHomr
        ? "支持 .pdf / .png / .jpg / .jpeg · 中文与空格文件名 · 适合扫描与拍照钢琴谱"
        : "支持多文件批量排队 · 中文与空格文件名 · 清晰印刷钢琴谱效果最佳";
      list.classList.add("hidden");
      list.innerHTML = "";
      startBtn.disabled = true;
      startBtn.textContent = "开始转换";
      return;
    }
    dropzone.classList.add("has-file");
    $("dzTitle").textContent = "已选择 " + state.files.length + " 个文件";
    $("dzMeta").textContent = "点击或拖入可继续添加文件 · 将按顺序串行转换";
    list.classList.remove("hidden");
    list.innerHTML = state.files.map((f, idx) => (
      '<div class="selected-item">' +
      '<span class="name">' + esc(f.name) + '</span>' +
      '<span class="size">' + esc(fmtBytes(f.size)) + '</span>' +
      '<button class="btn small" type="button" data-remove-idx="' + idx + '" aria-label="移除">移除</button>' +
      '</div>'
    )).join("");
    startBtn.disabled = false;
    startBtn.textContent = state.files.length > 1 ? ("加入队列（" + state.files.length + "）") : "开始转换";
  }

  function addFiles(fileList) {
    const incoming = Array.from(fileList || []);
    if (!incoming.length) return;
    const isHomr = ($("engineSelect") && $("engineSelect").value === "homr");
    const errors = [];
    incoming.forEach((file) => {
      const isPdf = /\.pdf$/i.test(file.name);
      const isImg = /\.(png|jpe?g)$/i.test(file.name);
      if (!isPdf && !(isHomr && isImg)) {
        errors.push(
          isImg
            ? (file.name + "：图片谱请先将识别引擎切换为 homr")
            : (file.name + (isHomr ? "：仅支持 .pdf / .png / .jpg / .jpeg 文件" : "：仅支持 .pdf 文件"))
        );
        return;
      }
      if (file.size > MAX_BYTES) {
        errors.push(file.name + "：超过 50 MB（" + fmtBytes(file.size) + "）");
        return;
      }
      state.files.push(file);
    });
    if (errors.length) showError("部分文件未加入", errors.join("；"));
    else hideError();
    renderSelectedFiles();
  }

  $("selectedList").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-remove-idx]");
    if (!btn) return;
    const idx = Number(btn.getAttribute("data-remove-idx"));
    if (!isNaN(idx)) {
      state.files.splice(idx, 1);
      renderSelectedFiles();
    }
  });

  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); fileInput.click(); }
  });
  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files.length) addFiles(fileInput.files);
    fileInput.value = "";
  });
  ["dragenter", "dragover"].forEach((name) => dropzone.addEventListener(name, (ev) => {
    ev.preventDefault(); ev.stopPropagation(); dropzone.classList.add("drag");
  }));
  ["dragleave", "drop"].forEach((name) => dropzone.addEventListener(name, (ev) => {
    ev.preventDefault(); ev.stopPropagation(); dropzone.classList.remove("drag");
  }));
  dropzone.addEventListener("drop", (ev) => {
    const files = ev.dataTransfer && ev.dataTransfer.files;
    if (files && files.length) addFiles(files);
  });
  window.addEventListener("dragover", (ev) => ev.preventDefault());
  window.addEventListener("drop", (ev) => ev.preventDefault());

  function showError(title, detail) {
    const box = $("errorBox");
    box.innerHTML = "<strong>" + esc(title) + "</strong>" + (detail ? "<div>" + esc(detail) + "</div>" : "");
    box.classList.remove("hidden");
  }
  function hideError() { $("errorBox").classList.add("hidden"); }

  // ---- convert queue ---------------------------------------------------
  startBtn.addEventListener("click", startConvertBatch);

  function statusLabel(status) {
    if (status === "queued") return "排队中";
    if (status === "running") return "转换中";
    if (status === "succeeded") return "已完成";
    if (status === "cancelled") return "已取消";
    if (status === "failed") return "失败";
    return status || "—";
  }

  function displayElapsed(job) {
    if (job.status === "queued") return "等待";
    let sec = Number(job.elapsedSec || 0);
    if (job.status === "running" && state.jobsSyncAt) {
      sec += Math.max(0, (Date.now() - state.jobsSyncAt) / 1000);
    }
    return sec.toFixed(1) + " s";
  }

  function renderQueue() {
    const wrap = $("queueWrap");
    const list = $("queueList");
    const visible = state.jobs.slice(0, 8);
    if (!visible.length) {
      wrap.classList.add("hidden");
      list.innerHTML = "";
      return;
    }
    wrap.classList.remove("hidden");
    const activeCount = state.jobs.filter((j) => j.status === "running").length;
    const queuedCount = state.jobs.filter((j) => j.status === "queued").length;
    $("queueSummary").textContent = (activeCount || queuedCount)
      ? ("转换队列 · 运行中 " + activeCount + " · 排队 " + queuedCount)
      : "最近任务";
    $("queueMeta").textContent = visible.length + " 条";
    list.innerHTML = visible.map((job) => {
      const canCancel = job.status === "queued" || job.status === "running";
      const errText = (job.status === "failed" && job.error)
        ? ((job.error.code || "ERROR") + " · " + (job.error.message || ""))
        : (job.stage || statusLabel(job.status));
      return '<div class="queue-item">' +
        (job.status === "running" ? '<div class="spinner" aria-hidden="true"></div>' : '') +
        '<div class="queue-info">' +
          '<div class="queue-name">' + esc(job.originalName || job.jobId) + ' <span class="status-pill ' + esc(job.status) + '">' + esc(statusLabel(job.status)) + '</span></div>' +
          '<div class="queue-stage">' + esc(errText) + '</div>' +
        '</div>' +
        '<span class="queue-time" data-job-time="' + esc(job.jobId) + '">' + esc(displayElapsed(job)) + '</span>' +
        (canCancel ? '<button class="btn small" type="button" data-cancel-job="' + esc(job.jobId) + '">取消</button>' : '') +
      '</div>';
    }).join("");
  }

  $("queueList").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-cancel-job]");
    if (!btn) return;
    const jobId = btn.getAttribute("data-cancel-job");
    btn.disabled = true;
    try {
      const resp = await fetch("/api/jobs/" + encodeURIComponent(jobId) + "/cancel", { method: "POST" });
      if (!resp.ok) { showToast("取消失败：" + await readError(resp), "err"); return; }
      showToast("已发送取消请求。", "");
      await loadJobs();
    } catch (e) {
      showToast("无法连接本地服务。", "err");
    }
  });

  function stopTimers() {
    if (state.pollTimer) { clearTimeout(state.pollTimer); state.pollTimer = null; }
    if (state.tickTimer) { clearInterval(state.tickTimer); state.tickTimer = null; }
  }

  function ensurePolling(hasActive) {
    if (hasActive) {
      if (!state.tickTimer) {
        state.tickTimer = setInterval(() => {
          state.jobs.forEach((job) => {
            if (job.status !== "running") return;
            const node = document.querySelector('[data-job-time="' + job.jobId + '"]');
            if (node) node.textContent = displayElapsed(job);
          });
        }, 250);
      }
      if (!state.pollTimer) {
        state.pollTimer = setTimeout(() => { state.pollTimer = null; loadJobs(); }, 1000);
      }
    } else {
      stopTimers();
    }
  }

  async function loadJobs(showLatestResult) {
    let data;
    try {
      const resp = await fetch("/api/jobs?limit=20");
      if (!resp.ok) return;
      data = await resp.json();
    } catch (e) {
      if (state.jobs.some((j) => j.status === "queued" || j.status === "running")) {
        state.pollTimer = setTimeout(() => { state.pollTimer = null; loadJobs(); }, 1500);
      }
      return;
    }
    const prevStatuses = new Map(state.jobs.map((j) => [j.jobId, j.status]));
    state.jobs = data.jobs || [];
    state.jobsSyncAt = Date.now();
    renderQueue();

    let newlySucceeded = null;
    let newlyFailed = null;
    state.jobs.forEach((job) => {
      const prev = prevStatuses.get(job.jobId);
      if (job.status === "succeeded" && (prev === "queued" || prev === "running")) {
        newlySucceeded = job;
      } else if (job.status === "failed" && (prev === "queued" || prev === "running")) {
        newlyFailed = job;
      }
    });
    if (newlySucceeded) {
      state.lastCompletedId = newlySucceeded.jobId;
      renderResult(newlySucceeded);
      loadHistory();
      showToast("转换完成：" + (newlySucceeded.originalName || ""), "ok");
    } else if (newlyFailed) {
      const err = newlyFailed.error || {};
      finishError(err.code, err.message, newlyFailed.logTail);
    } else if (showLatestResult && !state.lastResult) {
      const latestOk = state.jobs.find((j) => j.status === "succeeded");
      if (latestOk) renderResult(latestOk);
    }

    const hasActive = (data.activeCount || 0) > 0 || (data.queuedCount || 0) > 0;
    ensurePolling(hasActive);
  }

  async function startConvertBatch() {
    if (!state.files.length) return;
    hideError();
    const engine = $("engineSelect").value;
    const conflict = $("conflictSelect").value;
    const batch = state.files.slice();
    state.files = [];
    renderSelectedFiles();
    startBtn.disabled = true;

    const failed = [];
    const sheets = (engine !== "homr" && $("sheetsInput") ? $("sheetsInput").value.trim() : "");
    const autoFix = !!($("autoFixCheck") && $("autoFixCheck").checked);
    const defaultTempo = ($("defaultTempoInput") ? $("defaultTempoInput").value.trim() : "");
    for (const file of batch) {
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("engine", engine);
      form.append("conflict", conflict);
      if (sheets) form.append("sheets", sheets);
      form.append("autoFix", autoFix ? "true" : "false");
      form.append("mergeParts", "true");
      if (defaultTempo) form.append("defaultTempo", defaultTempo);
      try {
        const resp = await fetch("/api/convert", { method: "POST", body: form });
        if (!resp.ok) failed.push(file.name + "：" + await readError(resp));
      } catch (e) {
        failed.push(file.name + "：无法连接本地服务");
      }
    }
    if (failed.length) {
      showError("部分任务入队失败", failed.join("；"));
    } else {
      showToast("已加入转换队列（" + batch.length + " 个文件）", "");
    }
    await loadJobs();
  }

  function finishError(code, message, logTail) {
    let html = "<strong>转换失败</strong><div>" + esc(code || "ERROR") + " · " + esc(message || "未知错误") + "</div>";
    if (logTail && logTail.length) {
      html += '<details class="log"><summary>查看日志末尾 40 行</summary><pre class="logbox">' + esc(logTail.join("\n")) + "</pre></details>";
    }
    const box = $("errorBox");
    box.innerHTML = html;
    box.classList.remove("hidden");
  }

  // ---- result card -----------------------------------------------------
  function renderResult(job) {
    state.lastResult = job;
    $("resultCard").classList.remove("hidden");
    $("resultJobId").textContent = job.jobId || "";
    $("resultTitle").textContent = job.originalName || "(未命名)";
    const outputs = job.outputs || [];
    const main = outputs[0] || {};
    $("resultSub").textContent = [main.file || job.outputFile || "", job.engineVersion ? engineLabel(job.engine) + " " + job.engineVersion : engineLabel(job.engine), fmtSec(job.elapsedSec)].filter(Boolean).join(" · ");

    const s = job.summary || {};
    const metrics = [
      ["partCount", "声部 part"],
      ["staffCount", "谱表 staff"],
      ["measureCount", "小节"],
      ["noteCount", "音符"],
      ["validFingerings", "有效指法"]
    ];
    $("metrics").innerHTML = metrics.map((pair) => {
      const v = s[pair[0]];
      return '<div class="metric"><div class="k">' + esc(pair[1]) + '</div><div class="v">' + esc(v == null ? "—" : v) + "</div></div>";
    }).join("");

    const warnings = (job.warnings && job.warnings.length) ? job.warnings : (s.warnings || []);
    const wbox = $("warningsBox");
    if (warnings.length) {
      let html = '<div class="alert warn"><strong>识别提示（不影响导出与导入）</strong><ul>' +
        warnings.map((w) => "<li>" + esc(w) + "</li>").join("") + "</ul>";
      const text = warnings.join(" ");
      if (/tempo|key/.test(text)) {
        html += '<div class="explain">未安装 Tesseract 文字语言包时，速度文字与标题无法 OCR；谱面未标注调号时也不会生成 key。音符与谱表识别不受影响，可在 Cadence 中手动设置速度或调号。</div>';
      }
      html += "</div>";
      wbox.innerHTML = html;
      wbox.classList.remove("hidden");
    } else {
      wbox.classList.add("hidden");
      wbox.innerHTML = "";
    }

    const dl = $("downloadBtn");
    if (main.downloadUrl) {
      dl.href = main.downloadUrl;
      dl.setAttribute("download", main.file || "");
      dl.classList.remove("hidden");
    } else {
      dl.classList.add("hidden");
    }
    const prBtn = $("proofreadResultBtn");
    if (prBtn) {
      const mainFile = main.file || job.outputFile || "";
      if (mainFile) {
        prBtn.classList.remove("hidden");
        prBtn.onclick = () => { if (window.pdf2scoreOpenEditor) window.pdf2scoreOpenEditor(mainFile); };
      } else {
        prBtn.classList.add("hidden");
      }
    }
    $("logTail").textContent = (job.logTail && job.logTail.length) ? job.logTail.join("\n") : "(暂无日志)";
    $("downloadBtn").onclick = () => {};
    $("revealDirBtn").onclick = () => revealTarget(null);
  }

  async function revealTarget(outputFile) {
    try {
      const resp = await fetch("/api/history/reveal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ outputFile: outputFile || null })
      });
      if (!resp.ok) {
        const msg = await readError(resp);
        showToast("无法定位：" + msg, "err");
      }
    } catch (e) {
      showToast("无法连接本地服务。", "err");
    }
  }

  // ---- history ---------------------------------------------------------
  const searchInput = $("searchInput");
  searchInput.addEventListener("input", renderHistory);

  async function loadHistory() {
    try {
      const resp = await fetch("/api/history");
      if (!resp.ok) return;
      const data = await resp.json();
      state.history = data.entries || [];
    } catch (e) {
      return;
    }
    renderHistory();
  }

  function renderHistory() {
    const q = (searchInput.value || "").trim().toLowerCase();
    const rows = state.history.filter((item) => {
      if (!q) return true;
      return [item.displayTitle, item.originalName, item.outputFile, item.engine]
        .some((v) => String(v || "").toLowerCase().includes(q));
    });
    $("historyCount").textContent = rows.length + " / " + state.history.length + " 条";
    const body = $("historyBody");
    const empty = $("historyEmpty");
    if (!rows.length) {
      body.innerHTML = "";
      empty.textContent = state.history.length ? "没有匹配的条目，换个关键词试试。" : "还没有转换记录。拖入一份 PDF 乐谱开始第一次转换。";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");
    body.innerHTML = rows.map((item) => {
      const s = item.summary || {};
      const scale = s.measureCount != null ? (s.measureCount + " 小节 · " + (s.noteCount != null ? s.noteCount : "—") + " 音符") : "—";
      const meta = [engineLabel(item.engine), item.createdAt ? fmtDate(item.createdAt) : "", item.elapsedSec != null ? fmtSec(item.elapsedSec) : ""].filter((x) => x && x !== "—").join(" · ") || "—";
      const orig = (item.historical && !item.originalName)
        ? '<span class="tag">未记录原名（历史产物）</span>'
        : esc(item.originalName || "—");
      const title = esc(item.displayTitle || item.outputFile);
      const file = esc(item.outputFile);
      let actions = "";
      if (item.exists) {
        actions += '<button class="btn small" type="button" data-action="edit" data-file="' + esc(item.outputFile) + '">校对</button>';
        actions += '<a class="btn small" href="' + esc(item.downloadUrl) + '" download="' + esc(item.outputFile.split("/").pop()) + '">下载</a>';
        actions += '<button class="btn small" type="button" data-action="reveal" data-file="' + esc(item.outputFile) + '">定位</button>';
      } else {
        actions += '<span class="muted" style="font-size:12px">文件缺失</span>';
      }
      actions += '<button class="btn small danger" type="button" data-action="delete" data-file="' + esc(item.outputFile) + '" data-exists="' + (item.exists ? "1" : "0") + '">删除</button>';
      return "<tr>" +
        '<td class="title-cell"><button class="btn link" type="button" data-action="rename" data-file="' + esc(item.outputFile) + '" title="点击修改显示名">' + title + "</button></td>" +
        '<td><div class="orig-name">' + orig + "</div></td>" +
        '<td><div class="hash-name">' + file + "</div></td>" +
        '<td><div class="scale">' + esc(scale) + "</div></td>" +
        '<td><div class="meta-cell">' + esc(meta) + "</div></td>" +
        '<td><div class="row-actions">' + actions + "</div></td>" +
        "</tr>";
    }).join("");
  }

  $("historyBody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.getAttribute("data-action");
    const file = btn.getAttribute("data-file");
    const item = state.history.find((x) => x.outputFile === file);
    if (!item) return;

    if (action === "edit") {
      if (window.pdf2scoreOpenEditor) window.pdf2scoreOpenEditor(file);
      return;
    }
    if (action === "rename") {
      const result = await openRenameModal(item.displayTitle || "");
      if (!result || !result.confirmed) return;
      const title = (result.value || "").trim();
      if (!title) { showToast("显示名不能为空。", "err"); return; }
      await postRename(file, title);
      return;
    }
    if (action === "reveal") {
      await revealTarget(file);
      return;
    }
    if (action === "delete") {
      const exists = btn.getAttribute("data-exists") === "1";
      const result = await openDeleteModal(item.displayTitle || file, file, exists);
      if (!result || !result.confirmed) return;
      await postDelete(file, !!result.checked);
    }
  });

  async function postRename(file, title) {
    try {
      const resp = await fetch("/api/history/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ outputFile: file, displayTitle: title })
      });
      if (!resp.ok) { showToast("改名失败：" + await readError(resp), "err"); return; }
      showToast("显示名已更新。", "ok");
      await loadHistory();
    } catch (e) {
      showToast("无法连接本地服务。", "err");
    }
  }

  async function postDelete(file, deleteFile) {
    try {
      const resp = await fetch("/api/history/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ outputFile: file, deleteFile: !!deleteFile })
      });
      if (!resp.ok) { showToast("删除失败：" + await readError(resp), "err"); return; }
      showToast(deleteFile ? "已删除记录与产物文件。" : "已移除记录（文件保留）。", "ok");
      await loadHistory();
    } catch (e) {
      showToast("无法连接本地服务。", "err");
    }
  }

  // ---- modal & boot ----------------------------------------------------
  $("modalCancelBtn").addEventListener("click", () => closeModal({ confirmed: false }));
  $("modalConfirmBtn").addEventListener("click", () => closeModal({
    confirmed: true,
    value: $("modalInput").value,
    checked: $("modalCheck").checked
  }));
  $("modalBackdrop").addEventListener("click", (ev) => {
    if (ev.target === $("modalBackdrop")) closeModal({ confirmed: false });
  });
  $("modalInput").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      closeModal({ confirmed: true, value: $("modalInput").value, checked: false });
    }
  });
  window.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && modalResolver) closeModal({ confirmed: false });
  });

  async function loadOcrDiagnostics() {
    const note = $("ocrNote");
    if (!note) return;
    try {
      const resp = await fetch("/api/diagnostics/env");
      if (!resp.ok) return;
      const data = await resp.json();
      const ocr = data.ocr || {};
      if (ocr.status === "missing_eng") {
        note.innerHTML = "<strong>OCR 提示</strong>：" + esc(ocr.message || "") +
          ' <span class="mono">' + esc(ocr.tessdataDir || "") + "</span> " +
          '<button class="btn small" type="button" id="openTessdataBtn" style="margin-left:6px">打开 tessdata 目录</button>';
        note.classList.remove("hidden");
        const btn = $("openTessdataBtn");
        if (btn) btn.onclick = async () => {
          const r = await fetch("/api/diagnostics/reveal-tessdata", { method: "POST" });
          if (!r.ok) showToast("无法打开目录：" + await readError(r), "err");
        };
      } else {
        note.classList.add("hidden");
      }
    } catch (e) { /* optional */ }
  }

  function openAiSettings() {
    const ai = (state.settings && state.settings.aiAssist) || {};
    $("aiEnabled").checked = !!ai.enabled;
    $("aiProvider").value = ai.provider || "gemini";
    $("aiModel").value = ai.model || "";
    $("aiBaseUrl").value = ai.baseUrl || "";
    $("aiApiKey").value = "";
    $("aiKeyStatus").textContent = ai.hasApiKey ? ("已设置 " + (ai.apiKeyMask || "")) : "未设置";
    $("aiSettingsBackdrop").classList.remove("hidden");
  }

  async function saveAiSettings(clearKey) {
    const body = {
      enabled: $("aiEnabled").checked,
      provider: $("aiProvider").value,
      model: $("aiModel").value.trim(),
      baseUrl: $("aiBaseUrl").value.trim(),
      clearApiKey: !!clearKey
    };
    const keyVal = $("aiApiKey").value.trim();
    if (keyVal && !clearKey) body.apiKey = keyVal;
    const resp = await fetch("/api/settings/ai", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    if (!resp.ok) { showToast("保存失败：" + await readError(resp), "err"); return; }
    const data = await resp.json();
    if (!state.settings) state.settings = {};
    state.settings.aiAssist = data.aiAssist;
    $("aiSettingsBackdrop").classList.add("hidden");
    showToast(clearKey ? "已清除 API Key。" : "AI 辅助设置已保存。", "ok");
  }

  window.pdf2scoreToast = showToast;
  window.pdf2scoreRefreshHistory = loadHistory;

  function applyTheme(theme) {
    const next = theme === "sanctuary" ? "sanctuary" : "amber";
    document.documentElement.setAttribute("data-theme", next);
    const label = $("themeToggleText");
    if (label) label.textContent = next === "sanctuary" ? "浅色" : "深色";
    try { localStorage.setItem("pdf2score_theme", next); } catch (e) { /* ignore */ }
  }
  const initialTheme = (() => {
    try { return localStorage.getItem("pdf2score_theme") || "amber"; } catch (e) { return "amber"; }
  })();
  applyTheme(initialTheme);
  const themeBtn = $("themeToggleBtn");
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") || "amber";
      applyTheme(cur === "sanctuary" ? "amber" : "sanctuary");
    });
  }

  $("saveAudiverisBtn").addEventListener("click", saveAudiverisPath);
  $("pickAudiverisBtn").addEventListener("click", pickAudiverisPath);
  if ($("saveHomrBtn")) $("saveHomrBtn").addEventListener("click", saveHomrPath);
  if ($("pickHomrBtn")) $("pickHomrBtn").addEventListener("click", pickHomrPath);
  $("revealDataBtn").addEventListener("click", revealDataDir);
  $("cleanupWorkBtn").addEventListener("click", cleanupWorkCache);
  $("aiSettingsBtn").addEventListener("click", openAiSettings);
  $("aiCancelBtn").addEventListener("click", () => $("aiSettingsBackdrop").classList.add("hidden"));
  $("aiSaveBtn").addEventListener("click", () => saveAiSettings(false));
  $("aiClearKeyBtn").addEventListener("click", () => saveAiSettings(true));
  $("toggleAudiverisBtn").addEventListener("click", () => {
    state.forceShowAudiveris = !state.forceShowAudiveris;
    updateAudiverisUI();
  });
  if ($("toggleHomrBtn")) {
    $("toggleHomrBtn").addEventListener("click", () => {
      state.forceShowHomr = !state.forceShowHomr;
      updateHomrUI();
    });
  }
  loadSettings();
  loadEngines();
  loadOcrDiagnostics();
  loadHistory();
  loadJobs(true);
})();
