/* 回捞 Salvage 前端：零框架、无外部请求，所有 PDF/文件名等数据一律走 textContent。 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const STATUS = { intact: "完好", repaired: "可修复", partial: "部分受损", fragment: "仅片段" };
  const KIND = { photo: "照片", video: "视频", document: "文档", audio: "音频", other: "其他" };
  const ORIGIN = { directory: "目录项恢复", carved: "原始雕刻" };
  const INTEGRITY = { complete: "完整", partial: "部分受损", truncated: "中途截断" };
  const PREFERS_REDUCED = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const ICONS = {
    check: '<svg viewBox="0 0 14 14" fill="none" aria-hidden="true"><path d="m2.4 7.3 3 3 6.2-6.6" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    photo: '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><rect x="3" y="4.5" width="18" height="15" rx="2.4" stroke="currentColor" stroke-width="1.5"/><circle cx="8.2" cy="9.4" r="1.6" stroke="currentColor" stroke-width="1.4"/><path d="m4.5 17 5.2-5 3.7 3.5 2.7-2.4 3.5 3.9" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    video: '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><rect x="3" y="5.5" width="18" height="13" rx="2.4" stroke="currentColor" stroke-width="1.5"/><path d="m10.2 9.4 4.6 2.6-4.6 2.6V9.4Z" fill="currentColor"/></svg>',
    document: '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 3.5h7.5L18.5 8v12.5h-12.5V3.5Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M13 3.8V8.5h4.8M8.6 12.5h6.2M8.6 16h4.2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>',
    file: '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 3.5h7.5L18.5 8v12.5h-12.5V3.5Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M13 3.8V8.5h4.8" stroke="currentColor" stroke-width="1.5"/></svg>',
    drive: '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><rect x="3" y="5.5" width="18" height="13" rx="2.4" stroke="currentColor" stroke-width="1.5"/><path d="M6.5 14.6h5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/><circle cx="16.3" cy="14.4" r="1.1" fill="currentColor"/></svg>',
  };

  const ui = {
    brandHome: $("brandHome"), topFile: $("topFile"), topNote: $("topNote"), btnTopAction: $("btnTopAction"),
    viewHome: $("view-home"), viewProcessing: $("view-processing"), viewResult: $("view-result"), viewError: $("view-error"),
    btnPick: $("btnPick"), btnDemo: $("btnDemo"), btnDrives: $("btnDrives"), deviceRow: $("deviceRow"), btnHelp: $("btnHelp"),
    helpModal: $("helpModal"), helpClose: $("helpClose"), helpPick: $("helpPick"), helpDemo: $("helpDemo"),
    limitLabel: $("limitLabel"), footerVersion: $("footerVersion"),
    processEyebrow: $("processEyebrow"), processFile: $("processFile"), scanCells: $("scanCells"), scanBeam: $("scanBeam"),
    scanPercent: $("scanPercent"), scanRead: $("scanRead"), scanElapsed: $("scanElapsed"),
    progressSteps: $("progressSteps"), processHint: $("processHint"), btnCancel: $("btnCancel"),
    countNum: $("countNum"), resultEyebrow: $("resultEyebrow"), resultSub: $("resultSub"),
    btnDownload: $("btnDownload"), dlTitle: $("dlTitle"), dlMeta: $("dlMeta"), btnDetail: $("btnDetail"),
    detailPanel: $("detailPanel"), detailGrid: $("detailGrid"), detailNotes: $("detailNotes"),
    relicMap: $("relicMap"), relicSize: $("relicSize"),
    filters: $("filters"), selectedCount: $("selectedCount"), btnSelectAll: $("btnSelectAll"),
    deck: $("deck"), deckEmpty: $("deckEmpty"),
    errorTitle: $("errorTitle"), errorText: $("errorText"), errorTips: $("errorTips"),
    btnRetryPick: $("btnRetryPick"), btnErrorDemo: $("btnErrorDemo"),
    dropVeil: $("dropVeil"), fileInput: $("fileInput"), toast: $("toast"),
    drivesModal: $("drivesModal"), drivesList: $("drivesList"), drivesClose: $("drivesClose"),
    lightbox: $("lightbox"), lbClose: $("lbClose"), lbMedia: $("lbMedia"), lbTags: $("lbTags"),
    lbTitle: $("lbTitle"), lbDesc: $("lbDesc"), lbFacts: $("lbFacts"), lbNotes: $("lbNotes"),
    lbDownload: $("lbDownload"), lbSelectToggle: $("lbSelectToggle"),
  };

  const state = {
    phase: "home", seq: 0, controller: null, token: null, report: null,
    filter: "all", selected: new Set(), detailOpen: false, lightboxId: null,
    drives: [], health: { max_upload_bytes: 4 * 1024 ** 3, max_upload_label: "4.0 GB", demo_label: "演示样本_被格式化的SD卡.img", demo_bytes: 41943040 },
    proc: null, cells: [], defaultNotes: [], toastTimer: null, lastFocus: null,
  };

  // ------------------------------------------------------------------ 工具
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function humanBytes(n) {
    const v = Number(n) || 0;
    if (v < 1024) return `${Math.round(v)} B`;
    if (v < 1024 ** 2) return `${(v / 1024).toFixed(1)} KB`;
    if (v < 1024 ** 3) return `${(v / 1024 ** 2).toFixed(1)} MB`;
    return `${(v / 1024 ** 3).toFixed(2)} GB`;
  }
  function formatMs(ms) {
    const v = Number(ms) || 0;
    return v < 1000 ? `${Math.round(v)} ms` : `${(v / 1000).toFixed(2)} s`;
  }
  function fsNames(src) {
    const names = [];
    ((src && src.volumes) || []).forEach((v) => {
      const n = (v && v.filesystem) || "FAT32";
      if (!names.includes(n)) names.push(n);
    });
    return names.join(" / ") || "FAT32 / exFAT";
  }
  function itemFs(it) {
    return (it && it.filesystem) || "FAT32";
  }
  function recoveryMethod(it) {
    if (it && (it.recovery_method === "directory_entry" || it.recovery_method === "carved")) return it.recovery_method;
    return it && it.origin === "directory" ? "directory_entry" : "carved";
  }
  function itemFragmented(it) {
    if (it && typeof it.fragmented === "boolean") return it.fragmented;
    return Boolean(
      (it && it.original_size && it.size < it.original_size)
      || (it && ["repaired", "partial", "fragment"].includes(it.status))
    );
  }
  function itemIntegrity(it) {
    if (it && it.integrity) return it.integrity;
    return { intact: "complete", repaired: "truncated", partial: "partial", fragment: "partial" }[it && it.status] || "partial";
  }
  function recoverySummary(report) {
    const summ = (report && report.summary) || {};
    const origin = summ.by_origin || {};
    const items = (report && report.items) || [];
    return {
      named: summ.named_items != null ? Number(summ.named_items) : Number(origin.directory || 0),
      unnamed: summ.unnamed_items != null ? Number(summ.unnamed_items) : Number(origin.carved || 0),
      fragmented: summ.fragmented_items != null ? Number(summ.fragmented_items) : items.filter((it) => itemFragmented(it)).length,
    };
  }
  function getItem(id) {
    return state.report && state.report.items ? state.report.items.find((it) => it.id === id) : null;
  }
  function itemDetail(it) {
    if (it.kind === "photo" && it.width && it.height) return `${it.width}×${it.height}`;
    if (it.kind === "video") {
      if (it.duration) return `${Number(it.duration).toFixed(1)} 秒`;
      if (it.width && it.height) return `${it.width}×${it.height}`;
    }
    if (it.kind === "document" && it.pages) return `${it.pages} 页`;
    return (it.format || it.ext || KIND[it.kind] || "文件").toString().toUpperCase();
  }
  function apiError(data, fallback) {
    if (data && data.error && typeof data.error.message === "string" && data.error.message) return data.error.message;
    return fallback;
  }
  function toast(message, isError = false) {
    ui.toast.textContent = message;
    ui.toast.classList.toggle("is-error", Boolean(isError));
    ui.toast.classList.add("is-on");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => ui.toast.classList.remove("is-on"), 3200);
  }

  // ------------------------------------------------------------------ 阶段切换
  function setPhase(phase) {
    state.phase = phase;
    document.body.dataset.phase = phase;
    ui.viewHome.hidden = phase !== "home";
    ui.viewProcessing.hidden = phase !== "processing";
    ui.viewResult.hidden = phase !== "result";
    ui.viewError.hidden = phase !== "error";
    ui.btnTopAction.hidden = phase === "home";
    if (phase === "processing") ui.btnTopAction.textContent = "取消扫描";
    else if (phase === "result" || phase === "error") ui.btnTopAction.textContent = "换一个镜像";
  }
  function stopProcAnimation() {
    const p = state.proc;
    if (p && p.raf) cancelAnimationFrame(p.raf);
    if (p && p.timer) clearTimeout(p.timer);
  }
  function abortActive() {
    if (state.controller) {
      try { state.controller.abort(); } catch (_) { /* 忽略 */ }
      state.controller = null;
    }
  }
  function goHome() {
    stopProcAnimation();
    abortActive();
    state.seq += 1;
    state.proc = null;
    closeLightbox(true);
    closeDrives(true);
    closeHelp(true);
    setPhase("home");
    ui.topFile.textContent = "只读恢复工具";
    ui.topNote.textContent = "删除的数据不会立刻消失";
    window.scrollTo(0, 0);
  }
  function cancelProcessing(showToast = true) {
    if (state.phase !== "processing") return;
    stopProcAnimation();
    abortActive();
    state.seq += 1;
    state.proc = null;
    setPhase("home");
    ui.topFile.textContent = "只读恢复工具";
    ui.topNote.textContent = "删除的数据不会立刻消失";
    window.scrollTo(0, 0);
    if (showToast) toast("已取消扫描，源镜像没有被改动");
  }

  // ------------------------------------------------------------------ 首页 / 磁盘列表
  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      if (data && data.ok) {
        state.health = data;
        if (data.max_upload_label) ui.limitLabel.textContent = `单个镜像最大 ${data.max_upload_label}`;
        if (data.version) ui.footerVersion.textContent = `v${data.version}`;
      }
    } catch (_) { /* 保留默认文案 */ }
  }
  async function loadDrives() {
    try {
      const res = await fetch("/api/drives");
      const data = await res.json();
      if (data && data.ok && Array.isArray(data.drives) && data.drives.length) {
        state.drives = data.drives;
        ui.deviceRow.hidden = false;
      }
    } catch (_) { /* 忽略：没有本机磁盘也能正常上传镜像 */ }
  }
  function openDrives() {
    if (!state.drives.length) return;
    ui.drivesList.replaceChildren();
    state.drives.forEach((d) => {
      const row = el("div", "drive-item");
      const icon = el("span", "drive-icon");
      icon.innerHTML = ICONS.drive;
      const copy = el("div", "drive-copy");
      copy.append(el("b", "", d.label || d.path), el("small", "", `${d.path} · ${d.size_human || humanBytes(d.bytes)} · 只能只读扫描`));
      row.append(icon, copy);
      if (d.removable) row.append(el("span", "drive-flag", "可移动"));
      const btn = el("button", "btn-outline", "只读扫描");
      btn.type = "button";
      btn.addEventListener("click", () => {
        closeDrives(true);
        startDevice(d);
      });
      row.append(btn);
      ui.drivesList.append(row);
    });
    ui.drivesModal.hidden = false;
    syncOverlay();
    ui.drivesClose.focus();
  }
  function closeDrives(force = false) {
    if (ui.drivesModal.hidden) return;
    if (force) {
      ui.drivesModal.hidden = true;
      syncOverlay();
    }
  }
  function syncOverlay() {
    const anyOpen = !ui.lightbox.hidden || !ui.drivesModal.hidden || !ui.helpModal.hidden;
    document.body.classList.toggle("has-overlay", anyOpen);
  }
  function openHelp() {
    ui.helpModal.hidden = false;
    syncOverlay();
    ui.helpClose.focus();
  }
  function closeHelp() {
    if (ui.helpModal.hidden) return;
    ui.helpModal.hidden = true;
    syncOverlay();
  }
  function pickFile() {
    ui.fileInput.value = "";
    ui.fileInput.click();
  }

  // ------------------------------------------------------------------ 扫描动画
  function ensureCells() {
    if (state.cells.length) return;
    const heights = [16, 30, 46, 24, 62, 38, 80, 54, 34, 70, 44, 92, 58, 28, 74, 48, 100, 66, 40, 84, 52, 36, 68, 46, 90, 60, 32, 76, 50, 86, 42, 64, 30, 96, 56, 38, 72, 48, 82, 44, 60, 26, 54, 34];
    for (let i = 0; i < 44; i += 1) {
      const c = el("span", "scan-cell");
      c.style.height = `${heights[i % heights.length]}%`;
      ui.scanCells.append(c);
      state.cells.push(c);
    }
  }
  function captureDefaultNotes() {
    state.defaultNotes = [];
    ui.progressSteps.querySelectorAll("li").forEach((li) => {
      const note = li.querySelector("[data-note]");
      state.defaultNotes[Number(li.dataset.step)] = note ? note.textContent : "";
    });
  }
  function resetSteps() {
    ui.progressSteps.querySelectorAll("li").forEach((li) => {
      li.classList.remove("is-active", "is-done");
      const note = li.querySelector("[data-note]");
      const idx = Number(li.dataset.step);
      if (note && state.defaultNotes[idx] !== undefined) note.textContent = state.defaultNotes[idx];
    });
  }
  function setActiveStep(index) {
    ui.progressSteps.querySelectorAll("li").forEach((li) => {
      const n = Number(li.dataset.step);
      li.classList.toggle("is-active", n === index);
    });
  }
  function fillDoneSteps(report) {
    const s = report.source || {};
    const summ = report.summary || {};
    const st = summ.status || {};
    const stats = summ.stats || {};
    const origin = summ.by_origin || {};
    const notes = [
      `${humanBytes(s.bytes)} · ${s.sha256_short || ""}…`,
      s.recognized_filesystem
        ? `${fsNames(s)} · ${stats.dirs_scanned || 0} 个目录 / ${stats.live_files || 0} 个现存文件`
        : "未识别到 FAT32 / exFAT，已切换到原始签名雕刻",
      `目录项恢复 ${origin.directory || 0} 项 · 原始雕刻 ${origin.carved || 0} 项`,
      summ.total_items ? `完好 ${st.intact || 0} · 可修复 ${st.repaired || 0} · 部分 ${st.partial || 0} · 片段 ${st.fragment || 0}` : "没有找到可恢复项",
    ];
    ui.progressSteps.querySelectorAll("li").forEach((li) => {
      const n = Number(li.dataset.step);
      li.classList.remove("is-active");
      li.classList.add("is-done");
      const note = li.querySelector("[data-note]");
      if (note && notes[n]) note.textContent = notes[n];
    });
  }
  function paintScannerProgress(frac) {
    const n = state.cells.length;
    const lit = Math.max(0, Math.min(n, Math.round(frac * n)));
    state.cells.forEach((cell, i) => {
      cell.classList.remove("is-done", "is-hot", "is-live");
      cell.classList.toggle("is-lit", i < lit);
      cell.classList.toggle("is-hot", i === lit - 1 && frac < 1);
    });
    if (frac >= 1) {
      ui.scanBeam.style.opacity = "0";
    } else {
      ui.scanBeam.style.opacity = "1";
      ui.scanBeam.style.left = `calc(${(frac * 100).toFixed(1)}% - ${frac * 2}px)`;
    }
  }
  function paintScannerFromReport(report) {
    const bins = report && report.summary && report.summary.map && report.summary.map.bins ? report.summary.map.bins : [];
    const n = state.cells.length;
    state.cells.forEach((cell, i) => {
      cell.classList.remove("is-lit", "is-hot", "is-live", "is-done");
      if (!bins.length) return;
      const idx = Math.min(bins.length - 1, Math.round((i * (bins.length - 1)) / Math.max(1, n - 1)));
      const st = bins[idx];
      if (st === "found") cell.classList.add("is-lit", "is-hot");
      else if (st === "live") cell.classList.add("is-live");
    });
    ui.scanBeam.style.opacity = "0";
  }
  function beginProcessing(seq, label, bytes) {
    stopProcAnimation();
    abortActive();
    state.report = null;
    state.token = null;
    state.selected.clear();
    state.filter = "all";
    state.detailOpen = false;
    closeLightbox(true);
    closeDrives(true);
    ensureCells();
    setPhase("processing");
    ui.topFile.textContent = label;
    ui.topNote.textContent = "正在扫描";
    ui.processFile.textContent = label;
    ui.processEyebrow.textContent = "正在读取镜像";
    ui.processHint.textContent = "全程只读，不会改动源镜像。请不要关闭页面。";
    resetSteps();
    setActiveStep(0);
    const total = Math.max(0, Number(bytes) || 0);
    const started = performance.now();
    state.proc = {
      seq, label, total, started, shown: 0.015, raf: null, done: false, data: null,
      minMs: PREFERS_REDUCED ? 380 : 1350,
    };
    ui.scanPercent.textContent = "00";
    ui.scanRead.textContent = `已读 0 B${total ? ` / ${humanBytes(total)}` : ""}`;
    ui.scanElapsed.textContent = PREFERS_REDUCED ? "读取中" : "扫描中";
    paintScannerProgress(0.015);
    const p = state.proc;
    const tick = () => {
      if (!state.proc || state.proc.seq !== seq || state.proc.done) return;
      const elapsed = performance.now() - p.started;
      p.shown = Math.min(0.95, Math.max(p.shown, 1 - Math.exp(-elapsed / 620)));
      const pct = Math.max(1, Math.floor(p.shown * 100));
      ui.scanPercent.textContent = String(pct).padStart(2, "0");
      const readBytes = total ? Math.min(total, Math.floor(total * p.shown)) : 0;
      ui.scanRead.textContent = `已读 ${humanBytes(readBytes)}${total ? ` / ${humanBytes(total)}` : ""}`;
      const step = elapsed < 360 ? 0 : elapsed < 720 ? 1 : elapsed < 1080 ? 2 : 3;
      setActiveStep(step);
      paintScannerProgress(p.shown);
      ui.scanElapsed.textContent = elapsed > 7000 ? "仍在读取，大镜像请耐心等" : "只读扫描中";
      p.raf = requestAnimationFrame(tick);
    };
    p.raf = requestAnimationFrame(tick);
  }
  async function finishProcessing(seq, data) {
    const p = state.proc;
    if (!p || p.seq !== seq || p.done) return;
    p.done = true;
    if (p.raf) cancelAnimationFrame(p.raf);
    const report = data.report;
    fillDoneSteps(report);
    ui.processEyebrow.textContent = "扫描完成";
    ui.processHint.textContent = "扫描完成，正在整理结果…";
    ui.scanPercent.textContent = "100";
    ui.scanRead.textContent = `已读 ${humanBytes(report.source.bytes)} / ${humanBytes(report.source.bytes)}`;
    ui.scanElapsed.textContent = "读取完成";
    paintScannerFromReport(report);
    const elapsed = performance.now() - p.started;
    const wait = Math.max(0, p.minMs - elapsed) + (PREFERS_REDUCED ? 90 : 260);
    await sleep(wait);
    if (!state.proc || state.proc.seq !== seq) return;
    state.token = data.token;
    if (!report.summary || !report.summary.total_items) {
      showZeroResult(report);
    } else {
      enterResult(report);
    }
  }
  function failProcessing(seq, title, message) {
    const p = state.proc;
    if (!p || p.seq !== seq) return;
    stopProcAnimation();
    state.proc = null;
    state.controller = null;
    showError(title, message, { code: "scan_failed" });
  }

  // ------------------------------------------------------------------ 发起扫描
  async function requestScan(seq, url, options) {
    const ctrl = new AbortController();
    state.controller = ctrl;
    try {
      const res = await fetch(url, { ...options, signal: ctrl.signal });
      let data = null;
      try { data = await res.json(); } catch (_) { data = null; }
      if (seq !== state.seq) return;
      state.controller = null;
      if (!res.ok || !data || !data.ok) {
        const code = data && data.error && data.error.code ? data.error.code : "scan_failed";
        let title = "扫描没有完成。";
        if (code === "too_large") title = "这个镜像太大了。";
        else if (code === "device_unreadable" || code === "device_not_allowed") title = "没能读取这个磁盘。";
        else if (code === "upload_interrupted") title = "上传中断了。";
        else if (code === "empty_upload") title = "这个文件是空的。";
        failProcessing(seq, title, apiError(data, "扫描没有成功，请换一个镜像再试。"));
        return;
      }
      await finishProcessing(seq, data);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (seq !== state.seq) return;
      failProcessing(seq, "连不上本地服务。", "请确认启动回捞的终端还在运行；如果已经关闭，请重新运行 python -m salvage serve，然后刷新页面。");
    }
  }
  function startUpload(file) {
    if (!file) return;
    closeHelp();
    const seq = state.seq + 1;
    state.seq = seq;
    const label = file.name || "磁盘镜像.img";
    if (file.size === 0) {
      stopProcAnimation(); abortActive(); state.proc = null; state.report = null; state.token = null;
      state.seq = seq;
      ui.topFile.textContent = label;
      showError("这个文件是空的。", "选中的文件没有任何内容，无法作为磁盘镜像扫描。请重新选择制作好的镜像文件。", { code: "empty_upload" });
      return;
    }
    if (file.size > state.health.max_upload_bytes) {
      stopProcAnimation(); abortActive(); state.proc = null; state.report = null; state.token = null;
      state.seq = seq;
      ui.topFile.textContent = label;
      showError(
        "这个镜像太大了。",
        `这个文件有 ${humanBytes(file.size)}，超过了网页上传上限 ${state.health.max_upload_label || "4 GB"}。更大的磁盘或整盘设备建议用命令行只读扫描：salvage scan /path/to/image.img -o 恢复目录`,
        { code: "too_large" }
      );
      return;
    }
    beginProcessing(seq, label, file.size);
    requestScan(seq, `/api/scan?label=${encodeURIComponent(label)}`, {
      method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
    });
  }
  function startDemo() {
    closeHelp();
    const seq = state.seq + 1;
    state.seq = seq;
    const label = state.health.demo_label || "演示样本_被格式化的SD卡.img";
    beginProcessing(seq, label, state.health.demo_bytes || 41943040);
    requestScan(seq, "/api/scan", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ demo: true }),
    });
  }
  function startDevice(drive) {
    const seq = state.seq + 1;
    state.seq = seq;
    const label = `${drive.label || drive.path}.img`;
    beginProcessing(seq, label, drive.bytes || 0);
    requestScan(seq, "/api/scan", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ device: drive.path }),
    });
  }

  // ------------------------------------------------------------------ 错误 / 零结果
  function showError(title, text, opts = {}) {
    closeLightbox(true);
    closeDrives(true);
    closeHelp();
    setPhase("error");
    ui.errorTitle.textContent = title || "扫描没有完成。";
    ui.errorText.textContent = text || "";
    ui.errorTips.hidden = opts.code === "too_large" || opts.code === "device_unreadable";
    if (state.report && state.report.source) ui.topFile.textContent = state.report.source.label;
    ui.topNote.textContent = "扫描停止";
    window.scrollTo(0, 0);
  }
  function showZeroResult(report) {
    state.report = report;
    const src = report.source || {};
    const summ = report.summary || {};
    const stats = summ.stats || {};
    let title;
    let text;
    if (!src.recognized_filesystem && !stats.carved_candidates) {
      title = "这看起来不像存储卡镜像。";
      text = "没有识别到 FAT32 / exFAT 目录结构，也没找到 JPEG、PNG、MP4 或 PDF 的文件签名。它可能是别的格式、加密镜像、纯文本，或者内容已经被清零。";
    } else if (src.recognized_filesystem) {
      title = "目录还在，但文件都已经不在了。";
      text = `识别到了 ${fsNames(src)} 文件系统（扫描了 ${stats.dirs_scanned || 0} 个目录），但没有找到还能恢复的删除项或残片；数据簇可能已经被新文件覆盖或被清零。`;
    } else {
      title = "没捞到完整的文件。";
      text = "扫描到了几个文件签名，但都没能通过完整性校验，可能已经被覆盖或截断得太严重。";
    }
    showError(title, text, { code: "zero" });
  }

  // ------------------------------------------------------------------ 渲染结果页
  function describeItem(it) {
    const origin = it.origin;
    if (it.status === "intact") {
      return origin === "directory"
        ? "目录项虽然已经被删除，但文件的数据簇还没有被新内容覆盖，完整性检查通过。"
        : "没有目录项，靠文件签名从空闲空间里雕刻出来，完整性检查通过；原文件名和路径已经丢失。";
    }
    if (it.status === "repaired") {
      return origin === "directory"
        ? "尾部簇已经被其他文件占用，后半段原始数据找不回了；回捞保留了能解码的画面前半段，并重新封装成一张完整 JPEG。下载到的是修复版。"
        : "没有目录项，且结尾标记缺失；回捞保留了能解码的画面并重新封装成一张完整 JPEG。下载到的是修复版。";
    }
    if (it.status === "partial") {
      return "只找回了前面的可读部分，后面的数据已经损坏或被覆盖；下载到的是原始残片，不保证能正常打开。";
    }
    return "只剩下一段文件残片，结构不完整；下载到的是原始字节，仅供进一步尝试修复。";
  }
  function enterResult(report) {
    state.report = report;
    state.filter = "all";
    state.selected = new Set(report.items.map((it) => it.id));
    state.detailOpen = false;
    ui.detailPanel.hidden = true;
    ui.btnDetail.setAttribute("aria-expanded", "false");
    setPhase("result");
    ui.topFile.textContent = report.source.label;
    ui.topNote.textContent = "只读扫描完成";
    renderSummary();
    renderRelic();
    renderDetail();
    renderFilters();
    renderDeck();
    syncSelectionUI();
    window.scrollTo(0, 0);
  }
  function renderSummary() {
    const report = state.report;
    const summ = report.summary;
    const st = summ.status || {};
    const origin = summ.by_origin || {};
    ui.countNum.textContent = String(summ.total_items || 0);
    ui.resultEyebrow.textContent = `扫描完成 · 只读 · ${formatMs(summ.scanned_ms)}`;
    const parts = [];
    if (st.intact) parts.push(`${st.intact} 个完好无损`);
    if (st.repaired) parts.push(`${st.repaired} 个尾部受损已修复`);
    if (st.partial) parts.push(`${st.partial} 个只能保住部分数据`);
    if (st.fragment) parts.push(`${st.fragment} 个仅剩片段`);
    const rs = recoverySummary(report);
    let text = parts.length ? `${parts.join("，")}。` : "";
    if (rs.unnamed) text += `其中 ${rs.unnamed} 个无原文件名（靠文件签名雕刻找回）。`;
    if (rs.fragmented) text += `有 ${rs.fragmented} 个读取中途断了（碎片受损）。`;
    ui.resultSub.textContent = text;
  }
  function renderRelic() {
    const report = state.report;
    const bins = report.summary.map && report.summary.map.bins ? report.summary.map.bins : [];
    ui.relicMap.replaceChildren();
    bins.forEach((st, i) => {
      const b = el("span", `relic-bin${st === "found" ? " is-found" : st === "live" ? " is-live" : ""}`);
      b.title = st === "found" ? `第 ${i + 1} 格：有可恢复残片` : st === "live" ? `第 ${i + 1} 格：原有数据` : `第 ${i + 1} 格：空白或未知`;
      ui.relicMap.append(b);
    });
    ui.relicMap.setAttribute("aria-label", `磁盘残影分布：共 ${bins.length} 格，可恢复 ${report.summary.map.states.found || 0} 格，原有数据 ${report.summary.map.states.live || 0} 格`);
    ui.relicSize.textContent = `${humanBytes(report.source.bytes)} · ${bins.length} 格`;
  }
  function addDetailCell(label, value, opts = {}) {
    const cell = el("div", `detail-cell${opts.wide ? " is-wide" : ""}`);
    const dl = document.createElement("dl");
    dl.style.margin = "0";
    dl.append(el("dt", "", label));
    dl.append(el("dd", opts.mono ? "is-mono" : "", value));
    cell.append(dl);
    return cell;
  }
  function renderDetail() {
    const report = state.report;
    const src = report.source || {};
    const summ = report.summary || {};
    const stats = summ.stats || {};
    const origin = summ.by_origin || {};
    const vols = src.volumes || [];
    ui.detailGrid.replaceChildren();
    ui.detailGrid.append(addDetailCell("源镜像", `${src.label}`, {}));
    ui.detailGrid.append(addDetailCell("大小", humanBytes(src.bytes), {}));
    ui.detailGrid.append(addDetailCell("文件系统", vols.length ? vols.map((v) => `${(v && v.filesystem) || "FAT32"} · ${v.label}`).join(" / ") : "未识别（原始签名雕刻模式）", {}));
    ui.detailGrid.append(addDetailCell("卷参数", vols.length ? `簇 ${vols[0].cluster_bytes} B · ${Number(vols[0].clusters).toLocaleString("zh-CN")} 个簇` : "—", {}));
    ui.detailGrid.append(addDetailCell("目录与现存文件", `${stats.dirs_scanned || 0} 个目录 · ${stats.live_files || 0} 个现存文件`, {}));
    ui.detailGrid.append(addDetailCell("恢复来源", `目录项 ${origin.directory || 0} 项 · 原始雕刻 ${origin.carved || 0} 项`, {}));
    const rs = recoverySummary(report);
    ui.detailGrid.append(addDetailCell("原名与连续性", `有原名 ${rs.named} 项 · 无原文件名 ${rs.unnamed} 项 · 碎片受损 ${rs.fragmented} 项`, {}));
    ui.detailGrid.append(addDetailCell("跳过", `被覆盖 ${stats.skipped_overwritten || 0} 项 · 空数据 ${stats.skipped_empty || 0} 项`, {}));
    ui.detailGrid.append(addDetailCell("扫描耗时", formatMs(summ.scanned_ms), {}));
    ui.detailGrid.append(addDetailCell("源镜像 SHA-256", src.sha256 || "—", { wide: true, mono: true }));
    ui.detailNotes.replaceChildren();
    (report.notes || []).forEach((n) => ui.detailNotes.append(el("li", "", n)));
  }
  function renderFilters() {
    const items = state.report.items;
    const counts = { all: items.length, photo: 0, video: 0, document: 0, audio: 0, other: 0 };
    items.forEach((it) => { counts[it.kind] = (counts[it.kind] || 0) + 1; });
    const order = ["all", "photo", "video", "document", "audio", "other"];
    ui.filters.replaceChildren();
    order.forEach((key) => {
      if (key !== "all" && !counts[key]) return;
      const label = key === "all" ? "全部" : KIND[key];
      const btn = el("button", "filter-btn");
      btn.type = "button";
      btn.dataset.filter = key;
      btn.setAttribute("role", "tab");
      btn.append(el("span", "", label), el("span", "fc", String(counts[key] || 0)));
      btn.addEventListener("click", () => {
        state.filter = key;
        syncFilterUI();
        renderDeck();
        syncSelectionUI();
      });
      ui.filters.append(btn);
    });
    syncFilterUI();
  }
  function syncFilterUI() {
    ui.filters.querySelectorAll(".filter-btn").forEach((btn) => {
      const active = btn.dataset.filter === state.filter;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
  }
  function buildCard(it, index) {
    const card = el("article", "card");
    card.dataset.id = it.id;
    card.tabIndex = 0;
    card.style.animationDelay = `${Math.min(index * 36, 280)}ms`;
    const method = recoveryMethod(it);
    const fragmented = itemFragmented(it);
    const nameState = method === "carved" ? "无原文件名" : "有原文件名";
    const fragState = fragmented ? "碎片受损" : "连续读到尾";
    card.setAttribute("aria-label", `${it.name}，${STATUS[it.status] || it.status}，${nameState}，${fragState}，${humanBytes(it.size)}。按回车查看详情`);

    const tag = el("span", "status-tag", STATUS[it.status] || it.status);
    tag.dataset.status = it.status;
    card.append(tag);

    const pick = document.createElement("button");
    pick.type = "button";
    pick.className = "pick";
    pick.dataset.pick = it.id;
    pick.innerHTML = `<span class="pick-box">${ICONS.check}</span>`;
    pick.addEventListener("click", (e) => { e.stopPropagation(); toggleSelect(it.id); });
    card.append(pick);

    const media = el("div", "card-media");
    populateMedia(media, it, "card");
    card.append(media);

    const info = el("div", "card-info");
    const name = el("div", "card-name", it.name);
    name.title = it.name;
    const meta = el("div", "card-meta");
    meta.append(el("span", "", humanBytes(it.size)), el("span", "m-dot"));
    meta.append(el("span", "m-format", itemDetail(it)));
    const states = el("div", "card-states");
    const nameChip = el("span", "origin-chip", nameState);
    nameChip.dataset.origin = method;
    nameChip.title = method === "directory_entry"
      ? "从已删除目录项还原，保留了原文件名与目录路径"
      : "没有目录项，靠文件签名雕刻找回，原文件名不可考";
    const fragChip = el("span", `frag-chip${fragmented ? " is-fragmented" : ""}`, fragState);
    fragChip.title = fragmented
      ? "读取数据簇时中途被占用或截断，没有读到预期结尾"
      : "已连续读取到文件结尾，数据链没有中途断裂";
    states.append(nameChip, fragChip);
    info.append(name, meta, states);
    card.append(info);

    card.addEventListener("click", () => openLightbox(it.id));
    card.addEventListener("keydown", (e) => {
      if (e.target !== card) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openLightbox(it.id);
      }
    });
    return card;
  }
  function populateMedia(container, it, scope) {
    const kind = it.kind;
    const preview = it.preview && it.preview.data ? it.preview : null;
    if ((kind === "photo" || kind === "video") && preview) {
      const img = document.createElement("img");
      img.src = preview.data;
      img.alt = kind === "video" ? `${it.name} 的视频首帧预览` : `${it.name} 的缩略图`;
      img.draggable = false;
      container.append(img);
      if (kind === "video") {
        container.append(el("span", "play-badge"));
        if (scope === "lightbox") container.append(el("span", "lb-video-note", "视频首帧预览 · 下载后可播放"));
      }
      return;
    }
    if (kind === "document" && it.format === "PDF" && preview) {
      container.classList.add("is-doc");
      const img = document.createElement("img");
      img.src = preview.data;
      img.alt = `${it.name} 的首页预览`;
      img.draggable = false;
      container.append(img);
      return;
    }
    if (it.text_preview) {
      container.classList.add("is-text");
      const pre = el("pre", scope === "card" ? "text-snippet" : "", it.text_preview);
      container.append(pre);
      return;
    }
    const fb = el("div", "media-fallback");
    const icon = el("span");
    icon.innerHTML = ICONS[["photo", "video", "document"].includes(kind) ? kind : "file"];
    icon.style.display = "inline-flex";
    icon.style.width = scope === "lightbox" ? "56px" : "36px";
    icon.style.height = icon.style.width;
    fb.append(icon);
    fb.append(el("span", "", `${(it.format || it.ext || KIND[kind] || "FILE").toString().toUpperCase()} · 无内置预览`));
    if (scope === "lightbox") fb.append(el("span", "", "原始文件仍会完整放进恢复包"));
    container.append(fb);
  }
  function renderDeck() {
    const items = state.report ? state.report.items.filter((it) => state.filter === "all" || it.kind === state.filter) : [];
    ui.deck.replaceChildren();
    if (!items.length) {
      ui.deckEmpty.hidden = false;
      return;
    }
    ui.deckEmpty.hidden = true;
    const frag = document.createDocumentFragment();
    items.forEach((it, idx) => frag.append(buildCard(it, idx)));
    ui.deck.append(frag);
  }
  function syncSelectionUI() {
    const items = state.report && state.report.items ? state.report.items : [];
    const total = items.length;
    const byId = new Map(items.map((it) => [it.id, it]));
    const selCount = state.selected.size;
    ui.selectedCount.textContent = `已选 ${selCount} / ${total}`;
    const allSelected = total > 0 && selCount === total;
    ui.btnSelectAll.textContent = allSelected ? "取消全选" : "全选";
    ui.btnSelectAll.disabled = total === 0;
    ui.deck.querySelectorAll(".card").forEach((card) => {
      const id = card.dataset.id;
      const on = state.selected.has(id);
      card.classList.toggle("is-selected", on);
      const pick = card.querySelector(".pick");
      const it = byId.get(id);
      if (pick) {
        pick.setAttribute("aria-pressed", on ? "true" : "false");
        pick.setAttribute("aria-label", `${on ? "取消选择" : "选择"} ${it ? it.name : id}`);
      }
    });
    const selectedItems = items.filter((it) => state.selected.has(it.id));
    const bytes = selectedItems.reduce((sum, it) => sum + (Number(it.size) || 0), 0);
    if (selCount > 0) {
      ui.btnDownload.disabled = false;
      ui.dlTitle.textContent = "下载恢复包";
      ui.dlMeta.textContent = `已选 ${selCount} 个 · ${humanBytes(bytes)}`;
    } else {
      ui.btnDownload.disabled = true;
      ui.dlTitle.textContent = "先勾选要恢复的文件";
      ui.dlMeta.textContent = "在上方卡片右上角勾选";
    }
    if (!ui.lightbox.hidden && state.lightboxId) {
      ui.lbSelectToggle.textContent = state.selected.has(state.lightboxId) ? "从恢复包移除" : "加入恢复包";
    }
  }
  function toggleSelect(id) {
    if (state.selected.has(id)) state.selected.delete(id);
    else state.selected.add(id);
    syncSelectionUI();
  }
  function toggleSelectAll() {
    const items = state.report ? state.report.items : [];
    if (state.selected.size === items.length) state.selected.clear();
    else state.selected = new Set(items.map((it) => it.id));
    syncSelectionUI();
  }
  function toggleDetail() {
    state.detailOpen = !state.detailOpen;
    ui.detailPanel.hidden = !state.detailOpen;
    ui.btnDetail.setAttribute("aria-expanded", state.detailOpen ? "true" : "false");
  }

  // ------------------------------------------------------------------ 详情弹层
  function appendFact(dt, dd, mono = false) {
    ui.lbFacts.append(el("dt", "", dt), el("dd", mono ? "mono" : "", dd));
  }
  function openLightbox(id) {
    const it = getItem(id);
    if (!it) return;
    state.lightboxId = id;
    state.lastFocus = document.activeElement;
    ui.lbTags.replaceChildren();
    const tag = el("span", "status-tag", STATUS[it.status] || it.status);
    tag.dataset.status = it.status;
    const method = recoveryMethod(it);
    const fragmented = itemFragmented(it);
    const integrity = itemIntegrity(it);
    ui.lbTags.append(tag, el("span", "lb-origin", `${ORIGIN[it.origin] || it.origin} · ${(it.format || it.ext || "FILE").toString().toUpperCase()}`));
    const nameState = el("span", "lb-state", method === "carved" ? "无原文件名" : "有原文件名");
    nameState.dataset.tone = method === "carved" ? "note" : "ok";
    const fragState = el("span", "lb-state", fragmented ? "碎片受损 · 中途断了" : "连续读到结尾");
    fragState.dataset.tone = fragmented ? "warn" : "ok";
    ui.lbTags.append(nameState, fragState);
    if (it.origin === "directory" && it.deleted_entry) ui.lbTags.append(el("span", "lb-origin", `${itemFs(it)} 已删除目录项`));
    if (it.repair) ui.lbTags.append(el("span", "lb-origin", "已重新封装 JPEG"));

    ui.lbTitle.textContent = it.name;
    ui.lbDesc.textContent = describeItem(it);
    ui.lbFacts.replaceChildren();
    appendFact("可恢复大小", it.original_size && it.original_size !== it.size ? `${humanBytes(it.size)}（原始 ${humanBytes(it.original_size)}）` : humanBytes(it.size));
    const dimLine = it.kind === "photo" && it.width ? `${it.width}×${it.height} 像素` : it.kind === "video" ? `${it.width && it.height ? `${it.width}×${it.height} · ` : ""}${it.duration ? `${Number(it.duration).toFixed(1)} 秒` : "时长未知"}` : it.kind === "document" && it.pages ? `${it.pages} 页` : (it.format || it.ext || "—");
    appendFact("格式 / 尺寸", dimLine);
    appendFact("完整度置信", `${it.confidence}%`);
    appendFact("恢复方式", method === "directory_entry" ? `${itemFs(it)} 目录项 · ${it.dir_path || "/"}` : "原始签名雕刻（无目录项）");
    appendFact("原文件名", method === "directory_entry" ? `有（${itemFs(it)} 目录项还原）` : "无（文件名不可考，已按类型命名）");
    appendFact("读取连续性", fragmented ? "中途断了 · 碎片受损（只读到部分数据）" : "连续读到结尾（数据链未中断）");
    appendFact("完整性", `${INTEGRITY[integrity] || integrity}（${integrity}）`);
    appendFact("源盘偏移", `0x${Number(it.offset).toString(16).toUpperCase()} · ${Number(it.offset).toLocaleString("zh-CN")} 字节`, true);
    if (it.repair) appendFact("修复处理", "保留可解码画面并重新封装为 JPEG");

    ui.lbNotes.replaceChildren(el("span", "", "恢复说明"));
    const ul = document.createElement("ul");
    (it.notes || []).forEach((n) => ul.append(el("li", "", n)));
    ui.lbNotes.append(ul);

    ui.lbMedia.className = "lb-media";
    ui.lbMedia.replaceChildren();
    populateMedia(ui.lbMedia, it, "lightbox");
    ui.lbDownload.disabled = false;
    ui.lbDownload.textContent = "只下载这个";
    ui.lightbox.hidden = false;
    syncOverlay();
    syncSelectionUI();
    ui.lbClose.focus();
  }
  function closeLightbox(force = false) {
    if (ui.lightbox.hidden) return;
    if (!force && !state.lightboxId) return;
    ui.lightbox.hidden = true;
    state.lightboxId = null;
    syncOverlay();
    if (state.lastFocus && typeof state.lastFocus.focus === "function") {
      try { state.lastFocus.focus({ preventScroll: true }); } catch (_) { /* 忽略 */ }
    }
    state.lastFocus = null;
  }

  // ------------------------------------------------------------------ 下载
  async function downloadItems(ids, trigger, isLightbox = false) {
    if (!state.token) { toast("这次扫描会话已经过期，请重新选择镜像。", true); return; }
    if (!ids || !ids.length) { toast("先勾选要恢复的文件。", true); return; }
    if (trigger && trigger.dataset.busy === "1") return;
    if (trigger) {
      trigger.dataset.busy = "1";
      trigger.disabled = true;
      if (trigger === ui.btnDownload) {
        ui.dlTitle.textContent = "正在打包…";
        ui.dlMeta.textContent = `${ids.length} 个文件，请稍等`;
      } else {
        trigger.textContent = "正在打包…";
      }
    }
    try {
      const res = await fetch("/api/extract", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: state.token, ids }),
      });
      if (!res.ok) {
        let data = null;
        try { data = await res.json(); } catch (_) { data = null; }
        throw new Error(apiError(data, "打包失败，请重新扫描后再试。"));
      }
      const blob = await res.blob();
      const cd = res.headers.get("Content-Disposition") || "";
      const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
      let filename = "回捞恢复包.zip";
      if (m && m[1]) {
        try { filename = decodeURIComponent(m[1]); } catch (_) { /* 保留默认名 */ }
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast(`恢复包已生成 · ${ids.length} 个文件`);
    } catch (err) {
      toast((err && err.message) || "打包失败，请重试。", true);
    } finally {
      if (trigger) {
        delete trigger.dataset.busy;
        trigger.disabled = false;
        if (isLightbox) trigger.textContent = "只下载这个";
      }
      syncSelectionUI();
    }
  }

  // ------------------------------------------------------------------ 拖拽
  let dragDepth = 0;
  function hasFiles(e) {
    return Boolean(e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files"));
  }
  function showDropVeil() { ui.dropVeil.hidden = false; }
  function hideDropVeil() { dragDepth = 0; ui.dropVeil.hidden = true; }
  function bindDrag() {
    window.addEventListener("dragenter", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth += 1;
      showDropVeil();
    });
    window.addEventListener("dragover", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      if (ui.dropVeil.hidden) showDropVeil();
    });
    window.addEventListener("dragleave", (e) => {
      if (!hasFiles(e)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (e.relatedTarget === null || e.clientX <= 0 || e.clientY <= 0 || e.clientX >= window.innerWidth || e.clientY >= window.innerHeight || dragDepth === 0) {
        hideDropVeil();
      }
    });
    window.addEventListener("drop", (e) => {
      if (!hasFiles(e) && !(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length)) return;
      e.preventDefault();
      hideDropVeil();
      const file = e.dataTransfer && e.dataTransfer.files ? e.dataTransfer.files[0] : null;
      if (file) startUpload(file);
    });
  }

  // ------------------------------------------------------------------ 事件绑定
  function bind() {
    ui.brandHome.addEventListener("click", () => {
      if (state.phase === "processing") cancelProcessing();
      else goHome();
    });
    ui.btnTopAction.addEventListener("click", () => {
      if (state.phase === "processing") cancelProcessing();
      else goHome();
    });
    ui.btnPick.addEventListener("click", pickFile);
    ui.btnRetryPick.addEventListener("click", () => { goHome(); pickFile(); });
    ui.btnDemo.addEventListener("click", startDemo);
    ui.btnErrorDemo.addEventListener("click", startDemo);
    ui.btnDrives.addEventListener("click", openDrives);
    ui.btnHelp.addEventListener("click", openHelp);
    ui.helpClose.addEventListener("click", closeHelp);
    ui.helpPick.addEventListener("click", () => { closeHelp(); pickFile(); });
    ui.helpDemo.addEventListener("click", () => { closeHelp(); startDemo(); });
    ui.helpModal.addEventListener("click", (e) => {
      if (e.target && e.target.matches && e.target.matches("[data-close-help]")) closeHelp();
    });
    ui.drivesClose.addEventListener("click", () => closeDrives());
    ui.drivesModal.addEventListener("click", (e) => {
      if (e.target && e.target.matches && e.target.matches("[data-close-drives]")) closeDrives();
    });
    ui.btnCancel.addEventListener("click", () => cancelProcessing());
    ui.btnSelectAll.addEventListener("click", toggleSelectAll);
    ui.btnDetail.addEventListener("click", toggleDetail);
    ui.btnDownload.addEventListener("click", () => {
      const ids = state.report ? state.report.items.filter((it) => state.selected.has(it.id)).map((it) => it.id) : [];
      downloadItems(ids, ui.btnDownload, false);
    });
    ui.lbClose.addEventListener("click", () => closeLightbox());
    ui.lightbox.addEventListener("click", (e) => {
      if (e.target && e.target.matches && e.target.matches("[data-close-lightbox]")) closeLightbox();
    });
    ui.lbDownload.addEventListener("click", () => {
      if (state.lightboxId) downloadItems([state.lightboxId], ui.lbDownload, true);
    });
    ui.lbSelectToggle.addEventListener("click", () => {
      if (state.lightboxId) toggleSelect(state.lightboxId);
    });
    ui.fileInput.addEventListener("change", () => {
      const file = ui.fileInput.files && ui.fileInput.files[0];
      if (file) startUpload(file);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (!ui.lightbox.hidden) { closeLightbox(); return; }
      if (!ui.helpModal.hidden) { closeHelp(); return; }
      if (!ui.drivesModal.hidden) { closeDrives(); return; }
      if (state.phase === "processing") cancelProcessing();
    });
    bindDrag();
  }

  async function init() {
    bind();
    captureDefaultNotes();
    resetSteps();
    ensureCells();
    setPhase("home");
    await Promise.all([loadHealth(), loadDrives()]);
  }

  init();
})();