/* ============================================================
   内容知识库 · 全新行为层（按 2026-11-10 八张定稿图从零建立）
   不引用任何旧状态对象、旧渲染函数、旧 IIFE。
   ============================================================ */
(() => {
  "use strict";

  const API = "/api/v1";
  const diagnosticFetch = window.fetch.bind(window);
  const newOperationId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) => v.toString(16).padStart(2, "0")).join("");
  let diagnosticOperation = newOperationId();
  let diagnosticPage = "unknown";
  function recordDiagnostic(event) {
    const entry = { operation_id: diagnosticOperation, page: /^[a-z-]{1,40}$/.test(diagnosticPage) ? diagnosticPage : "unknown", ...event };
    diagnosticFetch(`${API}/diagnostics/events`, {
      method: "POST", headers: { "Content-Type": "application/json" }, keepalive: true,
      body: JSON.stringify(entry),
    }).then((response) => {
      if (!response.ok) throw new Error("diagnostic_upload_failed");
    }).catch(() => {
      try { window.chrome?.webview?.postMessage({ platform: "system", action: "diagnostic_event", event: entry }); }
      catch (_) { /* Diagnostic failure must not interrupt the product. */ }
    });
  }
  document.addEventListener("click", (event) => {
    const action = event.target.closest?.("[data-act]")?.dataset.act;
    if (!action || !/^[a-z0-9-]{1,100}$/.test(action)) return;
    diagnosticOperation = newOperationId();
    recordDiagnostic({ kind: "action", action });
  }, true);
  window.addEventListener("error", (event) => recordDiagnostic({
    kind: "error", error_type: /^[A-Za-z0-9_.]{1,100}$/.test(event.error?.name) ? event.error.name : "Error",
    line: Math.min(1000000, Math.max(0, event.lineno || 0)),
    source: /\/app\.js(?:[?#]|$)/.test(event.filename || "") ? "app.js" : "unknown",
    frames: (String(event.error?.stack || "").match(/app\.js:\d{1,7}:\d{1,7}/g) || []).slice(0, 20),
  }));
  window.addEventListener("unhandledrejection", (event) => recordDiagnostic({
    kind: "rejection", error_type: /^[A-Za-z0-9_.]{1,100}$/.test(event.reason?.name) ? event.reason.name : "Error",
    frames: (String(event.reason?.stack || "").match(/app\.js:\d{1,7}:\d{1,7}/g) || []).slice(0, 20),
  }));
  window.fetch = async (input, options = {}) => {
    const target = new URL(typeof input === "string" ? input : input.url, location.href);
    if (target.origin !== location.origin || !target.pathname.startsWith(`${API}/`) || target.pathname === `${API}/diagnostics/events`) {
      return diagnosticFetch(input, options);
    }
    const operationId = diagnosticOperation;
    const headers = new Headers(input instanceof Request ? input.headers : undefined);
    new Headers(options.headers).forEach((value, key) => headers.set(key, value));
    headers.set("X-Operation-Id", operationId);
    const started = performance.now();
    try {
      const response = await diagnosticFetch(input, { ...options, headers });
      if (!response.ok) {
        const requestId = response.headers.get("X-Request-Id") || "-";
        recordDiagnostic({ kind: "request", action: "request-failed", operation_id: operationId,
          request_id: /^E-\d{4}-[A-F0-9]{8}$/.test(requestId) ? requestId : "-", status: response.status,
          elapsed_ms: Math.min(86400000, Math.round(performance.now() - started)) });
      }
      return response;
    } catch (error) {
      recordDiagnostic({ kind: "request", action: "request-failed", operation_id: operationId,
        request_id: "-", status: 0, elapsed_ms: Math.min(86400000, Math.round(performance.now() - started)),
        error_type: /^[A-Za-z0-9_.]{1,100}$/.test(error.name) ? error.name : "Error" });
      throw error;
    }
  };
  const MAX_INTRODUCTION_CHARS = 100;
  const CONTRACT = "__API_CONTRACT_VERSION__";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  async function copyToClipboard(value) {
    const text = String(value ?? "");
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return;
      }
    } catch (_) { /* Fall back when clipboard permissions are unavailable. */ }
    const input = document.createElement("textarea");
    input.value = text;
    input.setAttribute("readonly", "");
    input.style.position = "fixed";
    input.style.opacity = "0";
    document.body.append(input);
    let copied;
    try {
      input.select();
      copied = document.execCommand("copy");
    } finally {
      input.remove();
    }
    if (!copied) throw new Error("浏览器未允许复制，请手动复制");
  }
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  const S = {
    route: "intake", previous: "intake",
    settingsReturnRoute: null, contentReturn: { route: "library" },
    history: [], historyById: new Map(), historyVersion: 0,
    historyLoadFailed: false, jobs: [], queue: null, tags: [], topics: [], sessions: [],
    starBusyIds: new Set(), purposeBusyIds: new Set(), libraryBatchRetry: null,
    settings: {}, connections: [], connectionChecks: new Set(), trash: null, summaryValidation: null,
    askArchivedSessions: [],
    accessInfo: null, accessHost: null, accessToken: null, accessTokenVersion: 0,
    activeDomainIds: [], activeTagIds: [], activePurposeCodes: [], starredOnly: false, libQuery: "",
    libSearchRemoteQuery: "", libSearchRemoteIds: null,
    libFilters: { platform: null, kind: null, duration: null, introduction: null },
    libFilterOpen: false, libFilterDimension: null,
    libMoreOpen: false, libCardDisplayOpen: false, libDomainShowOthers: false,
    libCardMetaOrder: (() => {
      try {
        const saved = JSON.parse(localStorage.getItem("kb.libCardMetaOrder") || "null");
        const valid = ["purpose", "tag", "domain"];
        if (Array.isArray(saved) && valid.every((k) => saved.includes(k)) && saved.length === valid.length) return saved;
      } catch {}
      return ["purpose", "tag", "domain"];
    })(),
    libCardMetaVisible: (() => {
      try {
        const saved = JSON.parse(localStorage.getItem("kb.libCardMetaVisible") || "null");
        if (saved && typeof saved === "object") {
          return { domain: Boolean(saved.domain), purpose: Boolean(saved.purpose), tag: Boolean(saved.tag) };
        }
      } catch {}
      return { domain: false, purpose: false, tag: true };
    })(),
    libEditMode: false, selectedContents: new Set(), libCollection: null,
    aiTriage: null,
    libView: localStorage.getItem("kb.libView") === "intro" ? "intro" : "cover",
    libCoverLayout: readCoverLayout(localStorage.getItem("kb.libCoverLayout")),
    libCoverSizes: {
      masonry: readCoverSize(localStorage.getItem("kb.libMasonryColWidth"), 254),
      justified: readCoverSize(localStorage.getItem("kb.libJustifiedRowHeight"), 214),
    },
    libCoverResetPending: false,
    uiSkin: ["warm-blue", "sky-magazine"].includes(localStorage.getItem("kb.uiSkin")) ? localStorage.getItem("kb.uiSkin") : "default",
    uiTheme: localStorage.getItem("kb.theme") === "night" ? "night" : "light",
    groupPick: null,
    libGroupMenu: null, libGroupSearch: { domain: "", tag: "" },
    libManageOpen: false, libManageScrollTop: 0, libGridScrollTop: 0,
    jobFilter: "all", jobEditMode: false, selectedJobs: new Set(),
    scopeKind: "all", scopeDomains: new Set(), scopeTags: new Set(), scopePurposes: new Set(),
    scopeContents: new Set(), scopeSelectingContents: false, askScopeOverrides: new Map(),
    applied: { kind: "all", domains: new Set(), tags: new Set(), purposes: new Set(), contents: new Set() },
    sessionId: null, sessionDetail: null, lastQueryId: null,
    askPending: null, askSubmitting: false, askQueries: new Map(),
    askState: "expanded", askWidths: { sessions: null, settings: null },
    asrLocalModels: null, asrLocalModelsLoading: false, asrLocalModelsError: null,
    summaryModels: [], asrModels: [],
    environmentCheck: null, environmentChecking: false, environmentCheckError: null,
    diagnosticExportClickSecond: null, diagnosticExportQueue: Promise.resolve(),
    jobsRefreshing: false, libraryRefreshing: false,
    settingsSection: "platform",
    modelTab: "speech",
    modelDrafts: { speech: {}, llm: {}, rerank: {}, embedding: {} },
    retrievalSettings: null, retrievalSettingsLoading: false, retrievalSettingsError: null,
    retrievalModels: { rerank: [], embedding: [] }, retrievalTests: {}, asrTestResult: null,
    settingsFormSnapshot: null,
    setupGuideDismissed: false, setupGuideOrigin: false,
    intakeTab: "link", intakeQuery: null,
    intakeSeq: 0, intakePreviewSnapshot: null, intakePreviewItems: [],
    intakeSubmitting: false, intakeQuerying: false, intakePhase: null,
    confirmAction: null,
    confirmPrompt: false,
    /* 11-22 R5：重复分流双主动作弹窗（继续导入 / 舍弃），回调式，Esc/遮罩不触发分流。 */
    triageImportAction: null, triageDiscardAction: null, triageDismissAction: null,
    triageReturnFocus: null,
    accountImport: null,
    accountImportBatches: new Map(),
    contentId: null, content: null, markdown: "", versions: [], versionIndex: 0,
    restylePendingContentId: null, restyleJobId: null,
    contentLoading: false, contentError: false, trashLoading: false, trashLoadFailed: false,
    trashBusyItem: null,
    settingsBusyActions: new Set(), contentRefreshing: false,
    uiActionBusy: new Set(), localUploading: false, localUploadIndex: 0, localUploadTotal: 0,
    groupPickSubmitting: false, libraryModeBusy: false, currentGroupRemoving: false,
    exportSubmitting: false, askCreating: false, askSessionBusy: new Map(), asrRemoving: false,
    platformConnectionBusy: new Set(),
    quickQuery: "", quickOpen: null, quickContext: null, editing: false,
    docPropertiesEditing: false, exportSubdir: "",
    confirmReturnFocus: null,
  };
  diagnosticPage = S.route;
  /* U-7：来源标签点击后按 key 取真实引用内容 id，不在 DOM 里塞长串数据。 */
  const sourceRefs = new Map();
  let sourceSeq = 0;
  let shellRequestSeq = 0;
  let contentLoadSequence = 0;
  let globalCacheEpoch = 0;
  const contentMutationEpoch = new Map();
  let aiTriageRunSeq = 0;
  let trashLoadSequence = 0;
  let askSessionLoadSeq = 0;
  let askIndexStatusLoadedAt = 0;
  let askIndexConfigSignature = "";
  let intakeProbeTimer = null;
  let jobsSyncPromise = null;
  let jobsSyncDirty = false;
  let librarySyncPromise = null;
  const USAGE_FLUSH_DEBOUNCE_MS = 1500;
  const pendingUsageCounters = Object.create(null);
  const pendingUsageEvents = [];
  let usageFlushTimer = null;
  let libSearchTrackTimer = null;
  let libSearchFetchTimer = null;
  let libSearchSeq = 0;
  let lastDuplicatePreviewSnapshot = null;
  let xhsImportReminder = null;
  let pendingCurrentNoteRequestId = null;

  function flushUsageTelemetry({ keepalive = false } = {}) {
    if (usageFlushTimer) {
      clearTimeout(usageFlushTimer);
      usageFlushTimer = null;
    }
    const counterKeys = Object.keys(pendingUsageCounters);
    if (!counterKeys.length && !pendingUsageEvents.length) return;
    const mergedCounters = {};
    counterKeys.forEach((key) => {
      const value = pendingUsageCounters[key];
      if (Number.isInteger(value) && value > 0) mergedCounters[key] = value;
      delete pendingUsageCounters[key];
    });
    const events = pendingUsageEvents.splice(0, pendingUsageEvents.length);
    const payloads = events.length
      ? events.map((entry, index) => {
          const counters = index === 0 ? { ...mergedCounters } : {};
          Object.entries(entry.counters || {}).forEach(([k, v]) => {
            counters[k] = (counters[k] || 0) + v;
          });
          return {
            counters,
            content_opened_id: entry.content_opened_id || null,
            is_filtered_find: Boolean(entry.is_filtered_find),
            reused_content_id: entry.reused_content_id || null,
          };
        })
      : [{ counters: mergedCounters }];
    payloads.forEach((payload) => {
      try {
        fetch(`${API}/telemetry/usage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
          keepalive: Boolean(keepalive),
        }).catch(() => {});
      } catch (_) { /* silent */ }
    });
  }

  function trackUsage(countersDelta = {}, opts = {}) {
    const cleanDelta = {};
    if (countersDelta && typeof countersDelta === "object") {
      Object.entries(countersDelta).forEach(([key, value]) => {
        const n = Number(value);
        if (Number.isInteger(n) && n > 0) cleanDelta[key] = n;
      });
    }
    if (opts && (opts.content_opened_id || opts.reused_content_id)) {
      if (pendingUsageEvents.length >= 50) pendingUsageEvents.shift();
      pendingUsageEvents.push({
        counters: cleanDelta,
        content_opened_id: opts.content_opened_id || null,
        is_filtered_find: Boolean(opts.is_filtered_find),
        reused_content_id: opts.reused_content_id || null,
      });
    } else {
      Object.entries(cleanDelta).forEach(([key, n]) => {
        pendingUsageCounters[key] = (pendingUsageCounters[key] || 0) + n;
      });
      if (!Object.keys(cleanDelta).length) return;
    }
    clearTimeout(usageFlushTimer);
    usageFlushTimer = setTimeout(() => flushUsageTelemetry(), USAGE_FLUSH_DEBOUNCE_MS);
  }

  /* ------------------------- 基础工具 ------------------------- */
  /* sticky：批量操作期间常驻显示，由下一次 toast 覆盖或结束时正常收起。
     默认 2.6 秒自动消失，短提示仍按原节奏。 */
  function toast(message, options = {}) {
    const box = $("#toast");
    box.textContent = message;
    box.hidden = false;
    clearTimeout(toast._timer);
    if (options.sticky) return;
    toast._timer = setTimeout(() => { box.hidden = true; }, options.duration ?? 2600);
  }
  function requestConfirmation(message, confirmLabel, action) {
    S.confirmPrompt = false;
    $("#ai-triage-continue-direct").hidden = true;
    $("#confirm-dialog-input-wrap").hidden = true;
    S.confirmAction = action;
    S.confirmReturnFocus = document.activeElement;
    $("button[data-act='confirm-cancel']", $("#confirm-dialog")).textContent = "取消";
    $("#confirm-dialog-message").textContent = message;
    $("#confirm-dialog-submit").textContent = confirmLabel;
    $("#confirm-dialog").hidden = false;
    $("button[data-act='confirm-cancel']", $("#confirm-dialog")).focus();
  }
  function requestSettingsDiscard(action) {
    requestConfirmation("放弃未保存的修改？", "放弃修改", action);
    $("button[data-act='confirm-cancel']", $("#confirm-dialog")).textContent = "留在本页";
  }
  function requestProductPrompt(title, label, value, action) {
    S.confirmPrompt = true;
    S.confirmAction = action;
    S.confirmReturnFocus = document.activeElement;
    $("#confirm-dialog-message").textContent = title;
    $("#confirm-dialog-submit").textContent = "确定";
    $("#confirm-dialog-input-label").textContent = label;
    $("#confirm-dialog-input").value = value;
    $("#confirm-dialog-input-wrap").hidden = false;
    $("#confirm-dialog").hidden = false;
    $("#confirm-dialog-input").focus();
    $("#confirm-dialog-input").select();
  }
  function closeConfirmation() {
    $("#confirm-dialog").hidden = true;
    $("#ai-triage-continue-direct").hidden = true;
    $("#confirm-dialog-input-wrap").hidden = true;
    $("#confirm-dialog-input").value = "";
    S.confirmAction = null;
    S.confirmPrompt = false;
    if (S.aiTriage) S.aiTriage.confirmContinueDirect = null;
    const target = S.confirmReturnFocus;
    S.confirmReturnFocus = null;
    if (target?.isConnected) target.focus();
  }
  /* 11-22 R5：重复分流双主动作弹窗。沿用 requestConfirmation 的回调式契约，
     不用 Promise。onImport/onDiscard 各自绑定；onDismiss 用于 Esc/遮罩关闭但不分流。
     lines 里的清单逐条用 textContent 填充，绝不拼 HTML（审核要求防 XSS）。 */
  function requestTriageConfirmation(summary, lines, onImport, onDiscard, onDismiss) {
    S.triageImportAction = onImport;
    S.triageDiscardAction = onDiscard;
    S.triageDismissAction = onDismiss || null;
    S.triageReturnFocus = document.activeElement;
    $("#triage-dialog-summary").textContent = summary;
    const list = $("#triage-dialog-list");
    list.replaceChildren();
    lines.forEach((line) => {
      const row = document.createElement("div");
      row.className = "triage-dialog__row";
      row.textContent = line;
      list.appendChild(row);
    });
    $("#triage-dialog").hidden = false;
    $("#triage-import").focus();
  }
  function closeTriageConfirmation() {
    $("#triage-dialog").hidden = true;
    S.triageImportAction = null;
    S.triageDiscardAction = null;
    S.triageDismissAction = null;
    const target = S.triageReturnFocus;
    S.triageReturnFocus = null;
    if (target?.isConnected) target.focus();
  }
  /* 只关闭、不执行任何分流（Esc / 遮罩）。onDismiss 由 jobAction 用于释放锁。 */
  function dismissTriage() {
    if ($("#triage-dialog").hidden) return;
    const onDismiss = S.triageDismissAction;
    closeTriageConfirmation();
    if (onDismiss) onDismiss();
  }
  function fmtDuration(seconds) {
    const n = Math.max(0, Math.round(Number(seconds) || 0));
    const h = Math.floor(n / 3600), m = Math.floor((n % 3600) / 60), s = n % 60;
    const pad = (v) => String(v).padStart(2, "0");
    return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }
  function isTextLikeContent(content) {
    return ["article", "image", "pdf"].includes(content?.kind);
  }
  function contentDurationLabel(content) {
    const duration = Number(content?.duration_seconds);
    return isTextLikeContent(content) || !(duration > 0) ? "" : fmtDuration(duration);
  }
  function fmtDate(value) {
    if (!value) return "—";
    const s = String(value).slice(0, 10);
    return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s : "—";
  }
  function fmtShortDate(value) {
    if (!value) return "";
    const match = String(value).match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!match) return "";
    const year = Number(match[1]);
    const month = match[2];
    const day = match[3];
    const nowYear = new Date().getFullYear();
    return year === nowYear ? `${month}.${day}` : `${year}.${month}.${day}`;
  }
  function platformLabel(p) {
    return ({ bilibili: "B站", xiaohongshu: "小红书", douyin: "抖音",
      zhihu: "知乎", wechat: "微信", youtube: "YouTube", web: "网页", local: "本地" })[p] || (p || "来源");
  }
  function inline(text) {
    return esc(text)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`(.+?)`/g, "<code>$1</code>");
  }
  function markdownTableCells(line) {
    return line.trim().replace(/^\||(?<!\\)\|$/g, "")
      .split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|"));
  }
  function readMarkdownTable(lines, start) {
    if (!lines[start].includes("|")) return null;
    const headers = markdownTableCells(lines[start]);
    let separator = start + 1;
    while (separator < lines.length && !lines[separator].trim()) separator++;
    if (separator === lines.length) return null;
    const framed = /^\s*\|.*\|\s*$/;
    const separators = markdownTableCells(lines[separator]);
    if (headers.length !== separators.length || !separators.every((cell) => /^:?-{3,}:?$/.test(cell))) return null;
    const framedTable = framed.test(lines[start]) && framed.test(lines[separator]);
    if ((headers.length === 1 || separator > start + 1) && !framedTable) return null;

    const rows = [];
    let end = separator;
    for (let index = separator + 1; index < lines.length; index++) {
      const line = lines[index];
      if (!line.trim()) continue;
      if (index > end + 1 && !(framedTable && framed.test(line))) break;
      if (!line.includes("|") || /^(?:#{1,6}|[-*+>]|[0-9]+[.)])\s/.test(line.trimStart())) break;
      const cells = markdownTableCells(line);
      if (cells.length !== headers.length) break;
      rows.push(cells);
      end = index;
    }
    return { headers, rows, end };
  }
  function mdToHtml(source, { tables = false } = {}) {
    const lines = String(source || "").split(/\r?\n/);
    const out = [];
    let list = null;
    const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
    for (let index = 0; index < lines.length; index++) {
      const line = lines[index].trimEnd();
      const heading = /^(#{1,4})\s+(.*)$/.exec(line);
      if (heading) {
        close();
        const level = Math.min(heading[1].length + 1, 4);
        out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
        continue;
      }
      const ordered = /^\d+[.)]\s+(.*)$/.exec(line);
      const bullet = /^[-*]\s+(.*)$/.exec(line);
      if (ordered || bullet) {
        const tag = ordered ? "ol" : "ul";
        if (list !== tag) { close(); list = tag; out.push(`<${tag}>`); }
        out.push(`<li>${inline((ordered || bullet)[1])}</li>`);
        continue;
      }
      close();
      if (!line.trim()) continue;
      const table = tables ? readMarkdownTable(lines, index) : null;
      if (table) {
        const head = table.headers.map((cell) => "<th>" + inline(cell) + "</th>").join("");
        const body = table.rows.map((row) =>
          "<tr>" + row.map((cell) => "<td>" + inline(cell) + "</td>").join("") + "</tr>").join("");
        out.push('<div class="doc-table"><table><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table></div>");
        index = table.end;
        continue;
      }
      out.push(`<p>${inline(line)}</p>`);
    }
    close();
    return out.join("");
  }
  function plainText(source) {
    return String(source || "")
      .replace(/^#{1,4}\s+/gm, "").replace(/^\d+[.)]\s+/gm, "")
      .replace(/^[-*]\s+/gm, "").replace(/\*\*|`/g, "");
  }
  async function api(path, options = {}) {
    const init = { ...options };
    init.headers = { ...(options.headers || {}) };
    if (init.body && typeof init.body !== "string") {
      init.body = JSON.stringify(init.body);
      init.headers["Content-Type"] = "application/json";
    }
    let response;
    try {
      response = await fetch(options.absolute ? path : (path.startsWith("/api") ? path : API + path), init);
    } catch (error) {
      if (error instanceof TypeError) {
        throw new Error("本地服务连接已断开，请重启应用后重试");
      }
      throw error;
    }
    // 11-25 R15：远程设备没有访问令牌时转到令牌页；其他 401（如平台未登录）照常报错。
    if (response.status === 401) {
      const body = await response.clone().json().catch(() => ({}));
      if (body.detail === "access_token_required") {
        window.location.replace("/ui/access.html");
        return new Promise(() => {});
      }
    }
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      let errorRef = "";
      try {
        const payload = await response.json();
        errorRef = typeof payload?.error_ref === "string" ? payload.error_ref : "";
        const body = payload.detail;
        // 参数校验失败时 detail 是数组，取第一条可读原因，不把整段 JSON 甩给用户。
        if (typeof body === "string") detail = body;
        else if (Array.isArray(body) && body[0]?.msg) detail = body[0].msg;
        else if (body) detail = JSON.stringify(body);
      } catch (_) { /* noop */ }
      if (errorRef) {
        const error = new Error(`服务遇到问题，请导出诊断包并提供错误编号 ${errorRef}`);
        error.status = response.status;
        error.detail = detail;
        throw error;
      }
      // 11-17 R1：后端机器错误码与英文异常原文不直接甩给用户。
      const error = new Error(humanizeApiError(detail));
      error.status = response.status;
      error.detail = detail;
      throw error;
    }
    return response.status === 204 ? null : response.json();
  }
  const post = (path, body, headers) => api(path, { method: "POST", body, headers });
  const patch = (path, body) => api(path, { method: "PATCH", body });
  const del = (path) => api(path, { method: "DELETE" });
  const contentOf = (entry) => entry?.content || entry || {};
  const idOf = (entry) => contentOf(entry).id;
  const CONTENT_CACHE_MAX_ENTRIES = 20;
  const CONTENT_CACHE_TTL_MS = 5 * 60 * 1000;
  const contentSnapshotCache = new Map();
  function getContentEpoch(contentId) {
    return contentMutationEpoch.get(contentId) || 0;
  }
  function contentHistoryRevision(contentId) {
    const content = contentOf(S.historyById.get(contentId));
    return JSON.stringify([
      content.updated_at, content.title, content.introduction, content.active_version_id,
      content.favorite, content.starred,
      content.tag_ids, content.domain_ids, content.use_case_ids,
    ]);
  }
  function replaceHistory(entries) {
    S.history = Array.isArray(entries) ? entries : [];
    S.historyById = new Map(S.history.filter((entry) => idOf(entry)).map((entry) => [idOf(entry), entry]));
    S.historyVersion += 1;
  }
  function getValidContentSnapshot(contentId) {
    const snapshot = contentSnapshotCache.get(contentId);
    if (!snapshot) return null;
    const stale = Date.now() - snapshot.fetchedAt > CONTENT_CACHE_TTL_MS
      || snapshot.mutationEpoch !== getContentEpoch(contentId)
      || snapshot.globalEpoch !== globalCacheEpoch
      || snapshot.historyRevision !== contentHistoryRevision(contentId);
    if (stale) {
      contentSnapshotCache.delete(contentId);
      return null;
    }
    contentSnapshotCache.delete(contentId);
    contentSnapshotCache.set(contentId, snapshot);
    return snapshot;
  }
  function putContentSnapshot(contentId, payload, expectedEpochs) {
    if (!expectedEpochs || getContentEpoch(contentId) !== expectedEpochs.content
      || globalCacheEpoch !== expectedEpochs.global) return null;
    const snapshot = {
      contentId,
      content: payload.content,
      versions: Array.isArray(payload.versions) ? payload.versions : [],
      markdown: payload.markdown || "",
      articleSources: Array.isArray(payload.articleSources) ? payload.articleSources : [],
      activeVersionId: payload.activeVersionId || null,
      historyRevision: contentHistoryRevision(contentId),
      mutationEpoch: expectedEpochs.content,
      globalEpoch: expectedEpochs.global,
      fetchedAt: Date.now(),
    };
    contentSnapshotCache.delete(contentId);
    contentSnapshotCache.set(contentId, snapshot);
    while (contentSnapshotCache.size > CONTENT_CACHE_MAX_ENTRIES) {
      contentSnapshotCache.delete(contentSnapshotCache.keys().next().value);
    }
    return snapshot;
  }
  function patchContentInMemory(contentId, partialContent, { invalidateSnapshot = false } = {}) {
    const previousEntry = S.historyById.get(contentId);
    const content = { ...contentOf(previousEntry), ...partialContent, id: contentId };
    const entry = previousEntry?.content ? { ...previousEntry, content } : content;
    S.historyById.set(contentId, entry);
    const index = S.history.findIndex((item) => idOf(item) === contentId);
    if (index >= 0) S.history[index] = entry;
    S.historyVersion += 1;
    const mutationEpoch = getContentEpoch(contentId) + 1;
    contentMutationEpoch.set(contentId, mutationEpoch);
    const snapshot = contentSnapshotCache.get(contentId);
    if (invalidateSnapshot) {
      contentSnapshotCache.delete(contentId);
    } else if (snapshot) {
      contentSnapshotCache.delete(contentId);
      contentSnapshotCache.set(contentId, {
        ...snapshot,
        content: { ...(snapshot.content || {}), ...partialContent, id: contentId },
        historyRevision: contentHistoryRevision(contentId),
        mutationEpoch,
      });
    }
    return content;
  }
  function invalidateContentSnapshots(idsOrAll, _reason = "") {
    if (idsOrAll === "all") {
      globalCacheEpoch += 1;
      contentSnapshotCache.clear();
      loadedThumbIds.clear();
      return;
    }
    for (const contentId of Array.isArray(idsOrAll) ? idsOrAll : [idsOrAll]) {
      if (!contentId) continue;
      contentMutationEpoch.set(contentId, getContentEpoch(contentId) + 1);
      contentSnapshotCache.delete(contentId);
    }
  }
  const thumbSrc = (id) => id ? `/api/v1/contents/${encodeURIComponent(id)}/thumbnail` : "";
  const loadedThumbIds = new Set();
  const markThumbLoaded = (id) => { if (id) loadedThumbIds.add(String(id)); };
  if (typeof window !== "undefined") window.__kbThumbLoaded = markThumbLoaded;
  const thumbnailLoadClass = "this.classList.add(performance.getEntriesByName(this.currentSrc).at(-1)?.transferSize === 0 ? 'is-cached' : 'is-loaded');window.__kbThumbLoaded?.(this.dataset.thumbId)";
  function categoryOf(content) {
    const tags = (content?.tag_names || []).filter(Boolean);
    if (tags.length) return tags[0];
    const value = String(content?.category || "").trim();
    return value && value !== "未分类" ? value : "";
  }
  function thumbImg(id, cls) {
    const cached = id && typeof loadedThumbIds !== "undefined" && loadedThumbIds.has(String(id));
    return id
      ? `<img class="${cls}${cached ? " is-cached" : ""}" src="${thumbSrc(id)}" data-thumb-id="${esc(id)}" alt="" loading="lazy" referrerpolicy="no-referrer" onload="${thumbnailLoadClass}" onerror="this.style.visibility='hidden'" />`
      : `<span class="${cls}"></span>`;
  }

  /* C3/C6：平台标志只用六个原文件；未知平台沿用通用文字回退，不发明新图标。
     尺寸（8.2% / 2.7%）与 contain / opacity 全部由 CSS 控制，JS 不写 inline 尺寸。 */
  const PLATFORM_BADGE_FILES = {
    bilibili: "bilibili.ico", zhihu: "zhihu.ico",
    xiaohongshu: "xiaohongshu.ico", wechat: "wechat.png",
    douyin: "douyin.ico", youtube: "youtube.ico",
  };
  function platformBadgeHtml(platform) {
    const file = PLATFORM_BADGE_FILES[String(platform || "").toLowerCase()];
    if (file) {
      return `<img class="platform-badge" src="/ui/platform-icons/${file}" alt="" referrerpolicy="no-referrer" />`;
    }
    const label = platformLabel(platform || "web");
    // 1-11/2-06：未知平台（含 local）沿用通用回退，改紧凑单字 + nowrap，不竖排、不发明新图标。
    const glyph = Array.from(label)[0] || "源";
    return `<span class="platform-badge platform-badge--generic" role="img" title="${esc(label)}来源" aria-label="${esc(label)}来源">${esc(glyph)}</span>`;
  }
  /* 1-10/2-05：无 thumbnail_url 的记录（本地识别导入）生成中性程序化占位封面，
     用真实标题排成两行小字 + 中性几何图标，不铺满巨大单字、不抢内容；
     内联 SVG data URI，不含任何其它条目的封面数据、不写入产品数据。
     圆角与平台标志由外层 .cover 提供。 */
  function placeholderThumb(title) {
    const text = String(title || "").replace(/\s+/g, " ").trim();
    if (S.uiTheme === "night") {
      const chars = Array.from(text || "未命名内容").slice(0, 12);
      const lines = [chars.slice(0, 6).join(""), chars.slice(6, 12).join("")].filter(Boolean);
      const label = lines.map((line, i) =>
        `<text x="160" y="${98 + i * 26}" text-anchor="middle" font-family="Microsoft YaHei,PingFang SC,sans-serif" `
        + `font-size="16" font-weight="500" fill="#a2a7b4">${esc(line)}</text>`).join("");
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180">`
        + `<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">`
        + `<stop offset="0" stop-color="#272932"/><stop offset="1" stop-color="#1c1e25"/></linearGradient></defs>`
        + `<rect width="320" height="180" fill="url(#g)"/>`
        + `<g fill="none" stroke="#484d5d" stroke-width="2">`
        + `<rect x="143" y="34" width="34" height="26" rx="4"/>`
        + `<path d="M149 42h22M149 48h16"/></g>`
        + label
        + `<path d="M84 148h152" stroke="#313540" stroke-width="1.5"/></svg>`;
      return `data:image/svg+xml,${encodeURIComponent(svg)}`;
    }
    const chars = Array.from(text).slice(0, 14);
    const lines = [chars.slice(0, 7).join(""), chars.slice(7, 14).join("")].filter(Boolean);
    const label = lines.map((line, i) =>
      `<text x="26" y="${92 + i * 30}" font-family="Microsoft YaHei,PingFang SC,sans-serif" `
      + `font-size="20" font-weight="400" fill="#7c8bab">${esc(line)}</text>`).join("");
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180">`
      + `<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">`
      + `<stop offset="0" stop-color="#f3f6fc"/><stop offset="1" stop-color="#e4ecfa"/></linearGradient></defs>`
      + `<rect width="320" height="180" fill="url(#g)"/>`
      + `<g fill="none" stroke="#c3d2ec" stroke-width="2">`
      + `<rect x="26" y="30" width="34" height="26" rx="4"/>`
      + `<path d="M32 38h22M32 44h16"/></g>`
      + label
      + `<path d="M26 154h268" stroke="#d5e0f2" stroke-width="1.5"/></svg>`;
    return `data:image/svg+xml,${encodeURIComponent(svg)}`;
  }
  /* 知识库卡片与任务缩略图共用一套封面模板；任务页不输出时长胶囊。 */
  function coverHtml(content, withDuration, cornerText) {
    const id = content?.id;
    // 任务页只传 {id, platform}：按 id 从真实 history 记录补齐 thumbnail_url/title/duration（不伪造）。
    const ref = id ? contentOf(S.historyById.get(id) || {}) : {};
    const thumbUrl = content?.thumbnail_url || ref.thumbnail_url || "";
    const title = content?.title || ref.title || "";
    const dur = Math.round(Number(content?.duration_seconds ?? ref.duration_seconds) || 0);
    const ph = placeholderThumb(title);
    const cached = id && typeof loadedThumbIds !== "undefined" && loadedThumbIds.has(String(id));
    const img = thumbUrl
      ? `<img class="cover__img${cached ? " is-cached" : ""}" src="${thumbSrc(id)}" data-thumb-id="${esc(id)}" alt="" loading="lazy" referrerpolicy="no-referrer" data-fallback="${ph}" onload="${thumbnailLoadClass}" onerror="this.onerror=null;this.src=this.dataset.fallback;this.classList.add('is-loaded')" />`
      : `<img class="cover__img is-loaded" src="${ph}" alt="" loading="lazy" referrerpolicy="no-referrer" />`;
    const badge = platformBadgeHtml(content?.platform || ref.platform);
    // 1-12：仅当存在真实时长才输出右下时长胶囊（空/0 不再显示「00:00」）。
    const duration = withDuration && dur > 0 && !isTextLikeContent({ kind: content?.kind ?? ref.kind })
      ? `<span class="duration-badge">${fmtDuration(dur)}</span>` : "";
    // 11-18 R1：只有父集合行传 cornerText；其余封面输出与改动前逐字一致。
    const corner = cornerText ? `<span class="cover__corner">${esc(cornerText)}</span>` : "";
    return `<span class="cover">${img}${badge}${duration}${corner}</span>`;
  }
  /* C8：把接口里持久化的 ISO 时间格式化为「YYYY-MM-DD HH:mm」，绝不 new Date()/硬编码。 */
  function fmtDateTime(value) {
    if (!value) return "";
    const m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})/.exec(String(value));
    return m ? `${m[1]} ${m[2]}:${m[3]}` : "";
  }

  /* ------------------------- 数据加载 ------------------------- */
  async function loadArchivedHistory() {
    const pageSize = 2000;
    const entries = [];
    for (let offset = 0; ; offset += pageSize) {
      const page = await api(`/history?archived_only=true&limit=${pageSize}&offset=${offset}&compact=true`);
      entries.push(...page);
      if (page.length < pageSize) return entries;
    }
  }
  async function loadBase() {
    const jobs = [
      ["history", loadArchivedHistory()], ["jobs", api("/jobs?compact=true")], ["queue", api("/queue")],
      ["tags", api("/tags")], ["catalog", api("/ask/catalog")],
      ["sessions", api("/ask/sessions")], ["settings", api("/settings")],
      ["connections", api("/platform-connections")],
    ];
    const result = await Promise.allSettled(jobs.map(([, promise]) => promise));
    result.forEach((item, index) => {
      const key = jobs[index][0];
      if (key === "history") S.historyLoadFailed = item.status !== "fulfilled";
      if (item.status === "fulfilled") {
        if (key === "connections") S.connections = item.value.connections || [];
        else if (key === "catalog") S.topics = item.value.topics || [];
        else S[key] = item.value;
      } else {
        console.warn(`[loadBase] ${key}`, item.reason);
      }
    });
    S.tags = Array.isArray(S.tags) ? S.tags : [];
    S.topics = Array.isArray(S.topics) ? S.topics : [];
    S.sessions = Array.isArray(S.sessions) ? S.sessions : [];
    replaceHistory(S.history);
    S.jobs = Array.isArray(S.jobs) ? S.jobs : [];
    S.queue = S.queue && typeof S.queue === "object" ? S.queue : null;
  }
  async function refresh(key, options = {}) {
    const map = {
      jobs: "/jobs?limit=2000&compact=true", queue: "/queue", tags: "/tags",
      catalog: "/ask/catalog", sessions: "/ask/sessions", settings: "/settings",
      trash: "/trash",
      connections: "/platform-connections",
    };
    if (key !== "history" && !map[key]) return;
    try {
      const value = key === "history" ? await loadArchivedHistory() : await api(map[key]);
      if (key === "history") {
        S.historyLoadFailed = false;
        replaceHistory(value);
      } else if (key === "catalog") {
        S.topics = value.topics || [];
      } else if (key === "settings") {
        const previousSummaryIdentity = summaryValidationIdentity("", "", "");
        S.settings = value;
        if (previousSummaryIdentity !== summaryValidationIdentity("", "", "")) {
          S.summaryValidation = null;
        }
        syncSetupGuide();
      }
      else if (key === "connections") {
        S.connections = value.connections || [];
        syncSetupGuide();
      }
      else S[key] = value;
      if (key === "jobs" && S.route === "content") renderResummarizeStatus();
      return true;
    } catch (error) {
      if (key === "history") S.historyLoadFailed = true;
      if (!options.quiet) toast(`刷新失败：${error.message}`);
    }
    return false;
  }
  /* 任务变更后合并 jobs + queue 刷新；只有可见数据变化才重绘列表。 */
  async function syncJobsAfterMutation(options = {}) {
    if (jobsSyncPromise) {
      jobsSyncDirty = true;
      const refreshed = await jobsSyncPromise;
      if (refreshed && options.feedback) toast("任务列表已刷新");
      return refreshed;
    }
    S.jobsRefreshing = true;
    syncJobsMutatingButtonsDisabled();
    jobsSyncPromise = (async () => {
      let allRefreshed = true;
      do {
        jobsSyncDirty = false;
        const before = jobsSignature();
        const [jobsRefreshed, queueRefreshed] = await Promise.all([
          refresh("jobs", { quiet: true }), refresh("queue", { quiet: true }),
        ]);
        allRefreshed = jobsRefreshed && queueRefreshed && allRefreshed;
        if (S.route === "tasks") {
          if (jobsSignature() !== before) renderJobs({ keepOrder: true });
          else syncJobsMutatingButtonsDisabled();
        }
      } while (jobsSyncDirty);
      return allRefreshed;
    })();
    try {
      const refreshed = await jobsSyncPromise;
      if (!refreshed && !options.quiet) toast("任务列表刷新失败，保留现有数据");
      if (refreshed && options.feedback) toast("任务列表已刷新");
      return refreshed;
    } finally {
      jobsSyncPromise = null;
      S.jobsRefreshing = false;
      syncJobsMutatingButtonsDisabled();
      if (S.route === "tasks") renderJobsToolbar();
    }
  }
  async function syncLibraryData(options = {}) {
    if (librarySyncPromise) return librarySyncPromise;
    S.libraryRefreshing = true;
    renderLibraryToolbar();
    librarySyncPromise = Promise.all([
      refresh("history", { quiet: true }), refresh("tags", { quiet: true }),
      refresh("catalog", { quiet: true }),
    ]).then((results) => results.every(Boolean));
    try {
      const refreshed = await librarySyncPromise;
      if (S.route === "library") renderLibrary();
      if (!refreshed && !options.quiet) toast("知识库刷新失败，保留现有数据");
      if (refreshed && options.feedback) toast("知识库已刷新");
      return refreshed;
    } finally {
      librarySyncPromise = null;
      S.libraryRefreshing = false;
      if (S.route === "library") renderLibraryToolbar();
    }
  }

  /* ------------------------- 路由 ------------------------- */
  function go(route, options = {}) {
    if (!["intake", "tasks", "library", "ask", "settings", "content", "trash"].includes(route)) return;
    if (S.route === "settings" && route !== "settings" && settingsFormIsDirty()) {
      return requestSettingsDiscard(() => {
        if (S.settingsSection === "model") resetModelDrafts();
        S.settingsFormSnapshot = currentSettingsFormSnapshot();
        go(route, options);
      });
    }
    if (S.route === "settings" && route !== "settings" && S.settingsSection === "model") resetModelDrafts();
    if (route === "settings" && S.route !== "settings") S.settingsReturnRoute = S.route;
    if (route !== "settings") S.setupGuideOrigin = false;
    if (route !== "content") S.previous = route;
    S.route = route;
    diagnosticPage = route;
    $$(".rail__item").forEach((button) => {
      const current = button.dataset.route === route ||
        ((route === "content" || route === "trash") && button.dataset.route === "library");
      button.classList.toggle("is-current", current);
      if (current) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    $$(".screen").forEach((screen) => { screen.hidden = screen.dataset.screen !== route; });
    closeSheet(); closePopmenu(); closeRestyle();
    if (route === "intake") syncSetupGuide();
    if (route === "library") {
      renderLibrary();
      void syncLibraryData();
    }
    if (route === "tasks") { renderJobs(); void syncJobsAfterMutation(); }
    else stopJobsWatch();
    if (route === "ask") {
      renderAsk();
      if (S.sessionId) void loadAskSession(S.sessionId);
    }
    if (route === "trash") renderTrash();
    if (route === "settings") {
      renderSettingsPane();
    }
    window.scrollTo({ top: 0, behavior: "instant" });
    if (route === "content" && options.contentId) return openContent(options.contentId);
    if (route === "content" && !S.contentId && S.history.length) openContent(idOf(S.history[0]));
  }

  /* ------------------------- 图六：Tooltip ------------------------- */
  let longPressTimer = null;
  function showTip(target) {
    const tip = $("#tip");
    const text = target.dataset.tip || target.getAttribute("aria-label");
    if (!text) return;
    tip.textContent = text;
    tip.hidden = false;
    const rect = target.getBoundingClientRect();
    const width = tip.getBoundingClientRect().width;
    const left = Math.min(rect.right + 10, window.innerWidth - width - 8);
    tip.style.left = `${Math.max(8, left)}px`;
    tip.style.top = `${rect.top + rect.height / 2 - tip.getBoundingClientRect().height / 2}px`;
  }
  function hideTip() { $("#tip").hidden = true; }
  function initTooltip() {
    document.addEventListener("pointerover", (event) => {
      const target = event.target.closest?.("[data-tip]");
      if (target) showTip(target);
    });
    document.addEventListener("pointerout", (event) => {
      if (event.target.closest?.("[data-tip]")) hideTip();
    });
    document.addEventListener("focusin", (event) => {
      const target = event.target.closest?.("[data-tip]");
      if (target) showTip(target);
    });
    document.addEventListener("focusout", hideTip);
    document.addEventListener("touchstart", (event) => {
      const target = event.target.closest?.("[data-tip]");
      if (!target) return;
      clearTimeout(longPressTimer);
      longPressTimer = setTimeout(() => showTip(target), 450);
    }, { passive: true });
    ["touchend", "touchcancel", "touchmove"].forEach((name) =>
      document.addEventListener(name, () => { clearTimeout(longPressTimer); setTimeout(hideTip, 900); }, { passive: true }));
    window.addEventListener("scroll", hideTip, { passive: true });
  }

  /* ------------------------- 图一：内容接入 ------------------------- */
  function intakeRows() {
    return $("#intake-links").value.split(/\r?\n/).map((v) => v.trim()).filter(Boolean);
  }
  function renderIntakeCount() {
    const count = intakeRows().length;
    $("#intake-count").textContent = `识别${count}条`;
  }
  function isVideoFile(file) {
    return Boolean(file?.type?.startsWith("video/"))
      || /\.(mp4|mkv|mov|avi|webm|m4v|flv|ts|mpeg|mpg)$/i.test(file?.name || "");
  }
  function renderIntakeControls() {
    const query = $('[data-act="intake-query"]');
    const submit = $('[data-act="intake-submit"]');
    const clear = $('[data-act="intake-clear"]');
    if (query) {
      query.disabled = S.intakeTab !== "link" || S.intakeQuerying || S.intakeSubmitting || S.intakeConfirming;
      query.textContent = S.intakeQuerying && !S.intakeSubmitting ? "查询中…" : "查询";
    }
    if (submit) {
      submit.disabled = S.intakeQuerying || S.intakeSubmitting || S.intakeConfirming
        || (S.intakeTab === "local" && S.localUploading);
      submit.textContent = S.localUploading
        ? `上传中 ${S.localUploadIndex}/${S.localUploadTotal}…`
        : S.intakeSubmitting ? (S.intakePhase === "query" ? "正在查询…" : "提交中…")
          : S.intakeConfirming ? "确认中…" : "提交";
    }
    if (clear) clear.disabled = S.intakeQuerying || S.intakeSubmitting || S.intakeConfirming;
    const localFile = $("#intake-file");
    if (localFile) localFile.disabled = S.localUploading || S.intakeConfirming;
  }
  async function withButtonBusy(key, button, pendingLabel, operation) {
    if (S.uiActionBusy.has(key)) return;
    S.uiActionBusy.add(key);
    const idleLabel = button?.textContent;
    const wasDisabled = Boolean(button?.disabled);
    if (button) {
      button.disabled = true;
      button.textContent = pendingLabel;
    }
    try {
      return await operation();
    } finally {
      S.uiActionBusy.delete(key);
      if (button && button.isConnected !== false) {
        button.disabled = wasDisabled;
        button.textContent = idleLabel;
      }
    }
  }
  async function withContentDeleteBusy(contentIds, button, pendingLabel, operation) {
    const keys = [...new Set(contentIds)].map((id) => `content-delete:${id}`);
    if (!keys.length || keys.some((key) => S.uiActionBusy.has(key))) return;
    keys.forEach((key) => S.uiActionBusy.add(key));
    const idleLabel = button?.textContent;
    const idleAriaLabel = button?.getAttribute?.("aria-label");
    const wasDisabled = Boolean(button?.disabled);
    if (button) {
      button.disabled = true;
      if (pendingLabel === null) button.setAttribute?.("aria-label", "删除中…");
      else button.textContent = pendingLabel;
    }
    try {
      return await operation();
    } finally {
      keys.forEach((key) => S.uiActionBusy.delete(key));
      if (button && button.isConnected !== false) {
        button.disabled = wasDisabled;
        if (pendingLabel === null) button.setAttribute?.("aria-label", idleAriaLabel || "删除");
        else button.textContent = idleLabel;
      }
    }
  }
  function intakeSnapshot(urls) { return urls.join("\n"); }
  function renderLocalFileList() {
    const input = $("#intake-file");
    const list = $("#intake-local-files");
    if (!input || !list) return;
    const files = Array.from(input.files || []);
    list.hidden = files.length === 0;
    list.innerHTML = files.map((file) =>
      `<span class="intake-local-files__item" title="${esc(file.name)}">${esc(file.name)}</span>`).join("");
  }
  function intakeIsCurrent(seq, snapshot) {
    return seq === S.intakeSeq && intakeSnapshot(intakeRows()) === snapshot;
  }
  function renderIntakePreview(state, items = [], message = "", options = {}) {
    const box = $("#intake-preview");
    box.hidden = !state;
    if (!state) { box.innerHTML = ""; return; }
    const stateText = state === "pending" ? "正在识别链接…" : state === "failed" ? (message || "识别失败") : "";
    box.innerHTML = `${stateText ? `<div class="intake-preview__state">${esc(stateText)}</div>` : ""}${items.map((item) => {
      const status = item.status || (item.duplicate ? "duplicate" : "ready");
      const title = item.title || item.input_url || item.source_url || "链接";
      const meta = [item.author, item.platform ? platformLabel(item.platform) : "", item.page_number ? `P${item.page_number}` : ""]
        .filter(Boolean).join(" · ");
      const statusText = options.submitting && ["ready", "duplicate"].includes(status) ? "提交中"
        : status === "submitting" ? "提交中"
          : status === "pending" ? "识别中" : status === "duplicate" ? "已存在"
          : status === "failed" || status === "timed_out" ? (item.reason || "识别失败") : "可提交";
      const placeholder = placeholderThumb(title);
      const cover = item.thumbnail_url
        ? `<img src="${esc(item.thumbnail_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" data-fallback="${esc(placeholder)}" onerror="this.onerror=null;this.src=this.dataset.fallback">`
        : `<img class="intake-preview__thumb" src="${esc(placeholder)}" alt="">`;
      return `<article class="intake-preview__item">${cover}<span class="intake-preview__body"><strong class="intake-preview__title" title="${esc(title)}">${esc(title)}</strong><span class="intake-preview__meta">${esc(meta || item.source_url || item.input_url || "")}</span></span><span class="intake-preview__status${status === "duplicate" ? " intake-preview__status--duplicate" : ""}">${esc(statusText)}</span></article>`;
    }).join("")}${message && state === "ready" ? `<div class="intake-preview__error">${esc(message)}</div>` : ""}`;
  }
  function invalidateIntakePreview() {
    S.xhsIntakePreRead = null;
    S.intakeSeq += 1;
    S.intakeQuery = null;
    S.intakePreviewSnapshot = null;
    S.intakePreviewItems = [];
    renderIntakePreview(null);
  }
  function previewItemsFromQuery(items) {
    return (items || []).map((item) => {
      let pageNumber = item.page_number;
      if (!pageNumber) {
        try {
          const parsed = new URL(item.source_url || item.input_url, window.location.origin);
          const value = Number(parsed.searchParams.get("p"));
          if (value > 0) pageNumber = value;
        } catch (_) { /* use available metadata */ }
      }
      return { ...item, page_number: pageNumber, title: item.title || item.input_url || item.source_url };
    });
  }
  function isHttpUrl(value) {
    try {
      const parsed = new URL(value);
      return (parsed.protocol === "http:" || parsed.protocol === "https:") && Boolean(parsed.hostname);
    } catch {
      return false;
    }
  }
  async function intakeQuery({ fromSubmit = false } = {}) {
    if (S.intakeQuerying || (S.intakeSubmitting && !fromSubmit)) return false;
    const urls = intakeRows();
    if (!urls.length) return toast("请先粘贴链接");
    S.intakeQuerying = true;
    renderIntakeControls();
    clearTimeout(intakeProbeTimer);
    intakeProbeTimer = null;
    const snapshot = intakeSnapshot(urls);
    const seq = ++S.intakeSeq;
    S.intakeQuery = null;
    S.intakePreviewSnapshot = null;
    S.intakePreviewItems = [];
    renderIntakePreview("pending");
    try {
      const results = await Promise.all(urls.map(async (url) => {
        if (!isHttpUrl(url)) {
          return { url, error: "请输入完整的 http 或 https 链接" };
        }
        if (isXhsIntakeLink(url)) {
          return { url, probe: { preview_status: "ready", items: [{ input_url: url, platform: "xiaohongshu" }] } };
        }
        try { return { url, probe: await post("/imports/probe", { url }) }; }
        catch (error) { return { url, error: error.message }; }
      }));
      if (!intakeIsCurrent(seq, snapshot)) return false;
      const items = results.flatMap(({ url, probe, error }) => {
        if (error || !probe || probe.preview_status !== "ready" || !probe.items?.length) {
          return [{ input_url: url, status: "failed", reason: error || probe?.preview_error || probe?.material_hint || "无法读取链接信息" }];
        }
        return probe.items.map((item) => ({ ...item, status: item.duplicate ? "duplicate" : "ready" }));
      });
      S.intakePreviewItems = items;
      S.intakePreviewSnapshot = snapshot;
      if (snapshot !== lastDuplicatePreviewSnapshot && items.some((item) => item.status === "duplicate")) {
        lastDuplicatePreviewSnapshot = snapshot;
        trackUsage({ duplicate_preview_hit_count: 1 });
      }
      const failed = items.filter((item) => !["ready", "duplicate"].includes(item.status));
      renderIntakePreview(failed.length === items.length ? "failed" : "ready", items,
        failed.length ? `有 ${failed.length} 条链接未能预览` : "");
      return failed.length === 0;
    } finally {
      S.intakeQuerying = false;
      renderIntakeControls();
    }
  }
  function lockIntake(locked) {
    $("#intake-links").disabled = locked;
    renderIntakeControls();
  }
  function summaryConfig() {
    return {
      summary_style: $("#import-settings-style").value,
      strength: $("#import-settings-strength").value,
      extra_instruction: $("#import-settings-extra-instruction").value.slice(0, 2000),
      vision_enabled: !$("#import-settings-vision-row").hidden
        && $("#import-settings-vision-enabled").checked === true,
    };
  }
  function requestImportSettings({ showVision = false } = {}) {
    if (S.importSettingsResolve) return Promise.resolve(null);
    const visionRow = $("#import-settings-vision-row");
    visionRow.hidden = !showVision;
    $("#import-settings-vision-enabled").checked = false;
    $("#import-settings-dialog").hidden = false;
    $("[data-act='import-settings-cancel']", $("#import-settings-dialog")).focus();
    return new Promise((resolve) => { S.importSettingsResolve = resolve; });
  }
  function finishImportSettings(confirmed) {
    const resolve = S.importSettingsResolve;
    if (!resolve) return;
    const settings = confirmed ? Object.freeze({ ...summaryConfig() }) : null;
    S.importSettingsResolve = null;
    $("#import-settings-dialog").hidden = true;
    resolve(settings);
  }
  function localFilesSnapshot(files) {
    return JSON.stringify(Array.from(files || [], (file) => [
      file.name, file.size, file.lastModified, file.type,
    ]));
  }
  /* R8：界面选项直接用后端合法枚举，导入与重新总结共用同一组值。 */
  async function intakeSubmit() {
    if (S.intakeTab === "local") return submitLocalFiles();
    const urls = intakeRows();
    if (S.intakeSubmitting || S.intakeConfirming) return;
    if (!urls.length) return toast("请先粘贴链接");
    const inputSnapshot = JSON.stringify(urls);
    S.intakeConfirming = true;
    renderIntakeControls();
    let settings;
    let xhsNotes;
    try {
      const probeSnapshot = intakeSnapshot(urls);
      while (S.intakeQuerying) await new Promise((resolve) => setTimeout(resolve, 50));
      if (JSON.stringify(intakeRows()) !== inputSnapshot) return toast("链接已更改，请重新确认");
      if (S.intakePreviewSnapshot !== probeSnapshot) await intakeQuery();
      const xhsUrls = urls.filter(isXhsIntakeLink);
      if (xhsUrls.length) xhsNotes = await readXhsIntakeNotes(xhsUrls, inputSnapshot);
      if (JSON.stringify(intakeRows()) !== inputSnapshot) return toast("链接已更改，请重新确认");
      if (xhsNotes && urls.every(isXhsIntakeLink) && [...xhsNotes.values()].every((entry) => entry.error)) {
        return toast(xhsNotes.values().next().value.error.message);
      }
      settings = await requestImportSettings({ showVision: linksMayContainVideo(urls, xhsNotes) });
    } catch (error) {
      return toast(error.message);
    } finally {
      S.intakeConfirming = false;
      renderIntakeControls();
    }
    if (!settings) return;
    if (JSON.stringify(intakeRows()) !== inputSnapshot) return toast("链接已更改，请重新确认");
    return submitIntakeLinks(urls, settings, xhsNotes);
  }
  async function submitIntakeLinks(urls, settings, xhsNotes) {
    const xhsUrls = urls.filter(isXhsIntakeLink);
    let xhsFailure = null;
    if (xhsUrls.length) {
      try { startXhsLinkImport(xhsUrls, { settings, notes: xhsNotes }); }
      catch (error) { xhsFailure = error; }
      urls = urls.filter((url) => !isXhsIntakeLink(url));
      if (xhsFailure && !urls.length) return toast(xhsFailure.message);
      $("#intake-links").value = urls.join("\n");
      invalidateIntakePreview();
      renderIntakeCount();
      if (!urls.length) return;
    }
    const snapshot = intakeSnapshot(urls);
    S.intakeSubmitting = true;
    S.intakePhase = "query";
    renderIntakeControls();
    try {
      if (S.intakePreviewSnapshot !== snapshot || !S.intakePreviewItems.length
        || !S.intakePreviewItems.every((item) => ["ready", "duplicate"].includes(item.status))) {
        const previewReady = await intakeQuery({ fromSubmit: true });
        if (!previewReady) return;
      }
      if (S.intakePreviewSnapshot !== snapshot
        || !S.intakePreviewItems.every((item) => ["ready", "duplicate"].includes(item.status))) {
        return toast("请先检查无法识别的链接");
      }
      const submitSeq = S.intakeSeq;
      S.intakePhase = "query";
      renderIntakeControls();
      const query = await post("/imports/query", { urls });
      S.intakeQuery = query;
      let result = query;
      while (result.status === "processing") {
        if (!intakeIsCurrent(submitSeq, snapshot)) {
          await post(`/imports/query/${query.query_id}/cancel`, {}).catch(() => {});
          return toast("链接内容已更改，已取消提交");
        }
        await new Promise((resolve) => setTimeout(resolve, 350));
        result = await api(`/imports/query/${query.query_id}`);
        S.intakeQuery = result;
        if (intakeIsCurrent(submitSeq, snapshot)) {
          S.intakePreviewItems = previewItemsFromQuery(result.items);
          renderIntakePreview("ready", S.intakePreviewItems);
        }
      }
      if (!intakeIsCurrent(submitSeq, snapshot)) return toast("链接内容已更改，已取消提交");
      const items = result.items || [];
      const itemIds = items
        .filter((item) => item.selectable !== false && ["ready", "duplicate"].includes(item.status))
        .map((item) => item.item_id);
      if (!itemIds.length || itemIds.length !== items.length) {
        S.intakePreviewItems = previewItemsFromQuery(items);
        renderIntakePreview("failed", S.intakePreviewItems, "部分链接未能读取，请修正后重试");
        if (!S.settings?.summary_configured && items.some((item) => item.status === "failed")) {
          requestConfirmation("尚未配置总结模型", "前往设置", async () => {
            S.settingsSection = "model";
            go("settings");
          });
        }
        return toast("部分链接未能读取，请修正后重试");
      }
      S.intakePhase = "submit";
      renderIntakeControls();
      renderIntakePreview("ready", S.intakePreviewItems, "", { submitting: true });
      lockIntake(true);
      const confirmation = await post("/imports/query/confirm", {
        query_id: query.query_id,
        item_ids: itemIds,
        duplicate_action: "reuse",
        ...settings,
      });
      if (!intakeIsCurrent(submitSeq, snapshot)) return toast("链接内容已更改，提交结果未应用到当前输入");
      const accepted = confirmation.accepted || [];
      const skipped = confirmation.skipped || [];
      const failed = confirmation.failed || [];
      const createdItems = accepted.filter((item) => !item.reused);
      const reusedCount = skipped.length + accepted.filter((item) => item.reused).length;
      const cfg = settings;
      const submitCounters = {
        [urls.length === 1 ? "intake_single_link_submit" : "intake_multi_link_submit"]: 1,
      };
      if (["quick", "standard", "deep"].includes(cfg.strength)) {
        submitCounters[`summary_strength_${cfg.strength}`] = 1;
      }
      if (String(cfg.extra_instruction || "").trim()) submitCounters.extra_instruction_used = 1;
      if (reusedCount > 0) submitCounters.triage_reuse_count = reusedCount;
      trackUsage(submitCounters);
      if (failed.length) {
        const matchedFailures = new Set();
        const resultItems = previewItemsFromQuery(items).map((item) => {
          const failureIndex = failed.findIndex((entry, index) =>
            !matchedFailures.has(index) && [item.input_url, item.source_url].includes(entry.url));
          if (failureIndex < 0) return item;
          matchedFailures.add(failureIndex);
          return { ...item, status: "failed", reason: failed[failureIndex].reason };
        });
        failed.forEach((entry, index) => {
          if (!matchedFailures.has(index)) {
            resultItems.push({ input_url: entry.url, title: entry.url, status: "failed", reason: entry.reason });
          }
        });
        S.intakePreviewItems = resultItems;
        S.intakePreviewSnapshot = null;
        renderIntakePreview("ready", resultItems, "部分提交失败；输入已保留，再次提交将重新查询");
        const jobsRefreshed = createdItems.length ? await refresh("jobs") : true;
        const parts = [`已接受 ${createdItems.length} 项`, `复用 ${reusedCount} 项`, `失败 ${failed.length} 项`];
        if (!jobsRefreshed) parts.push("任务列表刷新失败");
        toast(`${parts.join("，")}；输入已保留，再次提交将重新查询`);
        return;
      }
      if (!createdItems.length) {
        if (reusedCount) {
          $("#intake-links").value = "";
          invalidateIntakePreview();
          renderIntakeCount();
          const firstReusedId = accepted.find((item) => item.reused && item.content_id)?.content_id
            || skipped.find((item) => item.content_id)?.content_id
            || null;
          if (reusedCount === 1 && firstReusedId) {
            S.contentReturn = { route: "library", scrollTop: S.libGridScrollTop };
            S.quickContext = null;
            toast("内容已存在，已打开已有笔记");
            go("content", { contentId: firstReusedId });
            return;
          }
          toast(`已复用 ${reusedCount} 项已有内容，未新建任务`);
          return;
        }
        return toast("没有创建新任务");
      }
      const jobsRefreshed = await refresh("jobs");
      const created = jobsRefreshed
        ? createdItems.filter((item) => S.jobs.some((job) => job.id === item.job?.id))
        : [];
      if (created.length !== createdItems.length) {
        S.intakePreviewSnapshot = null;
        const reason = jobsRefreshed ? "部分任务未出现在任务列表" : "任务列表刷新失败";
        toast(`已接受 ${createdItems.length} 项，复用 ${reusedCount} 项，失败 0 项；${reason}，输入已保留`);
        return;
      }
      $("#intake-links").value = "";
      invalidateIntakePreview();
      renderIntakeCount();
      S.jobFilter = "all";
      $$("[data-job-filter]").forEach((item) => {
        const current = item.dataset.jobFilter === "all";
        item.classList.toggle("is-current", current);
        item.setAttribute("aria-selected", String(current));
      });
      go("tasks");
      toast(`已创建 ${created.length} 项，复用 ${reusedCount} 项，失败 0 项`);
    } catch (error) {
      // R8：提交失败不重置已选风格与强度。
      S.intakePreviewSnapshot = null;
      renderIntakePreview("ready", S.intakePreviewItems, "提交失败；输入已保留，再次提交将重新查询");
      toast(`提交失败：${error.message}；再次提交将重新查询`);
    } finally {
      S.intakeSubmitting = false;
      S.intakePhase = null;
      lockIntake(false);
      renderIntakeControls();
      if (xhsFailure) {
        const input = $("#intake-links");
        const currentUrls = intakeRows();
        if (!currentUrls.length) input.value = xhsUrls.join("\n");
        else if (JSON.stringify(currentUrls) === JSON.stringify(urls)) {
          input.value = [...xhsUrls, ...currentUrls].join("\n");
        }
        invalidateIntakePreview();
        renderIntakeCount();
        toast(xhsFailure.message);
      }
    }
  }
  async function submitLocalFiles() {
    if (S.localUploading || S.intakeConfirming) return;
    const input = $("#intake-file");
    if (!input?.files?.length) return toast("请先选择本地文件");
    const files = Array.from(input.files);
    const snapshot = localFilesSnapshot(files);
    S.intakeConfirming = true;
    renderIntakeControls();
    let settings;
    try {
      settings = await requestImportSettings({ showVision: files.some(isVideoFile) });
    } finally {
      S.intakeConfirming = false;
      renderIntakeControls();
    }
    if (!settings) return;
    if (localFilesSnapshot(input.files) !== snapshot) return toast("文件已更改，请重新确认");
    S.localUploading = true;
    S.localUploadIndex = 0;
    S.localUploadTotal = input.files.length;
    renderIntakeControls();
    try {
      const style = settings.summary_style;
      const strength = settings.strength;
      const extraInstruction = settings.extra_instruction?.trim() || "";
      const visionEnabled = settings.vision_enabled;
      let successCount = 0;
      for (let index = 0; index < files.length; index += 1) {
        const file = files[index];
        S.localUploadIndex = index + 1;
        renderIntakeControls();
        const params = new URLSearchParams({ summary_style: style, strength });
        if (extraInstruction) params.set("extra_instruction", extraInstruction);
        if (visionEnabled) params.set("vision_enabled", "true");
        const res = await fetch(`${API}/imports/local-file?${params.toString()}`, {
          method: "POST",
          headers: { "X-File-Name": encodeURIComponent(file.name) },
          body: file,
        });
        if (!res.ok) {
          let msg = "上传失败";
          try {
            const errJson = await res.json();
            const detail = Array.isArray(errJson?.detail)
              ? errJson.detail.map((item) => item?.msg || item?.message || (typeof item === "string" ? item : "")).filter(Boolean).join("；")
              : errJson?.detail;
            msg = detail || errJson?.error || msg;
          } catch (_) {}
          throw new Error(msg);
        }
        successCount++;
      }
      trackUsage({ intake_local_file_submit: 1 });
      $("#intake-local-count").textContent = `识别 ${successCount} 个`;
      input.value = "";
      renderLocalFileList();
      await refresh("jobs");
      return toast(`成功提交 ${successCount} 个文件`);
    } catch (error) { return toast(`识别失败：${error.message}`); }
    finally {
      S.localUploading = false;
      S.localUploadIndex = 0;
      S.localUploadTotal = 0;
      renderIntakeControls();
    }
  }

  const accountImportTitles = { favorite: "B站收藏", watchlater: "B站稍后再看", xiaohongshu: "小红书收藏" };
  const accountImportItemLabels = {
    pending: "待导入", importing: "导入中", queued: "已入队", existing: "已存在",
    failed: "失败", inaccessible: "不可访问", not_submitted: "未导入", unknown: "结果待核对",
  };
  const accountScanPath = (source) => `/imports/bilibili/${source}-scans`;
  function accountImportCandidateKey(state, item) {
    if (state?.source === "xiaohongshu") {
      return String(xhsNoteId(item?.url) || item?.id || item?.candidate_id || item?.url || "").replace(/^note:/, "");
    }
    return String(item?.candidate_id || item?.id || item?.url || "");
  }
  function snapshotAccountImportItems(state, candidates) {
    return candidates.map((sourceItem) => ({
      ...sourceItem,
      key: accountImportCandidateKey(state, sourceItem),
      candidateId: sourceItem.candidate_id || sourceItem.id || sourceItem.url,
      title: sourceItem.title || "未命名内容",
      url: sourceItem.url || "",
      originalDuplicateStatus: sourceItem.duplicate_status || "new",
      status: "pending",
      reason: "",
      sourceItem,
    }));
  }
  function visibleAccountImportCandidates(state) {
    const candidates = state.candidates || [];
    if (state.step !== "candidates") return candidates;
    const type = state.source === "xiaohongshu" ? state.contentType : "";
    if (!type && !state.onlyNew) return candidates;
    return candidates.filter((item) => (!type || item.type === type)
      && (!state.onlyNew || item.duplicate_status === "new"));
  }
  function accountImportCandidateSignature(state) {
    const candidates = visibleAccountImportCandidates(state);
    return JSON.stringify([
      state.step, state.source, Boolean(state.onlyNew), state.contentType || "",
      candidates.map((item) => {
        const id = accountImportCandidateKey(state, item);
        return [
          id, item.selectable !== false, item.duplicate_status || "",
          item.importError?.label || "", item.importError?.stage || "",
          item.importError?.message || "", state.selected.has(id),
          item.title || "", item.thumbnail_url || "", item.page_count || 0,
          item.imported_page_count || 0,
        ];
      }),
    ]);
  }
  function lockAccountImportCandidateRow(state, item) {
    const id = accountImportCandidateKey(state, item);
    item.selectable = false;
    state.selected.delete(id);
    const row = state.candidateNodeById?.get(id);
    if (!row) return;
    row.classList.add("is-disabled");
    const checkbox = row.querySelector("input[type='checkbox']");
    if (checkbox) {
      checkbox.checked = false;
      checkbox.disabled = true;
    }
    const meta = row.querySelector(".account-import__meta");
    if (meta) meta.textContent = item.duplicate_status === "queued" ? "已入队"
      : item.duplicate_status === "processing" ? "导入中" : "已存在";
  }
  function renderAccountImport(scanRenderSignature = null) {
    const state = S.accountImport;
    const modal = $("#account-import-modal");
    modal.hidden = !state;
    if (!state) return;
    $("#account-import-title").textContent = state.title;
    const tools = $("#account-import-tools");
    const body = $("#account-import-body");
    const footer = $("#account-import-count");
    const submit = $("#account-import-submit");
    const taskControl = $("#account-import-task-control");
    const allCandidates = state.candidates || [];
    const streamingScan = state.source !== "xiaohongshu" && state.step === "scanning" && allCandidates.length > 0;
    tools.hidden = (state.step !== "candidates" && !streamingScan) || state.submitting || state.confirming;
    const backToFolders = $("#account-import-back-folders");
    backToFolders.hidden = state.source !== "xiaohongshu" || state.step !== "candidates" || !state.folders.length;
    const candidates = visibleAccountImportCandidates(state);
    const typeFilter = $("[data-import-content-type]");
    typeFilter.hidden = state.source !== "xiaohongshu";
    typeFilter.value = state.contentType || "";
    const filteringByType = !typeFilter.hidden && Boolean(typeFilter.value);
    if (state.step === "folders") {
      body.innerHTML = state.folders.length ? `<div class="account-import__folders">${state.folders.map((folder) => `
        <button class="account-import__folder" type="button" data-act="account-import-folder" data-folder-id="${esc(folder.id)}" data-folder-title="${esc(folder.title)}">
          <span>${esc(folder.title)}</span>${folder.media_count == null ? "" : `<span class="account-import__meta">${Number(folder.media_count) || 0}</span>`}
        </button>`).join("")}</div>` : '<div class="account-import__empty">暂无收藏夹</div>';
    } else if (state.step === "candidates" || (state.step === "scanning" && allCandidates.length)) {
      const itemHtml = (item) => {
        const id = accountImportCandidateKey(state, item);
        const inaccessible = item.importError?.label === "不可访问";
        const status = inaccessible ? "不可访问"
          : ({ new: "未导入", summarized: "已导入", processing: "导入中", queued: "已入队", existing: "已存在", failed: "失败", unknown: "结果待核对" })[item.duplicate_status] || "待核对";
        const count = item.page_count > 1 ? `<span class="account-import__meta">${Number(item.imported_page_count) || 0}/${item.page_count} P</span>` : "";
        const importError = item.importError && !inaccessible
          ? `<span class="account-import__error" title="${esc(item.importError.message)}">${esc(item.importError.label || item.importError.stage)}</span>`
          : "";
        return `<label class="account-import__item ${item.selectable === false ? "is-disabled" : ""}" data-candidate-id="${esc(id)}">
          <input type="checkbox" data-import-pick="${esc(id)}" ${state.selected.has(id) ? "checked" : ""} ${item.selectable === false || state.submitting || state.confirming ? "disabled" : ""} />
          ${item.thumbnail_url ? `<img src="${esc(item.thumbnail_url)}" alt="" referrerpolicy="no-referrer" />` : '<span class="account-import__thumb"></span>'}
          <span class="account-import__item-title">${esc(item.title || "未命名内容")}</span><span class="account-import__meta" ${inaccessible ? `title="${esc(item.importError.message)}"` : ""}>${status}</span>${count}${importError}
        </label>`;
      };
      if (state.step === "scanning") {
        // 读取中只追加新条目：每秒整体重绘会把用户正在看的滚动位置清掉。
        let list = body.querySelector(".account-import__list");
        if (!list) {
          body.innerHTML = '<div class="account-import__list"></div>';
          list = body.querySelector(".account-import__list");
        }
        const statusLabelMap = { new: "未导入", summarized: "已导入", processing: "处理中", queued: "已入队", existing: "已存在", failed: "失败", unknown: "结果待核对" };
        const candidateById = new Map(allCandidates.map((item) => [accountImportCandidateKey(state, item), item]));
        const visibleIds = new Set(candidates.map((item) => accountImportCandidateKey(state, item)));
        const renderedIds = new Set();
        Array.from(list.children).forEach((node) => {
          const cid = node.dataset.candidateId;
          renderedIds.add(cid);
          node.hidden = !visibleIds.has(cid);
          const item = candidateById.get(cid);
          if (item) {
            node.classList.toggle("is-disabled", item.selectable === false);
            const cb = node.querySelector("input[type='checkbox']");
            if (cb) {
              cb.checked = state.selected.has(cid);
              cb.disabled = item.selectable === false || Boolean(state.submitting || state.confirming);
            }
            const meta = node.querySelector(".account-import__meta");
            const inaccessible = item.importError?.label === "不可访问";
            if (meta) {
              meta.textContent = inaccessible ? "不可访问" : statusLabelMap[item.duplicate_status] || "待核对";
              meta.title = inaccessible ? item.importError.message : "";
            }
            const title = node.querySelector(".account-import__item-title");
            if (title) title.textContent = item.title || "未命名内容";
            const error = node.querySelector(".account-import__error");
            if (item.importError && !inaccessible) {
              const errorHtml = `<span class="account-import__error" title="${esc(item.importError.message)}">${esc(item.importError.label || item.importError.stage)}</span>`;
              if (error) {
                error.title = item.importError.message || "";
                error.textContent = item.importError.label || item.importError.stage || "";
              } else node.insertAdjacentHTML("beforeend", errorHtml);
            } else if (error) error.remove();
          }
        });
        const added = candidates.filter((item) => !renderedIds.has(accountImportCandidateKey(state, item)));
        if (added.length) list.insertAdjacentHTML("beforeend", added.map(itemHtml).join(""));
      } else {
        body.innerHTML = candidates.length
          ? `<div class="account-import__list">${candidates.map(itemHtml).join("")}</div>`
          : `<div class="account-import__empty">${filteringByType ? "没有符合筛选条件的内容" : allCandidates.length ? `共 ${allCandidates.length} 条全部已导入` : "暂无内容"}</div>`;
      }
    } else {
      body.innerHTML = `<div class="account-import__empty">${esc(state.message || "正在读取…")}</div>`;
    }
    const candidateList = body.querySelector(".account-import__list");
    state.candidateNodeById = candidateList
      ? new Map(Array.from(candidateList.children).map((node) => [node.dataset.candidateId, node]))
      : new Map();
    const onlyNew = $("[data-import-new-only]");
    if (onlyNew) onlyNew.checked = Boolean(state.onlyNew);
    const pickedVisible = candidates.filter(
      (item) => state.selected.has(accountImportCandidateKey(state, item))).length;
    const countText = filteringByType
      ? `已选 ${pickedVisible} 条 · 显示 ${candidates.length} / 共 ${allCandidates.length} 条`
      : state.onlyNew
      ? `已选 ${pickedVisible} 条 · 未导入 ${candidates.length} / 共 ${allCandidates.length} 条`
      : `已选 ${pickedVisible} 条 · 共 ${allCandidates.length} 条`;
    const activeBatch = S.accountImportBatches.get(state.source);
    const task = state.source === "xiaohongshu" && activeBatch?.state === state
      ? activeBatch : state.xhsScanTask;
    const taskPhase = task?.phase || "";
    const hasIntervention = Boolean(task?.items && ["needs_verification", "needs_login", "platform_limit", "consecutive_failures"].includes(taskPhase));
    const canControlTask = state.source === "xiaohongshu"
      && (hasIntervention || ["checking_login", "checking_directory", "waiting_page", "scanning", "pausing", "paused", "importing", "cooling", "partial", "platform_limit", "needs_verification", "needs_login", "session_unconfirmed", "cancelled"].includes(taskPhase))
      && !(task?.items && ["partial", "completed"].includes(taskPhase));
    taskControl.hidden = !canControlTask;
    taskControl.disabled = taskPhase === "pausing" || taskPhase === "cancelled" || Boolean(task?.sessionCheckPending);
    taskControl.textContent = hasIntervention ? "处理提醒" : taskPhase === "pausing" ? "正在暂停"
      : taskPhase === "cancelled" ? "已取消"
      : taskPhase === "paused" ? "继续"
        : ["needs_verification", "needs_login", "session_unconfirmed"].includes(taskPhase) ? "检查登录"
          : ["partial", "platform_limit"].includes(taskPhase) ? "重新扫描" : "暂停";
    taskControl.dataset.act = hasIntervention ? "account-import-intervention-show" : ["needs_verification", "needs_login", "session_unconfirmed"].includes(taskPhase)
      ? "account-import-task-check" : "account-import-task-toggle";
    taskControl.dataset.source = state.source;
    taskControl.dataset.taskId = task?.taskId || "";
    const canBackground = Boolean(state.submitting)
      || (state.source === "xiaohongshu" && state.step === "scanning")
      || (state.source !== "xiaohongshu"
        && S.accountImportBatches.get(state.source)?.state === state
        && S.accountImportBatches.get(state.source).phase === "scanning");
    const hasImportingItems = allCandidates.some((item) => ["processing", "queued"].includes(item.duplicate_status));
    const showBackgroundBtn = canBackground || hasImportingItems;
    const bgBtn = $("#account-import-background");
    if (bgBtn) bgBtn.hidden = !showBackgroundBtn;
    const dismiss = $("#account-import-dismiss");
    dismiss.hidden = canBackground;
    dismiss.textContent = "取消";
    dismiss.dataset.act = "account-import-close";
    if (streamingScan) {
      const scanTotal = Number(state.scanTotal || 0);
      footer.textContent = `已选 ${pickedVisible} 条 · 已扫出 ${allCandidates.length}${scanTotal > 0 ? ` / 共 ${scanTotal} 条` : " 条"}`;
    } else if (state.step === "scanning" && taskPhase !== "pausing" && task?.startedAt) {
      const label = taskPhase === "checking_login" ? "正在检查小红书登录"
        : taskPhase === "waiting_page" ? `正在等待小红书加载下一页 · 已找到 ${task.found || 0} 条`
          : state.message || `已找到 ${allCandidates.length} 条`;
      footer.replaceChildren(document.createTextNode(`${label} · 已用时 `));
      const elapsed = document.createElement("span");
      elapsed.dataset.xhsElapsed = "";
      elapsed.textContent = elapsedLabel(task.startedAt);
      footer.append(elapsed);
    } else {
      footer.textContent = state.step === "candidates"
        ? `${countText}${state.xhsScanPartial ? " · 未读完整" : ""}`
        : state.step === "scanning" && taskPhase === "pausing" ? "正在暂停" : "";
    }
    submit.hidden = state.step !== "candidates" && !streamingScan;
    const retainedBatch = S.accountImportBatches.get(state.source);
    const batchOwnsCandidates = retainedBatch?.state === state && Boolean(retainedBatch.items)
      && retainedBatch.phase !== "completed";
    submit.disabled = pickedVisible === 0 || Boolean(state.submitting || state.confirming) || batchOwnsCandidates || Boolean(state.rescanBatch);
    submit.textContent = state.submitting ? "导入中…" : state.confirming ? "确认中…" : "导入所选";
    modal.classList.toggle("is-busy", Boolean(state.submitting || state.confirming));
    if (state.step === "scanning") {
      state.scanRenderSignature = scanRenderSignature ?? accountImportCandidateSignature(state);
    }
  }
  function syncAccountImportSelectionUi() {
    const state = S.accountImport;
    if (!state) return;
    const body = $("#account-import-body");
    const list = body?.querySelector(".account-import__list");
    if (!list) return renderAccountImport();
    $$("[data-import-pick]", list).forEach((checkbox) => {
      checkbox.checked = state.selected.has(checkbox.dataset.importPick);
    });
    const allCandidates = state.candidates || [];
    const candidates = visibleAccountImportCandidates(state);
    const pickedVisible = candidates.filter(
      (item) => state.selected.has(accountImportCandidateKey(state, item))).length;
    const typeFilter = $("[data-import-content-type]");
    const filteringByType = Boolean(typeFilter && !typeFilter.hidden && typeFilter.value);
    const streamingScan = state.source !== "xiaohongshu" && state.step === "scanning" && allCandidates.length > 0;
    const footer = $("#account-import-count");
    if (footer) {
      if (streamingScan) {
        const scanTotal = Number(state.scanTotal || 0);
        footer.textContent = `已选 ${pickedVisible} 条 · 已扫出 ${allCandidates.length}${scanTotal > 0 ? ` / 共 ${scanTotal} 条` : " 条"}`;
      } else if (state.step === "candidates") {
        const countText = filteringByType
          ? `已选 ${pickedVisible} 条 · 显示 ${candidates.length} / 共 ${allCandidates.length} 条`
          : state.onlyNew
            ? `已选 ${pickedVisible} 条 · 未导入 ${candidates.length} / 共 ${allCandidates.length} 条`
            : `已选 ${pickedVisible} 条 · 共 ${allCandidates.length} 条`;
        footer.textContent = `${countText}${state.xhsScanPartial ? " · 未读完整" : ""}`;
      }
    }
    const submit = $("#account-import-submit");
    if (submit) {
      const retainedBatch = S.accountImportBatches.get(state.source);
      const batchOwnsCandidates = retainedBatch?.state === state && Boolean(retainedBatch.items)
        && retainedBatch.phase !== "completed";
      submit.disabled = pickedVisible === 0 || Boolean(state.submitting || state.confirming) || batchOwnsCandidates || Boolean(state.rescanBatch);
    }
  }
  function updateAccountImportScanProgress(state) {
    if (S.accountImport !== state || state.step !== "scanning") return;
    const allCandidates = state.candidates || [];
    if (!allCandidates.length || state.source === "xiaohongshu") return;
    const visible = visibleAccountImportCandidates(state);
    const picked = visible.filter((item) => state.selected.has(accountImportCandidateKey(state, item))).length;
    const total = Number(state.scanTotal || 0);
    $("#account-import-count").textContent = `已选 ${picked} 条 · 已扫出 ${allCandidates.length}${total > 0 ? ` / 共 ${total} 条` : " 条"}`;
  }
  function closeAccountImport(force = false) {
    const state = S.accountImport;
    const batch = state && (S.accountImportBatches.get(state.source)
      || S.accountImportBatches.get(`${state.source}:import`));
    const active = Boolean(state && (state.submitting || state.step === "scanning"
      || ["scanning", "checking_login", "waiting_page", "importing", "cooling", "pausing"].includes(batch?.phase)));
    if (active && !force) {
      $("#account-import-close-confirm").hidden = false;
      return $("#account-import-close-confirm [data-act='account-import-background']")?.focus();
    }
    $("#account-import-close-confirm").hidden = true;
    if (state?.submitting) {
      S.accountImport = null;
      renderAccountImport();
      return;
    }
    S.accountImport = null;
    renderAccountImport();
    if (state?.scanId && ["queued", "running"].includes(state.scanStatus)) {
      del(`${accountScanPath(state.source)}/${state.scanId}`).catch(() => {});
    }
    if (state && state.source !== "xiaohongshu") {
      const scanBatch = S.accountImportBatches.get(state.source);
      if (scanBatch?.state === state && scanBatch.phase === "scanning") S.accountImportBatches.delete(state.source);
    }
    if (state?.source === "xiaohongshu" && state.shellRequestId && window.chrome?.webview) {
      window.chrome.webview.postMessage({
        platform: "xiaohongshu", action: "cancel_favorites",
        requestId: `account-import-cancel-${++shellRequestSeq}`,
        scanRequestId: state.shellRequestId,
      });
    }
    if (state?.source === "xiaohongshu" && state.xhsScanTask
      && isXhsTaskRegistered(state.xhsScanTask)) {
      state.xhsScanTask.cancelled = true;
      state.xhsScanTask.phase = "cancelled";
      if (state.xhsScanTask.progressTimer) clearInterval(state.xhsScanTask.progressTimer);
      state.xhsScanTask.progressTimer = null;
      S.accountImportBatches.delete(xhsTaskKey(state.xhsScanTask));
      if (state.rescanBatch) {
        state.rescanBatch.rescanInProgress = false;
        state.rescanBatch.rescanTaskId = null;
      }
      renderAccountImportProgress();
    }
    renderAccountImportProgress();
  }
  function backgroundAccountImport() {
    const state = S.accountImport;
    if (!state) return;
    $("#account-import-close-confirm").hidden = true;
    const batch = S.accountImportBatches.get(state.source);
    if (state.source !== "xiaohongshu" && batch?.state === state && batch.phase === "scanning") {
      state.backgrounded = true;
    }
    S.accountImport = null;
    renderAccountImport();
    renderAccountImportProgress();
    if (state.submitting || state.step === "scanning" || batch?.phase === "scanning")
      toast("已转入后台", { duration: 3000 });
  }
  function terminateAccountImport() {
    const state = S.accountImport;
    const batch = state && (S.accountImportBatches.get(state.source)
      || S.accountImportBatches.get(`${state.source}:import`));
    $("#account-import-close-confirm").hidden = true;
    if (!state) return;
    if (state.rescanBatch) {
      cancelXhsRescan(state.rescanBatch);
      S.accountImport = null;
      renderAccountImport();
      renderAccountImportProgress();
      return;
    }
    if (batch?.items && state.source === "xiaohongshu") {
      batch.stopRequested = true;
      if (!batch.processing) {
        batch.phase = "stopped";
        batch.reason = "已结束，未提交条目未导入";
        for (const item of batch.items.slice(batch.nextIndex)) {
          if (["pending", "not_submitted"].includes(item.status)) {
            item.status = "not_submitted";
            item.reason = "已结束，未提交";
            item.sourceItem.duplicate_status = item.originalDuplicateStatus;
          }
        }
      }
      S.accountImport = null;
      renderAccountImport();
      renderAccountImportProgress();
      return;
    }
    if (state.submitting) {
      backgroundAccountImport();
      return toast("提交已发出，无法撤回；仍在后台处理");
    }
    closeAccountImport(true);
  }
  function beginBilibiliScanProgress(state) {
    const batch = {
      source: state.source, state, phase: "scanning", startedAt: Date.now(),
      found: 0, processed: 0, total: 0, created: 0, reused: 0, failures: [],
    };
    S.accountImportBatches.set(state.source, batch);
    renderAccountImportProgress();
    return batch;
  }
  const XHS_SESSION_STATUSES = ["CONNECTED", "NOT_CONNECTED", "EXPIRED", "REAUTH_REQUIRED", "RISK_CONTROLLED", "PARTIAL"];
  function xhsScanTaskKey(state) {
    return state.rescanBatch ? "xiaohongshu:rescan" : "xiaohongshu";
  }
  function xhsTaskKey(task) {
    for (const [key, candidate] of S.accountImportBatches) {
      if (candidate === task) return key;
    }
    return null;
  }
  function isXhsTaskRegistered(task) {
    return xhsTaskKey(task) !== null;
  }
  function findXhsTask(taskId = null) {
    const tasks = [...S.accountImportBatches.values()].filter(
      (batch) => batch.source === "xiaohongshu" || batch.state?.source === "xiaohongshu",
    );
    return taskId ? tasks.find((batch) => batch.taskId === taskId) : tasks.find((batch) => batch.items) || tasks[0];
  }
  function findXhsImportBatch(taskId = null) {
    return [...S.accountImportBatches.values()].find((batch) => batch.items
      && batch.state?.source === "xiaohongshu" && (!taskId || batch.taskId === taskId));
  }
  function xhsOperationId() {
    return newOperationId();
  }
  function traceXhsFavorites(operationId, event, fields = {}) {
    window.chrome?.webview?.postMessage({
      platform: "xiaohongshu", action: "trace_favorites", requestId: operationId, event, ...fields,
    });
  }
  function requestDesktopShell(platform, action, onRequestId, payload = {}, options = {}) {
    const bridge = window.chrome?.webview;
    if (!bridge?.postMessage || !bridge.addEventListener) return Promise.reject(new Error("请在产品桌面壳中打开"));
    const scanningXhs = platform === "xiaohongshu" && action === "scan_favorites";
    const requestId = scanningXhs ? xhsOperationId() : `account-import-${++shellRequestSeq}`;
    const started = performance.now();
    const traceScan = (event, count = 0) => {
      if (scanningXhs) traceXhsFavorites(requestId, event, { count, ms: Math.round(performance.now() - started) });
    };
    const accepted = options.accepted || (scanningXhs
      ? ["CONNECTED", "PARTIAL", "PAUSED", "RISK_CONTROLLED", "NOT_CONNECTED"]
      : ["CONNECTED", "PARTIAL"]);
    const onProgress = options.onProgress || null;
    onRequestId?.(requestId);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        traceScan("scan_timeout");
        bridge.removeEventListener("message", receive);
        if (action === "scan_favorites") {
          bridge.postMessage({
            platform: "xiaohongshu", action: "cancel_favorites",
            requestId: `account-import-timeout-${++shellRequestSeq}`, scanRequestId: requestId,
          });
        }
        const error = new Error(action === "scan_favorites" ? "小红书收藏读取超时" : "小红书操作超时");
        if (platform === "xiaohongshu" && ["read_note", "read_note_link"].includes(action)) {
          error.observation = "bridge_timeout";
        }
        reject(error);
      }, options.timeoutMs || 120000);
      const receive = (event) => {
        const result = event.data;
        if (result?.requestId !== requestId) return;
        if (result.progress) { onProgress?.(result); return; }
        clearTimeout(timer);
        bridge.removeEventListener("message", receive);
        traceScan(result.status === "PARTIAL" ? "scan_partial" : accepted.includes(result.status) ? "scan_complete" : "scan_failed",
          result.candidates?.length || result.albums?.length || 0);
        if (accepted.includes(result.status)) resolve(result);
        else {
          const error = new Error(result.message || "小红书操作失败");
          error.status = result.status;
          error.observation = result.observation || "";
          reject(error);
        }
      };
      bridge.addEventListener("message", receive);
      traceScan("scan_start");
      bridge.postMessage({ platform, action, requestId, ...(scanningXhs ? { runId: requestId } : {}), ...payload, diagnosticOperationId: diagnosticOperation });
    });
  }
  function sendXhsShellCommand(action, payload = {}) {
    const bridge = window.chrome?.webview;
    if (!bridge?.postMessage) return false;
    bridge.postMessage({
      platform: "xiaohongshu", action, requestId: xhsOperationId(), ...payload,
    });
    return true;
  }
  let pendingXhsConnectPromise = null;
  async function connectXiaohongshu() {
    if (pendingXhsConnectPromise) {
      sendXhsShellCommand("set_window_mode", { mode: "full" });
      return pendingXhsConnectPromise;
    }
    const run = (async () => {
      const result = await requestDesktopShell("xiaohongshu", "open_login", null, {}, {
        timeoutMs: 30 * 60 * 1000, accepted: XHS_SESSION_STATUSES,
      });
      const connection = await saveXhsSession(result);
      await refresh("connections");
      trackUsage({ platform_connect_xiaohongshu_count: 1 });
      return connection;
    })();
    pendingXhsConnectPromise = run;
    try {
      return await run;
    } finally {
      if (pendingXhsConnectPromise === run) pendingXhsConnectPromise = null;
    }
  }

  let bilibiliQrAttempt = null;
  function closeBilibiliQrDialog() {
    const attempt = bilibiliQrAttempt;
    bilibiliQrAttempt = null;
    $("#bili-qr-dialog").hidden = true;
    if (attempt?.key) del(`/platform-connections/bilibili/qrcode/${encodeURIComponent(attempt.key)}`).catch(() => {});
  }

  async function openBilibiliQrDialog(onConnected = null) {
    closeBilibiliQrDialog();
    const attempt = { onConnected };
    bilibiliQrAttempt = attempt;
    const endpoint = "/platform-connections/bilibili/qrcode";
    const status = $("#bili-qr-status");
    const box = $("#bili-qr-box");
    const regenerate = $("#bili-qr-regen");
    box.replaceChildren();
    regenerate.hidden = true;
    status.textContent = "正在生成二维码…";
    $("#bili-qr-dialog").hidden = false;
    try {
      const qr = await post(endpoint, {});
      if (bilibiliQrAttempt !== attempt) {
        await del(`${endpoint}/${encodeURIComponent(qr.qrcode_key)}`);
        return;
      }
      attempt.key = qr.qrcode_key;
      const image = document.createElement("img");
      image.alt = "B站登录二维码";
      image.src = `data:image/svg+xml,${encodeURIComponent(qr.qrcode_svg)}`;
      box.append(image);
      status.textContent = "请使用手机 B 站 App 扫码";
      while (bilibiliQrAttempt === attempt) {
        await new Promise((resolve) => setTimeout(resolve, 1800));
        if (bilibiliQrAttempt !== attempt) return;
        const result = await post(`${endpoint}/poll`, { qrcode_key: attempt.key });
        if (bilibiliQrAttempt !== attempt) {
          if (result.status === "CONNECTED") await refresh("connections");
          return;
        }
        status.textContent = result.message;
        if (result.status === "CONNECTED") {
          closeBilibiliQrDialog();
          await refresh("connections");
          if (S.route === "settings") renderSettingsPane();
          toast("B站已连接");
          await attempt.onConnected?.();
          return;
        }
        if (result.status !== "CHECKING") break;
      }
    } catch (error) {
      if (bilibiliQrAttempt !== attempt) return;
      status.textContent = error.message;
    }
    if (bilibiliQrAttempt === attempt) regenerate.hidden = false;
  }

  async function saveXhsSession(result) {
    const status = XHS_SESSION_STATUSES.includes(result.status) && result.status !== "PARTIAL"
      ? result.status : "REAUTH_REQUIRED";
    return post("/platform-connections/xiaohongshu/browser-login", {
      status,
      message: String(result.message || "小红书登录状态暂时无法确认").slice(0, 500),
      browser_profile: result.browser_profile || null,
    });
  }
  async function saveXhsScanSession(result, task) {
    const confirmedStatus = result.status === "CONNECTED"
      || result.status === "NOT_CONNECTED" && result.session_invalidated === true
      || result.status === "EXPIRED" || result.status === "RISK_CONTROLLED"
      || result.status === "REAUTH_REQUIRED" && task.phase === "checking_login";
    if (!confirmedStatus) return;
    S.connections = (S.connections || []).map((connection) => connection.platform === "xiaohongshu"
      ? { ...connection, status: result.status, message: result.message || "" } : connection);
    try {
      await saveXhsSession(result);
      await refresh("connections");
    } catch (error) {
      toast(`小红书连接状态保存失败：${error.message}`);
    }
    if (S.route === "settings") renderSettingsPane();
  }
  async function checkXhsConnection({ refreshConnections = true } = {}) {
    const result = await requestDesktopShell("xiaohongshu", "check_session", null, {}, { accepted: XHS_SESSION_STATUSES });
    const savedConnection = await saveXhsSession(result);
    if (refreshConnections) await refresh("connections");
    else if (savedConnection) {
      S.connections = S.connections.map((connection) =>
        connection.platform === "xiaohongshu" ? savedConnection : connection);
    }
    return result;
  }
  /* 一键检查：B站走 HTTP 探测，小红书走桌面壳会话检查。 */
  async function checkAllConnections() {
    const connections = S.connections.filter(
      (item) => PLATFORM_LABELS[item.platform] && !S.platformConnectionBusy.has(item.platform),
    );
    if (!connections.length) return;
    connections.forEach((connection) => S.platformConnectionBusy.add(connection.platform));
    S.connectionChecks = new Set(connections.map((connection) => connection.platform));
    if (S.route === "settings") renderSettingsPane();
    const parts = await Promise.all(connections.map(async (conn) => {
      const label = conn.display_name || PLATFORM_LABELS[conn.platform];
      try {
        const result = conn.platform === "xiaohongshu"
          ? await checkXhsConnection({ refreshConnections: false })
          : await post(`/platform-connections/${conn.platform}/check`, {});
        if (conn.platform !== "xiaohongshu") {
          S.connections = S.connections.map((connection) =>
            connection.platform === conn.platform ? result : connection);
        }
        const statusLabel = conn.platform !== "xiaohongshu"
          ? result.status === "CONNECTED" ? "已连接" : "未连接"
          : result.status === "CONNECTED" ? "已连接"
            : result.status === "NOT_CONNECTED" ? "未连接"
              : result.status === "EXPIRED" ? "登录已失效"
                : result.status === "REAUTH_REQUIRED" ? "暂无法确认"
                  : result.status === "RISK_CONTROLLED" ? "需要验证" : "暂无法确认";
        return `${label}${statusLabel}`;
      } catch (error) {
        return `${label}检查失败`;
      } finally {
        S.platformConnectionBusy.delete(conn.platform);
        S.connectionChecks.delete(conn.platform);
        if (S.route === "settings") renderSettingsPane();
      }
    }));
    renderSettingsPane();
    toast(parts.length ? parts.join(" · ") : "没有可检查的平台");
  }
  function collectXhsProgress(state, result) {
    if (state.xhsScanTask?.cancelled) return;
    const incoming = Array.isArray(result.candidates) ? result.candidates : [];
    if (incoming.length) state.candidates = mergeXhsCandidates(state.candidates, incoming);
    const task = state.xhsScanTask;
    if (task && task.phase !== "pausing") {
      task.phase = "scanning";
      task.found = state.candidates.length;
      task.runId = state.shellRequestId || task.runId;
      S.accountImportBatches.set(xhsScanTaskKey(state), task);
    }
    state.message = `正在扫描收藏 · 已找到 ${state.candidates.length} 条`;
    if (!incoming.length && !task) return;
    renderAccountImport();
    renderAccountImportProgress();
  }
  function xhsNoteId(value) {
    const match = /\/(?:explore|discovery\/item|user\/profile\/[^/?#]+)\/([^/?#]+)/i.exec(String(value || ""));
    return match?.[1] || "";
  }
  function mergeXhsCandidates(current, incoming) {
    const merged = [...(current || [])];
    const indices = new Map();
    const keyOf = (item) => String(xhsNoteId(item.url) || item.id || item.candidate_id || item.url || "").replace(/^note:/, "");
    merged.forEach((item, index) => { const key = keyOf(item); if (key) indices.set(key, index); });
    for (const item of incoming || []) {
      const key = keyOf(item);
      if (!key) continue;
      const index = indices.get(key);
      if (index == null) {
        indices.set(key, merged.length);
        merged.push(item);
      } else {
        merged[index] = { ...merged[index], ...item };
      }
    }
    return merged;
  }
  function isXhsIntakeLink(value) {
    try {
      const url = new URL(value);
      return url.protocol === "https:" && ["xiaohongshu.com", "www.xiaohongshu.com", "xhslink.com", "www.xhslink.com"].includes(url.hostname);
    } catch {
      return false;
    }
  }
  function linksMayContainVideo(urls, xhsNotes) {
    return (xhsNotes && [...xhsNotes.values()].some((entry) => entry.note?.media_type === "video"))
      || (S.intakePreviewSnapshot === intakeSnapshot(urls)
        && S.intakePreviewItems.some((item) => item.platform !== "xiaohongshu" && (item.media_type || item.type) === "video"));
  }
  async function readXhsIntakeNotes(urls, inputSnapshot) {
    const active = S.accountImportBatches.get("xiaohongshu");
    if (active?.processing || (active && !["completed", "failed", "partial", "stopped", "cancelled"].includes(active.phase))
      || active?.items?.some((item) => item.status === "unknown")) {
      throw new Error("请先处理正在进行的小红书导入");
    }
    const preRead = S.xhsIntakePreRead?.snapshot === inputSnapshot
      ? S.xhsIntakePreRead : { snapshot: inputSnapshot, notes: new Map(), operationId: xhsOperationId() };
    S.xhsIntakePreRead = preRead;
    const unique = [...new Set(urls)];
    const tier = accountImportTier(unique.length);
    for (const [index, url] of unique.entries()) {
      if (JSON.stringify(intakeRows()) !== inputSnapshot) break;
      if (preRead.notes.has(url)) continue;
      const recovering = preRead.verifyUrl === url;
      if (index > 0 || recovering) {
        const wave = tier.waveSize && index % tier.waveSize === 0;
        const delay = randomDelay(preRead, ...(recovering ? [3000, 5000] : wave ? tier.cooldown : tier.interval));
        await new Promise((resolve) => setTimeout(resolve, delay));
        if (JSON.stringify(intakeRows()) !== inputSnapshot) break;
      }
      try {
        const read = await requestDesktopShell("xiaohongshu", "read_note_link", null, {
          url, operationId: preRead.operationId, verifyRecovery: recovering, intakePreRead: true,
        }, { accepted: ["CONNECTED", "INACCESSIBLE"], timeoutMs: 45000 });
        if (JSON.stringify(intakeRows()) !== inputSnapshot) break;
        if (read.status === "INACCESSIBLE") {
          preRead.notes.set(url, { inaccessible: true, error: new Error(read.message || "小红书笔记不可访问") });
        } else if (!["video", "image", "article"].includes(read.note?.media_type)
          || (read.note.media_type === "video" && !String(read.note.video_url || "").trim())) {
          preRead.notes.set(url, { error: new Error("无法读取小红书笔记类型或视频，请重试") });
        } else {
          preRead.notes.set(url, { note: read.note });
        }
      } catch (error) {
        const needsVerification = ["VERIFY_REQUIRED", "RISK_CONTROLLED"].includes(error.status);
        if (needsVerification || ["LOGIN_REQUIRED", "PLATFORM_LIMIT", "NOT_CONNECTED", "REAUTH_REQUIRED", "EXPIRED"].includes(error.status)) {
          preRead.verifyUrl = needsVerification ? url : null;
          if (needsVerification) throw new Error("请在小红书窗口完成验证后重新提交");
          throw error;
        }
        if (JSON.stringify(intakeRows()) !== inputSnapshot) break;
        preRead.notes.set(url, { error });
      }
    }
    if (S.xhsIntakePreRead === preRead) S.xhsIntakePreRead = null;
    return preRead.notes;
  }
  function startXhsLinkImport(urls, { currentPage = false, settings = {}, notes } = {}) {
    if (!window.chrome?.webview?.postMessage) throw new Error("请在产品桌面壳中导入小红书笔记");
    const active = S.accountImportBatches.get("xiaohongshu");
    if (active && !["completed", "failed", "partial", "stopped", "cancelled"].includes(active.phase)) {
      throw new Error("已有小红书任务，请在任务球中继续或结束后再导入");
    }
    if (active?.processing || active?.items?.some((item) => item.status === "unknown")) {
      throw new Error("请先在任务球中查看上一批小红书导入结果");
    }
    const items = [...new Set(urls)].map((url) => ({
      url, key: url, candidateId: url, title: "小红书笔记", status: "pending",
      originalDuplicateStatus: "new", currentPage, preReadNote: notes?.get(url),
    }));
    if (notes) items.sort((a, b) => Number(Boolean(a.preReadNote?.error)) - Number(Boolean(b.preReadNote?.error)));
    const state = { source: "xiaohongshu", title: "小红书链接导入", selected: new Set(items.map((item) => item.key)) };
    const batch = {
      source: state.source, state, items, settings: Object.freeze({ ...settings }), linkImport: true, nextIndex: 0,
      total: items.length, processed: 0, created: 0, reused: 0, failures: [],
      taskId: xhsOperationId(), runId: xhsOperationId(), operationId: xhsOperationId(),
      startedAt: Date.now(), phase: "importing",
    };
    S.accountImportBatches.set(state.source, batch);
    batch.completionPromise = stateImportResume(batch);
    return batch;
  }
  function xhsCandidateImported(candidate, history) {
    const noteId = String(candidate.id || candidate.candidate_id || "").replace(/^note:/, "") || xhsNoteId(candidate.url);
    if (!noteId || !Array.isArray(history)) return null;
    return history.some((entry) => {
      const content = contentOf(entry);
      return content.platform === "xiaohongshu"
        && xhsNoteId(content.canonical_url) === noteId;
    });
  }
  async function refreshXhsAccessUrls(candidates) {
    const urls = candidates.map((item) => item.url).filter(Boolean);
    if (!urls.length) return;
    try {
      await post("/imports/xiaohongshu/access-urls", urls);
    } catch {
      toast("小红书原文链接更新失败");
    }
  }
  function mapXhsCandidates(candidates, history) {
    return (candidates || []).map((item) => {
      const imported = xhsCandidateImported(item, history);
      return {
        ...item,
        duplicate_status: imported === true ? "summarized" : imported === false ? "new" : "unknown",
        selectable: true,
      };
    });
  }
  function prepareXhsScanTask(state, scope, albumId, resume = false) {
    let task = resume ? state.xhsScanTask : null;
    if (!task || task.cancelled || task.scope !== scope || task.albumId !== (albumId || null)) {
      task = {
        source: "xiaohongshu", state, taskId: xhsOperationId(), runId: null, scope, albumId: albumId || null,
        phase: "scanning", found: 0, processed: 0, total: 0, failures: [], startedAt: Date.now(),
      };
    }
    task.state = state;
    task.startedAt ||= Date.now();
    task.phase = scope === "directory" ? "checking_directory" : "scanning";
    task.reason = "";
    if (state.rescanBatch) {
      state.rescanBatch.rescanInProgress = true;
      state.rescanBatch.rescanTaskId = task.taskId;
    }
    if (!task.progressTimer) {
      task.progressTimer = setInterval(() => renderAccountImportProgress(), 1000);
    }
    state.xhsScanTask = task;
    S.accountImportBatches.set(xhsScanTaskKey(state), task);
    renderAccountImportProgress();
    return task;
  }
  function finishXhsScanTask(state, result) {
    const task = state.xhsScanTask;
    if (!task) return;
    const taskKey = xhsScanTaskKey(state);
    if (task.cancelled) {
      if (state.rescanBatch) {
        state.rescanBatch.rescanInProgress = false;
        state.rescanBatch.rescanTaskId = null;
      }
      return;
    }
    if (task.progressTimer) clearInterval(task.progressTimer);
    task.progressTimer = null;
    task.reason = result.message || "";
    task.found = Math.max(task.found || 0, state.candidates.length);
    task.phase = result.status === "PAUSED" ? "paused"
      : result.status === "RISK_CONTROLLED" ? (/验证/.test(result.message || "") ? "needs_verification" : "platform_limit")
        : result.status === "NOT_CONNECTED" ? "needs_login"
          : result.status === "REAUTH_REQUIRED" ? "session_unconfirmed"
          : result.status === "PARTIAL" ? "partial" : "completed";
    state.xhsScanPartial = ["PAUSED", "PARTIAL", "RISK_CONTROLLED", "NOT_CONNECTED", "REAUTH_REQUIRED"].includes(result.status);
    if (task.phase === "completed") {
      if (state.rescanBatch && task.scope !== "directory") refreshXhsImportBatch(state.rescanBatch, state.candidates);
      else if (state.rescanBatch) {
        state.rescanBatch.rescanInProgress = false;
        state.rescanBatch.rescanTaskId = null;
      } else if (S.accountImport !== state && ["candidates", "folders"].includes(state.step)) {
        task.phase = "scan_complete";
        S.accountImportBatches.set(taskKey, task);
      }
      if (task.phase !== "scan_complete" && S.accountImportBatches.get(taskKey) === task)
        S.accountImportBatches.delete(taskKey);
    } else {
      if (state.rescanBatch) state.rescanBatch.rescanInProgress = false;
      S.accountImportBatches.set(taskKey, task);
    }
    renderAccountImportProgress();
  }
  function refreshXhsImportBatch(batch, candidates) {
    const byId = new Map((candidates || []).map((candidate) => [
      String(candidate.id || candidate.candidate_id || xhsNoteId(candidate.url)).replace(/^note:/, ""), candidate,
    ]).filter(([id, candidate]) => id && candidate.url));
    const reopened = [];
    for (const [index, item] of batch.items.entries()) {
      const sourceItem = item.sourceItem || item;
      const id = String(item.id || item.candidateId || sourceItem.id || sourceItem.candidate_id || xhsNoteId(item.url)).replace(/^note:/, "");
      const candidate = byId.get(id);
      if (!candidate || !["pending", "not_submitted", "failed", "inaccessible"].includes(item.status)) continue;
      item.url = candidate.url;
      sourceItem.url = candidate.url;
      if (item.status !== "failed" || item.importError?.stage !== "笔记读取失败") continue;
      item.history = [...(item.history || []), item.reason].filter(Boolean);
      item.status = "pending";
      item.reason = "";
      item.importError = null;
      sourceItem.importError = null;
      sourceItem.duplicate_status = item.originalDuplicateStatus;
      batch.failures = batch.failures.filter((failure) => failure.candidateId !== item.candidateId);
      reopened.push(index);
    }
    if (reopened.length) {
      batch.processed = Math.max(0, batch.processed - reopened.length);
      const firstReopened = Math.min(...reopened);
      batch.retryItems = batch.items.filter((item, index) => index >= firstReopened
        && ["pending", "not_submitted"].includes(item.status));
      batch.nextIndex = 0;
      batch.retryRun = false;
      batch.phase = "paused";
      batch.pauseRequested = true;
      batch.consecutiveReadFailures = 0;
      batch.reason = "收藏已重新扫描，可以继续导入";
    } else {
      batch.reason = byId.size ? "已重新扫描收藏，原进度已保留" : "重扫未找到可更新的链接，原进度已保留";
    }
    batch.rescanInProgress = false;
    batch.rescanTaskId = null;
    renderAccountImportProgress();
  }
  function cancelXhsRescan(batch) {
    const task = batch.rescanTaskId ? findXhsTask(batch.rescanTaskId) : null;
    const state = task?.state;
    if (state?.shellRequestId && window.chrome?.webview) {
      window.chrome.webview.postMessage({
        platform: "xiaohongshu", action: "cancel_favorites",
        requestId: `account-import-cancel-${++shellRequestSeq}`,
        scanRequestId: state.shellRequestId,
      });
    }
    if (task) {
      task.cancelled = true;
      task.phase = "cancelled";
      if (task.progressTimer) clearInterval(task.progressTimer);
      task.progressTimer = null;
      S.accountImportBatches.delete(xhsTaskKey(task));
      if (state?.xhsScanTask === task) {
        state.xhsScanTask.cancelled = true;
        state.shellRequestId = null;
      }
      if (S.accountImport === state) S.accountImport = null;
    }
    batch.rescanInProgress = false;
    batch.rescanTaskId = null;
  }
  async function finishXhsScanAuthResult(state, task, result) {
    if (task.cancelled) return true;
    await saveXhsScanSession(result, task);
    if (task.cancelled) return true;
    if (!["NOT_CONNECTED", "REAUTH_REQUIRED", "RISK_CONTROLLED"].includes(result.status)) return false;
    state.candidates = mergeXhsCandidates(state.candidates, result.candidates || []);
    if (state.candidates.length) {
      await refreshXhsAccessUrls(state.candidates);
      if (task.cancelled) return true;
      const history = await api("/history?platform=xiaohongshu").catch(() => null);
      if (task.cancelled) return true;
      state.candidates = mapXhsCandidates(state.candidates, history);
    }
    state.step = state.candidates.length ? "candidates" : "error";
    state.message = result.message || "小红书登录状态暂时无法确认";
    state.shellRequestId = null;
    finishXhsScanTask(state, result);
    renderAccountImport();
    return true;
  }
  async function startXhsScan(state, { resume = false } = {}) {
    const task = prepareXhsScanTask(state, "directory", null, resume);
    state.xhsScanPartial = false;
    state.step = "scanning";
    state.message = "正在读取收藏目录";
    renderAccountImport();
    try {
      const result = await requestDesktopShell("xiaohongshu", "scan_favorites", (id) => {
        state.shellRequestId = id;
        task.runId = id;
      }, { scope: "directory", taskId: task.taskId }, {
        accepted: ["CONNECTED", "PARTIAL", "PAUSED", "RISK_CONTROLLED", "NOT_CONNECTED", "REAUTH_REQUIRED"],
        onProgress: (partial) => collectXhsProgress(state, partial),
      });
      if (task.cancelled || S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      if (await finishXhsScanAuthResult(state, task, result)) return;
      if (result.status === "PARTIAL") toast(result.message || "小红书收藏读取未完成");
      state.folders = [{ id: "__all_notes__", title: "笔记收藏" }, ...(result.albums || []).map((album) => ({
        id: album.album_id,
        title: album.title,
        media_count: album.media_count,
      }))];
      state.selected.clear();
      state.onlyNew = false;
      state.step = "folders";
      state.shellRequestId = null;
      finishXhsScanTask(state, result);
      renderAccountImport();
    } catch (error) {
      if (task.cancelled) return;
      if (S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      state.step = "error";
      state.message = error.message;
      state.shellRequestId = null;
      finishXhsScanTask(state, { status: error.status || "PARTIAL", message: error.message });
      toast(error.message);
      renderAccountImport();
    }
  }
  async function startXhsAlbumScan(state, albumId, { resume = false } = {}) {
    if (albumId === "__all_notes__") {
      return startXhsNotesScan(state, { resume });
    }
    state.activeAlbumId = albumId;
    const task = prepareXhsScanTask(state, "album", albumId, resume);
    state.xhsScanPartial = false;
    state.step = "scanning";
    state.message = "正在扫描收藏 · 已找到 0 条";
    if (!resume) {
      state.candidates = [];
      state.selected.clear();
    }
    renderAccountImport();
    try {
      const result = await requestDesktopShell("xiaohongshu", "scan_favorites", (id) => {
        state.shellRequestId = id;
        task.runId = id;
      }, { scope: "album", albumId, taskId: task.taskId, resume }, {
        accepted: ["CONNECTED", "PARTIAL", "PAUSED", "RISK_CONTROLLED", "NOT_CONNECTED", "REAUTH_REQUIRED"],
        onProgress: (partial) => collectXhsProgress(state, partial),
      });
      if (task.cancelled || S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      if (await finishXhsScanAuthResult(state, task, result)) return;
      if (result.status === "PARTIAL") toast(result.message || "小红书专辑读取未完成");
      const candidates = mergeXhsCandidates(state.candidates, result.candidates || []);
      await refreshXhsAccessUrls(candidates);
      if (task.cancelled) return;
      const history = await api("/history?platform=xiaohongshu");
      if (task.cancelled || S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      state.candidates = mapXhsCandidates(candidates, history);
      if (!resume) state.selected.clear();
      state.onlyNew = false;
      state.step = state.candidates.length ? "candidates" : "error";
      state.shellRequestId = null;
      finishXhsScanTask(state, result);
      if (result.status === "PAUSED") toast("已暂停，可导入已找到的笔记或继续扫描");
      renderAccountImport();
    } catch (error) {
      if (task.cancelled) return;
      if (S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      state.shellRequestId = null;
      if (state.candidates.length) {
        await refreshXhsAccessUrls(state.candidates);
        if (task.cancelled) return;
        const history = await api("/history?platform=xiaohongshu").catch(() => null);
        if (task.cancelled || S.accountImport !== state && !isXhsTaskRegistered(task)) return;
        state.candidates = mapXhsCandidates(state.candidates, history);
        state.step = "candidates";
        finishXhsScanTask(state, { status: error.status || "PARTIAL", message: error.message });
        toast(error.message);
        renderAccountImport();
      } else {
        state.step = "error";
        state.message = error.message;
        finishXhsScanTask(state, { status: error.status || "PARTIAL", message: error.message });
        toast(error.message);
        renderAccountImport();
      }
    }
  }
  async function startXhsNotesScan(state, { resume = false } = {}) {
    state.activeAlbumId = null;
    const task = prepareXhsScanTask(state, "notes", null, resume);
    state.xhsScanPartial = false;
    state.step = "scanning";
    state.message = "正在扫描收藏 · 已找到 0 条";
    if (!resume) {
      state.candidates = [];
      state.selected.clear();
    }
    renderAccountImport();
    try {
      const result = await requestDesktopShell("xiaohongshu", "scan_favorites", (id) => {
        state.shellRequestId = id;
        task.runId = id;
      }, { scope: "notes", taskId: task.taskId, resume }, {
        accepted: ["CONNECTED", "PARTIAL", "PAUSED", "RISK_CONTROLLED", "NOT_CONNECTED", "REAUTH_REQUIRED"],
        onProgress: (partial) => collectXhsProgress(state, partial),
      });
      if (task.cancelled || S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      if (await finishXhsScanAuthResult(state, task, result)) return;
      if (result.status === "PARTIAL") toast(result.message || "小红书收藏读取未完成");
      const candidates = mergeXhsCandidates(state.candidates, result.candidates || []);
      await refreshXhsAccessUrls(candidates);
      if (task.cancelled) return;
      const history = await api("/history?platform=xiaohongshu");
      if (task.cancelled || S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      state.candidates = mapXhsCandidates(candidates, history);
      if (!resume) state.selected.clear();
      state.onlyNew = false;
      state.step = state.candidates.length ? "candidates" : "error";
      state.shellRequestId = null;
      finishXhsScanTask(state, result);
      if (result.status === "PAUSED") toast("已暂停，可导入已找到的笔记或继续扫描");
      renderAccountImport();
    } catch (error) {
      if (task.cancelled) return;
      if (S.accountImport !== state && !isXhsTaskRegistered(task)) return;
      state.shellRequestId = null;
      if (state.candidates.length) {
        await refreshXhsAccessUrls(state.candidates);
        if (task.cancelled) return;
        const history = await api("/history?platform=xiaohongshu").catch(() => null);
        if (task.cancelled || S.accountImport !== state && !isXhsTaskRegistered(task)) return;
        state.candidates = mapXhsCandidates(state.candidates, history);
        state.step = "candidates";
        finishXhsScanTask(state, { status: error.status || "PARTIAL", message: error.message });
        toast(error.message);
        renderAccountImport();
      } else {
        state.step = "error";
        state.message = error.message;
        finishXhsScanTask(state, { status: error.status || "PARTIAL", message: error.message });
        toast(error.message);
        renderAccountImport();
      }
    }
  }
  function resumeXhsScan(state) {
    const task = state?.xhsScanTask;
    if (!task || task.cancelled) return;
    if (task.scope === "directory") return startXhsScan(state, { resume: true });
    if (task.scope === "album") return startXhsAlbumScan(state, task.albumId, { resume: true });
    return startXhsNotesScan(state, { resume: true });
  }
  function applyXhsTaskState(message) {
    const batch = findXhsTask(message.taskId);
    if (!batch || batch.taskId !== message.taskId || (batch.runId && message.runId && batch.runId !== message.runId)) return;
    if (batch.cancelled || batch.cancelRequested) return;
    const previousPhase = batch.phase;
    if (["cooling", "paused", "needs_verification", "needs_login", "platform_limit", "consecutive_failures", "partial", "completed", "failed", "stopped"].includes(batch.phase)
      && ["checking_login", "checking_directory", "waiting_page", "scanning", "importing", "pausing"].includes(message.phase)) return;
    Object.assign(batch, {
      phase: message.phase || batch.phase,
      reason: message.reason || batch.reason || "",
      found: Number(message.found) || batch.found || 0,
      processed: Number(message.processed) || batch.processed || 0,
      total: Number(message.total) || batch.total || 0,
      currentTitle: message.currentTitle || batch.currentTitle || "",
    });
    if (message.phase === "paused" && batch.scope && batch.scope !== "directory") {
      batch.state.xhsScanPartial = true;
      if (batch.state.candidates.length) batch.state.step = "candidates";
    }
    if (message.phase === "paused" && ["needs_login", "session_unconfirmed"].includes(previousPhase) && !batch.items) {
      batch.startedAt = Date.now();
      batch.state.xhsScanTask.startedAt = batch.startedAt;
      batch.state.xhsScanTask.phase = "paused";
      renderAccountImportProgress();
      void resumeXhsScan(batch.state);
      return;
    }
    renderAccountImport();
    renderAccountImportProgress();
  }
  function syncXhsTaskStatus(batch, phase, fields = {}) {
    if (!batch?.taskId || !batch?.runId) return;
    sendXhsShellCommand("sync_import_status", {
      taskId: batch.taskId, runId: batch.runId, phase,
      isImport: Boolean(batch.items),
      found: batch.found || 0, processed: batch.processed || 0, total: batch.total || 0,
      currentTitle: batch.current || batch.currentTitle || "", reason: batch.reason || batch.pauseReason || "",
      ...fields,
    });
  }
  function toggleXhsTask(taskId = null, action = null) {
    const batch = findXhsTask(taskId);
    if (!batch || (taskId && batch.taskId !== taskId)) return;
    if (batch.items && batch.source === "xiaohongshu") {
      if (batch.phase === "paused") {
        batch.pauseRequested = false;
        batch.pauseReason = "";
        batch.phase = "importing";
        batch.runId = xhsOperationId();
        batch.startedAt = batch.startedAt || Date.now();
        stateImportResume(batch);
        return;
      }
      if (["importing", "cooling", "pausing"].includes(batch.phase)) {
        batch.pauseRequested = true;
        batch.phase = "pausing";
        syncXhsTaskStatus(batch, "pausing");
        renderAccountImport();
        renderAccountImportProgress();
      }
      return;
    }
    const state = batch.state;
    if (!state?.xhsScanTask) return;
    if (batch.phase === "paused") {
      return resumeXhsScan(state);
    }
    if (["checking_login", "scanning", "waiting_page", "checking_directory", "pausing"].includes(batch.phase)) {
      if (batch.phase !== "pausing") {
        batch.phase = "pausing";
        state.message = "正在暂停，等待当前页面操作安全停止";
        renderAccountImport();
        renderAccountImportProgress();
        sendXhsShellCommand("pause_task", { taskId: batch.taskId, runId: batch.runId });
      }
      return;
    }
    if (["partial", "platform_limit"].includes(batch.phase)) {
      return resumeXhsScan(state);
    }
  }
  function stateImportResume(batch) {
    const state = batch.state;
    state.submitting = true;
    syncXhsTaskStatus(batch, "importing");
    if (!batch.progressTimer) batch.progressTimer = setInterval(() => renderAccountImportProgress(), 1000);
    renderAccountImport();
    renderAccountImportProgress();
    return continueAccountImport(batch);
  }
  function elapsedLabel(startedAt) {
    if (!startedAt) return "";
    const elapsed = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
    return elapsed < 60 ? `${elapsed} 秒` : `${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒`;
  }
  async function checkXhsTaskSession(taskId = null) {
    const batch = findXhsTask(taskId);
    if (!batch || (taskId && batch.taskId !== taskId)
      || batch.cancelled || batch.cancelRequested
      || batch.sessionCheckPending
      || !["needs_verification", "needs_login", "platform_limit", "session_unconfirmed"].includes(batch.phase)) return;
    const previousPhase = batch.phase;
    batch.sessionCheckPending = true;
    renderAccountImport();
    try {
      const result = await checkXhsConnection();
      if (!isXhsTaskRegistered(batch) || batch.cancelled || batch.cancelRequested
        || !["needs_verification", "needs_login", "platform_limit", "session_unconfirmed"].includes(batch.phase)) return;
      if (result.status === "CONNECTED") {
        if (batch.linkImport) {
          batch.pauseRequested = false;
          batch.pendingVerification = false;
          batch.runId = xhsOperationId();
          batch.phase = "importing";
          batch.reason = "";
          stateImportResume(batch);
          return;
        }
        if (batch.items) {
          batch.phase = "paused";
          batch.reason = "登录已确认，可以继续";
          batch.pauseRequested = true;
        } else {
          batch.startedAt = Date.now();
          batch.state.xhsScanTask.startedAt = batch.startedAt;
          batch.state.xhsScanTask.phase = "paused";
          batch.reason = "登录已确认，正在重新扫描";
          renderAccountImportProgress();
          toast("登录状态已确认，重新扫描收藏");
          return resumeXhsScan(batch.state);
        }
        syncXhsTaskStatus(batch, "paused", { reason: batch.reason });
        renderAccountImport();
        renderAccountImportProgress();
        toast("登录状态已确认");
      } else {
        batch.phase = result.status === "NOT_CONNECTED" || result.status === "EXPIRED" ? "needs_login"
          : result.status === "REAUTH_REQUIRED" ? "session_unconfirmed"
            : result.status === "RISK_CONTROLLED" ? "needs_verification" : previousPhase;
        batch.reason = result.message || "请在小红书窗口完成验证后重试";
        syncXhsTaskStatus(batch, batch.phase, { reason: batch.reason });
        renderAccountImportProgress();
        toast(batch.reason);
      }
    } catch (error) {
      if (batch.cancelled || batch.cancelRequested) return;
      batch.phase = previousPhase;
      batch.reason = error.message;
      renderAccountImportProgress();
      toast(error.message);
    } finally {
      batch.sessionCheckPending = false;
      if (!batch.cancelled && !batch.cancelRequested) renderAccountImport();
    }
  }
  async function handleXhsShellMessage(event) {
    const message = event.data;
    if (message?.type === "xhs-task-state") {
      applyXhsTaskState(message);
      return;
    }
    if (message?.type !== "xhs-shell-action" || !message.requestId) return;
    if (message.action === "invalidate_import_current_note") {
      if (pendingCurrentNoteRequestId === message.requestId) {
        pendingCurrentNoteRequestId = null;
        finishImportSettings(false);
      }
      return;
    }
    if (message.action === "cancel_task") {
      const batch = findXhsTask(message.taskId);
      if (!batch || batch.taskId !== message.taskId
        || (message.runId && batch.runId && batch.runId !== message.runId)) return;
      batch.cancelRequested = true;
      batch.reason = "已关闭小红书窗口，当前任务已取消";
      if (batch.items) {
        batch.pauseRequested = true;
        if (batch.processing) batch.phase = "pausing";
        else {
          batch.phase = "cancelled";
          batch.cancelled = true;
          batch.state.submitting = false;
        }
      } else {
        batch.cancelled = true;
        batch.phase = "cancelled";
        batch.state.xhsScanPartial = Boolean(batch.state.candidates.length);
        batch.state.shellRequestId = null;
        batch.state.message = batch.reason;
        if (batch.state.step === "scanning") {
          batch.state.step = batch.state.candidates.length ? "candidates" : "error";
        }
      }
      if (batch.progressTimer) clearInterval(batch.progressTimer);
      batch.progressTimer = null;
      if (batch.state.xhsScanTask) {
        batch.state.xhsScanTask.cancelled = true;
        batch.state.xhsScanTask.phase = "cancelled";
        if (batch.state.xhsScanTask.progressTimer) clearInterval(batch.state.xhsScanTask.progressTimer);
        if (batch.state.rescanBatch) {
          batch.state.rescanBatch.rescanInProgress = false;
          batch.state.rescanBatch.rescanTaskId = null;
        }
        batch.state.xhsScanTask.progressTimer = null;
      }
      renderAccountImport();
      renderAccountImportProgress();
      return;
    }
    if (message.action === "session_checked") {
      try {
        await saveXhsSession({
          status: message.status,
          message: message.message,
          session_invalidated: message.session_invalidated,
          browser_profile: message.browser_profile,
        });
        await refresh("connections");
        if (S.route === "settings") renderSettingsPane();
      } catch (error) {
        toast(`小红书连接状态保存失败：${error.message}`);
      }
      return;
    }
    if (["pause_task", "resume_task"].includes(message.action)) {
      toggleXhsTask(message.taskId, message.action);
      return;
    }
    if (message.action === "show_import_intervention") return reopenXhsImportReminder(message.taskId);
    if (message.action !== "import_current_note") return;
    if (pendingCurrentNoteRequestId) return;
    pendingCurrentNoteRequestId = message.requestId;
    let success = false;
    let reason = "";
    try {
      const settings = await requestImportSettings({ showVision: message.media_type === "video" });
      if (pendingCurrentNoteRequestId !== message.requestId) return;
      if (!settings) {
        reason = "已取消导入";
      } else {
        pendingCurrentNoteRequestId = null;
        const batch = startXhsLinkImport([message.url], { currentPage: true, settings });
        await batch.completionPromise;
        success = ["queued", "existing"].includes(batch.items[0]?.status);
        if (!success) reason = batch.items[0]?.reason || batch.reason || "导入未完成";
      }
    } catch (error) {
      reason = error.message || "无法开始导入，请重试";
      toast(reason);
    } finally {
      if (pendingCurrentNoteRequestId === message.requestId) pendingCurrentNoteRequestId = null;
    }
    window.chrome?.webview?.postMessage({
      platform: "xiaohongshu", action: "xhs-shell-action-result",
      requestId: message.requestId, success, message: reason,
    });
  }
  window.chrome?.webview?.addEventListener?.("message", handleXhsShellMessage);
  async function pollAccountScan(state, accepted) {
    const backgroundedBilibiliScan = state.source !== "xiaohongshu" && state.backgrounded
      && S.accountImportBatches.get(state.source)?.state === state;
    if (S.accountImport !== state && !backgroundedBilibiliScan) {
      del(`${accountScanPath(state.source)}/${accepted.scan_id}`).catch(() => {});
      return;
    }
    state.scanId = accepted.scan_id;
    state.scanStatus = accepted.status;
    state.step = "scanning";
    const scanBatch = state.source === "xiaohongshu" ? null
      : S.accountImportBatches.get(state.source)?.state === state
        ? S.accountImportBatches.get(state.source) : beginBilibiliScanProgress(state);
    renderAccountImport();
    const scanIsActive = () => state.source === "xiaohongshu"
      ? S.accountImport === state : S.accountImportBatches.get(state.source) === scanBatch;
    const mergeScanCandidates = (incoming) => {
      const previous = state.candidates || [];
      if (!previous.length) return incoming || [];
      const prevMap = new Map(previous.map((item) => [accountImportCandidateKey(state, item), item]));
      return (incoming || []).map((item) => {
        const key = accountImportCandidateKey(state, item);
        const prev = prevMap.get(key);
        if (prev && prev.selectable === false) {
          return { ...item, selectable: false, duplicate_status: prev.duplicate_status || "processing" };
        }
        return item;
      });
    };
    while (scanIsActive()) {
      const scan = await api(`${accountScanPath(state.source)}/${state.scanId}`);
      if (!scanIsActive()) return;
      state.scanStatus = scan.status;
      state.scanTotal = Number(scan.total || 0);
      if (Array.isArray(scan.candidates)) {
        state.candidates = mergeScanCandidates(scan.candidates);
      }
      if (scanBatch && S.accountImportBatches.get(state.source) === scanBatch) {
        scanBatch.found = Number(scan.fetched_count || 0);
        scanBatch.processed = scanBatch.found;
        scanBatch.total = Number(scan.total || 0);
        scanBatch.phase = ["queued", "running"].includes(scan.status) ? "scanning" : scan.status;
        renderAccountImportProgress();
      }
      if (scan.status === "failed") {
        if (scan.error?.code === "PLATFORM_RISK_CONTROL") {
          trackUsage({ account_scan_risk_paused_count: 1 });
        }
        throw new Error(scan.error?.user_message || "扫描失败");
      }
      if (scan.status === "cancelled") throw new Error("已取消扫描");
      if (["completed", "partial"].includes(scan.status)) {
        if (scanBatch && S.accountImportBatches.get(state.source) === scanBatch) {
          if (state.backgrounded) {
            scanBatch.phase = "scan_complete";
            scanBatch.found = Number(scan.fetched_count || 0);
            scanBatch.total = Number(scan.total || 0);
          } else S.accountImportBatches.delete(state.source);
          renderAccountImportProgress();
        }
        state.candidates = mergeScanCandidates(scan.candidates || []);
        for (const item of state.candidates) {
          if (item.selectable === false) state.selected.delete(accountImportCandidateKey(state, item));
        }
        state.step = "candidates";
        renderAccountImport();
        if (scan.status === "partial") toast(scan.error?.user_message || "扫描未完成，已显示已获取内容");
        return;
      }
      const renderSignature = accountImportCandidateSignature(state);
      if (renderSignature !== state.scanRenderSignature) {
        renderAccountImport(renderSignature);
      }
      else updateAccountImportScanProgress(state);
      await new Promise((resolve) => setTimeout(resolve, scan.poll_after_ms || accepted.poll_after_ms || 500));
    }
  }
  async function startFavoriteScan(folder) {
    const state = S.accountImport;
    state.step = "scanning";
    state.scanStatus = "queued";
    state.message = "正在读取…";
    beginBilibiliScanProgress(state);
    renderAccountImport();
    try {
      const url = `https://space.bilibili.com/favlist?fid=${encodeURIComponent(folder.id)}`;
      const accepted = await post(accountScanPath("favorite"), { url });
      await pollAccountScan(state, accepted);
    } catch (error) {
      if (S.accountImport !== state && S.accountImportBatches.get(state.source)?.state !== state) return;
      const scanBatch = S.accountImportBatches.get(state.source);
      if (scanBatch?.state === state) {
        scanBatch.phase = "failed";
        scanBatch.reason = error.message;
      }
      state.step = "error";
      state.message = error.message;
      toast(error.message);
      renderAccountImport();
      renderAccountImportProgress();
    }
  }
  async function startAccountImport(source) {
    let batch = S.accountImportBatches.get(source);
    const rescanBatch = source === "xiaohongshu" ? S.accountImportRescanBatch || null : null;
    if (source === "xiaohongshu") S.accountImportRescanBatch = null;
    if (source !== "xiaohongshu" && batch?.phase === "scan_complete") {
      S.accountImport = batch.state;
      S.accountImportBatches.delete(source);
      renderAccountImport();
      renderAccountImportProgress();
      return;
    }
    if (source !== "xiaohongshu" && batch?.phase === "scanning") {
      batch.state.backgrounded = false;
      S.accountImport = batch.state;
      renderAccountImport();
      renderAccountImportProgress();
      return;
    }
    if (batch?.items && !batch.state?.submitting && !batch.processing
      && !batch.items.some((item) => item.status === "unknown")
      && ["completed", "failed", "partial", "stopped", "cancelled"].includes(batch.phase)) {
      if (batch.progressTimer) clearInterval(batch.progressTimer);
      if (batch.completedTimer) clearTimeout(batch.completedTimer);
      S.accountImportBatches.delete(source);
      batch = null;
    }
    if (source === "xiaohongshu" && batch?.state && !batch.items
      && !["completed", "failed", "cancelled"].includes(batch.phase)) {
      S.accountImport = batch.state;
      renderAccountImport();
      renderAccountImportProgress();
      return;
    }
    if (batch?.state.submitting) {
      S.accountImport = null;
      renderAccountImport();
      $("#account-import-progress-dialog").hidden = false;
      renderAccountImportProgress();
      return;
    }
    if (source === "xiaohongshu" && batch?.items && !rescanBatch) {
      S.accountImport = null;
      renderAccountImport();
      $("#account-import-progress-dialog").hidden = false;
      renderAccountImportProgress();
      return;
    }
    if (source !== "xiaohongshu" && batch?.items) {
      S.accountImport = null;
      renderAccountImport();
      $("#account-import-progress-dialog").hidden = false;
      renderAccountImportProgress();
      return;
    }
    const platform = source === "xiaohongshu" ? "xiaohongshu" : "bilibili";
    if (!S.connections.some((connection) => connection.platform === platform && connection.status === "CONNECTED")) {
      try {
        if (platform === "bilibili") {
          return openBilibiliQrDialog(() => startAccountImport(source));
        }
        const connection = await connectXiaohongshu();
        if (connection.status !== "CONNECTED") return toast(connection.message || "小红书未连接");
      } catch (error) {
        return toast(error.message);
      }
    }
    const state = {
      source, title: accountImportTitles[source], step: "loading", folders: [], candidates: [],
      selected: new Set(), onlyNew: false, scanId: null, scanStatus: null,
    };
    if (rescanBatch) {
      state.rescanBatch = rescanBatch;
      rescanBatch.rescanInProgress = true;
    }
    S.accountImport = state;
    renderAccountImport();
    trackUsage({ account_scan_modal_open_count: 1 });
    try {
      if (source === "favorite") {
        state.folders = await api("/imports/bilibili/favorite-folders");
        if (S.accountImport !== state) return;
        state.step = "folders";
        renderAccountImport();
      } else if (source === "watchlater") {
        beginBilibiliScanProgress(state);
        const accepted = await post(accountScanPath(source), { url: "https://www.bilibili.com/watchlater" });
        await pollAccountScan(state, accepted);
      } else {
        await startXhsScan(state);
      }
    } catch (error) {
      if (S.accountImport !== state && S.accountImportBatches.get(source)?.state !== state) return;
      const scanBatch = S.accountImportBatches.get(source);
      if (source !== "xiaohongshu" && scanBatch?.state === state) {
        scanBatch.phase = "failed";
        scanBatch.reason = error.message;
      }
      state.step = "error";
      state.message = error.message;
      toast(error.message);
      renderAccountImport();
      renderAccountImportProgress();
    }
  }
  function renderAccountImportProgress() {
    const batches = [...S.accountImportBatches.values()];
    const modalState = S.accountImport;
    const modalBatch = modalState?.source === "xiaohongshu"
      ? batches.find((batch) => batch.state === modalState) : null;
    const modalTask = modalBatch?.state === modalState ? modalBatch : modalState?.xhsScanTask;
    const elapsedNode = $("#account-import-count [data-xhs-elapsed]");
    if (elapsedNode && modalTask?.startedAt) elapsedNode.textContent = elapsedLabel(modalTask.startedAt);
    const isRunning = (batch) => ["checking_login", "checking_directory", "waiting_page", "scanning", "importing", "cooling", "pausing"].includes(batch.phase)
      || Boolean(batch.state?.submitting);
    const running = batches.some(isRunning);
    const activeBatch = batches.find(isRunning);
    const processed = batches.reduce((sum, batch) => sum + batch.processed, 0);
    const total = batches.reduce((sum, batch) => sum + batch.total, 0);
    const hasXhsTask = batches.some((batch) => batch.state?.source === "xiaohongshu"
      && !["completed", "failed", "cancelled"].includes(batch.phase));
    const hasBilibiliScan = batches.some((batch) => batch.source !== "xiaohongshu" && batch.phase === "scanning");
    const hasBatchStatus = batches.some((batch) => ["needs_verification", "needs_login", "session_unconfirmed", "cancelled", "platform_limit", "consecutive_failures", "partial", "failed", "stopped", "scan_expired", "completed", "paused", "pausing", "scan_complete"].includes(batch.phase));
    const button = $("#account-import-progress");
    const details = $("#account-import-progress-dialog");
    const sphere = button.lastElementChild;
    button.hidden = !total && !hasXhsTask && !hasBilibiliScan && !hasBatchStatus;
    if (button.hidden) {
      button.firstElementChild.textContent = "";
      sphere.innerHTML = "";
      button.dataset.failures = "";
      button.classList.toggle("is-running", false);
      button.classList.toggle("is-indeterminate", false);
      button.classList.toggle("is-fading", false);
      button.classList.toggle("is-paused", false);
      button.classList.toggle("is-failed", false);
      button.classList.toggle("is-completed", false);
      button.classList.toggle("is-scanning", false);
      button.style.setProperty("--import-fill", "0%");
      details.hidden = true;
      return;
    }
    const activeXhsTask = activeBatch?.state?.source === "xiaohongshu" ? activeBatch : null;
    const scanning = ["checking_login", "scanning", "waiting_page", "checking_directory"].includes(activeBatch?.phase);
    const statusBatch = batches.find((batch) => ["needs_verification", "needs_login", "session_unconfirmed", "cancelled", "platform_limit", "consecutive_failures", "partial", "failed", "stopped", "scan_expired", "completed", "paused", "pausing", "scan_complete"].includes(batch.phase));
    const label = activeXhsTask?.phase === "checking_login" ? `正在检查小红书登录 · ${elapsedLabel(activeXhsTask.startedAt)}`
      : activeXhsTask?.phase === "waiting_page" ? `正在等待小红书加载下一页 · 已找到 ${activeXhsTask.found || 0} 条 · ${elapsedLabel(activeXhsTask.startedAt)}`
      : activeXhsTask?.phase === "scanning" || activeXhsTask?.phase === "checking_directory"
        ? `扫描中 · 已找到 ${activeXhsTask.found || 0} 条 · ${elapsedLabel(activeXhsTask.startedAt)}`
        : scanning && activeBatch?.source !== "xiaohongshu" ? `扫描中 · 已找到 ${activeBatch?.found || 0}${activeBatch?.total ? ` / ${activeBatch.total}` : ""}`
        : activeBatch?.phase === "cooling" && activeBatch.cooldownLabel ? `冷却中 · 剩余 ${activeBatch.cooldownRemaining || 0} 秒`
        : running ? (activeBatch?.phase === "pausing" ? "正在暂停"
          : `导入中 ${activeBatch?.processed || 0} / ${activeBatch?.total || 0}${activeBatch?.current ? ` · ${activeBatch.current}` : ""} · ${elapsedLabel(activeBatch?.startedAt)}`)
          : statusBatch?.phase === "needs_verification" ? "需要验证"
      : statusBatch?.phase === "needs_login" ? "请登录后继续"
            : statusBatch?.phase === "session_unconfirmed" ? "暂无法确认登录状态"
              : statusBatch?.phase === "cancelled" ? "已取消"
                  : statusBatch?.phase === "platform_limit" ? "平台暂时限制读取"
                    : statusBatch?.phase === "consecutive_failures" ? "连续读取失败，已暂停"
                  : statusBatch?.phase === "scan_expired" ? "扫描已过期"
                    : statusBatch?.phase === "stopped" ? "已停止"
                  : statusBatch?.phase === "completed" ? "已完成"
                  : statusBatch?.phase === "scan_complete"
                    ? (statusBatch.state?.step === "folders"
                      ? `收藏目录已读取 · 共 ${statusBatch.state.folders?.length || 0} 项`
                      : `扫描完成 · 已找到 ${statusBatch.found || 0} 条`)
                  : statusBatch?.phase === "partial" ? "部分完成"
                    : statusBatch?.items?.some((item) => item.status === "unknown") ? "结果待核对"
                      : batches.some((batch) => batch.phase === "paused" || batch.paused) ? "已暂停" : "有失败";
    button.classList.toggle("is-running", running);
    button.classList.toggle("is-indeterminate", scanning);
    button.classList.toggle("is-scanning", scanning);
    button.classList.toggle("is-paused", !running && ["paused", "pausing", "needs_login", "needs_verification", "platform_limit", "consecutive_failures"].includes(statusBatch?.phase));
    const failed = !running && (["failed", "stopped", "scan_expired"].includes(statusBatch?.phase)
      || statusBatch?.phase === "partial" && Boolean(statusBatch.items));
    const completed = !running && statusBatch?.phase === "completed";
    button.classList.toggle("is-failed", failed);
    button.classList.toggle("is-completed", completed);
    button.classList.toggle("is-fading", false);
    const activeFailureCount = activeBatch?.failures?.length ?? statusBatch?.failures?.length ?? 0;
    button.dataset.failures = activeFailureCount ? `失败 ${activeFailureCount}` : "";
    button.style.setProperty("--import-fill", total ? `${100 * processed / total}%` : "30%");
    button.firstElementChild.textContent = label;
    const orbBatch = activeBatch || statusBatch;
    const terminalCount = ["failed", "partial", "completed", "stopped", "scan_expired", "cancelled"].includes(orbBatch?.phase)
      ? (orbBatch?.created || 0) + (orbBatch?.reused || 0)
      : orbBatch?.processed || 0;
    const orbValue = scanning ? (activeBatch?.found || 0)
      : orbBatch?.phase === "scan_complete"
        ? (orbBatch.state?.step === "folders" ? (orbBatch.state.folders?.length || 0) : (orbBatch.found || 0))
        : orbBatch ? `${terminalCount}/${orbBatch.total}` : "";
    const orbSymbol = completed ? "✓" : failed && !activeFailureCount ? "!" : "";
    sphere.innerHTML = `<span>${orbSymbol ? `<b class="account-import-progress__symbol" aria-hidden="true">${orbSymbol}</b>` : ""}${esc(orbValue)}</span>`;
    const visibleBatch = S.accountImportBatches.get(`${S.accountImport?.source}:import`)
      || S.accountImportBatches.get(S.accountImport?.source);
    if (visibleBatch?.state === S.accountImport && S.accountImport?.submitting) {
      $("#account-import-count").textContent = `导入中 ${visibleBatch.processed} / ${visibleBatch.total}`;
    }
    if (!details.hidden) {
      $("#account-import-progress-body").innerHTML = batches.map((batch) => {
        const scanning = ["scanning", "checking_login", "waiting_page", "checking_directory"].includes(batch.phase);
      const batchLabel = batch.phase === "checking_login" ? `正在检查登录 · ${elapsedLabel(batch.startedAt)}`
          : batch.phase === "waiting_page" ? `等待下一页 · 已找到 ${batch.found || 0} 条 · ${elapsedLabel(batch.startedAt)}`
            : batch.phase === "session_unconfirmed" ? "登录状态暂无法确认"
              : batch.phase === "cancelled" ? "任务已取消"
                : batch.phase === "scan_complete"
                  ? (batch.state?.step === "folders"
                    ? `收藏目录已读取 · 共 ${batch.state.folders?.length || 0} 项`
                    : `已找到 ${batch.found || 0} 条`)
                : scanning ? `已找到 ${batch.found || 0} 条 · ${elapsedLabel(batch.startedAt)}`
                  : `已处理 ${batch.processed || 0} / ${batch.total || 0} 条 · ${elapsedLabel(batch.startedAt)}`;
        const status = batch.phase === "pausing" ? "正在暂停"
          : batch.phase === "paused" ? "已暂停"
            : batch.phase === "needs_verification" ? "需要验证"
                : batch.phase === "session_unconfirmed" ? "暂无法确认登录状态"
                  : batch.phase === "cancelled" ? "已取消"
            : batch.phase === "platform_limit" ? "平台暂时限制读取"
              : batch.phase === "consecutive_failures" ? "连续读取失败，已暂停"
                : batch.phase === "cooling" && batch.cooldownLabel ? `冷却中 · 剩余 ${batch.cooldownRemaining || 0} 秒`
                      : batch.phase === "partial" ? "部分完成"
                        : batch.phase === "scan_expired" ? "扫描已过期"
                          : batch.phase === "stopped" ? "已停止"
                            : batch.phase === "failed" ? "导入失败" : "";
        const canCheck = batch.source === "xiaohongshu" && !batch.items
          && ["needs_verification", "needs_login", "session_unconfirmed"].includes(batch.phase);
        const canToggle = batch.source === "xiaohongshu" && ["checking_login", "scanning", "waiting_page", "checking_directory", "importing", "cooling", "pausing", "paused", "partial", "platform_limit"].includes(batch.phase)
          && !(batch.items && ["partial", "completed", "needs_login", "needs_verification", "platform_limit"].includes(batch.phase));
        const itemRows = (batch.items || []).map((item) => `
          <div class="account-import-progress__item" data-status="${esc(item.status)}">
            <strong>${esc(item.title)}</strong><span>${esc(item.url)}</span>
            <span>${accountImportItemLabels[item.status] || "待核对"}</span>
            ${item.importError
              ? `<span title="${esc(item.importError.message || "")}">${esc(item.importError.label || item.importError.stage)}</span>`
              : item.reason ? `<span>${esc(item.reason)}</span>` : ""}
            ${(item.history || []).map((reason) => `<span>此前失败：${esc(reason)}</span>`).join("")}
            ${item.status === "unknown" && batch.items ? `<button class="btn btn--mini btn--outline" type="button" data-act="account-import-reconcile" data-source="${esc(batch.source)}" data-candidate-id="${esc(item.candidateId)}" ${item.reconciling ? "disabled" : ""}>${item.reconciling ? "核对中" : "核对结果"}</button>` : ""}
          </div>`).join("");
        const unknownCount = (batch.items || []).filter((item) => item.status === "unknown").length;
        const terminal = ["completed", "failed", "stopped", "scan_expired", "cancelled"].includes(batch.phase)
          || Boolean(batch.items && batch.phase === "partial");
        const actions = [
          batch.source === "xiaohongshu" && window.chrome?.webview ? `<button class="btn btn--outline" type="button" data-act="account-import-xhs-open-browser">打开小红书</button>` : "",
          batch.source === "xiaohongshu" && batch.items && ["needs_verification", "needs_login", "platform_limit", "consecutive_failures"].includes(batch.phase) ? `<button class="btn btn--primary" type="button" data-act="account-import-intervention-show" data-task-id="${esc(batch.taskId || "")}">处理提醒</button>` : "",
          canCheck ? `<button class="btn btn--outline" type="button" data-act="account-import-task-check" data-source="${esc(batch.state.source)}" data-task-id="${esc(batch.taskId || "")}" ${batch.sessionCheckPending ? "disabled" : ""}>${batch.sessionCheckPending ? "检查中…" : "检查登录"}</button>` : "",
          canToggle ? `<button class="btn btn--outline" type="button" data-act="account-import-task-toggle" data-source="${esc(batch.state.source)}" data-task-id="${esc(batch.taskId || "")}">${batch.phase === "paused" ? "继续" : batch.phase === "pausing" ? "正在暂停" : ["partial", "platform_limit"].includes(batch.phase) ? "重新扫描" : "暂停"}</button>` : "",
          ["importing", "cooling"].includes(batch.phase) && batch.items ? `<button class="btn btn--quiet" type="button" data-act="${batch.source === "xiaohongshu" ? "account-import-xhs-stop" : "account-import-bili-stop"}" data-source="${esc(batch.source)}" data-task-id="${esc(batch.taskId || "")}" ${batch.stopRequested ? "disabled" : ""}>${batch.stopRequested ? "正在停止" : "停止导入"}</button>` : "",
          batch.source === "xiaohongshu" && batch.phase === "pausing" && batch.items ? `<button class="btn btn--quiet" type="button" data-act="account-import-xhs-stop" data-source="xiaohongshu" data-task-id="${esc(batch.taskId || "")}" ${batch.stopRequested ? "disabled" : ""}>${batch.stopRequested ? "正在停止" : "停止导入"}</button>` : "",
          batch.source !== "xiaohongshu" && ["paused", "needs_login", "needs_verification", "platform_limit"].includes(batch.phase) ? `<button class="btn btn--primary" type="button" data-act="account-import-bili-continue" data-source="${esc(batch.source)}">继续</button>` : "",
          batch.source !== "xiaohongshu" && ["paused", "needs_login", "needs_verification", "platform_limit"].includes(batch.phase) ? `<button class="btn btn--quiet" type="button" data-act="account-import-bili-end" data-source="${esc(batch.source)}">结束</button>` : "",
          batch.source === "xiaohongshu" && ["paused", "needs_verification", "needs_login", "platform_limit", "consecutive_failures"].includes(batch.phase) && batch.items ? `<button class="btn btn--quiet" type="button" data-act="account-import-xhs-end" data-source="xiaohongshu" data-task-id="${esc(batch.taskId || "")}">结束</button>` : "",
          batch.items && batch.failures.length && ["failed", "partial"].includes(batch.phase) ? `<button class="btn btn--primary" type="button" data-act="${batch.source === "xiaohongshu" ? "account-import-xhs-retry" : "account-import-bili-retry"}" data-source="${esc(batch.source)}" data-task-id="${esc(batch.taskId || "")}">重试失败项</button>` : "",
          batch.phase === "scan_expired" || batch.source === "xiaohongshu" && batch.phase === "consecutive_failures" ? `<button class="btn btn--primary" type="button" data-act="account-import-rescan" data-source="${esc(batch.source)}" data-task-id="${esc(batch.taskId || "")}" ${batch.rescanInProgress ? "disabled" : ""}>重新扫描</button>` : "",
          batch.created + batch.reused ? `<button class="btn btn--outline" type="button" data-act="account-import-view-tasks">查看任务</button>` : "",
          terminal ? `<button class="btn btn--quiet" type="button" data-act="account-import-batch-confirm" data-source="${esc(batch.source)}" data-task-id="${esc(batch.taskId || "")}">确定</button>` : "",
          !batch.linkImport && !batch.state.submitting && S.accountImport !== batch.state ? `<button class="btn btn--outline" type="button" data-act="account-import-reopen" data-source="${esc(batch.state.source)}" data-task-id="${esc(batch.taskId || "")}">返回导入列表</button>` : "",
        ].filter(Boolean).join("");
        return `<section class="account-import-progress__batch">
          <strong>${esc(batch.state.title)} · ${batchLabel}</strong>
          ${batch.phase === "scanning" || batch.phase === "scan_complete"
            ? `<div>已找到 ${batch.found || 0}${batch.total ? ` / ${batch.total}` : ""} 条</div>`
            : batch.total ? `<div>已入队 ${batch.created} · 已存在 ${batch.reused} · 失败 ${batch.failures.length}${unknownCount ? ` · 待核对 ${unknownCount}` : ""}</div>` : ""}
          ${status ? `<div>${status}${batch.reason ? ` · ${esc(batch.reason)}` : ""}</div>` : ""}
          ${batch.current || batch.currentTitle ? `<div>${esc(batch.current || batch.currentTitle)}</div>` : ""}
          ${batch.paused ? `<div>已暂停 · ${esc(batch.paused)}</div>` : ""}
          ${itemRows || (batch.failures || []).map(({ title, message }) => `<div>${esc(title)} · ${esc(message)}</div>`).join("")}
          ${actions ? `<div class="account-import-progress__actions">${actions}</div>` : ""}
        </section>`;
      }).join("");
    }
  }

  async function importXhsCandidate(state, item, operationId, batch = null) {
    const noteId = item.id || xhsNoteId(item.url);
    const sourceItem = item.sourceItem || item;
    let note;
    try {
      const preReadNote = item.preReadNote;
      delete item.preReadNote;
      if (preReadNote?.inaccessible) return { inaccessible: true, reason: preReadNote.error.message };
      if (preReadNote?.error) throw preReadNote.error;
      const read = preReadNote || (batch?.linkImport
        ? await requestDesktopShell("xiaohongshu", "read_note_link", null, {
          operationId, url: item.url, currentPage: item.currentPage,
        }, { timeoutMs: 45000, accepted: ["CONNECTED", "INACCESSIBLE"] })
        : await requestDesktopShell("xiaohongshu", "read_note", null, {
        operationId,
        url: item.url,
        scope: state.activeAlbumId ? "album" : "notes",
        albumId: state.activeAlbumId || null,
      }, { timeoutMs: 45000, accepted: ["CONNECTED", "INACCESSIBLE"] }));
      if (read.status === "INACCESSIBLE")
        return { inaccessible: true, reason: read.message || "不可访问" };
      note = read.note || {};
      if (note.media_type === "video" && !String(note.video_url || "").trim()) {
        throw new Error("无法读取小红书视频，请重试");
      }
      if (!String(note.text || "").trim()
        && !String(note.video_url || "").trim()
        && !(Array.isArray(note.image_urls) && note.image_urls.length)
        && !String(note.thumbnail_url || "").trim()) throw new Error("正文与媒体均不可用");
      if (batch?.linkImport && note.title) item.title = note.title;
      if (typeof read.collectionRestored === "boolean") {
        traceXhsFavorites(operationId,
          read.collectionRestored ? "restore_complete" : "restore_failed", { noteId });
      }
      if (batch?.cancelRequested) return { cancelled: true };
    } catch (error) {
      if (batch?.cancelRequested) return { cancelled: true };
      item.importError = { stage: "笔记读取失败", message: error.message };
      sourceItem.importError = item.importError;
      traceXhsFavorites(operationId, "read_failed", { noteId });
      throw error;
    }
    try {
      if (batch) batch.backendSubmitStarted = true;
      item.submissionPayload = {
        submission_item_id: xhsOperationId(),
        xiaohongshu_source: {
          url: batch?.linkImport ? note.url : item.url || note.url,
          title: note.title || item.title || "",
          author: note.author || item.author || null,
          text: note.text,
          thumbnail_url: note.thumbnail_url || item.thumbnail_url || null,
          image_urls: Array.isArray(note.image_urls) ? note.image_urls : [],
          video_url: note.video_url || null,
          media_type: note.media_type || "unknown",
        },
        duplicate_action: "reuse",
        ...batch?.settings,
      };
      const result = await post("/imports/local", item.submissionPayload, { "X-Xhs-Operation-Id": operationId });
      delete item.submissionPayload;
      return result;
    } catch (error) {
      const rejected = [404, 409, 422].includes(error.status);
      if (rejected) delete item.submissionPayload;
      if (batch) batch.backendSubmitUncertain = !rejected;
      item.importError = { stage: "本地导入失败", message: error.message };
      sourceItem.importError = item.importError;
      traceXhsFavorites(operationId, "import_failed", { noteId });
      throw error;
    } finally {
      if (batch) batch.backendSubmitStarted = false;
    }
  }

  async function submitAccountImport() {
    const state = S.accountImport;
    if (!state || state.submitting || state.confirming
      || S.accountImportBatches.get(state.source)?.state.submitting) return;
    if (state.rescanBatch) return toast("重扫结果已更新原批次，请从进度继续");
    const currentBatch = S.accountImportBatches.get(state.source);
    const canResume = state.source !== "xiaohongshu" && currentBatch?.state === state
      && (["paused", "needs_login", "needs_verification", "platform_limit"].includes(currentBatch.phase)
        || currentBatch.retryRequested);
    const runBilibiliBatch = async (batch) => {
      if (batch.processing) return;
      if (batch.retryRequested) {
        batch.retryItems = batch.items.filter((item) => item.status === "failed");
        if (!batch.retryItems.length || batch.phase === "scan_expired") return;
        for (const item of batch.retryItems) item.history = [...(item.history || []), item.reason].filter(Boolean);
        batch.failures = batch.failures.filter((failure) => !batch.retryItems.some((item) => item.candidateId === failure.candidateId));
        batch.retryRequested = false;
        batch.retryRun = true;
        batch.nextIndex = 0;
      }
      batch.processing = true;
      batch.phase = "importing";
      batch.reason = "";
      batch.stopRequested = false;
      batch.startedAt ||= Date.now();
      state.submitting = true;
      try {
        renderAccountImport();
        renderAccountImportProgress();
        const activeItems = batch.retryItems || batch.items;
        while (batch.nextIndex < activeItems.length) {
          if (batch.stopRequested) {
            batch.phase = "stopped";
            batch.reason = "已按要求停止";
            break;
          }
          const item = activeItems[batch.nextIndex];
          const sourceItem = item.sourceItem;
          batch.current = item.title;
          item.status = "importing";
          item.reason = "";
          sourceItem.duplicate_status = "processing";
          sourceItem.importError = null;
          renderAccountImportProgress();
          try {
            item.submissionItemId ||= xhsOperationId();
            item.submissionPayload = {
              ...batch.settings,
              scan_id: batch.scanId, candidate_ids: [item.candidateId],
              submission_item_id: item.submissionItemId,
            };
            const response = await post("/imports/bilibili/scans/confirm", item.submissionPayload);
            const accepted = Array.isArray(response?.accepted) ? response.accepted : [];
            const skipped = Array.isArray(response?.skipped)
              ? response.skipped.filter((url) => url === item.url) : [];
            const failed = Array.isArray(response?.failed)
              ? response.failed.filter((result) => result?.url === item.url) : [];
            if (accepted.length + skipped.length + failed.length !== 1) {
              const acceptedJobId = accepted.length === 1 ? accepted[0]?.job?.id || accepted[0]?.id : null;
              if (acceptedJobId) item.uncertainJobId = String(acceptedJobId);
              item.status = "unknown";
              item.reason = "无法核对当前条目的入队结果";
              sourceItem.duplicate_status = "unknown";
              sourceItem.importError = { stage: "结果待核对", message: item.reason };
              if (!batch.retryRun) batch.processed += 1;
              batch.nextIndex += 1;
              batch.phase = "failed";
              batch.reason = item.reason;
            } else if (accepted.length === 1) {
              item.status = "queued";
              sourceItem.duplicate_status = "queued";
              sourceItem.importError = null;
              lockAccountImportCandidateRow(state, sourceItem);
              batch.created += 1;
              if (!batch.retryRun) batch.processed += 1;
              batch.nextIndex += 1;
            } else if (skipped.length === 1) {
              item.status = "existing";
              sourceItem.duplicate_status = "existing";
              sourceItem.importError = null;
              lockAccountImportCandidateRow(state, sourceItem);
              batch.reused += 1;
              if (!batch.retryRun) batch.processed += 1;
              batch.nextIndex += 1;
            } else {
              item.status = "failed";
              item.reason = failed[0].reason || "导入失败";
              sourceItem.duplicate_status = "failed";
              sourceItem.importError = { stage: "导入失败", message: item.reason };
              batch.failures.push({ candidateId: item.candidateId, key: item.key, url: item.url, title: item.title, message: item.reason });
              if (!batch.retryRun) batch.processed += 1;
              batch.nextIndex += 1;
            }
          } catch (error) {
            batch.current = "";
            if (error.detail === "scan_not_found") {
              item.status = "not_submitted";
              item.reason = "扫描已过期，请重新扫描";
              sourceItem.duplicate_status = item.originalDuplicateStatus;
              batch.phase = "scan_expired";
              batch.reason = item.reason;
              for (const remaining of activeItems.slice(batch.nextIndex)) {
                if (remaining.status === "pending") {
                  remaining.status = "not_submitted";
                  remaining.sourceItem.duplicate_status = remaining.originalDuplicateStatus;
                }
              }
              break;
            }
            const errorDetail = String(error.detail || "").toLowerCase();
            if (error.status === 422) {
              item.status = "failed";
              item.reason = error.message || "候选不可导入";
              sourceItem.duplicate_status = "failed";
              sourceItem.importError = { stage: "导入失败", message: item.reason };
              batch.failures.push({ candidateId: item.candidateId, key: item.key, url: item.url, title: item.title, message: item.reason });
              if (!batch.retryRun) batch.processed += 1;
              batch.nextIndex += 1;
            } else if (error.status === 401 || error.status === 403 || error.status === 429
              || /login_required|not_connected|session_expired|verification_required|captcha|risk_control|rate.?limit|too_many_requests/.test(errorDetail)) {
              item.status = "not_submitted";
              item.reason = error.status === 429 ? "平台暂时限制，请稍后继续" : "请处理登录或验证后继续";
              sourceItem.duplicate_status = item.originalDuplicateStatus;
              batch.phase = error.status === 429 || /rate.?limit|too_many_requests/.test(errorDetail) ? "platform_limit"
                : /verification_required|captcha|risk_control|验证/.test(errorDetail) ? "needs_verification" : "needs_login";
              batch.reason = item.reason;
            for (const remaining of activeItems.slice(batch.nextIndex + 1)) {
              if (remaining.status === "pending") {
                remaining.status = "not_submitted";
                remaining.reason = item.reason;
                remaining.sourceItem.duplicate_status = remaining.originalDuplicateStatus;
              }
            }
              break;
            } else {
              item.status = "unknown";
              item.reason = error.message || "无法确认导入结果";
              sourceItem.duplicate_status = "unknown";
              sourceItem.importError = { stage: "结果待核对", message: item.reason };
              if (!batch.retryRun) batch.processed += 1;
              batch.nextIndex += 1;
              batch.phase = "failed";
              batch.reason = item.reason;
              for (const remaining of activeItems.slice(batch.nextIndex)) {
                if (remaining.status === "pending") remaining.status = "not_submitted";
              }
              break;
            }
          }
          batch.current = "";
          renderAccountImportProgress();
          if (["failed", "scan_expired", "needs_login", "needs_verification", "platform_limit"].includes(batch.phase)) break;
          if (batch.stopRequested) {
            batch.phase = "stopped";
            batch.reason = "已按要求停止";
            break;
          }
          if (S.route === "tasks" && ["queued", "existing"].includes(item.status)) {
            void syncJobsAfterMutation({ quiet: true });
          }
        }
        if (batch.phase === "importing") batch.phase = batch.nextIndex >= activeItems.length
          ? (batch.failures.length || batch.items.some((item) => item.status === "unknown") ? "failed" : "completed") : "stopped";
        if (["stopped", "scan_expired", "failed"].includes(batch.phase)) {
          for (const remaining of activeItems.slice(batch.nextIndex)) {
            if (remaining.status === "pending") {
              remaining.status = "not_submitted";
              remaining.sourceItem.duplicate_status = remaining.originalDuplicateStatus;
            }
          }
        }
        if (batch.created + batch.reused) void syncJobsAfterMutation({ quiet: true });
      } catch (error) {
        batch.phase = "failed";
        batch.reason = error.message || "导入过程中发生错误";
        toast(batch.reason);
      } finally {
        batch.current = "";
        batch.processing = false;
        state.submitting = false;
        const pausedPhases = ["paused", "needs_login", "needs_verification", "platform_limit"];
        if (!pausedPhases.includes(batch.phase)) {
          batch.retryRun = false;
          batch.retryItems = null;
        }
        if (S.accountImport === state) {
          try {
            if (!["paused", "needs_login", "needs_verification", "platform_limit"].includes(batch.phase)) closeAccountImport();
            else renderAccountImport();
          } catch (error) {
            batch.reason ||= error.message || "导入界面更新失败";
          }
        }
        try {
          renderAccountImportProgress();
        } catch (error) {
          batch.reason ||= error.message || "进度界面更新失败";
        }
        if (batch.phase === "completed" && batch.created + batch.reused === batch.total) {
          toast(`新建 ${batch.created} · 复用 ${batch.reused}`);
        }
      }
    };
    if (canResume) return runBilibiliBatch(currentBatch);
    const picked = visibleAccountImportCandidates(state).filter((item) =>
      item.selectable !== false && state.selected.has(accountImportCandidateKey(state, item))).reverse();
    if (!picked.length) return;
    const isXhs = state.source === "xiaohongshu";
    if (isXhs && picked.length >= 61 && state.waveConfirmedCount !== picked.length) {
      xhsImportReminder = { kind: "wave_confirm", state, count: picked.length };
      renderXhsImportReminder();
      return;
    }
    if (isXhs) state.waveConfirmedCount = 0;
    const selectionSnapshot = JSON.stringify(picked.map((item) => [
      accountImportCandidateKey(state, item), item.url || "", item.title || "",
    ]));
    state.confirming = true;
    renderAccountImport();
    let settings;
    try {
      settings = await requestImportSettings({
        showVision: !isXhs || picked.some((item) => item.type === "video"),
      });
    } finally {
      state.confirming = false;
      if (S.accountImport === state) renderAccountImport();
    }
    if (!settings) return;
    const currentPicked = visibleAccountImportCandidates(state).filter((item) =>
      item.selectable !== false && state.selected.has(accountImportCandidateKey(state, item))).reverse();
    if (S.accountImport !== state || JSON.stringify(currentPicked.map((item) => [
      accountImportCandidateKey(state, item), item.url || "", item.title || "",
    ])) !== selectionSnapshot) {
      return toast("链接已更改，请重新确认");
    }
    const operationId = isXhs ? xhsOperationId() : null;
    const started = performance.now();
    const batchItems = snapshotAccountImportItems(state, picked).map((item) => ({
      ...item,
      ...(isXhs ? {} : { submissionItemId: xhsOperationId() }),
    }));
    if (isXhs) {
      const batch = {
        source: state.source, state, items: batchItems, nextIndex: 0,
        settings: Object.freeze({ ...settings }),
        total: picked.length, processed: 0, created: 0, reused: 0, failures: [],
        phase: "importing", taskId: xhsOperationId(), runId: xhsOperationId(),
        operationId, scanTask: state.xhsScanTask || null, startedAt: Date.now(),
        pauseRequested: false, rateTier: accountImportTier(picked.length).name,
      };
      state.xhsImportBatch = batch;
      S.accountImportBatches.set(state.source, batch);
      state.submitting = true;
      trackUsage({ intake_account_scan_submit: 1 });
      traceXhsFavorites(operationId, "import_start", { count: picked.length });
      syncXhsTaskStatus(batch, "importing");
      batch.progressTimer = setInterval(() => renderAccountImportProgress(), 1000);
      renderAccountImport();
      renderAccountImportProgress();
      await continueAccountImport(batch, started);
      return;
    }
    const batchKey = state.step === "scanning" ? `${state.source}:import` : state.source;
    const prevBatch = S.accountImportBatches.get(batchKey);
    if (prevBatch?.completedTimer) clearTimeout(prevBatch.completedTimer);
    const batch = {
      source: batchKey, state, items: batchItems, scanId: state.scanId,
      settings: Object.freeze({ ...settings }), nextIndex: 0,
      total: picked.length, processed: 0, created: 0, reused: 0, failures: [],
      phase: "importing", startedAt: Date.now(),
    };
    S.accountImportBatches.set(batchKey, batch);
    trackUsage({ intake_account_scan_submit: 1 });
    return runBilibiliBatch(batch);
  }

  async function reconcileXhsUnknown(candidateId) {
    const batch = S.accountImportBatches.get("xiaohongshu");
    const item = batch?.items?.find((entry) => entry.candidateId === candidateId && entry.status === "unknown");
    if (!item || item.reconciling || !item.submissionPayload) return;
    item.reconciling = true;
    renderAccountImportProgress();
    try {
      const result = await post("/imports/local", item.submissionPayload, {
        "X-Xhs-Operation-Id": batch.operationId,
      });
      if (S.accountImportBatches.get("xiaohongshu") !== batch) return;
      delete item.submissionPayload;
      const sourceItem = item.sourceItem || item;
      item.status = result.reused ? "existing" : "queued";
      if (result.reused) batch.reused += 1;
      else batch.created += 1;
      item.reason = "";
      item.importError = null;
      sourceItem.duplicate_status = item.status;
      sourceItem.importError = null;
      lockAccountImportCandidateRow(batch.state, sourceItem);
      if (!batch.items.some((entry) => entry.status === "unknown")) {
        batch.reason = "";
        if (batch.items.every((entry) => ["queued", "existing", "failed", "inaccessible"].includes(entry.status))) {
          batch.phase = batch.failures.length ? "partial" : "completed";
        }
      }
      syncXhsTaskStatus(batch, batch.phase, { reason: batch.reason });
      await syncJobsAfterMutation({ quiet: true });
    } catch (error) {
      item.reason = `核对失败：${error.message}`;
    } finally {
      item.reconciling = false;
      renderAccountImportProgress();
    }
  }

  async function reconcileBilibiliUnknown(source, candidateId) {
    const batch = S.accountImportBatches.get(source);
    const item = batch?.items?.find((entry) => entry.candidateId === candidateId && entry.status === "unknown");
    if (!item || item.reconciling) return;
    if (!item.uncertainJobId && !item.submissionPayload?.submission_item_id) {
      item.reason = "未收到可核对的任务编号，结果仍待核对";
      renderAccountImportProgress();
      return;
    }
    item.reconciling = true;
    renderAccountImportProgress();
    try {
      let outcome, failure;
      if (item.uncertainJobId) {
        const job = await api(`/jobs/${encodeURIComponent(item.uncertainJobId)}`);
        if (job.source_url === item.url && String(job.id) === item.uncertainJobId) outcome = "queued";
      } else {
        const result = await post("/imports/bilibili/scans/confirm", item.submissionPayload);
        const accepted = result?.accepted || [];
        const skipped = result?.skipped || [];
        const failed = result?.failed || [];
        if (accepted.length + skipped.length + failed.length === 1) {
          if (accepted[0]?.job?.id) outcome = "queued";
          else if (skipped[0] === item.url) outcome = "existing";
          else if (failed[0]?.url === item.url) {
            outcome = "failed";
            failure = failed[0].reason || "导入失败";
          }
        }
      }
      if (S.accountImportBatches.get(source) !== batch) return;
      if (outcome) {
        delete item.submissionPayload;
        item.status = outcome;
        item.reason = failure || "";
        item.sourceItem.duplicate_status = item.status;
        item.sourceItem.importError = failure ? { stage: "导入失败", message: failure } : null;
        if (failure) {
          batch.failures.push({ candidateId, key: item.key, url: item.url, title: item.title, message: failure });
        } else {
          lockAccountImportCandidateRow(batch.state, item.sourceItem);
          if (outcome === "existing") batch.reused += 1;
          else batch.created += 1;
        }
        batch.reason = "";
        if (batch.items.every((entry) => ["queued", "existing", "failed"].includes(entry.status))) {
          batch.phase = batch.failures.length ? "failed" : "completed";
        }
        await syncJobsAfterMutation({ quiet: true });
      } else {
        item.reason = "未找到与本次响应对应的任务，结果仍待核对";
      }
    } catch (error) {
      item.reason = `核对失败：${error.message || "任务列表暂不可用"}`;
    } finally {
      item.reconciling = false;
      renderAccountImportProgress();
    }
  }

  async function continueAccountImport(batch, started = performance.now()) {
    if (batch.processing) return;
    if (batch.retryRequested) {
      batch.retryItems = batch.items.filter((item) => item.status === "failed");
      if (!batch.retryItems.length) return;
      for (const item of batch.retryItems) item.history = [...(item.history || []), item.reason].filter(Boolean);
      batch.failures = batch.failures.filter((failure) => !batch.retryItems.some((item) => item.candidateId === failure.candidateId));
      batch.retryRequested = false;
      batch.retryRun = true;
      batch.nextIndex = 0;
      batch.rateTier = accountImportTier(batch.retryItems.length).name;
    }
    batch.processing = true;
    const state = batch.state;
    const activeItems = batch.retryItems || batch.items;
    batch.rateTier ||= accountImportTier(activeItems.length).name;
    let shellFailed = 0;
    let importFailed = 0;
    try {
      while (batch.nextIndex < activeItems.length) {
        if (batch.stopRequested) {
          batch.phase = "stopped";
          batch.reason = "已按要求停止";
          break;
        }
        if (batch.cancelRequested) {
          batch.phase = "cancelled";
          batch.reason = "已关闭小红书窗口，当前任务已取消";
          break;
        }
        if (batch.pauseRequested) {
          batch.phase = "paused";
          batch.reason = "已在当前笔完成后暂停";
          break;
        }
        if (batch.nextIndex > 0 || batch.recoveryPending) {
          const tier = accountImportTier(activeItems.length, batch.rateTier);
          let cooldown;
          let label = "";
          if (batch.recoveryPending) {
            cooldown = randomDelay(batch, 3000, 5000);
            label = "验证后缓冲";
          } else if (tier.name === "T2" && batch.nextIndex % 15 === 0) {
            cooldown = randomDelay(batch, 8000, 12000);
            label = "短休";
          } else if (tier.waveSize && batch.nextIndex % tier.waveSize === 0) {
            cooldown = randomDelay(batch, tier.cooldown[0], tier.cooldown[1]);
            label = `${Math.floor(batch.nextIndex / tier.waveSize)} 波`;
          } else {
            cooldown = randomDelay(batch, tier.interval[0], tier.interval[1]);
          }
          if (label && label !== "验证后缓冲") {
            toast(`已完成第 ${Math.ceil(batch.nextIndex / (tier.waveSize || 15))} 波（${batch.nextIndex}/${activeItems.length}），冷却 ${Math.ceil(cooldown / 1000)} 秒后继续`, { duration: 3000 });
          }
          if (!await waitAccountImportDelay(batch, cooldown, label)) {
            batch.phase = batch.stopRequested ? "stopped" : "paused";
            batch.reason = batch.stopRequested ? "已按要求停止" : "已暂停";
            break;
          }
          if (label === "短休"
            && !await waitAccountImportDelay(batch, randomDelay(batch, tier.interval[0], tier.interval[1]))) {
            batch.phase = batch.stopRequested ? "stopped" : "paused";
            batch.reason = batch.stopRequested ? "已按要求停止" : "已暂停";
            break;
          }
          if (label === "验证后缓冲") batch.recoveryPending = false;
          batch.phase = "importing";
          batch.cooldownUntil = 0;
        }
        const item = activeItems[batch.nextIndex];
        const sourceItem = item.sourceItem || item;
        const id = item.key || accountImportCandidateKey(state, item);
        const title = item.title;
        batch.current = title;
        batch.phase = "importing";
        item.importError = null;
        item.status = "importing";
        item.reason = "";
        sourceItem.importError = null;
        sourceItem.duplicate_status = "processing";
        batch.backendSubmitStarted = false;
        batch.backendSubmitUncertain = false;
        syncXhsTaskStatus(batch, "importing");
        renderAccountImport();
        renderAccountImportProgress();
        try {
          const result = await importXhsCandidate(state, item, batch.operationId, batch);
          if (result.cancelled) {
            item.status = "not_submitted";
            item.reason = "已停止，当前条目未提交";
            sourceItem.duplicate_status = "new";
            batch.phase = "cancelled";
            batch.reason = "已关闭小红书窗口，当前任务已取消";
            break;
          }
          if (result.inaccessible) {
            item.status = "inaccessible";
            item.reason = result.reason || "不可访问";
            item.importError = { stage: "不可访问", label: "不可访问", message: item.reason };
            sourceItem.importError = item.importError;
            sourceItem.duplicate_status = item.originalDuplicateStatus;
            batch.nextIndex += 1;
            if (!batch.retryRun) batch.processed += 1;
            renderAccountImport();
            renderAccountImportProgress();
            continue;
          }
          traceXhsFavorites(batch.operationId, result.reused ? "reused" : "created", {
            noteId: item.id || xhsNoteId(item.url), jobId: result.job.id,
          });
          if (result.reused) {
            batch.reused += 1;
            item.status = "existing";
            sourceItem.duplicate_status = "existing";
          } else {
            batch.created += 1;
            item.status = "queued";
            sourceItem.duplicate_status = "queued";
          }
          batch.consecutiveReadFailures = 0;
          item.reason = "";
          item.importError = null;
          sourceItem.importError = null;
          lockAccountImportCandidateRow(state, sourceItem);
          batch.nextIndex += 1;
          if (!batch.retryRun) batch.processed += 1;
        } catch (error) {
          if (batch.cancelRequested) {
            batch.phase = "cancelled";
            batch.reason = "已关闭小红书窗口，当前任务已取消";
            break;
          }
          const errorDetail = String(error.detail || "").toLowerCase();
          const phoneQrPrompt = error.status === "PHONE_QR_PROMPT" || error.observation === "phone_qr_prompt";
          const needsVerification = phoneQrPrompt || ["VERIFY_REQUIRED", "RISK_CONTROLLED"].includes(error.status)
            || /verify_required|risk_controlled|verification_required|captcha/.test(errorDetail);
          const needsLogin = error.status === 401
            || ["LOGIN_REQUIRED", "NOT_CONNECTED", "EXPIRED"].includes(error.status)
            || /not_connected|login_required|session_expired/.test(errorDetail);
          const platformLimit = [412, 429, "PLATFORM_LIMIT"].includes(error.status) || /rate.?limit|too_many_requests/.test(errorDetail);
          const needsIntervention = needsVerification || needsLogin || platformLimit;
          if (batch.linkImport && needsIntervention) item.currentPage = false;
          const uncertain = Boolean(batch.backendSubmitUncertain);
          const isXhsReadFailure = batch.source === "xiaohongshu"
            && item.importError?.stage === "笔记读取失败" && !needsIntervention && !uncertain;
          const readFailureLabels = {
            card_not_found: "未找到卡片",
            scope_invalid: "收藏范围失效",
            body_empty: "未读到正文",
            bridge_timeout: "读取超时",
          };
          const label = isXhsReadFailure
            ? readFailureLabels[error.observation] || "笔记读取失败"
            : null;
          item.status = needsIntervention ? "pending" : uncertain ? "unknown" : "failed";
          item.reason = error.message || (uncertain ? "无法确认导入结果" : "导入失败");
          item.importError = {
            stage: needsVerification ? "需要验证" : needsLogin ? "需要登录" : platformLimit ? "平台限制" : uncertain ? "结果待核对" : item.importError?.stage || "导入失败",
            message: item.reason,
            ...(label ? { label } : {}),
          };
          sourceItem.importError = item.importError;
          const failure = { candidateId: item.candidateId, url: item.url, title, message: item.reason };
          if (batch.stopRequested) {
            if (uncertain) {
              item.status = "unknown";
              item.reason = "无法确认导入结果";
              item.importError = { stage: "结果待核对", message: item.reason };
              sourceItem.importError = item.importError;
              sourceItem.duplicate_status = "unknown";
            } else if (needsIntervention) {
              item.status = "not_submitted";
              sourceItem.duplicate_status = item.originalDuplicateStatus;
              batch.consecutiveReadFailures = 0;
            } else {
              item.status = "failed";
              sourceItem.duplicate_status = "failed";
              batch.failures.push(failure);
              if (item.importError.stage === "笔记读取失败") shellFailed += 1;
              else importFailed += 1;
              if (item.importError.stage === "笔记读取失败") batch.consecutiveReadFailures = (batch.consecutiveReadFailures || 0) + 1;
            }
            batch.nextIndex += 1;
            if (!batch.retryRun) batch.processed += 1;
            batch.pauseRequested = false;
            batch.phase = "stopped";
            batch.reason = "已按要求停止";
            break;
          }
          if (needsVerification) {
            sourceItem.duplicate_status = item.originalDuplicateStatus;
            batch.consecutiveReadFailures = 0;
            batch.pauseRequested = true;
            batch.phase = "needs_verification";
            batch.reason = item.reason || "请先完成小红书验证";
            batch.pendingVerification = true;
            batch.interventionObservation = phoneQrPrompt ? "phone_qr_prompt" : "verification_required";
            trackUsage({ account_scan_risk_paused_count: 1 });
            syncXhsTaskStatus(batch, "needs_verification", { reason: batch.reason });
            showXhsImportReminder(batch, "needs_verification");
            break;
          }
          if (needsLogin || platformLimit) {
            sourceItem.duplicate_status = item.originalDuplicateStatus;
            batch.consecutiveReadFailures = 0;
            batch.pauseRequested = true;
            batch.phase = needsLogin ? "needs_login" : "platform_limit";
            batch.reason = item.reason || (needsLogin ? "请登录小红书后继续" : "平台暂时限制读取");
            syncXhsTaskStatus(batch, batch.phase, { reason: batch.reason });
            batch.interventionObservation = needsLogin ? "login_required" : "platform_limit";
            showXhsImportReminder(batch, batch.phase);
            break;
          }
          if (!uncertain) batch.failures.push(failure);
          if (uncertain) {
            sourceItem.duplicate_status = "unknown";
            batch.nextIndex += 1;
            if (!batch.retryRun) batch.processed += 1;
            for (const remaining of activeItems.slice(batch.nextIndex)) {
              if (["pending", "not_submitted"].includes(remaining.status)) {
                remaining.status = "not_submitted";
                remaining.reason = "前项结果待核对，后续未提交";
                remaining.sourceItem.duplicate_status = remaining.originalDuplicateStatus;
              }
            }
            batch.phase = "partial";
            batch.reason = "导入结果待核对，后续未提交";
            break;
          }
          sourceItem.duplicate_status = "failed";
          if (item.importError.stage === "笔记读取失败") shellFailed += 1;
          else importFailed += 1;
          if (item.importError.stage === "笔记读取失败") batch.consecutiveReadFailures = (batch.consecutiveReadFailures || 0) + 1;
          else batch.consecutiveReadFailures = 0;
          batch.nextIndex += 1;
          if (!batch.retryRun) batch.processed += 1;
          if (batch.consecutiveReadFailures >= 3) {
            batch.phase = "consecutive_failures";
            batch.reason = "已连续 3 条读取失败";
            batch.pauseRequested = true;
            batch.interventionObservation = "consecutive_failures";
            showXhsImportReminder(batch, "consecutive_failures");
            break;
          }
        }
        batch.current = "";
        if (!item.importError && S.route === "tasks") await syncJobsAfterMutation({ quiet: true });
        renderAccountImportProgress();
        if (batch.cancelRequested) {
          batch.phase = "cancelled";
          batch.reason = "已关闭小红书窗口，当前任务已取消";
          break;
        }
        if (batch.stopRequested) {
          batch.phase = "stopped";
          batch.reason = "已按要求停止";
          for (const remaining of activeItems.slice(batch.nextIndex)) {
            if (["pending", "not_submitted"].includes(remaining.status)) {
              remaining.status = "not_submitted";
              remaining.reason = "已停止，未提交";
              remaining.sourceItem.duplicate_status = remaining.originalDuplicateStatus;
            }
          }
          break;
        }
        if (batch.pauseRequested) {
          batch.phase = "paused";
          batch.reason = "已在当前笔完成后暂停";
          break;
        }
      }
      if (batch.cancelRequested) {
        batch.cancelled = true;
        batch.phase = "cancelled";
        batch.reason ||= "已关闭小红书窗口，当前任务已取消";
      } else if (!["paused", "needs_verification", "needs_login", "platform_limit", "consecutive_failures", "stopped"].includes(batch.phase)) {
        const hasUnknown = batch.items.some((item) => item.status === "unknown");
        if (batch.failures.length) {
          batch.phase = "partial";
          batch.reason = "部分导入失败";
        } else if (hasUnknown) {
          batch.phase = "partial";
          batch.reason = "导入结果待核对";
        } else {
          batch.phase = "completed";
          batch.reason = "导入完成";
        }
      }
      if (batch.phase === "stopped") {
        for (const remaining of activeItems.slice(batch.nextIndex)) {
          if (["pending", "not_submitted"].includes(remaining.status)) {
            remaining.status = "not_submitted";
            remaining.reason = "已停止，未提交";
            remaining.sourceItem.duplicate_status = remaining.originalDuplicateStatus;
          }
        }
      }
    } finally {
      batch.processing = false;
      batch.current = "";
      state.submitting = false;
      const pausedPhases = ["paused", "needs_verification", "needs_login", "platform_limit", "consecutive_failures"];
      if (!pausedPhases.includes(batch.phase)) {
        batch.retryRun = false;
        batch.retryItems = null;
      }
      if (batch.progressTimer) clearInterval(batch.progressTimer);
      batch.progressTimer = null;
      traceXhsFavorites(batch.operationId, "import_end", {
        created: batch.created, reused: batch.reused, shellFailed, importFailed,
        ms: Math.round(performance.now() - started),
      });
      if (!batch.cancelRequested) syncXhsTaskStatus(batch, batch.phase, { reason: batch.reason || "" });

      const scanTask = batch.scanTask;
      const keepImportBatch = ["paused", "needs_verification", "needs_login", "platform_limit", "consecutive_failures"].includes(batch.phase);
      if (!batch.items && !batch.cancelRequested && !keepImportBatch && scanTask && !scanTask.cancelled
        && ["paused", "partial", "needs_verification", "needs_login", "session_unconfirmed"].includes(scanTask.phase)) {
        scanTask.state.xhsScanTask = scanTask;
        S.accountImportBatches.set("xiaohongshu", scanTask);
        syncXhsTaskStatus(scanTask, scanTask.phase, { reason: scanTask.reason || "" });
      }
      if (S.accountImport === state) {
        if (["completed", "partial", "stopped", "cancelled"].includes(batch.phase)) {
          S.accountImport = null;
          renderAccountImport();
        } else renderAccountImport();
      }
      renderAccountImportProgress();
      const outcome = batch.phase === "cancelled" ? " · 已取消"
        : batch.phase === "paused" ? " · 已暂停"
        : batch.phase === "needs_verification" ? " · 需要验证"
          : batch.failures.length ? ` · 失败 ${batch.failures.length}`
            : batch.items.some((item) => item.status === "unknown") ? " · 结果待核对" : "";
      toast(`新建 ${batch.created} · 复用 ${batch.reused}${outcome}`);
      if (batch.created + batch.reused || batch.cancelRequested && batch.backendSubmitUncertain) {
        batch.backendSubmitStarted = false;
        batch.backendSubmitUncertain = false;
        await syncJobsAfterMutation({ quiet: true });
      }
    }
  }

  function accountImportTier(count, forcedName = null) {
    if (forcedName === "T3保守") return { name: "T3保守", interval: [5000, 8000], waveSize: 10, cooldown: [30000, 45000] };
    const name = forcedName || (count >= 61 ? "T3" : count >= 26 ? "T2" : "T1");
    if (name === "T3") return { name, interval: [3000, 5000], waveSize: 20, cooldown: [15000, 25000] };
    if (name === "T2") return { name, interval: [2000, 3500], waveSize: 15, cooldown: [8000, 12000] };
    return { name: "T1", interval: [400, 800], waveSize: 0, cooldown: [0, 0] };
  }
  function randomDelay(batch, min, max) {
    const random = typeof batch.random === "function" ? batch.random() : Math.random();
    return Math.round(min + random * (max - min));
  }
  async function waitAccountImportDelay(batch, duration, label = "") {
    const end = Date.now() + duration;
    batch.cooldownUntil = end;
    batch.cooldownLabel = label;
    batch.phase = "cooling";
    while (Date.now() < end) {
      if (batch.pauseRequested || batch.stopRequested || batch.cancelRequested) return false;
      batch.cooldownRemaining = Math.ceil((end - Date.now()) / 1000);
      renderAccountImportProgress();
      const step = Math.min(250, end - Date.now());
      if (typeof batch.waitForDelay === "function") await batch.waitForDelay(step);
      else if (typeof window !== "undefined") await new Promise((resolve) => setTimeout(resolve, step));
      else return true;
    }
    batch.cooldownRemaining = 0;
    return !batch.pauseRequested && !batch.stopRequested && !batch.cancelRequested;
  }
  function lowerAccountImportTier(name) {
    return name === "T1" ? "T2" : name === "T2" ? "T3" : "T3保守";
  }
  function closeXhsImportReminder() {
    xhsImportReminder = null;
    const dialog = $("#xhs-import-reminder");
    if (dialog) dialog.hidden = true;
    renderAccountImportProgress();
  }
  function renderXhsImportReminder() {
    const dialog = $("#xhs-import-reminder");
    if (!dialog) return;
    if (!xhsImportReminder) { dialog.hidden = true; return; }
    dialog.hidden = false;
    const reminder = xhsImportReminder;
    const batch = reminder.batch;
    let title = "", body = "", actions = [];
    if (reminder.kind === "wave_confirm") {
      const minutes = Math.max(1, Math.ceil(reminder.count * 4 / 60));
      title = "大批量导入提醒";
      body = `本次共选 ${reminder.count} 条，将按每 20 条一波自动冷却（预计约 ${minutes} 分钟），并消耗较多总结额度，期间可能触发小红书验证。`;
      actions = [
        `<button class="btn btn--primary" type="button" data-act="account-import-wave-continue">继续导入</button>`,
        `<button class="btn btn--quiet" type="button" data-act="account-import-intervention-close">返回调整勾选</button>`,
      ];
    } else {
      const done = batch.processed || 0, total = batch.total || batch.items?.length || 0;
      const repeated = (batch.interventionCount || 0) >= 2
        ? `<p>当前账号短时间内已多次受限，建议暂停 15～30 分钟后再继续。</p>` : "";
      if (reminder.kind === "needs_verification") {
        const phone = batch.interventionObservation === "phone_qr_prompt";
        title = phone ? "该笔记要求在手机扫码查看" : "小红书需要安全验证";
        body = phone
          ? `当前笔记「${esc(batch.current || (batch.retryItems || batch.items)[batch.nextIndex]?.title || "笔记")}」受网页查看限制，整批已暂停（${done}/${total}）。`
          : `已暂停在 ${done}/${total} 条，请在小红书窗口完成验证后继续。`;
        body += repeated;
        actions = [
          `<button class="btn btn--outline" type="button" data-act="account-import-intervention-open">打开小红书验证</button>`,
          ...(repeated ? [`<button class="btn btn--primary" type="button" data-act="account-import-intervention-later">稍后继续（保留进度）</button>`] : []),
          `<button class="btn ${repeated ? "btn--outline" : "btn--primary"}" type="button" data-act="account-import-intervention-resume">验证完成，继续导入</button>`,
          ...(phone ? [`<button class="btn btn--outline" type="button" data-act="account-import-intervention-skip">跳过此条，继续下一条</button>`] : []),
          `<button class="btn btn--quiet" type="button" data-act="account-import-xhs-end">结束本次导入</button>`,
        ];
      } else if (reminder.kind === "needs_login") {
        title = "小红书登录已失效";
        body = `已暂停在 ${done}/${total} 条，请重新登录后继续。${repeated}`;
        actions = [
          `<button class="btn btn--outline" type="button" data-act="account-import-intervention-open">去登录</button>`,
          ...(repeated ? [`<button class="btn btn--primary" type="button" data-act="account-import-intervention-later">稍后继续（保留进度）</button>`] : []),
          `<button class="btn ${repeated ? "btn--outline" : "btn--primary"}" type="button" data-act="account-import-intervention-resume">已登录，继续导入</button>`,
          `<button class="btn btn--quiet" type="button" data-act="account-import-xhs-end">结束本次导入</button>`,
        ];
      } else if (reminder.kind === "platform_limit") {
        title = "小红书暂时限制读取";
        body = `已暂停在 ${done}/${total} 条，建议稍后再继续，避免连续受限。${repeated}`;
        actions = [
          `<button class="btn btn--primary" type="button" data-act="account-import-intervention-later">稍后继续（保留进度）</button>`,
          `<button class="btn btn--outline" type="button" data-act="account-import-intervention-resume">立即尝试继续</button>`,
          `<button class="btn btn--quiet" type="button" data-act="account-import-xhs-end">结束本次导入</button>`,
        ];
      } else {
        title = "连续读取失败，已暂停";
        body = `已连续 3 条读取失败（${done}/${total}），收藏链接令牌可能已失效。${repeated}`;
        actions = [
          `<button class="btn btn--primary" type="button" data-act="account-import-rescan" data-source="xiaohongshu">重新扫描收藏</button>`,
          `<button class="btn btn--outline" type="button" data-act="account-import-intervention-next">继续尝试下一条</button>`,
          `<button class="btn btn--quiet" type="button" data-act="account-import-intervention-close">暂不处理（保留进度）</button>`,
          `<button class="btn btn--quiet" type="button" data-act="account-import-xhs-end">结束本次导入</button>`,
        ];
      }
    }
    $("#xhs-import-reminder-title").textContent = title;
    $("#xhs-import-reminder-body").innerHTML = body;
    $("#xhs-import-reminder-actions").innerHTML = actions.join("");
  }
  function showXhsImportReminder(batch, kind) {
    if (kind === "needs_verification" || kind === "platform_limit") {
      batch.interventionCount = (batch.interventionCount || 0) + 1;
    }
    xhsImportReminder = { batch, kind };
    renderXhsImportReminder();
    $("#xhs-import-reminder-close")?.focus();
  }
  function reopenXhsImportReminder(taskId = null) {
    const batch = findXhsImportBatch(taskId);
    if (!batch?.items || (taskId && batch.taskId !== taskId)
      || !["needs_verification", "needs_login", "platform_limit", "consecutive_failures"].includes(batch.phase)) return;
    xhsImportReminder = { batch, kind: batch.phase };
    renderXhsImportReminder();
    $("#xhs-import-reminder-close")?.focus();
  }
  async function resumeXhsImportIntervention() {
    const batch = xhsImportReminder?.batch || findXhsImportBatch();
    if (!batch?.items || batch.sessionCheckPending) return;
    const kind = batch.phase;
    if (xhsImportReminder?.batch !== batch || !["needs_verification", "needs_login", "platform_limit"].includes(kind)) return;
    const stillBlocked = () => isXhsTaskRegistered(batch)
      && batch.phase === kind && !batch.stopRequested && !batch.cancelRequested;
    batch.sessionCheckPending = true;
    renderXhsImportReminder();
    try {
      if (kind === "needs_verification") {
        await requestDesktopShell("xiaohongshu", "check_session_current", null, {}, { accepted: ["CONNECTED"] });
        if (!stillBlocked()) return;
        const item = (batch.retryItems || batch.items)[batch.nextIndex];
        if (!item) throw new Error("当前批次已无待导入条目");
        await requestDesktopShell("xiaohongshu", "read_note_link", null,
          { url: item.url, verifyRecovery: true, operationId: batch.operationId },
          { accepted: ["CONNECTED"], timeoutMs: 45000 });
      } else if (kind === "needs_login") {
        const checked = await checkXhsConnection();
        if (checked.status !== "CONNECTED") throw new Error(checked.message || "小红书登录状态暂无法确认");
      }
      if (!stillBlocked()) return;
      if (kind !== "needs_login") {
        batch.rateTier = lowerAccountImportTier(batch.rateTier || accountImportTier((batch.retryItems || batch.items).length).name);
        batch.recoveryPending = true;
      }
      batch.pauseRequested = false;
      batch.pendingVerification = false;
      batch.phase = "paused";
      batch.reason = "";
      batch.runId = xhsOperationId();
      closeXhsImportReminder();
      sendXhsShellCommand("set_window_mode", { mode: "retracted" });
      stateImportResume(batch);
    } catch (error) {
      if (!stillBlocked()) return;
      batch.reason = error.message || "暂未确认恢复条件";
      renderAccountImportProgress();
      renderXhsImportReminder();
    } finally {
      batch.sessionCheckPending = false;
    }
  }

  /* ------------------------- 图二：任务 ------------------------- */
  function jobTitle(job) {
    // 任务未归档前 history 里还没有内容记录，标题由 job 自带的内容标题提供。
    if (job.content_title) return job.content_title;
    const matched = S.history.find((entry) => entry?.job?.id === job.id);
    if (matched) return contentOf(matched).title;
    const archive = String(job.archive_path || "");
    const tail = archive.split(/[\\/]/).pop() || "";
    return tail.replace(/--content_[a-f0-9]+$/, "") || job.source_url || job.id;
  }
  /* C4：7 状态文字逐字按裁定表；状态由真实任务数据计算，不另建体系。
     R2：父任务另有「部分失败」，仅在集内既有成功又有失败时使用。 */
  const JOB_STATE_LABEL = {
    completed: "已完成", running: "进行中", switching: "保存进度",
    waiting: "排队中", paused: "已暂停", failed: "失败", cancelled: "已取消",
  };
  /* R3：默认 4 条，每次继续展开 +4。 */
  const JOB_PAGE_SIZE = 4;
  /* R6：阶段轴用接口真实 stage 值（queue/source/transcription/chunking/summary/archive）；
     state 只用于判断进行/完成/失败，不新增采集。 */
  const JOB_STAGE_ORDER = ["source", "transcription", "chunking", "summary", "archive", "embedding"];
  const JOB_STAGE_LABEL = {
    queue: "排队", source: "取材", transcription: "转写",
    chunking: "分段", summary: "总结", archive: "归档", embedding: "嵌入",
  };
  /* 11-17 R3：阶段轴合并成一条轨道后，只有当前段挂一个符号；符号随阶段换，统一 18px 网格、1.9 描边。 */
  const JOB_STAGE_ICON = {
    source: '<path d="M7 16.6h9.3a3.4 3.4 0 0 0 .3-6.8A5.3 5.3 0 0 0 7.3 9A3.8 3.8 0 0 0 7 16.6Z"/><path d="M12 8v4.8m0 0 1.9-1.9M12 12.8l-1.9-1.9"/>',
    transcription: '<path d="M5 10.5v3M9 7.5v9M13 9.5v5M17 11.2v1.6"/>',
    chunking: '<rect x="4.5" y="5" width="6.4" height="14" rx="1.8"/><rect x="13.1" y="5" width="6.4" height="14" rx="1.8"/>',
    summary: '<path d="M12 3.9a5.3 5.3 0 0 0-2.7 9.9v2.2h5.4v-2.2A5.3 5.3 0 0 0 12 3.9Z"/><path d="M10 18.8h4"/>',
    archive: '<path d="M4.3 8.2h15.4v10.6a1.5 1.5 0 0 1-1.5 1.5H5.8a1.5 1.5 0 0 1-1.5-1.5V8.2Z"/><path d="M4.3 8.2 6 4.9h12l1.7 3.3"/><path d="M10 11.6h4"/>',
    embedding: '<ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v6c0 1.7 3.1 3 7 3s7-1.3 7-3V6"/><path d="M5 12v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6"/>',
  };
  /* checkpoint 是持久化的细粒度标记，映射到阶段轴，供子行显示当前阶段。 */
  const JOB_CHECKPOINT_STAGE = {
    source_ready: "source", text_loaded: "source",
    transcribing: "transcription", transcript_ready: "transcription",
    chunking: "chunking", chunks_ready: "chunking",
    summarizing: "summary", introduction_generating: "summary", summary_ready: "summary",
    archiving: "archive", indexing: "archive", indexed: "archive",
  };
  /* R1/11-17：全链路失败提示统一中文。后端 error_message 保留原始异常供诊断，
     用户可见区域一律走这张表，不回显英文原文与系统错误码。
     规则按优先级排列：先具体成因，后通用兜底；stage 用阶段轴同一套键。 */
  const FAILURE_RULES = [
    { match: "不允许访问本地或内网地址", stage: "source", reason: "来源地址解析到了本地或内网地址，已出于安全原因拦截", suggestion: "请检查网络代理或虚拟网卡分流规则，关闭域名劫持或更换直连网络后重试" },
    { match: "未配置总结模型 API Key", stage: "summary", reason: "未配置总结模型密钥", suggestion: "请在设置页完成总结模型配置后重试" },
    { match: "未配置总结模型 ID", stage: "summary", reason: "未配置总结模型名称", suggestion: "请在设置页选择总结模型后重试" },
    { match: "WinError 206", stage: "archive", reason: "归档目录或文件名超过系统长度上限，笔记无法写入", suggestion: "请在设置页缩短归档目录，或更换较短的标题后重试" },
    { match: "文件名或扩展名太长", stage: "archive", reason: "归档目录或文件名超过系统长度上限，笔记无法写入", suggestion: "请在设置页缩短归档目录，或更换较短的标题后重试" },
    { match: "WinError 3", stage: "archive", reason: "归档路径不可用，笔记写入失败", suggestion: "请检查归档目录是否存在、是否被移动，然后重试" },
    { match: "Errno 2", stage: "archive", reason: "归档路径不可用，笔记写入失败", suggestion: "请检查归档目录是否存在、是否被移动，然后重试" },
    { match: "No such file or directory", stage: "archive", reason: "归档路径不可用，笔记写入失败", suggestion: "请检查归档目录是否存在、是否被移动，然后重试" },
    { match: "Unable to allocate", stage: "transcription", reason: "本地语音识别内存不足，无法处理这段音频", suggestion: "请更换较短的视频，或关闭其他占用内存的程序后重试" },
    { match: "Unable to download webpage", stage: "source", reason: "来源页面或音频下载超时、连接被中断", suggestion: "这是网络波动，请稍后单独重试；避免多个任务同时导入" },
    { match: "UNEXPECTED_EOF_WHILE_READING", stage: "source", reason: "与来源站点的加密连接在传输中被中断", suggestion: "请检查网络后重试，连续多条同时导入容易触发" },
    { match: "read operation timed out", stage: "source", reason: "读取来源页面或音频时超时", suggestion: "请稍后单独重试；避免多个任务同时导入" },
    { match: "TransportError", stage: "source", reason: "下载来源音频时网络中断", suggestion: "请检查网络后重试" },
    { match: "Got error", stage: "source", reason: "来源音频下载失败", suggestion: "请稍后单独重试；反复失败请检查登录状态" },
    { match: "音频下载失败", stage: "source", reason: "来源音频下载失败", suggestion: "请稍后单独重试；反复失败请检查登录状态" },
    { match: "网页响应不完整", stage: "source", reason: "来源公开页返回内容不完整，没有取到页面信息", suggestion: "请稍后重试；连续多条同时导入容易触发，建议逐条进行" },
    { match: "HTTP 401", stage: "", reason: "服务拒绝了当前密钥", suggestion: "请检查对应服务的密钥并测试连接后重试" },
    { match: "HTTP 403", stage: "", reason: "服务拒绝了本次访问", suggestion: "请检查对应服务的登录状态、密钥和访问权限后重试" },
    { match: "AccessDenied", stage: "", reason: "服务拒绝了本次访问", suggestion: "请检查对应服务的登录状态、密钥和访问权限后重试" },
    { match: "无法连接总结服务", stage: "summary", reason: "无法连接总结服务", suggestion: "请检查网络、接口地址与密钥，在设置页测试连接后重试" },
    { match: "总结服务请求超时", stage: "summary", reason: "总结服务请求超时，没有及时返回结果", suggestion: "请稍后重试；反复超时可在设置页调大超时时间" },
    { match: "未产生可用总结内容", stage: "summary", reason: "总结模型没有返回可用的内容", suggestion: "请重试当前任务；反复出现请更换模型" },
    { match: "总结生成失败", stage: "summary", reason: "生成总结时失败", suggestion: "请重试当前任务；反复出现请更换模型" },
    { match: "没有返回转写文本", stage: "transcription", reason: "视频里没有识别到可转写的人声（纯音乐、纯画面演示或静音）", suggestion: "这类素材语音识别无法生成文字，重试不会改善，请更换有语音的内容" },
    { match: "缺少可转写的音频文件", stage: "source", reason: "没有找到可转写的音频文件", suggestion: "临时音频已过期或被清理，请重试让系统重新下载音频" },
    { match: "可转写的音频文件为空", stage: "source", reason: "下载到的音频文件是空的", suggestion: "请重试；反复出现请更换来源" },
    { match: "ASR 转写在 120 秒内未返回", stage: "transcription", reason: "语音识别超时，未在限定时间内返回结果", suggestion: "请重试当前任务；长视频建议分段处理" },
    { match: "asr_timeout", stage: "transcription", reason: "语音识别超时，未在限定时间内返回结果", suggestion: "请重试当前任务；长视频建议分段处理" },
    { match: "视频内容未完整识别", stage: "transcription", reason: "转写内容不完整，只覆盖了视频的一部分", suggestion: "请更换内容来源；反复重试同一来源通常不会改善" },
    { match: "transcript_incomplete", stage: "transcription", reason: "转写内容不完整，只覆盖了视频的一部分", suggestion: "请更换内容来源；反复重试同一来源通常不会改善" },
    { match: "没有公开字幕", stage: "source", reason: "该视频没有公开字幕，且没有配置语音识别", suggestion: "请在设置页配置或安装语音识别后重试" },
    { match: "没有可读取的", stage: "source", reason: "未取得可用字幕，且没有可用的语音识别", suggestion: "请在设置页配置云端语音识别，或安装并选择本地模型后重试" },
    { match: "asr_runtime_unavailable", stage: "transcription", reason: "本地语音识别组件尚未安装", suggestion: "请在设置页安装本地语音识别组件后重试" },
    { match: "本地 ASR 组件尚未安装", stage: "transcription", reason: "本地语音识别组件尚未安装", suggestion: "请在设置页安装本地语音识别组件后重试" },
    { match: "asr_local_model_not_installed", stage: "transcription", reason: "本地语音识别模型尚未下载完成", suggestion: "请在设置页下载并选择一个模型后重试" },
    { match: "模型尚未下载完成", stage: "transcription", reason: "本地语音识别模型尚未下载完成", suggestion: "请在设置页下载并选择一个模型后重试" },
    { match: "asr_cloud_not_configured", stage: "source", reason: "没有配置云端语音识别", suggestion: "请在设置页配置云端语音识别，或改用本地模型" },
    { match: "disk_space", stage: "archive", reason: "磁盘空间不足，归档写入失败", suggestion: "请清理磁盘空间或更换归档目录后重试" },
    { match: "分段失败", stage: "chunking", reason: "内容分段处理失败，没有生成可用的分段", suggestion: "请重试当前任务；反复出现请更换内容来源" },
    { match: "分块失败", stage: "chunking", reason: "内容分段处理失败，没有生成可用的分段", suggestion: "请重试当前任务；反复出现请更换内容来源" },
    { match: "chunk", stage: "chunking", reason: "内容分段处理失败，没有生成可用的分段", suggestion: "请重试当前任务；反复出现请更换内容来源" },
    { match: "auth_required", stage: "source", reason: "来源平台需要登录后才能读取", suggestion: "请在设置页完成登录并重新检测来源" },
    { match: "access_restricted", stage: "source", reason: "来源平台限制了本次访问", suggestion: "请稍后再试，或在设置页完成登录后重新检测" },
    { match: "请先在设置页完成 B站二维码登录", stage: "source", reason: "来源平台需要登录后才能读取", suggestion: "请在设置页完成登录并重新检测来源" },
    { match: "source_not_found", stage: "source", reason: "找不到该来源，可能已删除或不可访问", suggestion: "请更换内容来源" },
    { match: "unsupported_source", stage: "source", reason: "当前版本无法处理这类来源", suggestion: "请更换内容来源" },
    { match: "model_unavailable", stage: "summary", reason: "总结模型当前不可用", suggestion: "请在设置页更换可用模型后重试" },
    { match: "invalid_output", stage: "summary", reason: "模型返回的内容格式不符合要求", suggestion: "请重试当前任务" },
    { match: "transient_network", stage: "source", reason: "网络连接中断，来源读取失败", suggestion: "请检查网络后重试" },
    { match: "URLError", stage: "source", reason: "网络连接中断，来源读取失败", suggestion: "请检查网络后重试" },
  ];
  /* R1/11-17：把任务失败翻译成「阶段 + 中文原因 + 下一步」，绝不回显原始英文。 */
  function humanizeFailure(job) {
    const raw = String(job?.error_message || "");
    const code = String(job?.error_code || "");
    const haystack = `${raw}\n${code}`;
    const rule = FAILURE_RULES.find((item) => haystack.includes(item.match));
    const stageKey = job?.failure_stage
      || JOB_CHECKPOINT_STAGE[String(job?.checkpoint || "")]
      || (rule && rule.stage)
      || "";
    const stage = stageKey === "queue" ? "开始前" : JOB_STAGE_LABEL[stageKey] || "处理";
    const structured = Boolean(job?.failure_type);
    const reason = structured ? job.failure_reason : rule ? rule.reason : "暂时无法确定失败原因";
    const suggestion = structured ? job.failure_suggestion : rule ? rule.suggestion : "请查看诊断详情";
    return { stage, stageKey, reason, suggestion, text: `【${stage}阶段】${reason}。${suggestion}` };
  }
  /* R1/11-17：接口返回的机器错误码／英文原文同样不直接甩给用户，覆盖所有操作类提示。 */
  function humanizeApiError(detail) {
    const raw = String(detail == null ? "" : detail).trim();
    if (!raw) return "操作未成功，请稍后重试";
    /* 11-22 R2：任务状态类机器码单独给出可行动文案，不再落进 snake_case 泛化分支。 */
    const TASK_CODE_TEXT = {
      job_not_deletable: "该任务状态暂不允许删除，请先取消再删除",
      job_not_retryable: "该任务状态不支持重试，请改用继续或先取消",
      job_not_cancellable: "该任务状态暂不允许取消，请刷新后重试",
    };
    if (TASK_CODE_TEXT[raw]) return TASK_CODE_TEXT[raw];
    if (FAILURE_RULES.some((item) => raw.includes(item.match))) {
      return humanizeFailure({ error_message: raw, error_code: "", checkpoint: "" }).text;
    }
    if (/^[a-z][a-z0-9_]*$/.test(raw)) return "操作未成功：该项当前不可用。请刷新后重试；若反复出现请查看诊断信息";
    if (/^HTTP \d+/.test(raw)) return "请求未成功，服务暂时不可用。请稍后重试";
    if (/^[\x00-\x7F]+$/.test(raw)) return "操作未成功：服务返回了无法识别的错误。请稍后重试，若反复出现请查看诊断信息";
    return raw;
  }
  /* R1/R3/R10：跨重绘保留滚动、展开与已选。 */
  const expandedCollections = new Set();
  const expandedJobs = new Set();
  const jobEvents = new Map();
  const jobViewLimit = new Map();
  /* 11-21 R1（v2）：批量操作锁。锁的范围覆盖「请求 → 刷新 → 重绘」整段，
     期间批量按钮、行内按钮、合集按钮都不接新操作，避免同一批任务被重复触发。 */
  let jobsBatchBusy = false;
  let jobGroupBusyAction = null;
  const jobActionsInFlight = new Map();
  let queueMoveBusy = false;
  const JOB_MUTATING_ACTS = new Set([
    "jobs-pause", "jobs-resume", "jobs-retry", "jobs-delete",
    "job-pause", "job-resume", "job-retry", "job-start", "job-delete",
    "job-group-pause", "job-group-delete",
  ]);
  function syncJobsMutatingButtonsDisabled() {
    const busy = S.jobsRefreshing || jobsBatchBusy;
    $$("#jobs-list [data-act]").forEach((button) => {
      const action = button.dataset.act;
      if (!JOB_MUTATING_ACTS.has(action)) return;
      const jobId = button.dataset.jobId;
      button.disabled = Boolean(busy || (jobId && jobActionsInFlight.has(jobId))
        || (!jobId && jobGroupBusyAction));
    });
  }

  function jobState(job) {
    // execution_state 是后端算好的用户可见状态：被抢占让出执行权的任务虽然存
    // 的是 paused，但对用户就是「排队中」，因为轮到它时会自动接力。
    // 11-18c R2：只有用户自己停的（含重启遗留）才是「已暂停」，必须点「继续」。
    const raw = String(job.execution_state || job.state || job.status || "").toLowerCase();
    let key = "waiting";
    if (raw === "completed") key = "completed";
    else if (raw === "running" || raw === "processing" || ["acquiring", "extracting", "transcribing", "chunking", "summarizing", "archiving", "indexing"].includes(raw)) key = "running";
    else if (raw === "switching") key = "switching";
    else if (raw === "paused") key = "paused";
    else if (raw === "failed" || raw === "error") key = "failed";
    else if (raw === "cancelled" || raw === "canceled") key = "cancelled";
    /* 队列已认领但还没进第一阶段的任务仍是 queued，接口按 state 报 waiting。
       补上队列的认领事实，顶部才不会出现「排队中」的真空帧。 */
    if (key === "waiting" && S.queue && S.queue.active_job_id === job.id) key = "running";
    let action = "查看笔记", act = "job-open";
    if (key === "running" || key === "switching") { action = "暂停"; act = "job-pause"; }
    /* 11-18c R2：排队中 = 系统会自己接手（点它是插队抢占），已暂停 = 必须人点才走。 */
    else if (key === "waiting") { action = "插队"; act = "job-start"; }
    else if (key === "paused") { action = "继续"; act = "job-resume"; }
    else if (key !== "completed") { action = "重试"; act = "job-retry"; }
    return { key, label: JOB_STATE_LABEL[key], action, act };
  }
  function jobPlatform(job) {
    const matched = S.history.find((entry) => entry?.job?.id === job.id);
    return job.content_platform || contentOf(matched).platform || "";
  }
  function jobInFilter(job) {
    /* 11-18c R2：判据只有一条——系统还会不会自己接手。会 → 进行中（含排队中），
       不会 → 未完成（失败 / 已取消 / 已暂停）。 */
    const key = jobState(job).key;
    if (S.jobFilter === "all") return true;
    if (S.jobFilter === "completed") return key === "completed";
    if (S.jobFilter === "incomplete") return key === "failed" || key === "cancelled" || key === "paused";
    return key !== "completed" && key !== "failed" && key !== "cancelled" && key !== "paused";
  }
  /* 内容身份：重试沿用 content_id，缺失时用源地址+P 兜底。去重与排序锚点共用同一把键。 */
  function contentKey(job) {
    return job.content_id ? `content:${job.content_id}` : jobIdentity(job);
  }
  /* 内容首次入库时间：重试新建任务也不变，作为稳定排序锚点；缺失时退回任务创建时间。 */
  function jobAnchorTime(job) {
    return String(job.content_created_at || job.created_at || "");
  }
  function filteredJobs() {
    /* 11-21 R4：归并必须发生在筛选之前。重试会新建任务并共用 content_id，
       若先按「未完成」筛掉新的进行中任务，旧失败记录就会躲过归并、又留在失败区。
       先对全量按内容身份取最新一条，再套当前筛选，同一内容全局只保留一条。 */
    const latest = new Map();
    S.jobs.forEach((job) => {
      const mergeKey = contentKey(job);
      const previous = latest.get(mergeKey);
      if (!previous || String(job.created_at || "") >= String(previous.created_at || "")) {
        latest.set(mergeKey, job);
      }
    });
    // R10：全选范围 = 当前筛选结果，与列表用同一份归并后的筛选。
    return Array.from(latest.values()).filter(jobInFilter);
  }
  /* 合集标题去掉归档批次前缀（batch_<hex>-），只留用户能读的标题。 */
  function cleanCollectionTitle(value) {
    return String(value || "").replace(/^batch_[0-9a-f]{6,}-/i, "").trim();
  }
  /* 同一 BVID+P 的重试与重复导入归为一条；不同 P 各自保留，父集仍按 BVID 聚合。 */
  function jobIdentity(job) {
    const url = String(job.source_url || "");
    const matched = url.match(/\/(BV[0-9A-Za-z]{10})(?:\/|\?|$)/i);
    if (matched) {
      const page = new URL(url, window.location.href).searchParams.get("p") || "1";
      return `bili:${matched[1]}:p${page}`;
    }
    return job.content_id || job.source_url || job.id;
  }
  /* R2/裁定 B：父任务按 collection_id 聚合；无合集字段的单条任务平铺成一行。 */
  function jobCollections() {
    const buckets = new Map();
    /* 队列的运行时顺序比 job.queue_position 权威：持久化位置常常只有部分任务有值。 */
    const queueIndex = new Map(
      ((S.queue && Array.isArray(S.queue.items)) ? S.queue.items : [])
        .map((item) => [item.job_id, Number(item.queue_position)])
    );
    const queuePositionOf = (group) => {
      const live = queueIndex.get(group.jobs[0].id);
      if (Number.isFinite(live)) return live;
      const raw = group.jobs[0].queue_position;
      const stored = raw === null || raw === undefined ? NaN : Number(raw);
      return Number.isFinite(stored) ? stored : NaN;
    };
    /* 11-21 R3（v2）：排序锚点改用后端返回的内容首次入库时间（content_created_at）。
       它在重试、删除旧尝试、列表截断之后都不变，比在前端扫 S.jobs 取最早 created_at 稳。
       合集锚点取全量任务里的最早值，与当前筛选无关——切标签不改变同一组的位置。 */
    const groupAnchor = new Map();
    S.jobs.forEach((job) => {
      const key = job.collection_id || jobIdentity(job);
      const at = jobAnchorTime(job);
      const previous = groupAnchor.get(key);
      if (!previous || at < previous) groupAnchor.set(key, at);
    });
    /* 11-18b R4 / 11-21 R2（v2）：按内容取最新一条已由 filteredJobs() 统一完成。
       这里不再二次归并——同一份数据上重复归并是幂等空转，还会掩盖上游顺序问题。 */
    filteredJobs().forEach((job) => {
      /* 无合集时按内容身份分桶，恢复「重试项归原集」；job:<id> 会让每个任务独占一桶。 */
      const key = job.collection_id || jobIdentity(job);
      if (!buckets.has(key)) {
        buckets.set(key, { key, collectionId: job.collection_id || null, jobs: [] });
      }
      buckets.get(key).jobs.push(job);
    });
    const groups = [];
    buckets.forEach((bucket) => {
      // 重试项归原集：同一 BVID+P 只保留最新一条任务，避免重复导入显示成几十行。
      const latest = new Map();
      bucket.jobs.forEach((job) => {
        const identity = jobIdentity(job);
        const previous = latest.get(identity);
        if (!previous || String(job.created_at || "") >= String(previous.created_at || "")) {
          latest.set(identity, job);
        }
      });
      const jobs = Array.from(latest.values());
      // 原始序号：优先用归档序号，缺失时按创建先后补位，不重排用户看到的顺序含义。
      const createdOrder = jobs.slice()
        .sort((a, b) => String(a.created_at || "").localeCompare(String(b.created_at || "")));
      const fallbackOrder = new Map(createdOrder.map((job, index) => [job.id, index + 1]));
      const orderOf = (job) => {
        const numbered = Number(job.batch_item_number);
        return Number.isFinite(numbered) && numbered > 0 ? numbered : (fallbackOrder.get(job.id) || 0);
      };
      // 位置只由导入序号决定：成功或失败都不改变所在位置，队列按序号依次往前走。
      jobs.sort((a, b) => orderOf(a) - orderOf(b));
      const states = jobs.map((job) => jobState(job).key);
      const countOf = (key) => states.filter((item) => item === key).length;
      /* 11-18c R2：父集合行不再挂状态词，stateKey 只服务排序与分组；
         「部分失败」已删——「3 成功 + 2 取消」不再被误标成失败。 */
      let stateKey = "cancelled";
      if (states.includes("running") || states.includes("switching")) stateKey = "running";
      else if (states.includes("waiting")) stateKey = "running";
      else if (states.includes("paused")) stateKey = "paused";
      else if (states.length && countOf("completed") === states.length) stateKey = "completed";
      else if (countOf("failed") > 0) stateKey = "failed";
      const representative = jobs[0];
      // 只导入了一个 P 时不建空父集，仍按单条任务显示。
      const isCollection = Boolean(bucket.collectionId) && jobs.length > 1;
      const total = Number(representative.collection_total) || jobs.length;
      const completed = countOf("completed");
      const runningJob = jobs.find((job) => ["running", "switching"].includes(jobState(job).key));
      const current = runningJob ? orderOf(runningJob) : Math.min(total, completed + 1);
      /* 11-18c R2：两个区——组内还有会自己跑的任务（进行中 / 排队中）在最上，其余算已结束。
         已暂停不再单独占一区：它归「未完成」，要等用户点「继续」。 */
      const hasRunning = states.includes("running") || states.includes("switching");
      const hasQueued = states.includes("waiting");
      const zone = hasRunning || hasQueued ? 0 : 1;
      groups.push({
        key: bucket.key,
        collectionId: bucket.collectionId,
        isCollection,
        jobs,
        orderOf,
        zone,
        anchor: jobs.map(jobAnchorTime).sort()[0] || "",
        /* 组锚点独立于当前筛选：同一合集在「全部」与「未完成」下停在同一位置。 */
        sortAnchor: groupAnchor.get(bucket.key) || jobs.map(jobAnchorTime).sort()[0] || "",
        title: cleanCollectionTitle(representative.collection_title)
          || (isCollection ? `导入 ${jobs.length} 条` : jobTitle(representative)),
        total,
        completed,
        current,
        stateKey,
        hasRunning,
        createdAt: String(representative.created_at || ""),
      });
    });
    /* 有活任务的组在最上（跑着的先于排队的，排队按队列位次）；已结束的按内容首次入库时间倒序。
       锚点相同时用合集键兜底，顺序不再依赖后端返回顺序。 */
    const anchorOf = (group) => group.sortAnchor || group.anchor || "";
    groups.sort((a, b) => {
      if (a.zone !== b.zone) return a.zone - b.zone;
      if (a.zone === 0) {
        if (a.hasRunning !== b.hasRunning) return a.hasRunning ? -1 : 1;
        const posA = queuePositionOf(a);
        const posB = queuePositionOf(b);
        const liveA = Number.isFinite(posA), liveB = Number.isFinite(posB);
        if (liveA && liveB && posA !== posB) return posA - posB;
        if (liveA !== liveB) return liveA ? -1 : 1;
        return anchorOf(a).localeCompare(anchorOf(b)) || String(a.key).localeCompare(String(b.key));
      }
      return anchorOf(b).localeCompare(anchorOf(a)) || String(a.key).localeCompare(String(b.key));
    });
    return groups;
  }
  function jobStagesHtml(job) {
    const state = jobState(job);
    const events = jobEvents.get(job.id);
    if (!events) return `<div class="job-stages"><p class="job-stages__hint">正在读取阶段…</p></div>`;
    const latest = new Map();
    events.forEach((event) => { if (event.stage) latest.set(event.stage, event); });
    const reached = JOB_STAGE_ORDER.filter((stage) => latest.has(stage));
    const lastReached = state.key === "failed" && job.failure_stage
      ? job.failure_stage : reached[reached.length - 1] || "";
    const resultOf = (stage) => {
      if (Object.keys(job.stage_results || {}).length || job.failure_stage) return job.stage_results?.[stage] || "";
      if (stage === "transcription" && job.asr_skipped && (latest.has(stage) || state.key === "completed")) {
        return job.asr_skipped_reason === "subtitle_hit" ? "skipped" : "reused";
      }
      // 旧任务没有阶段结果：只接受成功检查点，不再用“后面有事件”推断成功。
      const checkpoint = { source: "text_loaded", transcription: "transcript_ready", chunking: "chunks_ready", summary: "summary_ready", archive: "indexed" }[stage];
      return (state.key === "completed" && (job.archive_path || job.content_id)) || events.some((event) => event.checkpoint === checkpoint) ? "completed" : "";
    };
    const classOf = (stage) => {
      if (stage === lastReached && state.key === "failed") return "is-failed";
      const result = resultOf(stage);
      if (result === "failed") return "is-failed";
      if (result === "skipped" || result === "reused" || result === "disabled") return "is-skipped";
      if (result === "completed") return "is-done";
      if (result === "running" || result === "pending") return "is-active";
      if (stage === lastReached && state.key === "paused") return "is-paused";
      return stage === lastReached ? "is-active" : "";
    };
    /* 11-17 R3：五段等宽合成一条轨道。已完成段满格、当前段按百分比、未到段留空。 */
    const segs = JOB_STAGE_ORDER.map((stage) => {
      const event = latest.get(stage);
      const current = stage === lastReached;
      // R6：该阶段之后已有新阶段就说明它已走完；未执行阶段不带任何完成态。
      const done = Boolean(resultOf(stage));
      const failed = Boolean(event) && current && state.key === "failed";
      const progress = event && Number.isFinite(Number(event.progress))
        ? Math.max(0, Math.min(100, Number(event.progress))) : null;
      const cls = classOf(stage);
      // R6：没有数据就不画进度。
      const width = failed || done ? 100 : current ? (progress == null ? 0 : progress) : 0;
      return `<li class="job-stage ${cls}"><span class="job-stage__bar"><span style="width:${width}%"></span></span></li>`;
    }).join("");
    const labels = JOB_STAGE_ORDER.map((stage) => {
      const event = latest.get(stage);
      const current = stage === lastReached;
      const progress = event && Number.isFinite(Number(event.progress))
        ? Math.max(0, Math.min(100, Number(event.progress))) : null;
      const cls = classOf(stage);
      // R6：百分比只写当前段，已完成段不重复数字。
      const result = resultOf(stage);
      const suffix = result === "skipped" ? " · 无需执行"
        : result === "reused" ? " · 已复用"
        : result === "disabled" ? " · 未配置"
        : (stage === "embedding" && result === "pending") ? " · 排队中"
        : (stage === "embedding" && result === "running") ? " · 嵌入中"
        : (stage === "embedding" && result === "failed") ? " · 失败"
        : (stage === "summary" && current && !result && event?.checkpoint === "introduction_generating") ? " · 生成简介"
        : "";
      const pct = current && !result && state.key !== "failed" && progress != null ? ` ${progress}%` : "";
      return `<span class="job-stage__label ${cls}" title="${esc(JOB_STAGE_LABEL[stage] + suffix)}">${esc(JOB_STAGE_LABEL[stage] || stage)}${suffix}${pct}</span>`;
    }).join("");
    /* 11-17 R3：只有当前段挂符号，位置由阶段序号决定，和轨道等宽列对齐。 */
    const stageIndex = JOB_STAGE_ORDER.indexOf(lastReached);
    const mark = stageIndex < 0 ? "" : `<div class="job-stages__marks"><span class="job-stages__mark ${
      state.key === "failed" ? "is-failed" : state.key === "paused" ? "is-paused" : state.key === "completed" ? "is-done" : ""
    }" style="grid-column:${stageIndex + 1}"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${
      JOB_STAGE_ICON[lastReached] || ""}</svg></span></div>`;
    let note = "";
    if (state.key === "waiting") {
      // 11-18 R2：排队改在状态行显示且只在展开态出现；这里只留恢复建议，避免同屏重复。
      note = job.recovery_suggestion || "等待前序任务结束";
    } else if (state.key === "failed") {
      // 11-17 R1：不再展示后端原始英文异常，改为「阶段 + 中文原因 + 下一步」。
      note = job.error_ref ? `错误编号 ${job.error_ref}` : "诊断详情";
    } else if (state.key === "paused") {
      const pausedStage = JOB_CHECKPOINT_STAGE[job.checkpoint];
      note = `已暂停在「${JOB_STAGE_LABEL[pausedStage] || "当前阶段"}」`;
    }
    /* 整条轨道作为一个进度条朗读，不逐段念五个数字。 */
    const overallProof = stageIndex < 0 ? null : (() => {
      const event = latest.get(lastReached);
      const progress = event && Number.isFinite(Number(event.progress))
        ? Math.max(0, Math.min(100, Number(event.progress))) : 0;
      return {
        value: Math.round(((stageIndex + progress / 100) / JOB_STAGE_ORDER.length) * 100),
        text: `${JOB_STAGE_LABEL[lastReached] || lastReached} ${progress}%，第 ${stageIndex + 1} / ${JOB_STAGE_ORDER.length} 阶段`,
      };
    })();
    const attrs = overallProof
      ? ` role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${overallProof.value}" aria-valuetext="${esc(overallProof.text)}"`
      : "";
    const embeddingFailed = resultOf("embedding") === "failed";
    const retryingEmbedding = jobActionsInFlight.get(job.id) === "提交中…";
    const embeddingRetryBtn = embeddingFailed
      ? ` <button class="link-btn link-btn--primary" type="button" data-act="job-embedding-retry" data-id="${esc(job.id)}"${retryingEmbedding || jobsBatchBusy ? " disabled" : ""}>${retryingEmbedding ? "提交中…" : "重试嵌入"}</button>`
      : "";
    const hintHtml = (note || state.key === "failed" || embeddingFailed)
      ? `<p class="job-stages__hint">${esc(note || (embeddingFailed ? "嵌入失败，已归档内容仍可浏览" : ""))}${state.key === "failed" ? ` <a href="${API}/jobs/${encodeURIComponent(job.id)}/diagnostics/export" download>导出诊断</a>` : ""}${embeddingRetryBtn}</p>`
      : "";
    return `<div class="job-stages"${attrs}>${mark}<ol class="job-stage-list">${segs}</ol><div class="job-stage-labels">${labels}</div>${hintHtml}</div>`;
  }
  /* 11-18 R2：排队位次以运行时队列为准，持久化 queue_position 只作回退。 */
  function jobQueueBadge(job) {
    const items = (S.queue && Array.isArray(S.queue.items)) ? S.queue.items : [];
    const index = items.findIndex((item) => item.job_id === job.id);
    const position = index >= 0 ? index + 1 : Number(job.queue_position);
    const total = items.length || (Number.isFinite(position) && position > 0 ? position : 0);
    return Number.isFinite(position) && position > 0 && total > 0
      ? `排队 第${position}/共${total}` : "等待前序任务结束";
  }
  function jobVisionBadge(job) {
    const labels = {
      queued: "画面识别排队中",
      running: "画面识别中",
      reused: "已复用画面识别",
      completed: "画面识别完成",
      skipped: "画面识别已跳过",
      skipped_oversize: "视频超限已跳过画面识别",
      timeout_skipped: "画面识别超时已跳过",
      failed: "画面识别失败",
      unavailable: "没有可用画面，请重新导入",
    };
    const warnings = xhsVideoMaterialWarnings(job.xhs_video_material);
    const label = warnings.vision || labels[job.vision_status];
    return [label, warnings.asr].filter(Boolean).map((text) =>
      `<span class="job-card__vision" data-vision="${esc(job.vision_status || "")}">${text}</span>`
    ).join("");
  }
  function xhsVideoMaterialWarnings(material) {
    if (!material || material.video_status === "failed") return {};
    const vision = { unavailable: "没有可用画面，请重新导入", failed: "画面识别失败" }[material.vision_status];
    const asr = { failed: "口播转写失败", unavailable: "口播转写不可用" }[material.asr_status];
    return { vision, asr };
  }
  function jobCover(job, cornerText) {
    return coverHtml({ id: job.content_id, platform: jobPlatform(job), title: job.content_title, thumbnail_url: job.thumbnail_url }, false, cornerText);
  }
  function jobRowHtml(job, options = {}) {
    const state = jobState(job);
    const pendingAction = jobActionsInFlight.get(job.id);
    const actionDisabled = Boolean(pendingAction || jobsBatchBusy);
    const expanded = expandedJobs.has(job.id);
    const selected = S.selectedJobs.has(job.id);
    const note = options.index ? `<span class="job-index">${esc(String(options.index))}</span>` : "";
    const stageKey = job.failure_stage || JOB_CHECKPOINT_STAGE[job.checkpoint] || "";
    const stage = stageKey === "queue" && state.key === "failed" ? "开始前" : stageKey ? JOB_STAGE_LABEL[stageKey] : "";
    /* 11-17 R2：失败态收起时也能看到阶段与中文原因，不用先展开阶段轴。 */
    const failure = state.key === "failed" ? humanizeFailure(job) : null;
    /* 只有等待中的任务能被拖拽换位；进行中、已结束的位置由状态决定。 */
    const draggable = !queueMoveBusy && !options.child && options.zone === 0 && state.key === "waiting";
    /* 11-18 R2：排队只在按下阶段、展开之后出现，接在状态行右侧而非进度轴中央。 */
    const queueBadge = expanded && state.key === "waiting" ? jobQueueBadge(job) : "";
    const visionBadge = jobVisionBadge(job);
    const stageLabel = expanded ? "收起阶段" : "展开阶段";
    return `<div class="job-card ${options.child ? "job-card--child" : ""} ${selected ? "is-selected" : ""}" data-job-row="${esc(job.id)}"${draggable ? ` draggable="true" data-drag-job="${esc(job.id)}"` : ""} role="listitem">
      <input class="job-card__pick" type="checkbox" data-job-pick="${esc(job.id)}" ${selected ? "checked" : ""} aria-label="选择任务" />
      ${note}
      ${options.child ? "" : jobCover(job)}
      <div class="job-card__main"><div>
        <div class="job-card__title" title="${esc(jobTitle(job))}">${esc(jobTitle(job))}</div>
        <div class="job-card__meta">
          <span class="job-state" data-state="${state.key}" aria-label="任务状态：${state.label}">${state.label}</span>
          ${stage && state.key !== "completed" ? `<span class="job-card__stage">${esc(stage)}</span>` : ""}
          ${queueBadge ? `<span class="job-card__queue">${esc(queueBadge)}</span>` : ""}
          ${visionBadge}
        </div>
        ${failure ? `<div class="job-card__failure" title="${esc(failure.text)}">${esc(failure.text)}</div>` : ""}
        ${failure && job.recovery_action === "settings" ? `<button class="link-btn link-btn--primary" type="button" data-act="job-settings" data-section="${failure.stageKey === "archive" || job.failure_type === "archive_write_failed" ? "storage" : failure.stageKey === "transcription" || String(job.failure_type).startsWith("asr_") ? "asr" : "model"}">前往设置</button>` : ""}
      </div></div>
      <button class="link-btn job-stage-toggle" type="button" data-act="job-stage" data-job-id="${esc(job.id)}" aria-expanded="${expanded}" aria-label="${stageLabel}" title="${stageLabel}"><svg class="ico"><use href="#i-${expanded ? "down" : "chev-right"}"/></svg></button>
      <button class="btn btn--quiet" type="button" data-act="${state.act}" data-job-id="${esc(job.id)}"${actionDisabled ? " disabled" : ""}>${esc(pendingAction || state.action)}</button>
      ${S.jobEditMode ? "" : `<button class="link-btn job-del-btn" type="button" data-act="job-delete" data-job-id="${esc(job.id)}" aria-label="删除" title="删除"${actionDisabled ? " disabled" : ""}>${pendingAction ? esc(pendingAction) : '<svg class="ico"><use href="#i-trash"/></svg>'}</button>`}
      ${expanded ? jobStagesHtml(job) : ""}
    </div>`;
  }
  function collectionRowHtml(group) {
    const expanded = expandedCollections.has(group.key);
    const limit = jobViewLimit.get(group.key) || JOB_PAGE_SIZE;
    const shown = expanded ? group.jobs.slice(0, limit) : [];
    const everySelected = group.jobs.every((job) => S.selectedJobs.has(job.id));
    const someSelected = !everySelected && group.jobs.some((job) => S.selectedJobs.has(job.id));
    /* 11-18 R1：下拉入口移到「已完成」旁，封面直接接复选框，前端与普通行对齐。 */
    const expandBtn = `<button class="job-expand" type="button" data-act="job-expand" data-group-key="${esc(group.key)}" aria-expanded="${expanded}" aria-label="${expanded ? "收起视频集" : "展开视频集"}"><svg class="ico"><use href="#i-${expanded ? "down" : "chev-right"}"/></svg></button>`;
    const head = `<div class="job-card job-card--group ${everySelected ? "is-selected" : ""}" role="listitem">
      <input class="job-card__pick" type="checkbox" data-job-group="${esc(group.key)}" data-group-state="${someSelected ? "some" : "all"}" ${everySelected ? "checked" : ""} aria-label="选择整集" />
      ${jobCover(group.jobs[0], "合集")}
      <div class="job-card__main"><div>
        <div class="job-card__title" title="${esc(group.title)}">${esc(group.title)}</div>
        <div class="job-card__note">第 ${group.current} 项 · 已完成 ${group.completed} / ${group.total}</div>
      </div></div>
      ${expandBtn}
      <button class="btn btn--quiet" type="button" data-act="job-group-pause" data-group-key="${esc(group.key)}"${jobsBatchBusy || jobGroupBusyAction ? " disabled" : ""}>${jobGroupBusyAction?.key === group.key && jobGroupBusyAction.action === "pause" ? "暂停中…" : "暂停整集"}</button>
      <button class="btn btn--quiet" type="button" data-act="job-group-delete" data-group-key="${esc(group.key)}"${jobsBatchBusy || jobGroupBusyAction ? " disabled" : ""}>${jobGroupBusyAction?.key === group.key && jobGroupBusyAction.action === "delete" ? "删除中…" : "删除整集"}</button>
      <span class="job-card__count">${group.jobs.length} 项</span>
    </div>`;
    if (!expanded) return head;
    const children = shown.map((job) => jobRowHtml(job, { child: true, index: group.orderOf(job) })).join("");
    const more = group.jobs.length > shown.length
      ? `<button class="job-more" type="button" data-act="job-expand-more" data-group-key="${esc(group.key)}">继续展开</button>`
      : "";
    return `${head}<div class="job-children">${children}${more}</div>`;
  }
  /* 任务页进入后状态不会自己变：可见且有未结束任务时每 4 秒刷新一次列表。
     刷新只换状态标签，位置由导入序号决定，不重排。 */
  /* 11-22：paused 计入终态——页面只剩暂停任务时它不会自行变化（必须点继续），
     继续/重试等入口都走 syncJobsAfterMutation 显式刷新，不需要轮询空转。 */
  const JOB_TERMINAL_STATES = new Set(["completed", "failed", "cancelled", "paused"]);
  let jobsWatchTimer = null;
  let dragJobId = null;
  function stopJobsWatch() {
    if (jobsWatchTimer) clearTimeout(jobsWatchTimer);
    jobsWatchTimer = null;
  }
  function startJobsWatch() {
    stopJobsWatch();
    if (S.route !== "tasks") return;
    jobsWatchTimer = setTimeout(jobsWatchTick, 4000);
  }
  function jobsSignature() {
    const states = (S.jobs || []).map((job) => [
      job.id, job.state, job.execution_state, job.status, job.progress, job.checkpoint,
      job.error_code, job.error_message, job.error_ref,
      job.failure_type, job.failure_reason, job.failure_suggestion, job.failure_stage,
      job.recovery_action, job.recovery_suggestion,
      job.title, job.content_title, job.content_platform, job.thumbnail_url,
      job.content_id, job.source_url, job.archive_path, job.created_at, job.content_created_at,
      job.updated_at, job.queue_position, job.asr_skipped, job.asr_skipped_reason,
      job.stage_results, job.embedded_state || job.embedding_status,
      job.collection_id, job.collection_title, job.collection_total,
      job.batch_id, job.batch_name, job.batch_item_number, job.batch_total,
    ]);
    const queue = ((S.queue && Array.isArray(S.queue.items)) ? S.queue.items : [])
      .map((item) => [item.job_id, item.queue_position]);
    return JSON.stringify([states, S.queue?.active_job_id || null, queue]);
  }
  async function jobsWatchTick() {
    jobsWatchTimer = null;
    if (S.route !== "tasks") return;
    if (dragJobId) { jobsWatchTimer = setTimeout(jobsWatchTick, 4000); return; }   // 拖拽中不重绘
    const live = S.jobs.some((job) => !JOB_TERMINAL_STATES.has(jobState(job).key));
    if (document.visibilityState === "visible" && !S.jobEditMode && live) {
      const before = jobsSignature();
      await Promise.all([refresh("jobs", { quiet: true }), refresh("queue", { quiet: true })]);
      // 状态没变就不重绘，避免整列表每几秒重建一次。
      if (S.route === "tasks" && jobsSignature() !== before) { renderJobs({ keepOrder: true }); return; }
    }
    jobsWatchTimer = setTimeout(jobsWatchTick, 4000);
  }
  /* 轮询重绘保持组顺序：队列位次每完成一项就整体前移，按它排序会让整列表跳动。
     唯一例外是「当前位」——正在跑的组；没有运行项时取队列第一个。它永远固定在最上，
     上一条结束后下一条即使还在待机也立刻顶上来。 */
  let lastGroupOrder = new Map();
  function currentGroupKey(groups) {
    const running = groups.find((group) => group.hasRunning);
    if (running) return running.key;
    const queueIds = ((S.queue && Array.isArray(S.queue.items)) ? S.queue.items : [])
      .map((item) => item.job_id);
    for (const id of queueIds) {
      const hit = groups.find((group) => group.jobs.some((job) => job.id === id));
      if (hit) return hit.key;
    }
    const waiting = groups.find((group) => group.jobs.some((job) => jobState(job).key === "waiting"));
    return waiting ? waiting.key : "";
  }
  function renderJobs(options = {}) {
    const list = $("#jobs-list");
    const scrollTop = list.scrollTop;
    const groups = jobCollections();
    if (options.keepOrder && lastGroupOrder.size) {
      /* 轮询只更新状态：当前位固定最上，其余组保持原位，新出现的组追加末尾。 */
      const current = currentGroupKey(groups);
      const rank = (group) => {
        if (group.key === current) return -1;
        return lastGroupOrder.has(group.key) ? lastGroupOrder.get(group.key) : 9999;
      };
      groups.sort((a, b) => rank(a) - rank(b));
    }
    lastGroupOrder = new Map(groups.map((group, index) => [group.key, index]));
    const totalJobs = groups.reduce((sum, group) => sum + group.jobs.length, 0);
    $("#jobs-total").textContent = `共 ${totalJobs} 项`;
    {
      const savedFilter = S.jobFilter;
      const counts = { all: 0, running: 0, incomplete: 0, completed: 0 };
      const labels = { all: "全部", running: "进行中", incomplete: "待处理", completed: "已完成" };
      for (const key of Object.keys(counts)) {
        S.jobFilter = key;
        counts[key] = jobCollections().reduce((sum, group) => sum + group.jobs.length, 0);
      }
      S.jobFilter = savedFilter;
      $$("[data-job-filter]").forEach((btn) => {
        const key = btn.dataset.jobFilter;
        if (labels[key]) {
          btn.textContent = counts[key] > 0 ? `${labels[key]} ${counts[key]}` : labels[key];
        }
      });
    }
    // C5：常驻复选框 DOM，编辑态由 #jobs-list.is-editing 切换显隐（默认零占位）。
    list.classList.toggle("is-editing", S.jobEditMode);
    list.innerHTML = groups.length ? groups.map((group) =>
      (group.isCollection ? collectionRowHtml(group) : jobRowHtml(group.jobs[0], { zone: group.zone }))).join("")
      : `<div class="card" style="color:var(--ink-3)">当前筛选下没有任务</div>`;
    /* 11-21 R1（v2）：批量操作未走完时，重绘出来的行内按钮同样保持禁用。 */
    syncJobsMutatingButtonsDisabled();
    // R10：父集半选由 DOM 属性表达，重绘后按已选状态回填。
    $$("[data-job-group]", list).forEach((box) => {
      const group = groups.find((item) => item.key === box.dataset.jobGroup);
      if (!group) return;
      const picked = group.jobs.filter((job) => S.selectedJobs.has(job.id)).length;
      box.indeterminate = picked > 0 && picked < group.jobs.length;
    });
    list.scrollTop = scrollTop;   // R1：重排后保留滚动位置
    renderJobsToolbar();
    startJobsWatch();
  }
  function visibleJobIds() {
    // R10：全选与「共 N 项」用同一批去重后的代表任务，重试产生的重复任务不参与。
    return jobCollections().flatMap((group) => group.jobs.map((job) => job.id));
  }
  function renderJobsToolbar() {
    const editing = S.jobEditMode;
    $("#jobs-edit-btn").textContent = editing ? "退出编辑" : "编辑";
    $("#jobs-refresh-btn").hidden = editing;
    $("#jobs-refresh-btn").disabled = S.jobsRefreshing;
    $("#jobs-refresh-btn").textContent = S.jobsRefreshing ? "刷新中…" : "刷新列表";
    $("#jobs-batch-inline").hidden = !(editing && S.selectedJobs.size > 0);
    $("#jobs-selected-inline").textContent = `已选 ${S.selectedJobs.size} 项`;
    const selectAll = $("#jobs-select-all");
    if (selectAll) {
      selectAll.hidden = !editing;
      const visible = visibleJobIds();
      const allPicked = visible.length > 0 && visible.every((id) => S.selectedJobs.has(id));
      selectAll.textContent = allPicked ? "取消全选" : "全选";
      selectAll.disabled = visible.length === 0;
    }
  }
  function syncJobRowStage(jobId) {
    const list = $("#jobs-list");
    const row = $(`[data-job-row="${CSS.escape(jobId)}"]`, list);
    const job = (S.jobs || []).find((item) => item.id === jobId);
    if (!row || !job) return;
    const expanded = expandedJobs.has(jobId);
    const toggle = $(`[data-act="job-stage"]`, row);
    if (toggle) {
      const stageLabel = expanded ? "收起阶段" : "展开阶段";
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.setAttribute("aria-label", stageLabel);
      toggle.title = stageLabel;
      const use = $("svg use", toggle);
      if (use) use.setAttribute("href", `#i-${expanded ? "down" : "chev-right"}`);
    }
    const meta = $(".job-card__meta", row);
    if (meta) {
      const queueBadge = expanded && jobState(job).key === "waiting" ? jobQueueBadge(job) : "";
      const existingQueue = $(".job-card__queue", meta);
      if (queueBadge) {
        if (existingQueue) existingQueue.textContent = queueBadge;
        else meta.insertAdjacentHTML("beforeend", `<span class="job-card__queue">${esc(queueBadge)}</span>`);
      } else if (existingQueue) {
        existingQueue.remove();
      }
    }
    Array.from(row.children || []).forEach((el) => {
      if (el.classList?.contains("job-stages")) el.remove();
    });
    if (expanded) row.insertAdjacentHTML("beforeend", jobStagesHtml(job));
  }
  function syncJobCollectionGroup(groupKey) {
    const list = $("#jobs-list");
    const box = $(`[data-job-group="${CSS.escape(groupKey)}"]`, list);
    const head = box?.closest?.(".job-card--group");
    const group = jobCollections().find((item) => item.key === groupKey);
    if (!head || !group) return renderJobs();
    const expanded = expandedCollections.has(group.key);
    const expandBtn = $(`[data-act="job-expand"]`, head);
    if (expandBtn) {
      expandBtn.setAttribute("aria-expanded", String(expanded));
      expandBtn.setAttribute("aria-label", expanded ? "收起视频集" : "展开视频集");
      const use = $("svg use", expandBtn);
      if (use) use.setAttribute("href", `#i-${expanded ? "down" : "chev-right"}`);
    }
    const next = head.nextElementSibling;
    const hasChildren = Boolean(next && next.classList?.contains("job-children"));
    if (!expanded) {
      if (hasChildren) next.remove();
      return;
    }
    const limit = jobViewLimit.get(group.key) || JOB_PAGE_SIZE;
    const shown = group.jobs.slice(0, limit);
    const childrenHtml = shown.map((job) => jobRowHtml(job, { child: true, index: group.orderOf(job) })).join("");
    const moreHtml = group.jobs.length > shown.length
      ? `<button class="job-more" type="button" data-act="job-expand-more" data-group-key="${esc(group.key)}">继续展开</button>`
      : "";
    if (hasChildren) next.innerHTML = `${childrenHtml}${moreHtml}`;
    else head.insertAdjacentHTML("afterend", `<div class="job-children">${childrenHtml}${moreHtml}</div>`);
    syncJobsMutatingButtonsDisabled();
  }
  function syncJobsSelectionUi() {
    const list = $("#jobs-list");
    if (!list) return;
    list.classList.toggle("is-editing", S.jobEditMode);
    $$("[data-job-pick]", list).forEach((box) => {
      const id = box.dataset.jobPick;
      const selected = S.selectedJobs.has(id);
      box.checked = selected;
      box.closest(".job-card")?.classList.toggle("is-selected", selected);
    });
    const groups = jobCollections();
    $$("[data-job-group]", list).forEach((box) => {
      const group = groups.find((item) => item.key === box.dataset.jobGroup);
      if (!group) return;
      const picked = group.jobs.filter((job) => S.selectedJobs.has(job.id)).length;
      const everySelected = picked === group.jobs.length;
      box.checked = everySelected;
      box.indeterminate = picked > 0 && picked < group.jobs.length;
      box.dataset.groupState = picked > 0 && !everySelected ? "some" : "all";
      box.closest(".job-card--group")?.classList.toggle("is-selected", everySelected);
    });
    renderJobsToolbar();
  }
  function syncJobRowPending(jobId) {
    const list = $("#jobs-list");
    const row = $(`[data-job-row="${CSS.escape(jobId)}"]`, list);
    const job = (S.jobs || []).find((item) => item.id === jobId);
    if (!row || !job) return;
    const state = jobState(job);
    const pendingAction = jobActionsInFlight.get(jobId);
    const actionBtn = $(`[data-act="${state.act}"]`, row);
    if (actionBtn) actionBtn.textContent = pendingAction || state.action;
    const delBtn = $(`[data-act="job-delete"]`, row);
    if (delBtn) {
      delBtn.innerHTML = pendingAction ? esc(pendingAction) : '<svg class="ico"><use href="#i-trash"/></svg>';
    }
    const embedBtn = $(`[data-act="job-embedding-retry"]`, row);
    if (embedBtn) {
      embedBtn.disabled = Boolean(pendingAction || jobsBatchBusy);
      embedBtn.textContent = pendingAction === "提交中…" ? "提交中…" : "重试嵌入";
    }
    syncJobsMutatingButtonsDisabled();
  }
  function syncJobGroupPending(groupKey) {
    const list = $("#jobs-list");
    const box = $(`[data-job-group="${CSS.escape(groupKey)}"]`, list);
    const head = box?.closest?.(".job-card--group");
    if (!head) return;
    const pauseBtn = $(`[data-act="job-group-pause"]`, head);
    if (pauseBtn) {
      pauseBtn.textContent = jobGroupBusyAction?.key === groupKey && jobGroupBusyAction.action === "pause"
        ? "暂停中…" : "暂停整集";
    }
    const delBtn = $(`[data-act="job-group-delete"]`, head);
    if (delBtn) {
      delBtn.textContent = jobGroupBusyAction?.key === groupKey && jobGroupBusyAction.action === "delete"
        ? "删除中…" : "删除整集";
    }
    syncJobsMutatingButtonsDisabled();
  }
  /* 11-22 R2/R3：唯一删除路径——批量删除与「舍弃」共用，复用现成 cancel+DELETE
     两端点，不新增接口。终态直接 DELETE；paused→cancel→DELETE；
     running/waiting/switching→pause 成功后走 cancel→DELETE（pause 失败计入 skip）。
     cancel 成功但 DELETE 失败 → 任务已是 cancelled 终态、未卡中间态，返回 cancelled:true，
     再次点删除会按终态直接 DELETE 完成清理（重试安全）。 */
  async function deleteJobWithState(job) {
    const id = job?.id;
    if (!id) return { ok: false, reason: "missing-id" };
    const key = jobState(job).key;
    try {
      if (["running", "switching", "waiting"].includes(key)) {
        try { await post(`/jobs/${id}/pause`, {}); }
        catch (error) { return { ok: false, skipped: true, reason: error.message }; }
      }
      if (["paused", "running", "switching", "waiting"].includes(key)) {
        await post(`/jobs/${id}/cancel`, {});
        try {
          await del(`/jobs/${id}`);
          return { ok: true, mode: key === "paused" ? "cancel-delete" : "pause-cancel-delete" };
        } catch (error) {
          return { ok: false, cancelled: true, reason: error.message };
        }
      }
      await del(`/jobs/${id}`);
      return { ok: true, mode: "direct-delete" };
    } catch (error) {
      return { ok: false, reason: error.message };
    }
  }
  /* 11-22 R1：服务端判重（活跃归档口径 + 两层匹配）。失败返回 null，调用方跳过
     查重弹窗、直接走原流程，不让判重接口故障阻断批量操作。 */
  async function checkDuplicateJobs(ids) {
    try {
      const result = await post("/jobs/duplicate-check", { job_ids: ids });
      return Array.isArray(result?.items) ? result.items : [];
    } catch (error) {
      console.warn("[duplicate-check]", error.message);
      return null;
    }
  }
  /* 11-22 R4：继续导入——走现成 resummarize 管线新建带「（N）」后缀内容，
     返回新 job id；同一 matched_content_id 只调用一次（由 runBatch 去重）。 */
  async function resummarizeDuplicate(matchedContentId) {
    const result = await post(`/contents/${encodeURIComponent(matchedContentId)}/resummarize`, {});
    return result?.job?.id || "";
  }

  async function runJobRowAction(jobId, pendingLabel, request, feedback) {
    if (jobsBatchBusy) return toast("上一批操作还在进行中，请稍候");
    if (jobActionsInFlight.has(jobId)) return;
    const activeBefore = S.queue?.active_job_id || null;
    jobActionsInFlight.set(jobId, pendingLabel);
    syncJobRowPending(jobId);
    try {
      const result = await request();
      const refreshed = await syncJobsAfterMutation({ quiet: true });
      if (!refreshed) return toast("状态刷新失败，请刷新任务列表");
      const job = (S.jobs || []).find((item) => item.id === jobId) || null;
      const state = job ? jobState(job).key : "";
      toast(feedback({ result, state, job, activeBefore, queue: S.queue }));
    } catch (error) {
      toast(error.message);
    } finally {
      jobActionsInFlight.delete(jobId);
      syncJobRowPending(jobId);
    }
  }

  async function jobAction(action, jobId) {
    /* 11-21 R1（v2）：锁一直持有到刷新与重绘结束，刷新窗口期不再接同一批操作。 */
    if (jobsBatchBusy) return toast("上一批操作还在进行中，请稍候");
    if (jobId && jobActionsInFlight.has(jobId)) return toast("任务操作还在进行中，请稍候");
    /* 11-18c R3：批量按列表顺序接力，不按勾选顺序——否则队列里的先后跟用户看到的相反。 */
    const listOrder = new Map((S.jobs || []).map((job, index) => [job.id, index]));
    const ids = (jobId ? [jobId] : Array.from(S.selectedJobs))
      .sort((a, b) => (listOrder.get(a) ?? 0) - (listOrder.get(b) ?? 0));
    if (!ids.length) return toast("请先勾选任务");
    const route = { pause: "pause", resume: "resume", retry: "retry", delete: "" }[action];
    /* 批量继续走队尾（front=false）；单条行内「继续」仍默认插队。 */
    const query = action === "resume" ? "?front=false" : "";
    const batchButtons = $$('#jobs-batch-inline [data-act]');
    jobsBatchBusy = true;
    const pendingLabel = { pause: "暂停中…", resume: "恢复中…", retry: "重试中…", delete: "删除中…" }[action];
    ids.forEach((id) => jobActionsInFlight.set(id, pendingLabel));
    batchButtons.forEach((button) => { button.disabled = true; });
    renderJobs();
    /* R5：锁的三条释放路径都收敛到 finish——① 动作执行完 ② Esc/遮罩 ③ 执行中失败。
       finish 幂等，弹窗期间锁保持，勾选集在 dismiss 时保留。 */
    const retryProgress = $("#jobs-batch-progress");
    const showRetryProgress = (message) => {
      retryProgress.hidden = false;
      retryProgress.textContent = message;
    };
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      if (action === "retry") retryProgress.hidden = true;
      jobsBatchBusy = false;
      ids.forEach((id) => jobActionsInFlight.delete(id));
      batchButtons.forEach((button) => { button.disabled = false; });
      $$("#jobs-list [data-act]").forEach((button) => {
        if (JOB_MUTATING_ACTS.has(button.dataset.act)) button.disabled = false;
      });
      renderJobs();
    };

    /* plan = null 或 { mode: "import"|"discard", dupById, handledContents? }。
       import 按 matched_content_id 去重，同批同内容只建一份副本。 */
    const runBatch = async (plan) => {
      const mode = plan?.mode || "";
      /* 成功与失败分开计数：慢请求不等于卡死，失败项也要在进度里看得见。 */
      let ok = 0;
      let failed = 0;
      let resumed = 0;
      let skipped = 0;
      let directDeleted = 0;
      let cancelDeleted = 0;
      let deleteSkipped = 0;
      let imported = 0;
      let discarded = 0;
      let cleanupFailed = 0;
      let pauseConfirmed = 0;
      let pauseUnconfirmed = 0;
      let resumeQueued = 0;
      let resumeStarted = 0;
      let resumeUnconfirmed = 0;
      let refreshFailed = 0;
      const retriedIds = [];
      /* R7：逐项记录旧→新 job ID，迁移点以服务端返回的新 ID 为准，
         最终用两个 ID 分别核对「新卡进入进行区」与「旧卡离开失败区」。 */
      const retryPairs = [];
      try {
        if (action === "retry") showRetryProgress(`正在重试 ${ids.length} 项…`);
        for (let index = 0; index < ids.length; index += 1) {
          const id = ids[index];
          /* 请求发出前先报「第几项」，单条慢请求期间反馈也不会断。 */
          if (action === "retry") {
            showRetryProgress(`正在重试第 ${index + 1}/${ids.length} 项（成功 ${ok}，失败 ${failed}）`);
          }
          let changed = false;
          try {
            const item = (S.jobs || []).find((jobItem) => jobItem.id === id) || {};
            const dup = plan?.dupById.get(id);
            if (dup && mode === "discard") {
              /* R3 舍弃：与批量删除共用 deleteJobWithState，只删任务不动 content。 */
              const result = await deleteJobWithState(item);
              if (result.ok) { discarded += 1; ok += 1; }
              else { failed += 1; }
            } else if (dup && mode === "import") {
              /* R4 继续导入：走 resummarize 新建带「（N）」后缀内容；同批同内容一份副本。 */
              const contentKey = dup.matched_content_id || id;
              if (!plan.handledContents.has(contentKey)) {
                plan.handledContents.add(contentKey);
                const newId = await resummarizeDuplicate(contentKey);
                if (newId) {
                  imported += 1;
                  ok += 1;
                  retriedIds.push(newId);
                  /* 新任务成功入队后才清理同一内容的全部旧任务。 */
                  ids.forEach((siblingId) => {
                    const siblingDup = plan.dupById.get(siblingId);
                    if (siblingDup && (siblingDup.matched_content_id || siblingId) === contentKey) {
                      plan.handledContents.add(siblingId);
                    }
                  });
                  for (const siblingId of ids) {
                    const siblingDup = plan.dupById.get(siblingId);
                    if (!siblingDup || (siblingDup.matched_content_id || siblingId) !== contentKey) continue;
                    const clean = await deleteJobWithState((S.jobs || []).find((jobItem) => jobItem.id === siblingId) || {});
                    if (clean.ok) discarded += 1; else cleanupFailed += 1;
                  }
                } else {
                  failed += 1;
                }
              }
            } else if (action === "delete") {
              /* R2：三态分流——终态直接删，暂停 cancel→删，进行中 pause→cancel→删。
                 失败原因由 humanizeApiError 呈现，四类结果分别计数。 */
              const result = await deleteJobWithState(item);
              if (result.ok) {
                ok += 1;
                if (result.mode === "direct-delete") directDeleted += 1;
                else cancelDeleted += 1;
              } else if (result.skipped) deleteSkipped += 1;
              else failed += 1;
            } else if (action === "retry") {
              /* 11-22：后端 /retry 只接受 failed/cancelled，暂停任务返回 409 job_not_retryable。
                 按每项当前状态分流：暂停→继续（resume，返回 JobResponse.id），
                 排队/进行中→跳过（系统本就会接手，重试无意义），其余才走 retry（返回 ImportResponse.job.id）。 */
              const current = jobState(item).key;
              if (current === "paused") {
                const result = await post(`/jobs/${id}/resume?front=false`, {});
                resumed += 1;
                if (result?.id) retriedIds.push(result.id);
              } else if (["running", "switching", "waiting", "completed"].includes(current)) {
                skipped += 1;
              } else {
                const result = await post(`/jobs/${id}/retry`, {});
                if (result?.job?.id) {
                  retriedIds.push(result.job.id);
                  retryPairs.push({ oldId: id, newId: result.job.id });
                }
              }
              ok += 1;
            } else {
              const result = await post(`/jobs/${id}/${route}${query}`, {});
              ok += 1;
            }
            changed = true;
          } catch (error) {
            failed += 1;
            console.warn("[jobAction]", id, error.message);
          }
          if (changed) {
            /* 11-22：每项成功后立即刷新 jobs+queue 并重绘。四类批量动作都会改变
               任务的筛选归属（继续/重试离开未完成区、暂停进入未完成区、删除消失），
               等整批结束才刷会让前几项滞留在原区。 */
            const refreshed = await syncJobsAfterMutation({ quiet: true });
            if (!refreshed) refreshFailed += 1;
            else if (action === "pause" || action === "resume") {
              const latest = (S.jobs || []).find((jobItem) => jobItem.id === id);
              const key = latest ? jobState(latest).key : "";
              if (action === "pause") {
                if (key === "paused") pauseConfirmed += 1;
                else pauseUnconfirmed += 1;
              } else if (key === "waiting") resumeQueued += 1;
              else if (key === "running") resumeStarted += 1;
              else resumeUnconfirmed += 1;
            }
          }
          if (action === "retry") {
            showRetryProgress(`已处理 ${index + 1}/${ids.length} 项（成功 ${ok}，失败 ${failed}）`);
          }
        }
        if (jobId) S.selectedJobs.delete(jobId);
        else S.selectedJobs.clear();
        const finalRefreshed = await syncJobsAfterMutation({ quiet: true });
        if (!finalRefreshed) refreshFailed += 1;
        if (action === "retry") {
          if (!finalRefreshed) {
            const parts = [`已处理 ${ok}/${ids.length} 项`];
            if (failed) parts.push(`${failed} 项请求失败`);
            parts.push("状态刷新失败，结果未核实");
            toast(parts.join("，"));
            return;
          }
          /* 最终提示只报刷新后核对到的结果：HTTP 成功不等于真的进了进行区。 */
          const stateOf = (jobId) => {
            const job = (S.jobs || []).find((item) => item.id === jobId);
            return job ? jobState(job).key : "";
          };
          const liveKeys = ["running", "switching", "waiting"];
          const endedKeys = ["completed", "failed", "cancelled", "paused"];
          const entered = retriedIds.filter((jobId) => liveKeys.includes(stateOf(jobId))).length;
          const ended = retriedIds.filter((jobId) => endedKeys.includes(stateOf(jobId))).length;
          const missing = retriedIds.length - entered - ended;
          /* R7：新版进入进行区后，旧失败卡应被按内容归并顶掉；不整批隐藏，
             只按每个旧 ID 的真实展示结果核对，避免掩盖未刷新或再次失败。 */
          const shownIds = new Set(filteredJobs().map((job) => job.id));
          const oldStillShown = retryPairs.filter((pair) => shownIds.has(pair.oldId)).length;
          const parts = [`已进入进行区 ${entered} 项`];
          if (oldStillShown) parts.push(`${oldStillShown} 项旧卡仍在原区`);
          if (imported) parts.push(`${imported} 项已生成带序号副本`);
          if (discarded) parts.push(`${discarded} 项重复任务已舍弃`);
          if (cleanupFailed) parts.push(`${cleanupFailed} 项副本已生成但旧任务待清理`);
          if (resumed) parts.push(`${resumed} 项已暂停转继续`);
          if (skipped) parts.push(`${skipped} 项进行中/已完成已跳过`);
          if (failed) parts.push(`${failed} 项请求失败`);
          if (ended) parts.push(`${ended} 项已结束`);
          if (missing > 0) parts.push(`${missing} 项未出现在列表中`);
          toast(parts.join("，"));
        } else if (mode === "import" || mode === "discard") {
          const parts = [];
          if (imported) parts.push(`继续导入 ${imported} 份副本`);
          if (discarded) parts.push(`舍弃 ${discarded} 条重复任务`);
          if (cleanupFailed) parts.push(`${cleanupFailed} 项旧任务待清理，可再次舍弃`);
          if (resumed) parts.push(`${resumed} 项已暂停转继续`);
          if (skipped) parts.push(`${skipped} 项已跳过`);
          if (failed) parts.push(`${failed} 项请求失败`);
          toast(parts.length ? parts.join("，") : "没有可处理的项目");
        } else if (action === "delete") {
          /* R2 四类反馈：直接删除 N / 暂停转取消删除 M / 跳过 K / 失败 J。 */
          const parts = [`直接删除 ${directDeleted} 项`];
          if (cancelDeleted) parts.push(`暂停转取消删除 ${cancelDeleted} 项`);
          if (deleteSkipped) parts.push(`跳过保留 ${deleteSkipped} 项`);
          if (failed) parts.push(`失败 ${failed} 项`);
          if (!finalRefreshed) parts.push("列表刷新失败，显示可能未更新");
          toast(parts.join("，"));
        } else if (action === "pause") {
          const parts = [`已暂停 ${pauseConfirmed} 项`];
          if (pauseUnconfirmed) parts.push(`${pauseUnconfirmed} 项状态未确认`);
          if (failed) parts.push(`${failed} 项操作失败`);
          if (refreshFailed) parts.push(`${refreshFailed} 次状态刷新失败`);
          toast(parts.join("，"));
        } else if (action === "resume") {
          const parts = [`已重新排队 ${resumeQueued} 项`, `已开始处理 ${resumeStarted} 项`];
          if (resumeUnconfirmed) parts.push(`${resumeUnconfirmed} 项状态未确认`);
          if (failed) parts.push(`${failed} 项操作失败`);
          if (refreshFailed) parts.push(`${refreshFailed} 次状态刷新失败`);
          toast(parts.join("，"));
        } else {
          toast(`已处理 ${ok}/${ids.length} 项${failed ? `，${failed} 项未成功` : ""}`);
        }
      } finally {
        if (ok > 0 && !mode) {
          if (action === "pause" || action === "resume") trackUsage({ job_pause_resume_count: 1 });
          else if (action === "retry") trackUsage({ job_manual_retry_count: 1 });
        }
        finish();
      }
    };

    /* R1：重试/继续前服务端判重；删除入口不弹查重（唯一口径）。查重失败返回 null，
       不阻断、直接走原流程，避免判重接口故障拖垮批量操作。 */
    if (action === "retry" || action === "resume") {
      const checked = await checkDuplicateJobs(ids);
      if (checked) {
        const dupById = new Map();
        const byContent = new Map();
        checked.forEach((entry) => {
          if (!entry?.is_duplicate) return;
          dupById.set(entry.job_id, entry);
          const key = entry.matched_content_id || entry.job_id;
          if (!byContent.has(key)) byContent.set(key, { title: entry.matched_title || "未命名内容", count: 0 });
          byContent.get(key).count += 1;
        });
        if (dupById.size) {
          const allLines = [];
          byContent.forEach((group) => allLines.push(`《${group.title}》— ${group.count} 条任务命中`));
          const lines = allLines.slice(0, 8);
          if (allLines.length > 8) lines.push(`……等 ${allLines.length} 条内容`);
          const summary = `选中 ${ids.length} 项中有 ${dupById.size} 条在知识库已有内容（${byContent.size} 条内容）。继续导入将新建 ${byContent.size} 份带序号副本并移除对应旧任务；舍弃则只移除这 ${dupById.size} 条任务、知识库内容保留。其余任务照常处理。`;
          requestTriageConfirmation(
            summary, lines,
            () => runBatch({ mode: "import", dupById, handledContents: new Set() }),
            () => runBatch({ mode: "discard", dupById }),
            () => finish(),
          );
          return;
        }
      }
    }
    return runBatch(null);
  }
  async function loadJobStages(jobId) {
    try {
      jobEvents.set(jobId, await api(`/jobs/${encodeURIComponent(jobId)}/events`));
    } catch (error) {
      /* 11-22：失败不能写空数组缓存——[] 会让加载骨架消失、渲染出空白轨道，
         且缓存命中后再点展开也不重试。删掉条目保留重试能力，错误交给 toast。 */
      jobEvents.delete(jobId);
      toast(`读取阶段失败：${error.message}`);
    }
    syncJobRowStage(jobId);
  }

  /* ------------------------- 图三：知识库 ------------------------- */
  function libraryEntries() {
    const query = S.libQuery.trim().toLowerCase();
    const ctx = {
      domainIds: S.activeDomainIds, tagIds: S.activeTagIds,
      purposeCodes: S.activePurposeCodes, starredOnly: S.starredOnly, filters: S.libFilters,
    };
    return S.history.filter((entry) => {
      const content = contentOf(entry);
      if (!contentMatchesFilters(content, ctx)) return false;
      if (!query) return true;
      if (S.libSearchRemoteQuery === query && S.libSearchRemoteIds?.has(content.id)) return true;
      return [content.title, content.author, content.introduction,
        ...(content.domain_names || []), ...(content.tag_names || [])]
        .filter(Boolean).some((value) => String(value).toLowerCase().includes(query));
    });
  }
  /* 11-23：结构化筛选的唯一实现——知识库列表与详情左栏共用，保证类内 OR、类间 AND 的口径一致。 */
  function contentMatchesFilters(content, ctx) {
    const f = ctx.filters || {};
    const domainIds = ctx.domainIds || [];
    const tagIds = ctx.tagIds || [];
    const purposeCodes = ctx.purposeCodes || [];
    const isTextLike = ["article", "image", "pdf"].includes(content.kind);
    const bounds = { short: [0, 300], medium: [300, 900], long: [900, 1800], xl: [1800, Infinity] };
    const matchesSelectedValues = (selected, values) => !selected.length
      || (selected.includes("other") && !values.length)
      || selected.some((id) => id !== "other" && values.includes(id));
    if (ctx.starredOnly && !content.starred) return false;
    if (ctx.mode === "remove") {
      const ids = ctx.modeKind === "tag" ? content.tag_ids || [] : [];
      if (!ids.includes(ctx.modeTargetId)) return false;
    } else {
      if (!matchesSelectedValues(domainIds, content.domain_ids || [])) return false;
      if (!matchesSelectedValues(tagIds, content.tag_ids || [])) return false;
      if (!matchesSelectedValues(purposeCodes, content.purposes || [])) return false;
    }
    if (f.platform && content.platform !== f.platform) return false;
    if (f.kind === "article" && !isTextLike) return false;
    if (f.kind && f.kind !== "article" && content.kind !== f.kind) return false;
    if (f.introduction === "missing" && String(content.introduction || "").trim()) return false;
    if (f.duration) {
      const seconds = Number(content.duration_seconds);
      const range = bounds[f.duration];
      if (
        isTextLike || !Number.isFinite(seconds) || seconds <= 0 || !range
        || seconds < range[0] || seconds >= range[1]
      ) return false;
    }
    return true;
  }
  /* 11-23：进入详情时冻结当时的筛选条件与有序内容 ID 快照；左栏与上下条按快照驱动，详情改属性不立刻移出。 */
  function currentQuickContext() {
    const filters = S.libFilters;
    const ids = visibleLibraryContentIds();
    const active = S.activeDomainIds.length || S.activeTagIds.length || S.activePurposeCodes.length
      || S.starredOnly || Boolean(S.libSearch?.trim()) || Boolean(S.libCollection)
      || Object.keys(filters).some((key) => filters[key]);
    return active ? {
      ids,
      domainIds: [...S.activeDomainIds], tagIds: [...S.activeTagIds],
      purposeCodes: [...S.activePurposeCodes], starredOnly: S.starredOnly, filters: { ...filters },
    } : { ids };
  }
  /* R4：合集归属与归档资格来自该内容最新的成功任务；失败重试不覆盖已保存的笔记归属。 */
  function archivedJobByContent() {
    const map = new Map();
    S.jobs.forEach((job) => {
      if (!job.content_id || String(job.state || "").toLowerCase() !== "completed") return;
      const previous = map.get(job.content_id);
      if (!previous || String(job.created_at || "") >= String(previous.created_at || "")) {
        map.set(job.content_id, job);
      }
    });
    return map;
  }
  /* 11-22：合集归属统一取数——history 自带 job（含 paused/failed）优先，
     archivedJobByContent（只认 completed）兜底。内容页侧栏与知识库页共用，避免口径分叉。 */
  function collectionInfoOf(entry, jobMap) {
    const entryJob = entry && typeof entry.job === "object" ? entry.job : null;
    const archived = jobMap.get(idOf(entry));
    const source = entryJob?.collection_id ? entryJob : archived;
    return {
      collectionId: String(source?.collection_id || ""),
      title: String(source?.collection_title || ""),
      total: Number(source?.collection_total) || 0,
    };
  }
  /* R4：失败/进行中的最新重试不移出已有归档内容；从未成功归档的内容仍保持单条。 */
  function libraryGroups() {
    const jobMap = archivedJobByContent();
    const buckets = new Map();
    const singles = [];
    libraryEntries().forEach((entry) => {
      const info = collectionInfoOf(entry, jobMap);
      if (!info.collectionId) { singles.push({ type: "single", entry }); return; }
      if (!buckets.has(info.collectionId)) {
        buckets.set(info.collectionId, {
          type: "collection", id: info.collectionId,
          rawTitle: info.title, total: info.total, entries: [],
        });
      }
      buckets.get(info.collectionId).entries.push(entry);
    });
    // 进集标题：优先合集名，缺名时用集内条数，不留「导入 条」这种空位。
    buckets.forEach((bucket) => {
      bucket.title = cleanCollectionTitle(bucket.rawTitle)
        || `导入 ${bucket.total || bucket.entries.length} 条`;
    });
    // 进入某个集后只列该集的已归档内容；单条内容不成集，避免只含一项的父集。
    if (S.libCollection) {
      const bucket = buckets.get(S.libCollection);
      return { collections: [], singles: (bucket?.entries || []).map((entry) => ({ type: "single", entry })) };
    }
    const collections = [];
    buckets.forEach((bucket) => {
      if (bucket.entries.length > 1) collections.push(bucket);
      else bucket.entries.forEach((entry) => singles.push({ type: "single", entry }));
    });
    return { collections, singles };
  }
  const PURPOSE_OPTIONS = [
    { id: "inspiration", name: "灵感" }, { id: "knowledge", name: "知识" },
    { id: "tool", name: "工具" }, { id: "temporary", name: "临时" },
  ];
  function visibleLibraryContentIds() {
    const groups = libraryGroups();
    return Array.from(new Set([
      ...groups.collections.flatMap((group) => group.entries.map(idOf)),
      ...groups.singles.map((item) => idOf(item.entry)),
    ]));
  }
  function syncContentStarButtons(contentId) {
    const starred = contentOf(S.historyById.get(contentId)).starred === true;
    const label = starred ? "取消星标" : "设为星标";
    const selector = `[data-act="tile-star"][data-content-id="${CSS.escape(contentId)}"], [data-act="doc-star"][data-content-id="${CSS.escape(contentId)}"]`;
    $$(selector).forEach((button) => {
      button.disabled = S.starBusyIds.has(contentId);
      button.classList.toggle("is-starred", starred);
      button.textContent = starred ? "★" : "☆";
      button.setAttribute("aria-label", label);
      button.setAttribute("aria-pressed", String(starred));
      button.dataset.tip = label;
      button.title = label;
    });
  }
  async function toggleContentStar(contentId) {
    if (!contentId || S.starBusyIds.has(contentId)) return;
    const current = contentOf(S.historyById.get(contentId)).starred === true;
    S.starBusyIds.add(contentId);
    syncContentStarButtons(contentId);
    let changed = false;
    try {
      const updated = await patch(`/contents/${encodeURIComponent(contentId)}`, { starred: !current });
      const content = patchContentInMemory(contentId, updated);
      if (S.contentId === contentId && S.content) Object.assign(S.content, content);
      changed = content.starred !== current;
    } catch (error) {
      toast(error.message);
    } finally {
      S.starBusyIds.delete(contentId);
      if (S.route === "library" && S.starredOnly && changed) renderLibrary();
      else {
        syncContentStarButtons(contentId);
        if (S.route === "content") syncQuickItemStar(contentId);
      }
    }
  }
  async function toggleContentPurpose(contentId, purposeId, button) {
    if (!contentId || !purposeId || S.purposeBusyIds.has(contentId)) return;
    const current = Array.isArray(contentOf(S.historyById.get(contentId)).purposes)
      ? contentOf(S.historyById.get(contentId)).purposes : [];
    const next = current.includes(purposeId)
      ? current.filter((id) => id !== purposeId)
      : [...current, purposeId];
    S.purposeBusyIds.add(contentId);
    if (button) button.disabled = true;
    try {
      const updated = await patch(`/contents/${encodeURIComponent(contentId)}`, { purposes: next });
      const content = patchContentInMemory(contentId, updated);
      if (S.contentId === contentId && S.content) Object.assign(S.content, content);
      const selected = (content.purposes || []).includes(purposeId);
      if (button) {
        button.classList.toggle("is-selected", selected);
        button.setAttribute("aria-pressed", String(selected));
      }
      if (S.route === "library") renderLibrary();
    } catch (error) {
      toast(error.message);
    } finally {
      S.purposeBusyIds.delete(contentId);
      if (button) button.disabled = false;
    }
  }
  const GROUP_PICK_FIELDS = { domain: "domain_ids", tag: "tag_ids", purpose: "purposes" };
  function groupPickCounts(contentIds) {
    const counts = { domain: new Map(), tag: new Map(), purpose: new Map() };
    for (const id of contentIds) {
      const content = contentOf(S.historyById.get(id));
      for (const [kind, field] of Object.entries(GROUP_PICK_FIELDS)) {
        for (const value of content[field] || []) {
          counts[kind].set(value, (counts[kind].get(value) || 0) + 1);
        }
      }
    }
    return counts;
  }
  function openGroupPick(contentIds, options = {}) {
    const scope = options.scope === "purpose" || options.scope === "group" ? options.scope : "all";
    const allowedKinds = scope === "purpose"
      ? ["purpose"]
      : scope === "group" ? ["tag", "domain"] : ["purpose", "tag", "domain"];
    const kind = allowedKinds.includes(options.kind) ? options.kind : allowedKinds[0];
    S.groupPick = {
      contentIds: [...contentIds], failures: [], scope, allowedKinds, kind, counts: groupPickCounts(contentIds),
      changes: { domain: new Map(), tag: new Map(), purpose: new Map() },
      resetDomains: false, newTag: "",
    };
    renderGroupPickModal();
  }
  function closeGroupPickModal() {
    if (S.groupPickSubmitting) return;
    S.groupPick = null;
    $("#group-pick-modal").hidden = true;
  }
  function renderBatchFailures(failures) {
    return failures.map(({ id, reason }) => {
      const title = contentOf(S.historyById.get(id)).title || id;
      const message = {
        content_not_found: "内容不存在",
        tag_not_found: "所选标签不存在",
        domain_ids_invalid: "单条内容最多设置 5 个领域",
      }[reason] || reason || "请求失败";
      return `<div class="group-pick__row"><span>${esc(title)} · ${esc(message)}</span></div>`;
    }).join("");
  }
  function renderGroupPickModal() {
    const state = S.groupPick;
    const modal = $("#group-pick-modal");
    modal.hidden = !state;
    if (!state) return;
    $("#group-pick-title").textContent = state.scope === "purpose"
      ? (state.contentIds.length === 1 ? "选择用处" : "批量选择用处")
      : (state.contentIds.length === 1 ? "编辑分组" : "批量编辑");
    const groups = state.kind === "domain" ? (S.topics || [])
      : state.kind === "tag" ? (S.tags || []) : PURPOSE_OPTIONS;
    const changes = state.changes[state.kind];
    const counts = state.counts[state.kind];
    const list = $("#group-pick-list");
    const scroll = list.scrollTop;
    const busy = S.groupPickSubmitting;
    const resetting = state.kind === "domain" && state.resetDomains;
    const failures = $("#group-pick-failures");
    failures.hidden = !state.failures.length;
    failures.innerHTML = renderBatchFailures(state.failures);
    list.innerHTML = groups.map((group) => {
      const checked = changes.get(group.id) ?? (counts.get(group.id) === state.contentIds.length);
      return `<label class="group-pick__row"><input type="checkbox" data-group-pick-id="${esc(group.id)}"
        ${checked ? "checked" : ""} ${busy || resetting ? "disabled" : ""} /><span>${esc(group.name)}</span></label>`;
    }).join("") || '<div class="group-pick__row"><span>暂无选项</span></div>';
    $$('[data-group-pick-id]', list).forEach((input) => {
      const id = input.dataset.groupPickId;
      input.indeterminate = !changes.has(id) && (counts.get(id) || 0) > 0
        && counts.get(id) < state.contentIds.length;
    });
    list.scrollTop = scroll;
    const newTag = $("#group-pick-new-tag");
    newTag.hidden = state.kind !== "tag";
    newTag.disabled = busy;
    newTag.value = state.newTag;
    const tabs = $("#group-pick-tabs");
    if (tabs) tabs.hidden = state.allowedKinds.length <= 1;
    $$("[data-act='group-pick-kind']", modal).forEach((button) => {
      const visible = state.allowedKinds.includes(button.dataset.kind);
      button.hidden = !visible;
      button.classList.toggle("is-current", button.dataset.kind === state.kind);
      button.setAttribute("aria-selected", String(button.dataset.kind === state.kind));
      button.disabled = busy;
    });
    const resetDomains = $("#group-pick-reset-domains");
    resetDomains.hidden = state.kind !== "domain";
    resetDomains.disabled = busy;
    resetDomains.setAttribute("aria-pressed", String(resetting));
    resetDomains.textContent = resetting ? "取消恢复自动领域" : "恢复自动领域";
    syncGroupPickSummary();
  }
  function syncGroupPickSummary() {
    const state = S.groupPick;
    const modal = $("#group-pick-modal");
    $("#group-pick-count").textContent = `${state.contentIds.length} 条内容`;
    const submit = $("[data-act='group-pick-submit']", modal);
    submit.textContent = S.groupPickSubmitting ? "保存中…"
      : state.failures.length ? `重试失败 (${state.failures.length})` : "保存";
    submit.disabled = S.groupPickSubmitting || (!state.failures.length && !state.resetDomains
      && !state.newTag.trim() && !Object.values(state.changes).some((changes) => changes.size));
  }
  function groupPickPayload(content, state) {
    const payload = {};
    for (const [kind, field] of Object.entries(GROUP_PICK_FIELDS)) {
      const current = content[field] || [];
      const next = new Set(current);
      for (const [id, checked] of state.changes[kind]) {
        if (checked) next.add(id);
        else next.delete(id);
      }
      if (next.size !== current.length || current.some((id) => !next.has(id))) {
        payload[field] = [...next];
      }
    }
    if (state.resetDomains && ["manual", "cleared"].includes(content.domain_override_state)) {
      payload.domain_reset_to_auto = true;
    }
    return payload;
  }
  async function submitGroupPick() {
    const state = S.groupPick;
    if (!state || S.groupPickSubmitting) return;
    const ids = state.contentIds;
    S.groupPickSubmitting = true;
    renderGroupPickModal();
    try {
      if (state.newTag.trim()) {
        const tag = await findOrCreateContentTag(state.newTag.trim(), S.tags);
        state.changes.tag.set(tag.id, true);
        state.newTag = "";
      }
      const report = await runLibraryBatches(ids, async (batchIds) => {
        const result = { succeeded: [], skipped: [], failed: [] };
        for (const id of batchIds) {
          const content = contentOf(S.historyById.get(id));
          const payload = groupPickPayload(content, state);
          if (!Object.keys(payload).length) {
            result.skipped.push(id);
            continue;
          }
          try {
            if (payload.domain_ids?.length > 5) throw new Error("domain_ids_invalid");
            const updated = await patch(`/contents/${encodeURIComponent(id)}`, payload);
            patchContentInMemory(id, updated);
            if (S.contentId === id && S.content) Object.assign(S.content, updated);
            result.succeeded.push(id);
          } catch (error) {
            result.failed.push({ id, reason: error.message });
          }
        }
        return result;
      });
      state.failures = report.failed;
      if (state.failures.length) {
        state.contentIds = state.failures.map(({ id }) => id);
        state.counts = groupPickCounts(state.contentIds);
      }
      renderLibrary();
      toast(`已更新 ${report.succeeded.length} 条，跳过 ${report.skipped.length} 条，失败 ${report.failed.length} 条`);
      if (!state.failures.length) {
        S.groupPickSubmitting = false;
        closeGroupPickModal();
      }
    } catch (error) {
      toast(error.message);
    } finally {
      S.groupPickSubmitting = false;
      if (S.groupPick) renderGroupPickModal();
    }
  }
  function libraryCoverOrientation(platform) {
    return String(platform || "").toLowerCase() === "xiaohongshu" ? "portrait" : "landscape";
  }
  function currentLibCols() {
    if (typeof getComputedStyle === "function" && typeof document !== "undefined") {
      const raw = getComputedStyle(document.documentElement).getPropertyValue("--lib-cols");
      const parsed = Number.parseInt(String(raw || "").trim(), 10);
      if (parsed > 0) return parsed;
    }
    return 5;
  }
  function renderAdaptiveLibraryRows(tileItems, cols) {
    const colCount = Math.max(1, Math.floor(Number(cols) || 5));
    const rows = [];
    for (let i = 0; i < tileItems.length; i += colCount) {
      const row = tileItems.slice(i, i + colCount);
      const rowHtml = row.map((item) => item.html).join("");
      let portraitCount = 0;
      let landscapeCount = 0;
      row.forEach((item) => {
        if (item.orientation === "portrait") portraitCount += 1;
        else landscapeCount += 1;
      });
      if (landscapeCount === 0) {
        rows.push(`<div class="lib-cards-row lib-cards-row--pure-portrait">${rowHtml}</div>`);
      } else if (portraitCount === 0) {
        rows.push(`<div class="lib-cards-row lib-cards-row--pure-landscape">${rowHtml}</div>`);
      } else {
        const tracks = row.map((item) =>
          item.orientation === "portrait" ? "minmax(0, 1fr)" : "minmax(0, 1.25fr)"
        );
        while (tracks.length < colCount) tracks.push("minmax(0, 1.125fr)");
        const gapPx = (landscapeCount / colCount) > 0.4 ? 16 : 20;
        rows.push(
          `<div class="lib-cards-row lib-cards-row--mixed" style="grid-template-columns:${tracks.join(" ")};--lib-row-gap:${gapPx}px">${rowHtml}</div>`
        );
      }
    }
    return rows.join("");
  }
  const PURPOSE_LABELS = { knowledge: "知识", tool: "工具", inspiration: "灵感", temporary: "临时" };
  function renderCardMetaHtml(content, options = {}) {
    const interactive = Boolean(options.interactive);
    const maxVisible = Number(options.maxVisible) > 0 ? Number(options.maxVisible) : 4;
    const visible = options.forceAll
      ? { domain: true, purpose: true, tag: true }
      : (S.libCardMetaVisible || { domain: false, purpose: false, tag: true });
    const order = S.libCardMetaOrder || ["purpose", "tag", "domain"];
    if (!order.some((key) => visible[key])) return "";
    const chips = [];
    order.forEach((key) => {
      if (!visible[key]) return;
      if (key === "domain") {
        (content?.domain_names || []).forEach((name, index) => {
          if (!name) return;
          const id = (content?.domain_ids || [])[index] || "";
          if (interactive && id) {
            chips.push(`<button class="tile__chip tile__chip--domain" type="button" data-act="lib-group-select" data-kind="domain" data-id="${esc(id)}" title="领域：${esc(name)}">${esc(name)}</button>`);
          } else {
            chips.push(`<span class="tile__chip tile__chip--domain" title="领域：${esc(name)}">${esc(name)}</span>`);
          }
        });
      } else if (key === "purpose") {
        (content?.purposes || []).filter(Boolean).forEach((code) => {
          const label = PURPOSE_LABELS[code] || code;
          if (interactive) {
            chips.push(`<button class="tile__chip tile__chip--purpose" type="button" data-act="lib-group-select" data-kind="purpose" data-id="${esc(code)}" title="用处：${esc(label)}"><i class="tile__dot tile__dot--${esc(code)}"></i>${esc(label)}</button>`);
          } else {
            chips.push(`<span class="tile__chip tile__chip--purpose" title="用处：${esc(label)}"><i class="tile__dot tile__dot--${esc(code)}"></i>${esc(label)}</span>`);
          }
        });
      } else if (key === "tag") {
        (content?.tag_names || []).forEach((name, index) => {
          if (!name) return;
          const id = (content?.tag_ids || [])[index] || "";
          if (interactive && id) {
            chips.push(`<button class="tile__chip tile__chip--tag" type="button" data-act="lib-group-select" data-kind="tag" data-id="${esc(id)}" title="标签：${esc(name)}">${esc(name)}</button>`);
          } else {
            chips.push(`<span class="tile__chip tile__chip--tag" title="标签：${esc(name)}">${esc(name)}</span>`);
          }
        });
      }
    });
    if (!chips.length) return "";
    const shown = chips.slice(0, maxVisible);
    const hiddenCount = chips.length - shown.length;
    if (hiddenCount > 0) {
      shown.push(`<span class="tile__chip tile__chip--more" title="还有 ${hiddenCount} 项">+${hiddenCount}</span>`);
    }
    return `<div class="tile__meta">${shown.join("")}</div>`;
  }
  function renderIntroMetaHtml(content) {
    const parts = [];
    const dateText = fmtShortDate(content?.created_at);
    if (dateText) {
      parts.push(`<span class="intro-card__meta-date">${esc(dateText)}</span>`);
    }
    const visible = { domain: true, purpose: true, tag: true };
    const order = S.libCardMetaOrder || ["purpose", "tag", "domain"];
    const chips = [];
    order.forEach((key) => {
      if (!visible[key]) return;
      if (key === "domain") {
        (content?.domain_names || []).forEach((name, index) => {
          if (!name) return;
          const id = (content?.domain_ids || [])[index] || "";
          chips.push(id
            ? `<button class="tile__chip tile__chip--domain" type="button" data-act="lib-group-select" data-kind="domain" data-id="${esc(id)}" title="领域：${esc(name)}">${esc(name)}</button>`
            : `<span class="tile__chip tile__chip--domain" title="领域：${esc(name)}">${esc(name)}</span>`);
        });
      } else if (key === "purpose") {
        (content?.purposes || []).filter(Boolean).forEach((code) => {
          const label = PURPOSE_LABELS[code] || code;
          chips.push(`<button class="tile__chip tile__chip--purpose" type="button" data-act="lib-group-select" data-kind="purpose" data-id="${esc(code)}" title="用处：${esc(label)}"><i class="tile__dot tile__dot--${esc(code)}"></i>${esc(label)}</button>`);
        });
      } else if (key === "tag") {
        (content?.tag_names || []).forEach((name, index) => {
          if (!name) return;
          const id = (content?.tag_ids || [])[index] || "";
          chips.push(id
            ? `<button class="tile__chip tile__chip--tag" type="button" data-act="lib-group-select" data-kind="tag" data-id="${esc(id)}" title="标签：${esc(name)}">${esc(name)}</button>`
            : `<span class="tile__chip tile__chip--tag" title="标签：${esc(name)}">${esc(name)}</span>`);
        });
      }
    });
    if (chips.length) {
      const shown = chips.slice(0, 3);
      const hiddenCount = chips.length - shown.length;
      if (hiddenCount > 0) {
        shown.push(`<span class="tile__chip tile__chip--more" title="还有 ${hiddenCount} 项">+${hiddenCount}</span>`);
      }
      parts.push(...shown);
    } else {
      const platform = platformLabel(content?.platform);
      const duration = contentDurationLabel(content);
      if (platform) parts.push(`<span class="intro-card__meta-text">${esc(platform)}</span>`);
      if (duration) parts.push(`<span class="intro-card__meta-text intro-card__meta-num">${esc(duration)}</span>`);
    }
    if (!parts.length) return "";
    return `<div class="tile__meta intro-card__meta">${parts.join('<span class="intro-card__sep" aria-hidden="true">·</span>')}</div>`;
  }
  function readCoverLayout(value) {
    return value === "masonry" || value === "justified" ? value : "classic";
  }
  function readCoverSize(value, fallback) {
    const size = Number(value);
    return size >= 60 && size <= 390 && size % 2 === 0 ? size : fallback;
  }
  function renderLibraryCoverMetadata(content) {
    const visible = S.libCardMetaVisible;
    const values = { domain: content.domain_names || [], purpose: content.purposes || [], tag: content.tag_names || [] };
    const labels = { purpose: PURPOSE_LABELS };
    const groups = S.libCardMetaOrder.filter((kind) => visible[kind]).map((kind) =>
      values[kind].filter(Boolean).map((value) => {
        const label = kind === "purpose" ? labels.purpose[value] || value : value;
        const dot = kind === "purpose" ? `<i class="tile__dot tile__dot--${esc(value)}"></i>` : "";
        return `<span class="tile__chip tile__chip--${kind}" data-meta-kind="${kind}" title="${esc(label)}">${dot}<span>${esc(label)}</span></span>`;
      })).filter((items) => items.length);
    const chips = groups.map((items) => items[0]).concat(groups.flatMap((items) => items.slice(1)));
    if (!chips.length) return "";
    return `<div class="tile__meta library-cover-meta">${chips.join("")}<button class="tile__chip tile__chip--more" data-act="lib-card-meta-more" type="button" aria-controls="popmenu" aria-expanded="false" hidden></button></div>`;
  }
  function fitLibraryCoverMetadata(cards, layout) {
    for (const card of cards) {
      const meta = $(".library-cover-meta", card);
      if (!meta) continue;
      const chips = $$(".library-cover-meta [data-meta-kind]", card);
      const rows = card.dataset.sizeTier === "full" && layout === "masonry" ? 2
        : ["title", "cover"].includes(card.dataset.sizeTier) ? 0 : 1;
      const more = meta.lastElementChild;
      chips.forEach((chip) => { chip.hidden = false; });
      more.hidden = rows === 0;
      if (!rows) { chips.forEach((chip) => { chip.hidden = true; }); continue; }
      more.textContent = `+${chips.length}`;
      let used = 0, line = 1, shown = 0;
      for (const chip of chips) {
        const width = chip.offsetWidth + 5;
        if (used + width + (shown < chips.length - 1 ? more.offsetWidth + 5 : 0) > meta.clientWidth && line < rows) {
          line += 1; used = 0;
        }
        if (used + width + (shown < chips.length - 1 ? more.offsetWidth + 5 : 0) > meta.clientWidth) break;
        used += width; shown += 1;
      }
      chips.forEach((chip, index) => { chip.hidden = index >= shown; });
      more.hidden = shown === chips.length;
      more.textContent = `+${chips.length - shown}`;
    }
  }
  let libraryCardMetaAnchor;
  function toggleLibraryCoverMetadata(anchor) {
    const wasOpen = libraryCardMetaAnchor === anchor;
    closePopmenu();
    if (wasOpen) return;
    const menu = $("#popmenu");
    menu.classList.add("is-card-meta");
    const chips = $$(".library-cover-meta [data-meta-kind]", anchor.parentElement);
    menu.innerHTML = S.libCardMetaOrder.map((kind) => {
      const values = chips.filter((chip) => chip.dataset.metaKind === kind);
      return values.length ? `<section><strong>${kind === "domain" ? "领域" : kind === "purpose" ? "用处" : "标签"}</strong><ul>${values.map((chip) => `<li>${esc(chip.textContent)}</li>`).join("")}</ul></section>` : "";
    }).join("");
    menu.hidden = false;
    const rect = anchor.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${rect.bottom + menu.offsetHeight + 8 < innerHeight ? rect.bottom + 6 : Math.max(8, rect.top - menu.offsetHeight - 6)}px`;
    libraryCardMetaAnchor = anchor;
    anchor.setAttribute("aria-expanded", "true");
  }
  function activeCoverLayout() {
    return S.libView === "cover" && !S.libCollection && S.libCoverLayout !== "classic"
      ? S.libCoverLayout : null;
  }
  let libCoverItems = [];
  let libCoverWidth = 0;
  let libCoverFrame = 0;
  const libCoverRatios = new Map();

  function rememberLibraryCover(img) {
    if (!img.dataset.thumbId || img.getAttribute("src") === img.dataset.fallback
        || img.src.startsWith("data:image/svg+xml") || !img.naturalWidth || !img.naturalHeight) return;
    const ratio = img.naturalWidth / img.naturalHeight;
    if (libCoverRatios.get(img.dataset.thumbId) === ratio) return;
    libCoverRatios.set(img.dataset.thumbId, ratio);
    scheduleLibraryCover();
  }

  function measureLibraryCover(grid, layout) {
    const canvas = $(".library-cover-canvas", grid);
    const width = canvas?.getBoundingClientRect().width;
    libCoverWidth = grid.clientWidth;
    if (!width) return;
    const cards = Array.from(canvas.children);
    const ratios = libCoverItems.map((item) => libCoverRatios.get(String(item.thumbId))
      ?? (item.orientation === "portrait" ? 0.75 : 16 / 9));
    const target = S.libCoverSizes[layout];
    const boxes = LibraryCoverLayout.measure(layout, ratios, width, target).items;
    cards.forEach((card, index) => {
      const box = boxes[index];
      card.style.width = `${box.width}px`;
      card.style.setProperty("--cover-height", `${box.height}px`);
      card.dataset.sizeTier = LibraryCoverLayout.sizeTier(box.width, box.height);
      card.classList.toggle("is-cover-fit", LibraryCoverLayout.fitsCover(box.width, box.height, ratios[index]));
    });
    fitLibraryCoverMetadata(cards, layout);
    const titleHeights = cards.map((card) => $(".tile__title", card).offsetHeight);
    const bodyHeights = cards.map((card) => $(".tile__body", card).offsetHeight);
    const placement = LibraryCoverLayout.measure(layout, ratios, width, target, bodyHeights);
    const rowTitleHeights = new Map();
    if (layout === "justified") placement.items.forEach(({ y }, index) => {
      rowTitleHeights.set(y, Math.max(rowTitleHeights.get(y) || 0, titleHeights[index]));
    });
    const final = layout === "justified"
      ? LibraryCoverLayout.measure(layout, ratios, width, target, bodyHeights.map((height, index) =>
        height + rowTitleHeights.get(placement.items[index].y) - titleHeights[index]))
      : placement;
    cards.forEach((card, index) => {
      const box = final.items[index];
      card.style.left = `${box.x}px`;
      card.style.top = `${box.y}px`;
      if (layout === "justified") card.style.setProperty("--title-height", `${rowTitleHeights.get(placement.items[index].y)}px`);
    });
    canvas.style.height = `${final.height}px`;
  }

  function scheduleLibraryCover() {
    if (libCoverFrame) return;
    libCoverFrame = requestAnimationFrame(() => {
      libCoverFrame = 0;
      const layout = activeCoverLayout();
      const grid = $("#lib-grid");
      if (!layout || S.route !== "library" || !grid.clientWidth || !libCoverItems.length) return;
      if ($("#popmenu").classList.contains("is-card-meta")) closePopmenu();
      const { top, bottom } = grid.getBoundingClientRect();
      const anchor = $$(".library-cover-card", grid).find((card) => {
        const rect = card.getBoundingClientRect();
        return rect.bottom > top && rect.top < bottom;
      });
      const offset = anchor?.getBoundingClientRect().top;
      measureLibraryCover(grid, layout);
      if (anchor) grid.scrollTop += anchor.getBoundingClientRect().top - offset;
      S.libGridScrollTop = grid.scrollTop;
    });
  }

  function tileHtml(entry, coverLayout = false) {
    const content = contentOf(entry);
    const pickSet = S.selectedContents;
    if (S.libView === "intro") {
      const metaHtml = renderIntroMetaHtml(content);
      const starLabel = content.starred ? "取消星标" : "设为星标";
      const starDisabled = S.starBusyIds.has(content.id) ? " disabled" : "";
      const starIcon = content.starred ? "#i-star-fill" : "#i-star";
      return `<article class="tile intro-card intro-card--${libraryCoverOrientation(content.platform)} ${pickSet.has(content.id) ? "is-selected" : ""}" role="listitem" data-content-id="${esc(content.id)}">
          <div class="intro-card__media">
            <div class="intro-card__frame">
              <input class="tile__pick" type="checkbox" data-content-pick="${esc(content.id)}" data-mode-pick="${esc(content.id)}" ${pickSet.has(content.id) ? "checked" : ""} aria-label="选择内容" />
              ${coverHtml(content, true)}
              <button class="tile__star intro-card__star-badge ${content.starred ? "is-starred" : ""}" type="button" data-act="tile-star" data-content-id="${esc(content.id)}" aria-label="${starLabel}" title="${starLabel}"${starDisabled}><svg class="ico"><use href="${starIcon}"/></svg></button>
            </div>
          </div>
          <div class="intro-card__body">
            <div class="intro-card__head">
              <span class="intro-card__title" title="${esc(content.title || "")}">${esc(content.title || "未命名内容")}</span>
              <div class="intro-card__actions">
                <button class="tile__star intro-card__action-star ${content.starred ? "is-starred" : ""}" type="button" data-act="tile-star" data-content-id="${esc(content.id)}" aria-label="${starLabel}" title="${starLabel}"${starDisabled}><svg class="ico"><use href="${starIcon}"/></svg></button>
                <button class="tile__more intro-card__action-more" type="button" data-act="tile-more" data-content-id="${esc(content.id)}" aria-label="更多操作"><svg class="ico"><use href="#i-more"/></svg></button>
              </div>
            </div>
            <div class="intro-card__introduction">${String(content.introduction || "").trim() ? esc(content.introduction) : '<span class="is-muted">暂无简介</span>'}</div>
            ${metaHtml}
          </div>
        </article>`;
    }
    const orientation = libraryCoverOrientation(content.platform);
    return `<article class="tile tile--${orientation}${coverLayout ? " library-cover-card" : ""} ${pickSet.has(content.id) ? "is-selected" : ""}" role="listitem" data-content-id="${esc(content.id)}"${coverLayout ? " tabindex=\"0\"" : ""}>
        <input class="tile__pick" type="checkbox" data-content-pick="${esc(content.id)}" data-mode-pick="${esc(content.id)}" ${pickSet.has(content.id) ? "checked" : ""} aria-label="选择内容" />
        ${coverHtml(content, true)}
        <div class="cover__actions">
          <button class="tile__star ${content.starred ? "is-starred" : ""}" type="button" data-act="tile-star" data-content-id="${esc(content.id)}" aria-label="${content.starred ? "取消星标" : "设为星标"}" title="${content.starred ? "取消星标" : "设为星标"}"${S.starBusyIds.has(content.id) ? " disabled" : ""}><svg class="ico"><use href="${content.starred ? "#i-star-fill" : "#i-star"}"/></svg></button>
          <button class="tile__more" type="button" data-act="tile-more" data-content-id="${esc(content.id)}" aria-label="更多操作"><svg class="ico"><use href="#i-more"/></svg></button>
        </div>
        <div class="tile__body">
          <span class="tile__title" title="${esc(content.title || "")}">${esc(content.title || "未命名内容")}</span>
          ${coverLayout ? renderLibraryCoverMetadata(content) : renderCardMetaHtml(content)}
        </div>
      </article>`;
  }
  function collectionTileHtml(group, coverLayout = false) {
    const first = contentOf(group.entries[0]);
    const count = group.entries.length;
    const starredCount = group.entries.filter((entry) => contentOf(entry).starred).length;
    const total = Math.max(count, Number(group.total) || 0);
    const starSuffix = starredCount > 0 ? ` · ★ ${starredCount}` : "";
    if (S.libView === "intro") {
      const pickSet = S.selectedContents;
      const selectedCount = group.entries.filter((entry) => pickSet.has(idOf(entry))).length;
      const sampleTitles = group.entries.slice(0, 2).map((entry) => contentOf(entry).title).filter(Boolean);
      const introduction = sampleTitles.length
        ? `<span class="is-muted">包含：${esc(sampleTitles.join(" · "))}${count > 2 ? ` 等 ${count} 条` : ""}</span>`
        : `<span class="is-muted">共 ${count} 条内容</span>`;
      const latestAt = group.entries.map((entry) => String(contentOf(entry).created_at || "")).sort().pop() || "";
      const dateText = fmtShortDate(latestAt);
      const metaParts = [];
      if (dateText) metaParts.push(`<span class="intro-card__meta-date">${esc(dateText)}</span>`);
      metaParts.push(`<span class="tile__chip tile__chip--domain">合集 ${count} 条</span>`);
      if (starredCount > 0) metaParts.push(`<span class="intro-card__meta-star">★${starredCount}</span>`);
      return `<article class="tile tile--collection intro-card intro-card--${libraryCoverOrientation(first.platform)} ${selectedCount ? "is-selected" : ""}" role="listitem" data-collection-id="${esc(group.id)}">
          <div class="intro-card__media">
            <div class="intro-card__frame">
              <input class="tile__pick" type="checkbox" data-collection-pick="${esc(group.id)}" data-selected-count="${selectedCount}" data-total-count="${count}" ${selectedCount === count ? "checked" : ""} aria-label="选择合集内容" />
              ${coverHtml(first, false)}
            </div>
          </div>
          <div class="intro-card__body">
            <div class="intro-card__head">
              <span class="intro-card__title" title="${esc(group.title)}">${esc(group.title)}</span>
            </div>
            <div class="intro-card__introduction">${introduction}</div>
            <div class="tile__meta intro-card__meta">${metaParts.join('<span class="intro-card__sep" aria-hidden="true">·</span>')}</div>
          </div>
        </article>`;
    }
    const pickSet = S.selectedContents;
    const selectedCount = group.entries.filter((entry) => pickSet.has(idOf(entry))).length;
    const orientation = libraryCoverOrientation(first.platform);
    return `<article class="tile tile--collection tile--${orientation}${coverLayout ? " library-cover-card" : ""} ${selectedCount ? "is-selected" : ""}" role="listitem" data-collection-id="${esc(group.id)}"${coverLayout ? " tabindex=\"0\"" : ""}>
        <input class="tile__pick" type="checkbox" data-collection-pick="${esc(group.id)}" data-selected-count="${selectedCount}" data-total-count="${count}" ${selectedCount === count ? "checked" : ""} aria-label="选择合集内容" />
        ${coverHtml(first, true)}
        <span class="tile__collection-count">${count} 条</span>
        <div class="tile__body">
          <span class="tile__title" title="${esc(group.title)}">${esc(group.title)}</span>
          <div class="tile__meta"><span class="tile__tag">${count} / ${total} 条${starSuffix}</span></div>
          ${coverLayout ? renderLibraryCoverMetadata(first) : ""}
        </div>
      </article>`;
  }
  function renderLibrary() {
    const browser = $("#lib-browser-view");
    const groupsView = $("#lib-groups-view");
    const triageView = $("#ai-triage-view");
    browser.hidden = S.libManageOpen || Boolean(S.aiTriage);
    groupsView.hidden = !S.libManageOpen || Boolean(S.aiTriage);
    triageView.hidden = !S.aiTriage;
    if (S.aiTriage) {
      renderAiTriage();
      return;
    }
    if (S.libManageOpen) {
      renderLibraryGroups();
      return;
    }
    const domainIds = new Set(S.topics.map((topic) => topic.id));
    const tagIds = new Set(S.tags.map((tag) => tag.id));
    const purposeIds = new Set(PURPOSE_OPTIONS.map((item) => item.id));
    S.activeDomainIds = S.activeDomainIds.filter((id) => domainIds.has(id));
    S.activeTagIds = S.activeTagIds.filter((id) => tagIds.has(id));
    S.activePurposeCodes = S.activePurposeCodes.filter((id) => purposeIds.has(id));
    renderLibraryGroupFilters();
    const entries = libraryEntries();
    $("#lib-count").textContent = `共 ${entries.length} 条`;
    renderFilterPanel();
    const groups = libraryGroups();
    const createdAtOf = (entry) => String(contentOf(entry).created_at || "");
    // A：合集卡与单条卡统一按内容创建时间倒序；合集卡取集内最新成员时间。
    const coverLayout = activeCoverLayout();
    const tileItems = groups.collections.map((group) => ({
      at: group.entries.map(createdAtOf).sort().pop() || "",
      orientation: libraryCoverOrientation(contentOf(group.entries[0]).platform),
      thumbId: contentOf(group.entries[0]).id,
      html: collectionTileHtml(group, Boolean(coverLayout)),
    })).concat(groups.singles.map((item) => ({
      at: createdAtOf(item.entry),
      orientation: libraryCoverOrientation(contentOf(item.entry).platform),
      thumbId: contentOf(item.entry).id,
      html: tileHtml(item.entry, Boolean(coverLayout)),
    })));
    tileItems.sort((a, b) => (a.at === b.at ? 0 : (a.at > b.at ? -1 : 1)));
    const adaptive = !coverLayout && S.libView !== "intro" && tileItems.length > 0;
    let cards = "";
    if (coverLayout && tileItems.length) {
      cards = `<div class="library-cover-canvas">${tileItems.map((tile) => tile.html).join("")}</div>`;
    } else if (adaptive) {
      const cols = currentLibCols();
      S.libRenderedCols = cols;
      cards = renderAdaptiveLibraryRows(tileItems, cols);
    } else {
      cards = tileItems.map((tile) => tile.html).join("");
    }
    const back = S.libCollection
      ? `<button class="lib-back" type="button" data-act="lib-collection-back">‹ 返回知识库</button>`
      : "";
    const grid = $("#lib-grid");
    const scrollTop = grid.scrollTop;
    const emptyMessage = S.historyLoadFailed ? "知识库加载失败，请点击「刷新」重试" : "没有符合条件的内容";
    grid.innerHTML = back + (cards || `<p style="color:var(--ink-3)">${emptyMessage}</p>`);
    grid.classList.toggle("is-intro-view", S.libView === "intro");
    grid.classList.toggle("is-adaptive-rows", adaptive);
    grid.classList.toggle("is-layout-masonry", coverLayout === "masonry");
    grid.classList.toggle("is-layout-justified", coverLayout === "justified");
    if ($(".is-card-meta", $("#popmenu"))) closePopmenu();
    $$("[data-collection-pick]", grid).forEach((input) => {
      input.indeterminate = Number(input.dataset.selectedCount) > 0
        && Number(input.dataset.selectedCount) < Number(input.dataset.totalCount);
    });
    renderLibraryToolbar();
    if (coverLayout && tileItems.length) {
      libCoverItems = tileItems;
      measureLibraryCover(grid, coverLayout);
    } else {
      libCoverItems = [];
    }
    const reset = S.libCoverResetPending && S.libView === "cover" && !S.libCollection;
    if (reset) {
      S.libCoverResetPending = false;
      S.libGridScrollTop = 0;
    }
    grid.scrollTop = reset ? 0 : S.libGridScrollTop || scrollTop;
  }
  function createAiTriageDraft() {
    return {
      existingIds: new Set(), newGroups: [], candidates: [],
      creating: false, createName: "", editingCandidateId: null,
      goal: "", suggesting: false, suggestError: "", suggestController: null,
      suggestSeq: 0,
    };
  }
  function openAiTriage(contentIds, scopeExpanded) {
    const ids = Array.from(new Set(contentIds));
    const historyById = new Map(S.history.map((entry) => [idOf(entry), entry]));
    const triage = {
      stage: "setup", activeKind: "tag", domainMode: "append",
      byKind: { tag: createAiTriageDraft(), domain: createAiTriageDraft() },
      contentIds: ids,
      contentById: new Map(historyById),
      scopeMode: "all", scopeGroupIds: new Set(), scopeTitleFilter: "",
      scopeFilters: { purpose: "", platform: "", star: "" },
      scopeContents: new Set(ids), scopeExpanded,
      collectionHistory: null, collectionTitles: new Map(),
      exitSnapshot: {
        libManageOpen: S.libManageOpen,
        libEditMode: S.libEditMode,
        selectedContents: new Set(S.selectedContents),
        scrollTop: $("#lib-grid").scrollTop,
      },
      activeBucket: null, returnSnapshot: null, confirmContinueDirect: null,
      suggestLoading: false, manualSequence: 0, popmenuAssignments: new Map(),
      review: null,
    };
    S.aiTriage = triage;
    S.libManageOpen = false;
    renderLibrary();
  }
  function aiTriageEntryTitle(entry) {
    const triage = S.aiTriage;
    if (triage.collectionHistory !== S.history) {
      const jobMap = archivedJobByContent();
      const groups = new Map();
      S.history.forEach((item) => {
        const info = collectionInfoOf(item, jobMap);
        if (!info.collectionId) return;
        if (!groups.has(info.collectionId)) groups.set(info.collectionId, { title: info.title, total: info.total, entries: [] });
        groups.get(info.collectionId).entries.push(item);
      });
      triage.collectionTitles = new Map();
      groups.forEach((group) => {
        if (group.entries.length < 2 && group.total < 2) return;
        const title = cleanCollectionTitle(group.title) || `合集 ${group.total || group.entries.length}`;
        group.entries.forEach((item) => triage.collectionTitles.set(idOf(item), title));
      });
      triage.collectionHistory = S.history;
    }
    const content = contentOf(entry);
    const title = String(content.title || "未命名内容");
    const collection = triage.collectionTitles.get(idOf(entry));
    return collection ? `[${collection}] ${title}` : title;
  }
  function aiTriageScopeEntries() {
    const triage = S.aiTriage;
    const { purpose, platform, star } = triage.scopeFilters || {};
    const query = String(triage.scopeTitleFilter || "").trim().toLocaleLowerCase();
    return S.history.filter((entry) => {
      const content = contentOf(entry);
      if (purpose && !content.purposes?.includes(purpose)) return false;
      if (platform && content.platform !== platform) return false;
      if (star && Boolean(content.starred) !== (star === "starred")) return false;
      const tagIds = content.tag_ids || [];
      const domainIds = content.domain_ids || [];
      if (triage.scopeMode === "without-tag" && tagIds.length) return false;
      if (triage.scopeMode === "without-domain" && domainIds.length) return false;
      if (triage.scopeMode === "tag" && (!triage.scopeGroupIds.size
        || !Array.from(triage.scopeGroupIds).some((id) => tagIds.includes(id)))) return false;
      if (triage.scopeMode === "domain" && (!triage.scopeGroupIds.size
        || !Array.from(triage.scopeGroupIds).some((id) => domainIds.includes(id)))) return false;
      return !query || aiTriageEntryTitle(entry).toLocaleLowerCase().includes(query);
    });
  }
  function aiTriageSelectedEntries() {
    const ids = S.aiTriage.scopeContents;
    return S.history.filter((entry) => ids.has(idOf(entry)));
  }
  function aiTriageCurrentDraft() {
    return S.aiTriage.byKind[S.aiTriage.activeKind];
  }
  function aiTriageExistingGroups(kind = S.aiTriage.activeKind) {
    return kind === "domain" ? S.topics : S.tags;
  }
  function aiTriageTargetGroups() {
    const triage = S.aiTriage;
    const draft = aiTriageCurrentDraft();
    const existing = aiTriageExistingGroups().filter((group) => draft.existingIds.has(group.id));
    const groups = existing.map((group) => {
      const candidate = draft.candidates.find((item) => item.selected && item.existing_group_id === group.id);
      return {
        id: `existing-${group.id}`, existing_id: group.id, name: String(group.name || "").trim().slice(0, 120),
        criterion: String(candidate?.criterion || "").trim().slice(0, 120), kind: triage.activeKind,
      };
    });
    if (triage.activeKind !== "domain") draft.newGroups.forEach((group) => {
      const name = String(group.name || "").trim().slice(0, 120)
        || String(group._savedName || "").trim().slice(0, 120);
      if (!name) return;
      groups.push({
        id: group.client_id, existing_id: null, name,
        criterion: String(group.criterion || "").trim().slice(0, 120), kind: triage.activeKind,
      });
    });
    return groups;
  }
  function pruneAiTriageSelection(triage) {
    const available = new Set(S.history.map(idOf));
    const before = triage.scopeContents.size;
    for (const id of triage.scopeContents) {
      if (!available.has(id)) triage.scopeContents.delete(id);
    }
    const removed = before - triage.scopeContents.size;
    if (removed) toast(`已移除 ${removed} 条失效的分拣内容`);
    return removed;
  }
  function renderAiTriageScopeList() {
    const triage = S.aiTriage;
    pruneAiTriageSelection(triage);
    const scope = $("#ai-triage-scope-list");
    const entries = aiTriageScopeEntries();
    const hiddenCount = triage.scopeContents.size - entries.filter((entry) => triage.scopeContents.has(idOf(entry))).length;
    $("#ai-triage-scope-count").textContent = `已选 ${triage.scopeContents.size} 条${hiddenCount ? ` · 未显示 ${hiddenCount} 条` : ""}`;
    const signature = JSON.stringify([
      Boolean(triage.scopeExpanded), triage.scopeMode, [...(triage.scopeGroupIds || [])].sort(),
      triage.scopeTitleFilter, triage.scopeFilters, S.historyVersion,
      entries.map((entry) => [idOf(entry), Boolean(contentOf(entry).starred)]),
    ]);
    if (scope.dataset?.renderSignature === signature) {
      $$("input[data-act='ai-triage-scope-item']", scope).forEach((input) => {
        input.checked = triage.scopeContents.has(input.dataset.aiTriageContentId);
      });
      return;
    }
    if (scope.dataset) scope.dataset.renderSignature = signature;
    const prevScroll = scope.scrollTop || 0;
    scope.innerHTML = entries.length ? entries.map((entry) => {
      const id = idOf(entry);
      const title = aiTriageEntryTitle(entry);
      const star = contentOf(entry).starred ? '<span aria-label="已加星">★</span>' : "";
      return `<label class="ai-triage-scope__item" role="listitem"><input type="checkbox" data-act="ai-triage-scope-item" data-ai-triage-content-id="${esc(id)}" ${triage.scopeContents.has(id) ? "checked" : ""} /><span class="ai-triage-scope__item-title" title="${esc(title)}">${esc(title)}</span>${star}</label>`;
    }).join("") : '<p class="ai-triage-review__empty">0 条</p>';
    scope.scrollTop = prevScroll;
  }
  function syncAiTriageScopeStats() {
    const triage = S.aiTriage;
    if (!triage) return;
    const entries = aiTriageScopeEntries();
    const hiddenCount = triage.scopeContents.size - entries.filter((entry) => triage.scopeContents.has(idOf(entry))).length;
    $("#ai-triage-progress").textContent = `已选 ${triage.scopeContents.size} 条`;
    $("#ai-triage-scope-toggle").textContent = triage.scopeExpanded
      ? "分拣范围 · 收起" : `分拣范围 · 已选 ${triage.scopeContents.size} 条 + 展开`;
    $("#ai-triage-scope-count").textContent = `已选 ${triage.scopeContents.size} 条${hiddenCount ? ` · 未显示 ${hiddenCount} 条` : ""}`;
    $("#ai-triage-setup-summary").textContent = `共选 ${aiTriageTargetGroups().length} 个目标分组 · 待分拣 ${triage.scopeContents.size} 条`;
  }
  function renderAiTriage() {
    const triage = S.aiTriage;
    if (!triage) return;
    $("#lib-browser-view").hidden = true;
    $("#lib-groups-view").hidden = true;
    $("#ai-triage-view").hidden = false;
    const setup = triage.stage === "setup";
    const review = triage.stage === "review";
    $("#ai-triage-setup").hidden = !setup;
    $("#ai-triage-review").hidden = !review;
    $("#ai-triage-done").hidden = triage.stage !== "done";
    $("#ai-triage-setup-foot").hidden = !setup;
    $("#ai-triage-review-foot").hidden = !review;
    $("#ai-triage-exit").hidden = review;
    $("#ai-triage-back").hidden = !review;
    $("#ai-triage-stop").hidden = !review || !triage.review?.analyzing;
    $("#ai-triage-stop").disabled = !triage.review?.analyzing;
    if (setup) {
      $("#ai-triage-progress").textContent = `已选 ${triage.scopeContents.size} 条`;
      renderAiTriageSetup();
      return;
    }
    if (review) {
      if (!triage.review.initialized) renderAiTriageReview();
      renderAiTriageReviewStats();
      return;
    }
    $("#ai-triage-progress").textContent = "分拣完成";
    renderAiTriageDone();
  }
  function renderAiTriageSetup() {
    const triage = S.aiTriage;
    const draft = aiTriageCurrentDraft();
    $("#ai-triage-scope-toggle").setAttribute("aria-expanded", String(triage.scopeExpanded));
    $("#ai-triage-scope-toggle").textContent = triage.scopeExpanded
      ? "分拣范围 · 收起" : `分拣范围 · 已选 ${triage.scopeContents.size} 条 + 展开`;
    $("#ai-triage-scope-body").hidden = !triage.scopeExpanded;
    $(".ai-triage-scope").classList.toggle("is-collapsed", !triage.scopeExpanded);
    $("#ai-triage-scope-count").textContent = `${triage.scopeContents.size} / ${S.history.length} 条`;
    $$("[data-ai-triage-filter]").forEach((select) => {
      if (select.dataset.aiTriageFilter === "platform") {
        const platforms = [...new Set(S.history.map((entry) => contentOf(entry).platform).filter(Boolean))];
        select.innerHTML = '<option value="">全部平台</option>' + platforms.map((platform) =>
          `<option value="${esc(platform)}">${esc(platformLabel(platform))}</option>`).join("");
      }
      select.value = triage.scopeFilters?.[select.dataset.aiTriageFilter] || "";
    });
    $("#ai-triage-scope-title-filter").value = triage.scopeTitleFilter;
    $$("[data-act='ai-triage-scope-mode']").forEach((button) => {
      const selected = button.dataset.aiTriageMode === triage.scopeMode;
      button.classList.toggle("is-current", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    const scopeKind = triage.scopeMode === "tag" ? "tag" : triage.scopeMode === "domain" ? "domain" : null;
    const scopeGroups = $("#ai-triage-scope-groups");
    scopeGroups.hidden = !scopeKind;
    if (scopeKind) {
      scopeGroups.innerHTML = aiTriageExistingGroups(scopeKind).map((group) => {
        const selected = triage.scopeGroupIds.has(group.id);
        return `<button class="ai-triage-pill ${selected ? "is-current" : ""}" type="button" data-act="ai-triage-scope-group" data-ai-triage-group-id="${esc(group.id)}" aria-pressed="${selected}">${esc(group.name)}</button>`;
      }).join("");
    } else scopeGroups.replaceChildren();
    renderAiTriageScopeList();
    $("#ai-triage-existing-groups").innerHTML = aiTriageExistingGroups().map((group) => {
      const selected = draft.existingIds.has(group.id);
      return `<button class="ai-triage-target-chip ${selected ? "is-selected" : ""}" type="button" data-act="ai-triage-existing-toggle" data-ai-triage-group-id="${esc(group.id)}" aria-pressed="${selected}">${selected ? "✓ " : ""}${esc(group.name)}</button>`;
    }).join("");
    $("#ai-triage-new-groups").innerHTML = draft.newGroups.map((group) =>
      `<span class="ai-triage-target-chip is-selected"><span>${esc(group.name)}</span><button class="ai-triage-target-chip__remove" type="button" data-act="ai-triage-target-remove" data-ai-triage-target-id="${esc(group.client_id)}" aria-label="移除 ${esc(group.name)}">×</button></span>`
    ).join("");
    $("#ai-triage-create").hidden = triage.activeKind === "domain" || !draft.creating;
    $("#ai-triage-create-open").hidden = triage.activeKind === "domain";
    $("#ai-triage-create-open").textContent = "+ 新建标签";
    $("#ai-triage-domain-mode").hidden = triage.activeKind !== "domain";
    $$("[data-act='ai-triage-domain-mode']").forEach((button) => {
      const selected = button.dataset.mode === triage.domainMode;
      button.classList.toggle("is-current", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    $("#ai-triage-create-name").value = draft.createName;
    $("#ai-triage-goal").value = draft.goal;
    $$("[data-act='ai-triage-kind-switch']").forEach((button) => {
      const selected = button.dataset.aiTriageKind === triage.activeKind;
      button.classList.toggle("is-current", selected);
      button.setAttribute("aria-selected", String(selected));
    });
    $("#ai-triage-suggest").disabled = draft.suggesting;
    $("#ai-triage-suggest").textContent = draft.suggesting ? "生成中…" : "让 AI 建议";
    $("#ai-triage-suggest-cancel").hidden = !draft.suggesting;
    const suggestError = $("#ai-triage-suggest-error");
    suggestError.hidden = !draft.suggestError;
    suggestError.innerHTML = draft.suggestError
      ? `<span>${esc(draft.suggestError)}</span><button class="link-btn link-btn--primary" type="button" data-act="ai-triage-suggest">重试</button>` : "";
    renderAiTriageCandidates();
    const targets = aiTriageTargetGroups();
    $("#ai-triage-setup-summary").textContent = `共选 ${targets.length} 个目标分组 · 待分拣 ${triage.scopeContents.size} 条`;
  }
  function renderAiTriageCandidates() {
    const draft = aiTriageCurrentDraft();
    $("#ai-triage-candidates").innerHTML = draft.candidates.map((candidate) => {
      const editing = draft.editingCandidateId === candidate.id;
      const samples = (candidate.rep_ids || []).map((id) => {
        const entry = S.aiTriage.contentById.get(id) || S.history.find((item) => idOf(item) === id);
        return entry ? aiTriageEntryTitle(entry) : "";
      }).filter(Boolean);
      return `<article class="ai-triage-candidate${candidate.selected ? " is-selected" : ""}${editing ? " is-editing" : ""}" data-ai-triage-candidate-card="${esc(candidate.id)}">
        <div class="ai-triage-candidate__head">
          <input type="checkbox" data-act="ai-triage-cand-toggle" data-ai-triage-candidate-id="${esc(candidate.id)}" ${candidate.selected ? "checked" : ""} aria-label="选择 ${esc(candidate.name)}" />
          ${editing
            ? `<input class="input" type="text" maxlength="120" data-ai-triage-candidate-field="name" data-ai-triage-candidate-id="${esc(candidate.id)}" value="${esc(candidate.name)}" aria-label="组名" />`
            : `<span class="ai-triage-candidate__name">${esc(candidate.name)}</span>`}
          <span class="ai-triage-candidate__badge">${candidate.existing_group_id ? "已有" : "新"}</span>
        </div>
        ${editing
          ? `<div class="ai-triage-candidate__edit"><input class="input" type="text" maxlength="120" data-ai-triage-candidate-field="criterion" data-ai-triage-candidate-id="${esc(candidate.id)}" value="${esc(candidate.criterion || "")}" aria-label="归入条件" /><button class="link-btn link-btn--primary" type="button" data-act="ai-triage-cand-save" data-ai-triage-candidate-id="${esc(candidate.id)}">保存</button></div>`
          : `<p class="ai-triage-candidate__criterion">${esc(candidate.criterion || "")}</p>`}
        <div class="ai-triage-candidate__samples">${samples.map((title) => `<span>${esc(title)}</span>`).join("")}</div>
        <div class="ai-triage-candidate__tools"><button class="link-btn" type="button" data-act="ai-triage-cand-edit" data-ai-triage-candidate-id="${esc(candidate.id)}">✎ 编辑</button><button class="link-btn link-btn--danger" type="button" data-act="ai-triage-cand-remove" data-ai-triage-candidate-id="${esc(candidate.id)}">✕ 移除</button></div>
      </article>`;
    }).join("");
  }
  function setAiTriageCandidateSelected(candidateId, selected) {
    const draft = aiTriageCurrentDraft();
    const candidate = draft.candidates.find((item) => item.id === candidateId);
    if (!candidate) return;
    candidate.selected = Boolean(selected);
    if (candidate.existing_group_id) {
      if (candidate.selected) draft.existingIds.add(candidate.existing_group_id);
      else if (!draft.candidates.some((item) => item !== candidate && item.selected
        && item.existing_group_id === candidate.existing_group_id)) {
        draft.existingIds.delete(candidate.existing_group_id);
      }
    } else if (candidate.selected) {
      if (!draft.newGroups.some((item) => item.source_candidate_id === candidate.id)) {
        candidate.source_candidate_id = candidate.id;
        draft.newGroups.push(candidate);
      }
    } else {
      draft.newGroups = draft.newGroups.filter((item) => item.source_candidate_id !== candidate.id);
    }
    renderAiTriage();
  }
  function aiTriageApplyScopeMode(mode) {
    const triage = S.aiTriage;
    triage.scopeMode = mode;
    triage.scopeGroupIds.clear();
    renderAiTriage();
  }
  function aiTriageSetKind(kind) {
    if (!["tag", "domain"].includes(kind) || kind === S.aiTriage.activeKind) return;
    S.aiTriage.activeKind = kind;
    renderAiTriage();
  }
  function aiTriageRequireModel() {
    if (String(S.settings.summary_model || "").trim() && S.settings.summary_api_key_configured) return true;
    requestConfirmation("尚未配置总结模型", "前往设置", async () => {
      S.settingsSection = "model";
      go("settings");
    });
    return false;
  }
  async function aiTriageRequest(path, body, signal) {
    const controller = new AbortController();
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 120000);
    const abort = () => controller.abort();
    if (signal) {
      if (signal.aborted) controller.abort();
      else signal.addEventListener("abort", abort, { once: true });
    }
    try {
      return await api(path, { method: "POST", body, signal: controller.signal });
    } catch (error) {
      if (timedOut) {
        const timeoutError = new Error("请求超时", { cause: error });
        timeoutError.triageTimeout = true;
        timeoutError.status = 504;
        throw timeoutError;
      }
      if (error?.status === 404 && error?.detail === "Not Found") {
        const unavailableError = new Error("当前服务版本不支持 AI 分拣，请重启产品服务", { cause: error });
        unavailableError.triageUnavailable = true;
        unavailableError.status = 404;
        unavailableError.detail = error.detail;
        throw unavailableError;
      }
      throw error;
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener("abort", abort);
    }
  }
  function aiTriageCancelSuggest() {
    const draft = aiTriageCurrentDraft();
    if (!draft.suggesting) return;
    draft.suggestController?.abort();
    draft.suggestSeq += 1;
    draft.suggestController = null;
    draft.suggesting = false;
    draft.suggestError = "已取消";
    renderAiTriage();
  }
  async function aiTriageSuggest() {
    if (!S.aiTriage) return;
    const triage = S.aiTriage;
    const draft = aiTriageCurrentDraft();
    const contentIds = Array.from(triage.scopeContents);
    if (draft.suggesting) return;
    if (!contentIds.length) return toast("请先选择待分拣内容");
    if (!aiTriageRequireModel()) return;
    const controller = new AbortController();
    const sequence = ++draft.suggestSeq;
    draft.suggestController = controller;
    draft.suggesting = true;
    draft.suggestError = "";
    renderAiTriage();
    const targetGroups = aiTriageTargetGroups().map((group) => ({
      id: group.existing_id || group.id, name: group.name, criterion: group.criterion || "",
    }));
    const baseScopeLabel = ({
      all: "全部", "without-tag": "不含已有标签", "without-domain": "不含领域", domain: "按领域", tag: "按标签",
    })[triage.scopeMode];
    const scopeGroupNames = (triage.scopeMode === "domain" || triage.scopeMode === "tag")
      ? aiTriageExistingGroups(triage.scopeMode)
        .filter((group) => triage.scopeGroupIds.has(group.id))
        .map((group) => group.name)
      : [];
    const rawScopeLabel = scopeGroupNames.length
      ? `${triage.scopeMode === "domain" ? "领域" : "标签"}：${scopeGroupNames.join("、")}`
      : String(baseScopeLabel || "");
    const scopeLabel = rawScopeLabel.length > 200 ? `${rawScopeLabel.slice(0, 199)}…` : rawScopeLabel;
    try {
      const result = await aiTriageRequest("/triage/suggest", {
        content_ids: contentIds,
        target_kind: triage.activeKind,
        scope_label: scopeLabel,
        goal: draft.goal.trim().slice(0, 500) || undefined,
        selected_groups: targetGroups,
      }, controller.signal);
      if (sequence !== draft.suggestSeq || S.aiTriage !== triage) return;
      const selectedCandidates = draft.candidates.filter((candidate) => candidate.selected);
      const candidates = (result.groups || [])
        .filter((group) => triage.activeKind !== "domain" || group.existing_group_id)
        .map((group, index) => {
        const existingId = group.existing_group_id || null;
        const clientId = `suggestion-${sequence}-${index}`;
        return {
          id: clientId,
          client_id: clientId,
          name: group.name, kind: group.kind, criterion: group.criterion,
          existing_group_id: existingId, rep_ids: group.rep_ids || [],
          selected: Boolean(existingId && draft.existingIds.has(existingId)),
        };
      });
      draft.candidates = selectedCandidates.concat(candidates);
    } catch (error) {
      if (sequence !== draft.suggestSeq || S.aiTriage !== triage) return;
      draft.suggestError = error.triageTimeout ? "请求超时" : error.message || "请求失败";
    } finally {
      if (sequence === draft.suggestSeq && S.aiTriage === triage) {
        draft.suggesting = false;
        draft.suggestController = null;
        renderAiTriage();
      }
    }
  }
  function aiTriageToggleExistingGroup(groupId) {
    const draft = aiTriageCurrentDraft();
    const selected = !draft.existingIds.has(groupId);
    if (selected) draft.existingIds.add(groupId);
    else draft.existingIds.delete(groupId);
    draft.candidates.forEach((candidate) => {
      if (candidate.existing_group_id === groupId) candidate.selected = selected;
    });
    renderAiTriage();
  }
  function aiTriageSelectAllExistingGroups() {
    const draft = aiTriageCurrentDraft();
    aiTriageExistingGroups().forEach((group) => draft.existingIds.add(group.id));
    draft.candidates.forEach((candidate) => {
      if (candidate.existing_group_id && draft.existingIds.has(candidate.existing_group_id)) {
        candidate.selected = true;
      }
    });
    renderAiTriage();
  }
  function aiTriageRemoveTarget(clientId) {
    const draft = aiTriageCurrentDraft();
    const removed = draft.newGroups.find((group) => group.client_id === clientId);
    draft.newGroups = draft.newGroups.filter((group) => group.client_id !== clientId);
    if (removed?.source_candidate_id) {
      const candidate = draft.candidates.find((item) => item.id === removed.source_candidate_id);
      if (candidate) candidate.selected = false;
    }
    renderAiTriage();
  }
  function aiTriageCreateGroup() {
    const triage = S.aiTriage;
    if (triage.activeKind === "domain") return;
    const draft = aiTriageCurrentDraft();
    const name = $("#ai-triage-create-name").value.trim();
    draft.createName = name;
    if (!name) return;
    const clientId = `manual-${++triage.manualSequence}`;
    draft.newGroups.push({
      id: clientId, client_id: clientId, name, criterion: "", kind: triage.activeKind,
      existing_id: null, selected: true, source_candidate_id: null,
    });
    draft.creating = false;
    draft.createName = "";
    renderAiTriage();
  }
  function aiTriageDomSuffix(value) {
    return encodeURIComponent(String(value)).replaceAll("%", "_");
  }
  function aiTriageMakeReview(contentIds, targetGroups) {
    const matchesByGroup = new Map(targetGroups.map((group) => [group.id, new Map()]));
    const assignments = new Map(targetGroups.map((group) => [group.id, new Set()]));
    return {
      initialized: false, contentIds: [...contentIds], targetGroups,
      matchesByGroup, assignments, rowByPair: new Map(), maybeRowByPair: new Map(),
      assignmentOverrides: new Set(),
      nonMatchRows: new Map(), failedRows: new Map(), failedIds: new Map(), failedBatches: [],
      unmatchedIds: new Set(), alreadyInIds: new Set(), insufficientIds: new Set(), needsRefineIds: new Set(),
      processedIds: new Set(), activeBucket: targetGroups.length ? `group:${targetGroups[0].id}` : "maybe",
      analyzing: false, applying: false, refining: false, retrying: false, refineDone: 0, refineTotal: 0,
      retryIds: new Set(), retryDone: new Set(), currentPhase: "preview",
      activeRun: null, circuitError: null, applyPending: false, applyToken: null,
      applyPayload: null, applyError: "", continueAfterApply: null, receipt: null,
    };
  }
  function aiTriagePanel(bucket) {
    return $$("[data-ai-triage-panel]", $("#ai-triage-result-lists"))
      .find((panel) => panel.dataset.aiTriagePanel === bucket);
  }
  function aiTriageList(bucket) {
    return aiTriagePanel(bucket)?.firstElementChild || null;
  }
  function renderAiTriageReview() {
    const triage = S.aiTriage;
    const review = triage.review;
    const targets = $("#ai-triage-review-targets");
    const panels = [];
    targets.innerHTML = review.targetGroups.map((group) => {
      const bucket = `group:${group.id}`;
      const suffix = aiTriageDomSuffix(group.id);
      panels.push(`<section class="ai-triage-review__panel" data-ai-triage-panel="${esc(bucket)}" hidden><div class="ai-triage-review__list" id="ai-triage-list-${suffix}"></div></section>`);
      return `<button class="ai-triage-bucket" type="button" data-act="ai-triage-bucket" data-ai-triage-bucket="${esc(bucket)}" data-ai-triage-group-id="${esc(group.id)}"><span>${esc(group.name)}</span><span class="ai-triage-bucket__count" id="ai-triage-count-${suffix}">已选 0 / 0</span></button>`;
    }).join("");
    ["maybe", "unmatched", "insufficient", "failed"].forEach((bucket) => {
      panels.push(`<section class="ai-triage-review__panel" data-ai-triage-panel="${bucket}" hidden><div class="ai-triage-review__list" id="ai-triage-list-${bucket}"></div></section>`);
    });
    $("#ai-triage-result-lists").innerHTML = panels.join("");
    review.initialized = true;
    review.activeBucket = triage.activeBucket || review.activeBucket;
    triage.activeBucket = review.activeBucket;
    aiTriageActivateBucket(review.activeBucket);
    renderAiTriageReviewStats();
  }
  function aiTriageActivateBucket(bucket, resetScroll = true) {
    const triage = S.aiTriage;
    const review = triage.review;
    if (!review) return;
    const panel = aiTriagePanel(bucket);
    if (!panel || (bucket === "failed" && !review.failedIds.size)) return;
    review.activeBucket = bucket;
    triage.activeBucket = bucket;
    $$("[data-ai-triage-panel]", $("#ai-triage-result-lists")).forEach((item) => { item.hidden = item !== panel; });
    $$("[data-act='ai-triage-bucket']").forEach((button) => {
      button.classList.toggle("is-current", button.dataset.aiTriageBucket === bucket);
    });
    const group = bucket.startsWith("group:")
      ? review.targetGroups.find((item) => `group:${item.id}` === bucket) : null;
    $("#ai-triage-review-title").textContent = group?.name
      || ({ maybe: "待判断", unmatched: "无合适分组", insufficient: "材料不足", failed: "分析失败" })[bucket] || "";
    $("#ai-triage-review-actions").hidden = !group;
    $("#ai-triage-continue").hidden = bucket !== "unmatched";
    $("#ai-triage-retry-failed").hidden = bucket !== "failed" || !review.failedIds.size;
    aiTriagePopulateBucket(bucket);
    if (resetScroll) $("#ai-triage-result-scroll").scrollTop = 0;
  }
  function appendAiTriageNode(list, node) {
    list.querySelector?.(".ai-triage-review__empty")?.remove();
    return list.appendChild(node);
  }
  function aiTriagePopulateBucket(bucket) {
    const review = S.aiTriage.review;
    const list = aiTriageList(bucket);
    if (!list) return;
    const append = (row) => {
      if (row && row.parentElement !== list) appendAiTriageNode(list, row);
    };
    if (bucket.startsWith("group:")) {
      const groupId = bucket.slice("group:".length);
      review.matchesByGroup.get(groupId)?.forEach((_match, contentId) => {
        append(review.rowByPair.get(`${groupId}\u0000${contentId}`));
      });
    } else if (bucket === "maybe") {
      const resolvedIds = new Set();
      review.matchesByGroup?.forEach((matches) => matches.forEach((match, id) => {
        if (match.tier === "high") resolvedIds.add(id);
      }));
      review.assignments?.forEach((ids) => ids.forEach((id) => resolvedIds.add(id)));
      Array.from(review.maybeRowByPair.entries()).forEach(([pairKey, rowNode]) => {
        const contentId = pairKey.slice(pairKey.indexOf("\u0000") + 1);
        if (resolvedIds.has(contentId)) {
          rowNode?.remove();
          review.maybeRowByPair.delete(pairKey);
        }
      });
      review.matchesByGroup?.forEach((matches, groupId) => matches.forEach((match, contentId) => {
        if (match.tier !== "maybe" || resolvedIds.has(contentId)) return;
        const pairKey = `${groupId}\u0000${contentId}`;
        if (!review.maybeRowByPair.has(pairKey)) {
          const group = review.targetGroups?.find((item) => item.id === groupId);
          const maybeRow = aiTriageReviewRow(contentId, {
            groupId, evidence: match.evidence, quickAssign: true, groupName: group?.name || "",
          });
          if (maybeRow) review.maybeRowByPair.set(pairKey, maybeRow);
        }
      }));
      review.maybeRowByPair.forEach(append);
    } else if (bucket === "failed") {
      review.failedRows.forEach(append);
    } else {
      review.nonMatchRows.forEach((row, key) => {
        if (key.startsWith(`${bucket}\u0000`)) append(row);
      });
    }
  }
  function aiTriageReviewRow(contentId, options = {}) {
    const entry = S.aiTriage.contentById.get(contentId) || S.history.find((item) => idOf(item) === contentId);
    if (!entry) return null;
    const content = contentOf(entry);
    const row = document.createElement("div");
    row.className = "ai-triage-review__row";
    row.dataset.aiTriageContentId = contentId;
    if (options.groupId) {
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.dataset.act = "ai-triage-item-pick";
      checkbox.dataset.aiTriageGroupId = options.groupId;
      checkbox.dataset.aiTriageContentId = contentId;
      checkbox.checked = S.aiTriage.review.assignments.get(options.groupId)?.has(contentId) || false;
      checkbox.disabled = S.aiTriage.review.applying || S.aiTriage.review.applyPending;
      row.append(checkbox);
    }
    const thumbnail = document.createElement("span");
    thumbnail.className = "ai-triage-review__thumb";
    thumbnail.innerHTML = coverHtml(content, false);
    row.append(thumbnail);
    const title = document.createElement("button");
    title.type = "button";
    title.className = "ai-triage-review__open";
    title.dataset.act = "ai-triage-content-open";
    title.dataset.aiTriageContentId = contentId;
    title.textContent = aiTriageEntryTitle(entry);
    row.append(title);
    const evidence = document.createElement("span");
    evidence.className = "ai-triage-review__evidence";
    evidence.dataset.aiTriageEvidence = "true";
    const evidenceText = options.error || (options.evidence ? `依据：${options.evidence}` : "");
    evidence.textContent = evidenceText;
    evidence.title = evidenceText;
    row.append(evidence);
    if (options.quickAssign) {
      const assign = document.createElement("button");
      assign.type = "button";
      assign.className = "link-btn";
      assign.dataset.act = "ai-triage-quick-assign";
      assign.dataset.aiTriageContentId = contentId;
      assign.dataset.aiTriageGroupId = options.groupId;
      assign.disabled = S.aiTriage.review.applying || S.aiTriage.review.applyPending;
      assign.textContent = `+ 加入「${options.groupName}」`;
      row.append(assign);
    } else if (options.copy) {
      const copy = document.createElement("button");
      copy.type = "button";
      copy.className = "link-btn";
      copy.dataset.act = "ai-triage-assign-menu";
      copy.dataset.aiTriageContentId = contentId;
      copy.disabled = S.aiTriage.review.applying || S.aiTriage.review.applyPending;
      copy.textContent = "复制到 ▾";
      row.append(copy);
    }
    return row;
  }
  function aiTriageAppendMatch(match) {
    const review = S.aiTriage.review;
    const bucket = `group:${match.group_id}`;
    const key = `${match.group_id}\u0000${match.content_id}`;
    const unmatchedKey = `unmatched\u0000${match.content_id}`;
    review.nonMatchRows.get(unmatchedKey)?.remove();
    review.nonMatchRows.delete(unmatchedKey);
    review.unmatchedIds.delete(match.content_id);
    let row = review.rowByPair.get(key);
    if (!row) {
      row = aiTriageReviewRow(match.content_id, {
        groupId: match.group_id, tier: match.tier, evidence: match.evidence,
      });
      if (row) {
        review.rowByPair.set(key, row);
        const list = aiTriageList(bucket);
        if (list && review.activeBucket === bucket) appendAiTriageNode(list, row);
      }
    } else {
      const checkbox = row.querySelector("input[data-act='ai-triage-item-pick']");
      if (checkbox) checkbox.checked = review.assignments.get(match.group_id)?.has(match.content_id) || false;
      const evidence = row.querySelector("[data-ai-triage-evidence]");
      if (evidence) evidence.textContent = match.evidence ? `依据：${match.evidence}` : "";
    }
    const contentHasResolved = match.tier === "high"
      || Array.from(review.matchesByGroup?.values() || [])
        .some((groupMatches) => groupMatches.get(match.content_id)?.tier === "high")
      || Array.from(review.assignments?.values() || [])
        .some((ids) => ids.has(match.content_id));
    if (match.tier === "maybe" && !contentHasResolved) {
      if (!review.maybeRowByPair.has(key)) {
        const group = review.targetGroups.find((item) => item.id === match.group_id);
        const maybeRow = aiTriageReviewRow(match.content_id, {
          groupId: match.group_id, evidence: match.evidence,
          quickAssign: true, groupName: group?.name || "",
        });
        if (maybeRow) {
          review.maybeRowByPair.set(key, maybeRow);
          if (review.activeBucket === "maybe") appendAiTriageNode(aiTriageList("maybe"), maybeRow);
        }
      }
    } else {
      const maybeRow = review.maybeRowByPair.get(key);
      maybeRow?.remove();
      review.maybeRowByPair.delete(key);
      if (contentHasResolved) {
        Array.from(review.maybeRowByPair.entries()).forEach(([pairKey, rowNode]) => {
          if (pairKey.endsWith(`\u0000${match.content_id}`)) {
            rowNode?.remove();
            review.maybeRowByPair.delete(pairKey);
          }
        });
      }
    }
  }
  function aiTriageAppendNonMatch(bucket, contentId) {
    const review = S.aiTriage.review;
    const key = `${bucket}\u0000${contentId}`;
    if (review.nonMatchRows.has(key)) return;
    const row = aiTriageReviewRow(contentId, { copy: bucket !== "failed" });
    if (!row) return;
    review.nonMatchRows.set(key, row);
    if (review.activeBucket === bucket) appendAiTriageNode(aiTriageList(bucket), row);
  }
  function aiTriageMergePreview(batch, result) {
    const review = S.aiTriage.review;
    (result.insufficient_ids || []).forEach((id) => {
      review.insufficientIds.add(id);
      aiTriageAppendNonMatch("insufficient", id);
    });
    (result.already_in_ids || []).forEach((id) => {
      review.alreadyInIds?.add(id);
      review.unmatchedIds.delete(id);
      const unmatchedKey = `unmatched\u0000${id}`;
      review.nonMatchRows.get(unmatchedKey)?.remove();
      review.nonMatchRows.delete(unmatchedKey);
    });
    (result.unmatched_ids || []).forEach((id) => {
      if (review.insufficientIds.has(id) || review.alreadyInIds?.has(id)) return;
      review.unmatchedIds.add(id);
      aiTriageAppendNonMatch("unmatched", id);
    });
    (result.matches || []).forEach((match) => {
      const groupMatches = review.matchesByGroup.get(match.group_id);
      if (!groupMatches) return;
      const previous = groupMatches.get(match.content_id);
      groupMatches.set(match.content_id, { ...previous, ...match });
      const key = `${match.group_id}\u0000${match.content_id}`;
      if (match.tier === "high" && !review.assignmentOverrides.has(key)) {
        review.assignments.get(match.group_id).add(match.content_id);
      }
      const stored = groupMatches.get(match.content_id);
      aiTriageAppendMatch(stored);
      review.unmatchedIds.delete(match.content_id);
    });
    (result.needs_refine_ids || []).forEach((id) => review.needsRefineIds.add(id));
    batch.forEach((id) => review.processedIds.add(id));
    renderAiTriageReviewStats();
  }
  function aiTriageFailureIds() {
    return new Set(S.aiTriage.review?.failedIds.keys() || []);
  }
  function aiTriageRecordFailedBatch(ids, error, phase = "preview", priorMaybe = []) {
    const review = S.aiTriage.review;
    const cleanIds = Array.from(new Set(ids));
    if (!cleanIds.length) return;
    const message = error?.triageTimeout ? "请求超时" : String(error?.message || "请求失败");
    review.failedBatches = review.failedBatches.filter((batch) =>
      !batch.ids.some((id) => cleanIds.includes(id))
    );
    review.failedBatches.push({ ids: cleanIds, error: message, phase, priorMaybe });
    cleanIds.forEach((id) => {
      review.failedIds.set(id, message);
      review.processedIds.add(id);
      if (review.retrying) review.retryDone.add(id);
      const row = review.failedRows.get(id);
      if (row) {
        const evidence = row.querySelector("[data-ai-triage-evidence]");
        if (evidence) {
          evidence.textContent = message;
          evidence.title = message;
        }
      } else {
        const failedRow = aiTriageReviewRow(id, { error: message });
        if (failedRow) {
          review.failedRows.set(id, failedRow);
          if (review.activeBucket === "failed") appendAiTriageNode(aiTriageList("failed"), failedRow);
        }
      }
    });
    if (error?.triageUnavailable || aiTriageIsAuthFailure(error)) {
      review.circuitError = error;
    }
    renderAiTriageReviewStats();
  }
  function aiTriageIsAuthFailure(error) {
    const detail = `${error?.detail || ""} ${error?.message || ""}`;
    return [401, 403].includes(Number(error?.status))
      || /\bHTTP\s+(?:401|403)\b/i.test(detail)
      || (Number(error?.status) === 404 && /model|模型/i.test(detail))
      || /model.{0,40}(not found|does not exist|不存在)|模型.{0,20}(不存在|未找到)/i.test(detail);
  }
  function aiTriageMatchCount() {
    return Array.from(S.aiTriage.review.assignments.values())
      .reduce((count, ids) => count + ids.size, 0);
  }
  function aiTriageUnassignedIds() {
    const review = S.aiTriage.review;
    const assigned = new Set();
    review.assignments.forEach((ids) => ids.forEach((id) => assigned.add(id)));
    const skipped = new Set((review.receipt?.skipped || []).map((item) => item.content_id));
    return review.contentIds.filter((id) =>
      !review.insufficientIds.has(id) && !review.alreadyInIds?.has(id) && !skipped.has(id) && !assigned.has(id)
    );
  }
  function renderAiTriageReviewStats() {
    const triage = S.aiTriage;
    const review = triage?.review;
    if (!review) return;
    review.targetGroups.forEach((group) => {
      const count = $(`#ai-triage-count-${aiTriageDomSuffix(group.id)}`);
      if (!count) return;
      count.textContent = `已选 ${review.assignments.get(group.id)?.size || 0} / ${review.matchesByGroup.get(group.id)?.size || 0}`;
    });
    const resolvedIds = new Set();
    review.matchesByGroup.forEach((matches) => matches.forEach((match, id) => {
      if (match.tier === "high") resolvedIds.add(id);
    }));
    review.assignments.forEach((ids) => ids.forEach((id) => resolvedIds.add(id)));
    const maybeIds = new Set();
    review.matchesByGroup.forEach((matches) => matches.forEach((match, id) => {
      if (match.tier === "maybe" && !resolvedIds.has(id)) maybeIds.add(id);
    }));
    $("#ai-triage-count-maybe").textContent = String(maybeIds.size);
    $("#ai-triage-count-unmatched").textContent = String(review.unmatchedIds.size);
    $("#ai-triage-count-insufficient").textContent = String(review.insufficientIds.size);
    $("#ai-triage-count-failed").textContent = String(review.failedIds.size);
    $("#ai-triage-failed-bucket").hidden = !review.failedIds.size;
    if (review.activeBucket === "failed" && !review.failedIds.size) aiTriageActivateBucket("maybe");
    if (review.circuitError) {
      const unavailable = review.circuitError.triageUnavailable;
      $("#ai-triage-circuit").hidden = false;
      $("#ai-triage-circuit-message").textContent = unavailable
        ? review.circuitError.message : "模型鉴权或配置异常";
      $("#ai-triage-circuit-settings").hidden = Boolean(unavailable);
    }
    if (review.analyzing) {
      $("#ai-triage-progress").textContent = review.refining
        ? `长文复核：${review.refineDone} / ${review.refineTotal}`
        : review.retrying
          ? `重试进度：${review.retryDone.size} / ${review.retryIds.size}`
          : `分析进度：${review.processedIds.size} / ${review.contentIds.length}`;
    } else {
      const total = review.contentIds.length;
      const failed = review.failedIds.size;
      $("#ai-triage-progress").textContent = failed === total && failed > 0
        ? `分析失败 · 共 ${total} 条`
        : `分析完成 · 共 ${total} 条${failed ? ` · 失败 ${failed} 条` : ""}`;
    }
    const selectedCount = aiTriageMatchCount();
    const assignmentsLocked = review.applying || review.applyPending;
    $("#ai-triage-back").disabled = assignmentsLocked;
    if (review.inputLocked !== assignmentsLocked) {
      review.inputLocked = assignmentsLocked;
      $$("#ai-triage-result-lists [data-act='ai-triage-item-pick'], #ai-triage-result-lists [data-act='ai-triage-quick-assign'], #ai-triage-result-lists [data-act='ai-triage-assign-menu'], #ai-triage-review-actions button")
        .forEach((control) => { control.disabled = assignmentsLocked; });
    }
    $("#ai-triage-review-summary").textContent = `已选 ${selectedCount} 项 · 共 ${review.contentIds.length} 条`;
    $("#ai-triage-apply").textContent = `应用所选 (${selectedCount})`;
    $("#ai-triage-apply").disabled = review.analyzing || review.applying || review.applyPending || selectedCount === 0;
    $("#ai-triage-apply-check").hidden = !review.applyPending;
    $("#ai-triage-apply-error").hidden = !review.applyError;
    $("#ai-triage-apply-error").textContent = review.applyError;
    $("#ai-triage-stop").hidden = !review.analyzing;
    $("#ai-triage-stop").disabled = !review.analyzing;
    $("#ai-triage-retry-failed").hidden = review.activeBucket !== "failed" || !review.failedIds.size;
    $("#ai-triage-continue").hidden = review.activeBucket !== "unmatched";
    $("#ai-triage-continue").disabled = review.analyzing || review.applying || review.applyPending;
    $("#ai-triage-done-continue").hidden = !aiTriageUnassignedIds().length;
  }
  async function runAiTriageBatchPool(batches, sequence, requestBatch, onSuccess, onFailure) {
    const triage = S.aiTriage;
    const controller = triage.controller;
    const run = triage.activeRun || { next: 0, active: new Map() };
    triage.activeRun = run;
    let nextIndex = 0;
    const worker = async () => {
      while (nextIndex < batches.length && sequence === triage.runSeq
        && !controller.signal.aborted && !triage.circuitBroken) {
        const index = nextIndex++;
        const batch = batches[index];
        run.next = nextIndex;
        run.active.set(index, batch);
        try {
          const result = await requestBatch(batch, controller.signal);
          if (sequence !== triage.runSeq) return;
          await onSuccess(batch, result);
        } catch (error) {
          if (sequence !== triage.runSeq) return;
          const failure = triage.circuitBroken ? triage.authError || error : error;
          if ((error?.triageUnavailable || aiTriageIsAuthFailure(error)) && !triage.circuitBroken) {
            triage.circuitBroken = true;
            triage.authError = error;
            controller.abort();
          }
          if (!controller.signal.aborted || triage.circuitBroken) await onFailure(batch, failure);
        } finally {
          run.active.delete(index);
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(3, batches.length) }, () => worker()));
    return { nextIndex, circuitBroken: Boolean(triage.circuitBroken), error: triage.authError || null };
  }
  function aiTriageStartPool(phase, batches, retrying) {
    const triage = S.aiTriage;
    const review = triage.review;
    triage.runSeq = ++aiTriageRunSeq;
    triage.controller = new AbortController();
    triage.circuitBroken = false;
    triage.authError = null;
    review.currentPhase = phase;
    review.analyzing = true;
    review.refining = phase === "refine";
    review.retrying = retrying;
    review.activeRun = { phase, batches, next: 0, active: new Map() };
    triage.activeRun = review.activeRun;
    return triage.runSeq;
  }
  function aiTriagePriorMaybe(ids) {
    const review = S.aiTriage.review;
    const eligible = new Set(ids);
    const prior = [];
    review.matchesByGroup.forEach((matches, groupId) => matches.forEach((match, contentId) => {
      if (eligible.has(contentId) && match.tier === "maybe") {
        prior.push({ group_id: groupId, content_id: contentId, evidence: match.evidence || "" });
      }
    }));
    return prior.slice(0, 25);
  }
  function aiTriageApplyRefine(updates) {
    const review = S.aiTriage.review;
    (updates || []).forEach((update) => {
      const matches = review.matchesByGroup.get(update.group_id);
      const previous = matches?.get(update.content_id);
      if (!previous) return;
      const key = `${update.group_id}\u0000${update.content_id}`;
      if (update.tier === "none") {
        if (review.assignmentOverrides.has(key) && review.assignments.get(update.group_id).has(update.content_id)) {
          return;
        }
        matches.delete(update.content_id);
        review.assignments.get(update.group_id)?.delete(update.content_id);
        review.rowByPair.get(key)?.remove();
        review.rowByPair.delete(key);
        review.maybeRowByPair.get(key)?.remove();
        review.maybeRowByPair.delete(key);
        const remainsMatched = Array.from(review.matchesByGroup.values())
          .some((groupMatches) => groupMatches.has(update.content_id));
        if (!review.insufficientIds.has(update.content_id) && !review.alreadyInIds?.has(update.content_id) && !remainsMatched) {
          review.unmatchedIds.add(update.content_id);
          aiTriageAppendNonMatch("unmatched", update.content_id);
        } else {
          review.unmatchedIds.delete(update.content_id);
          const unmatchedKey = `unmatched\u0000${update.content_id}`;
          review.nonMatchRows.get(unmatchedKey)?.remove();
          review.nonMatchRows.delete(unmatchedKey);
        }
      } else {
        const match = { ...previous, ...update };
        matches.set(update.content_id, match);
        if (!review.assignmentOverrides.has(key)) {
          if (update.tier === "high") review.assignments.get(update.group_id)?.add(update.content_id);
          else review.assignments.get(update.group_id)?.delete(update.content_id);
        }
        aiTriageAppendMatch(match);
      }
    });
    renderAiTriageReviewStats();
  }
  function aiTriagePreviewGroups(groups = []) {
    return (groups || []).map((group) => ({
      id: group.id,
      existing_id: group.existing_id ?? null,
      name: String(group.name || "").trim().slice(0, 120),
      criterion: String(group.criterion || "").trim().slice(0, 120),
    })).filter((group) => group.name);
  }
  async function aiTriageRunRefine(retrying = false, requestedBatches = null) {
    const triage = S.aiTriage;
    const review = triage.review;
    let batches = requestedBatches;
    if (!batches) {
      const ids = Array.from(review.needsRefineIds).filter((id) => aiTriagePriorMaybe([id]).length).slice(0, 60);
      batches = [];
      for (let index = 0; index < ids.length; index += 5) batches.push(ids.slice(index, index + 5));
    }
    if (!batches.length) return;
    review.refineDone = 0;
    review.refineTotal = batches.reduce((total, batch) => total + batch.length, 0);
    const sequence = aiTriageStartPool("refine", batches, retrying);
    renderAiTriageReviewStats();
    const result = await runAiTriageBatchPool(
      batches, sequence,
      (ids, signal) => {
        const priorMaybe = aiTriagePriorMaybe(ids);
        return aiTriageRequest("/triage/refine-maybe", {
          batch_content_ids: ids, target_kind: triage.activeKind,
          groups: aiTriagePreviewGroups(review.targetGroups), prior_maybe: priorMaybe,
        }, signal);
      },
      (ids, response) => {
        aiTriageApplyRefine(response.updates);
        ids.forEach((id) => {
          review.refineDone += 1;
          if (review.retrying) review.retryDone.add(id);
        });
        renderAiTriageReviewStats();
      },
      (ids, error) => aiTriageRecordFailedBatch(ids, error, "refine", aiTriagePriorMaybe(ids)),
    );
    if (sequence !== triage.runSeq) return;
    if (result.circuitBroken) {
      batches.slice(result.nextIndex).forEach((batch) =>
        aiTriageRecordFailedBatch(batch, result.error, "refine", aiTriagePriorMaybe(batch))
      );
    }
    review.analyzing = false;
    review.refining = false;
    review.retrying = false;
    review.activeRun = null;
    triage.activeRun = null;
    triage.controller = null;
    renderAiTriageReviewStats();
  }
  async function aiTriageRunPreviewBatches(batches, retrying = false) {
    const triage = S.aiTriage;
    const review = triage.review;
    if (!batches.length) return { circuitBroken: false };
    const sequence = aiTriageStartPool("preview", batches, retrying);
    renderAiTriageReviewStats();
    const result = await runAiTriageBatchPool(
      batches, sequence,
      (ids, signal) => aiTriageRequest("/triage/preview", {
        batch_content_ids: ids, target_kind: triage.activeKind,
        groups: aiTriagePreviewGroups(review.targetGroups),
      }, signal),
      (ids, response) => {
        aiTriageMergePreview(ids, response);
        if (review.retrying) ids.forEach((id) => review.retryDone.add(id));
      },
      (ids, error) => aiTriageRecordFailedBatch(ids, error, "preview"),
    );
    if (sequence !== triage.runSeq) return { cancelled: true };
    if (result.circuitBroken) {
      batches.slice(result.nextIndex).forEach((batch) =>
        aiTriageRecordFailedBatch(batch, result.error, "preview")
      );
    }
    review.analyzing = false;
    review.refining = false;
    review.retrying = false;
    review.activeRun = null;
    triage.activeRun = null;
    triage.controller = null;
    renderAiTriageReviewStats();
    return result;
  }
  async function aiTriageStartPreview() {
    if (!S.aiTriage || S.aiTriage.stage !== "setup") return;
    const triage = S.aiTriage;
    if (pruneAiTriageSelection(triage)) {
      renderAiTriageSetup();
      return;
    }
    const contentIds = S.history.map(idOf).filter((id) => triage.scopeContents.has(id));
    if (!contentIds.length) return toast("请先选择待分拣内容");
    const targetGroups = aiTriageTargetGroups();
    if (!targetGroups.length) return toast(triage.activeKind === "domain" ? "请先选择已有领域" : "请先选择或新建标签");
    if (!aiTriageRequireModel()) return;
    triage.contentIds = contentIds;
    triage.review = aiTriageMakeReview(contentIds, targetGroups);
    triage.stage = "review";
    triage.activeBucket = triage.review.activeBucket;
    const batches = [];
    for (let index = 0; index < contentIds.length; index += 15) batches.push(contentIds.slice(index, index + 15));
    renderAiTriage();
    const result = await aiTriageRunPreviewBatches(batches);
    if (result.cancelled || S.aiTriage !== triage) return;
    if (!result.circuitBroken) await aiTriageRunRefine();
    else renderAiTriageReviewStats();
  }
  function aiTriageStop() {
    const triage = S.aiTriage;
    const review = triage?.review;
    const run = triage?.activeRun;
    if (!review?.analyzing || !run) return;
    const pending = run.batches.slice(run.next);
    const active = Array.from(run.active.values());
    const unique = new Map();
    [...active, ...pending].forEach((batch) => unique.set(batch.join("\u0000"), batch));
    triage.runSeq = ++aiTriageRunSeq;
    triage.controller?.abort();
    Array.from(unique.values()).forEach((batch) => aiTriageRecordFailedBatch(
      batch, new Error("已停止"), run.phase, run.phase === "refine" ? aiTriagePriorMaybe(batch) : [],
    ));
    review.analyzing = false;
    review.refining = false;
    review.retrying = false;
    review.activeRun = null;
    triage.activeRun = null;
    triage.controller = null;
    renderAiTriageReviewStats();
  }
  function aiTriageBackToSetup() {
    const triage = S.aiTriage;
    if (!triage || triage.review?.applying || triage.review?.applyPending) return;
    const returnToSetup = () => {
      triage.runSeq = ++aiTriageRunSeq;
      triage.controller?.abort();
      triage.activeRun = null;
      triage.controller = null;
      triage.review = null;
      triage.stage = "setup";
      renderAiTriage();
    };
    const review = triage.review;
    const hasResults = Boolean(review && (review.analyzing || review.activeRun
      || review.processedIds?.size || review.failedIds?.size
      || [...(review.assignments?.values?.() || [])].some((ids) => ids.size)));
    if (hasResults) return requestConfirmation("返回上一步将清除本轮分拣结果。", "返回上一步", returnToSetup);
    return returnToSetup();
  }
  function aiTriageClearFailures(ids) {
    const review = S.aiTriage.review;
    ids.forEach((id) => {
      review.failedIds.delete(id);
      review.failedRows.get(id)?.remove();
      review.failedRows.delete(id);
    });
    review.failedBatches = review.failedBatches.filter((batch) => !batch.ids.some((id) => ids.includes(id)));
  }
  async function aiTriageRetryFailed() {
    if (!S.aiTriage || !aiTriageRequireModel()) return;
    const triage = S.aiTriage;
    const review = triage.review;
    if (!review?.failedBatches.length || review.analyzing) return;
    const failed = review.failedBatches.map((batch) => ({ ...batch, ids: [...batch.ids] }));
    const ids = Array.from(new Set(failed.flatMap((batch) => batch.ids)));
    aiTriageClearFailures(ids);
    review.retryIds = new Set(ids);
    review.retryDone.clear();
    review.circuitError = null;
    $("#ai-triage-circuit").hidden = true;
    review.retrying = true;
    renderAiTriageReviewStats();
    const previewBatches = failed.filter((batch) => batch.phase === "preview").map((batch) => batch.ids);
    const refineBatches = failed.filter((batch) => batch.phase === "refine").map((batch) => batch.ids);
    const needsRefineBeforeRetry = new Set(review.needsRefineIds);
    if (previewBatches.length) {
      const result = await aiTriageRunPreviewBatches(previewBatches, true);
      if (result.cancelled || S.aiTriage !== triage || result.circuitBroken) return;
    }
    const retryRefineIds = Array.from(new Set([
      ...refineBatches.flat(),
      ...Array.from(review.needsRefineIds).filter((id) => !needsRefineBeforeRetry.has(id)),
    ])).filter((id) => aiTriagePriorMaybe([id]).length).slice(0, 60);
    const retryRefineBatches = [];
    for (let index = 0; index < retryRefineIds.length; index += 5) {
      retryRefineBatches.push(retryRefineIds.slice(index, index + 5));
    }
    if (retryRefineBatches.length) await aiTriageRunRefine(true, retryRefineBatches);
    else renderAiTriageReviewStats();
  }
  function aiTriageOpenSettings() {
    S.settingsSection = "model";
    go("settings");
  }
  function aiTriageBuildApplyPayload(review, token) {
    const assignments = [];
    const groupsWithAssignments = new Set();
    review.assignments.forEach((contentIds, groupId) => contentIds.forEach((contentId) => {
      assignments.push({ group_client_id: groupId, content_id: contentId });
      groupsWithAssignments.add(groupId);
    }));
    return {
      apply_token: token,
      target_kind: S.aiTriage.activeKind,
      ...(S.aiTriage.activeKind === "domain" ? {
        mode: S.aiTriage.domainMode,
        confirm_override_content_ids: review.confirmOverrideContentIds || [],
      } : {}),
      groups: review.targetGroups.filter((group) => groupsWithAssignments.has(group.id)).map((group) => ({
        client_id: group.id, existing_id: group.existing_id || undefined,
        name: group.name, kind: group.kind,
      })),
      assignments,
    };
  }
  async function aiTriageFinishApply(triage, review, receipt) {
    if (S.aiTriage !== triage || triage.review !== review) return;
    review.receipt = receipt;
    review.applyPending = false;
    review.applying = false;
    review.applyError = "";
    const appliedGroups = [...(receipt.created_groups || []), ...(receipt.updated_groups || [])];
    triage.appliedGroups = appliedGroups.map((group) => ({ ...group, kind: group.kind || triage.activeKind }));
    invalidateContentSnapshots(review.applyPayload.assignments.map((item) => item.content_id), "ai-triage-apply");
    await Promise.all([refresh("history", { quiet: true }), refresh("tags", { quiet: true })]);
    if (S.aiTriage !== triage || triage.review !== review) return;
    if (review.continueAfterApply) {
      const ids = review.continueAfterApply;
      review.continueAfterApply = null;
      aiTriageStartSetup(ids, true);
      return;
    }
    triage.stage = "done";
    renderAiTriage();
  }
  async function aiTriageApply(confirmedOverrides = null) {
    const triage = S.aiTriage;
    const review = triage?.review;
    if (!review || review.analyzing || review.applying || review.applyPending || !aiTriageMatchCount()) return;
    const assignedIds = new Set();
    review.assignments.forEach((contentIds) => contentIds.forEach((id) => assignedIds.add(id)));
    const overrideIds = triage.activeKind === "domain"
      ? [...assignedIds].filter((id) => ["manual", "cleared"].includes(
        contentOf(triage.contentById.get(id) || S.historyById.get(id)).domain_override_state,
      )) : [];
    if (overrideIds.length && confirmedOverrides === null) {
      const choices = document.createElement("div");
      const modeLabel = triage.domainMode === "replace" ? "替换" : "追加";
      for (const id of overrideIds) {
        const content = contentOf(triage.contentById.get(id) || S.historyById.get(id));
        const current = (content.domain_ids || []).map((domainId) =>
          S.topics.find((topic) => topic.id === domainId)?.name || domainId);
        const suggested = review.targetGroups.filter((group) =>
          review.assignments.get(group.id)?.has(id)).map((group) => group.name);
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = id;
        label.append(input, `${content.title || id} · 原领域：${current.join("、") || "无"} · ${modeLabel}：${suggested.join("、")}`);
        const row = document.createElement("div");
        row.append(label);
        choices.append(row);
      }
      requestConfirmation("勾选允许修改人工领域的内容。未勾选的内容将跳过。", "应用分拣", () => {
        if (S.aiTriage !== triage || triage.review !== review) return;
        return aiTriageApply(Array.from(choices.querySelectorAll("input:checked"), (input) => input.value));
      });
      $("#confirm-dialog-message").append(choices);
      return;
    }
    review.confirmOverrideContentIds = (confirmedOverrides || []).filter((id) => overrideIds.includes(id));
    const token = review.applyToken || newOperationId();
    review.applyToken = token;
    review.applyPayload = aiTriageBuildApplyPayload(review, token);
    review.applying = true;
    review.applyError = "";
    renderAiTriageReviewStats();
    try {
      const receipt = await aiTriageRequest("/triage/apply", review.applyPayload);
      await aiTriageFinishApply(triage, review, receipt);
    } catch (error) {
      if (S.aiTriage !== triage || triage.review !== review) return;
      review.applying = false;
      if (error.triageTimeout) {
        review.applyPending = true;
        review.applyError = "保存响应超时";
      } else review.applyError = error.message || "保存失败";
      renderAiTriageReviewStats();
    }
  }
  async function aiTriageCheckApply() {
    const triage = S.aiTriage;
    const review = triage?.review;
    if (!review?.applyPending || !review.applyToken) return;
    review.applying = true;
    review.applyError = "正在核对保存结果";
    renderAiTriageReviewStats();
    try {
      const receipt = await api(`/triage/apply/${encodeURIComponent(review.applyToken)}`);
      await aiTriageFinishApply(triage, review, receipt);
      return;
    } catch (error) {
      if (S.aiTriage !== triage || triage.review !== review) return;
      if (error.status !== 404) {
        review.applying = false;
        review.applyError = "保存响应超时";
        renderAiTriageReviewStats();
        return;
      }
    }
    try {
      const receipt = await aiTriageRequest("/triage/apply", review.applyPayload);
      await aiTriageFinishApply(triage, review, receipt);
    } catch (error) {
      if (S.aiTriage !== triage || triage.review !== review) return;
      review.applying = false;
      review.applyPending = true;
      review.applyError = "保存响应超时";
      renderAiTriageReviewStats();
    }
  }
  function aiTriageStartSetup(contentIds, expand = true) {
    const triage = S.aiTriage;
    if (!triage) return;
    const ids = Array.from(new Set(contentIds));
    triage.stage = "setup";
    triage.contentIds = ids;
    triage.scopeMode = "all";
    triage.scopeGroupIds.clear();
    triage.scopeTitleFilter = "";
    triage.scopeContents = new Set(ids);
    triage.scopeExpanded = expand;
    triage.review = null;
    triage.activeBucket = null;
    renderAiTriage();
  }
  function aiTriageContinue() {
    const triage = S.aiTriage;
    const review = triage?.review;
    if (!review || review.analyzing || review.applying || review.applyPending) return;
    const remaining = aiTriageUnassignedIds();
    if (!remaining.length) return toast("没有可继续分拣的内容");
    const selectedCount = aiTriageMatchCount();
    if (!selectedCount) return aiTriageStartSetup(remaining);
    requestConfirmation(
      `有 ${selectedCount} 项已选结果尚未保存。`,
      "先保存并继续",
      async () => {
        review.continueAfterApply = remaining;
        await aiTriageApply();
      },
    );
    triage.confirmContinueDirect = () => aiTriageStartSetup(remaining);
    $("#ai-triage-continue-direct").hidden = false;
  }
  function renderAiTriageDone() {
    const triage = S.aiTriage;
    const review = triage.review;
    const groups = triage.appliedGroups || [];
    $("#ai-triage-done-groups").innerHTML = groups.map((group) =>
      `<button class="ai-triage-pill" type="button" data-act="ai-triage-view-applied" data-ai-triage-kind="${esc(group.kind)}" data-ai-triage-group-id="${esc(group.id)}">查看「${esc(group.name)}」</button>`
    ).join("");
    const skipped = review.receipt?.skipped || [];
    const skippedNode = $("#ai-triage-done-skipped");
    skippedNode.hidden = !skipped.length;
    skippedNode.textContent = skipped.length ? `跳过 ${skipped.length} 条` : "";
    $("#ai-triage-done-continue").hidden = !aiTriageUnassignedIds().length;
  }
  function aiTriageAbortPending() {
    const triage = S.aiTriage;
    if (!triage) return;
    triage.runSeq = ++aiTriageRunSeq;
    triage.controller?.abort();
    triage.activeRun = null;
    triage.controller = null;
    Object.values(triage.byKind).forEach((draft) => {
      draft.suggestSeq += 1;
      draft.suggestController?.abort();
      draft.suggestController = null;
      draft.suggesting = false;
    });
  }
  function aiTriageExit() {
    const triage = S.aiTriage;
    if (!triage) return;
    aiTriageAbortPending();
    S.aiTriage = null;
    S.libManageOpen = triage.exitSnapshot.libManageOpen;
    S.libEditMode = triage.exitSnapshot.libEditMode;
    S.selectedContents = new Set(triage.exitSnapshot.selectedContents);
    renderLibrary();
    $("#lib-grid").scrollTop = triage.exitSnapshot.scrollTop;
    S.libGridScrollTop = triage.exitSnapshot.scrollTop;
  }
  function aiTriageViewApplied(kind, groupId) {
    const triage = S.aiTriage;
    if (!triage || !groupId) return;
    S.activeTagIds = kind === "tag" ? [groupId] : [];
    S.activeDomainIds = kind === "domain" ? [groupId] : [];
    S.libCollection = null;
    S.libManageOpen = false;
    S.libEditMode = false;
    S.selectedContents.clear();
    aiTriageAbortPending();
    S.aiTriage = null;
    renderLibrary();
    $("#lib-grid").scrollTop = 0;
  }
  function aiTriageOpenContent(contentId) {
    const triage = S.aiTriage;
    if (!triage?.review || !contentId) return;
    triage.returnSnapshot = {
      bucket: triage.review.activeBucket,
      scrollTop: $("#ai-triage-result-scroll").scrollTop,
    };
    S.contentReturn = { route: "ai-triage" };
    S.quickContext = null;
    return go("content", { contentId });
  }
  function aiTriageRestoreReturn() {
    const triage = S.aiTriage;
    const snapshot = triage?.returnSnapshot;
    if (!triage?.review || !snapshot) return;
    aiTriageActivateBucket(snapshot.bucket, false);
    $$("[data-act='ai-triage-item-pick']").forEach((checkbox) => {
      checkbox.checked = triage.review.assignments.get(checkbox.dataset.aiTriageGroupId)?.has(checkbox.dataset.aiTriageContentId) || false;
    });
    $("#ai-triage-result-scroll").scrollTop = snapshot.scrollTop;
    triage.returnSnapshot = null;
    renderAiTriageReviewStats();
  }
  function aiTriageAssignContent(groupId, contentId) {
    const review = S.aiTriage.review;
    if (review.applying || review.applyPending) return;
    const matches = review.matchesByGroup.get(groupId);
    if (!matches || !S.aiTriage.contentById.has(contentId)) return;
    const group = review.targetGroups.find((item) => item.id === groupId);
    const match = matches.get(contentId) || {
      group_id: groupId, content_id: contentId, tier: "high", evidence: "",
    };
    match.tier = "high";
    matches.set(contentId, match);
    review.assignments.get(groupId).add(contentId);
    review.assignmentOverrides.add(`${groupId}\u0000${contentId}`);
    review.unmatchedIds.delete(contentId);
    aiTriageAppendMatch(match);
    const maybeRow = review.maybeRowByPair.get(`${groupId}\u0000${contentId}`);
    maybeRow?.remove();
    review.maybeRowByPair.delete(`${groupId}\u0000${contentId}`);
    if (group) {
      const checkbox = review.rowByPair.get(`${groupId}\u0000${contentId}`)?.querySelector("input");
      if (checkbox) checkbox.checked = true;
    }
    renderAiTriageReviewStats();
  }
  function aiTriageOpenAssignMenu(anchor, contentId) {
    const triage = S.aiTriage;
    const review = triage.review;
    triage.popmenuAssignments.clear();
    const items = review.targetGroups.map((group, index) => {
      const token = `assign-${index}`;
      triage.popmenuAssignments.set(token, { groupId: group.id, contentId });
      return { act: "ai-triage-assign-item", arg: token, label: group.name };
    });
    if (items.length) openPopmenu(anchor, items);
  }
  function aiTriageOpenManualMenu(anchor, groupId) {
    const triage = S.aiTriage;
    const review = triage.review;
    const group = review.targetGroups.find((item) => item.id === groupId);
    if (!group) return;
    const assigned = review.matchesByGroup.get(groupId);
    triage.popmenuAssignments.clear();
    const items = review.contentIds.filter((id) => !assigned.has(id) && !review.insufficientIds.has(id)).map((id, index) => {
      const entry = triage.contentById.get(id);
      const token = `manual-${index}`;
      triage.popmenuAssignments.set(token, { groupId, contentId: id });
      return { act: "ai-triage-manual-add-item", arg: token, label: aiTriageEntryTitle(entry) };
    });
    if (items.length) openPopmenu(anchor, items);
  }
  function renderLibraryGroupFilters() {
    const renderFilter = (kind) => {
      const filters = {
        domain: { groups: S.topics, selected: S.activeDomainIds, label: "领域", menu: "domain" },
        tag: { groups: S.tags, selected: S.activeTagIds, label: "标签", menu: "tag" },
        purpose: { groups: PURPOSE_OPTIONS, selected: S.activePurposeCodes, label: "用处", menu: "purpose" },
      };
      const { groups, selected: selectedIds, label, menu: menuName } = filters[kind];
      const emptyLabels = { domain: "未设置领域", tag: "未添加标签", purpose: "未设置用处" };
      const groupOptions = [{ id: "other", name: emptyLabels[kind] }, ...groups];
      const first = groupOptions.find((group) => group.id === selectedIds[0]);
      const filterLabel = first
        ? `${first.name}${selectedIds.length > 1 ? ` +${selectedIds.length - 1}` : ""}`
        : label;
      $(`#lib-${menuName}-filter-label`).textContent = filterLabel;
      const menu = $(`#lib-${menuName}-filter-menu`);
      menu.hidden = S.libGroupMenu !== kind;
      $(`[data-act="lib-group-menu-toggle"][data-kind="${kind}"]`).setAttribute("aria-expanded", String(!menu.hidden));
      if (menu.hidden) return;
      const counts = new Map(groupOptions.map((group) => [group.id, 0]));
      S.history.forEach((entry) => {
        const content = contentOf(entry);
        const ids = kind === "domain" ? content.domain_ids || []
          : kind === "tag" ? content.tag_ids || [] : content.purposes || [];
        if (!ids.length) counts.set("other", counts.get("other") + 1);
        else ids.forEach((id) => counts.set(id, (counts.get(id) || 0) + 1));
      });
      const query = String(S.libGroupSearch?.[kind] || "").trim().toLowerCase();
      const renderOption = (group, isEmpty = false) => {
        const selected = selectedIds.includes(group.id);
        const hidden = query && !group.name.toLowerCase().includes(query);
        return `<button class="lib-group-filter__option ${selected ? "is-selected" : ""} ${isEmpty ? "is-empty-group" : ""}" type="button" data-act="lib-group-select" data-kind="${kind}" data-id="${esc(group.id)}" data-filter-label="${esc(group.name)}" aria-pressed="${selected}" ${hidden ? "hidden" : ""}><span>${esc(group.name)}</span><small>${counts.get(group.id) || 0}</small><span class="lib-group-filter__check" aria-hidden="true">✓</span></button>`;
      };
      let itemsHtml = "";
      let othersToggleHtml = "";
      if (kind === "domain" && !query) {
        const populated = groupOptions.filter((group) => (counts.get(group.id) || 0) > 0 || selectedIds.includes(group.id));
        const emptyOthers = groupOptions.filter((group) => !populated.includes(group));
        itemsHtml = populated.map((group) => renderOption(group, false)).join("")
          + (S.libDomainShowOthers && emptyOthers.length ? emptyOthers.map((group) => renderOption(group, true)).join("") : "");
        if (emptyOthers.length) {
          othersToggleHtml = `<button class="lib-group-filter__others-toggle ${S.libDomainShowOthers ? "is-expanded" : ""}" type="button" data-act="lib-domain-others-toggle"><span>${S.libDomainShowOthers ? "收起其他分组" : "查看其他分组"}</span><svg class="ico" aria-hidden="true"><use href="#i-down"/></svg></button>`;
        }
      } else {
        itemsHtml = groupOptions.map((group) => renderOption(group, (counts.get(group.id) || 0) === 0)).join("");
      }
      const visibleCount = groupOptions.filter((group) => !query || group.name.toLowerCase().includes(query)).length;
      const search = kind === "purpose" ? "" : `<label class="search search--soft lib-group-filter__search"><svg class="ico"><use href="#i-search"/></svg><input type="search" data-lib-group-search="${kind}" value="${esc(S.libGroupSearch?.[kind] || "")}" placeholder="搜索${label}" aria-label="搜索${label}" /></label>`;
      menu.innerHTML = `${search}<div class="lib-group-filter__items">${itemsHtml}<span class="lib-group-filter__empty lib-group-filter__empty-search" ${visibleCount ? "hidden" : ""}>没有匹配项</span></div>${othersToggleHtml}<button class="lib-group-filter__clear" type="button" data-act="lib-group-clear" data-kind="${kind}" ${selectedIds.length ? "" : "disabled"}>清除所选</button>`;

    };
    renderFilter("purpose");
    renderFilter("tag");
    renderFilter("domain");
    const starred = $("#lib-starred-filter");
    starred?.setAttribute("aria-pressed", String(S.starredOnly));
    starred?.classList.toggle("is-current", S.starredOnly);
  }
  function closeLibraryGroupMenu() {
    S.libGroupMenu = null;
    S.libDomainShowOthers = false;
    S.libGroupSearch = { domain: "", tag: "" };
    $$(".lib-group-filter__menu").forEach((menu) => { menu.hidden = true; });
    $$(".lib-group-filter__trigger").forEach((trigger) => trigger.setAttribute("aria-expanded", "false"));
  }
  function closeLibraryMoreMenu() {
    S.libMoreOpen = false;
    S.libCardDisplayOpen = false;
    const moreMenu = $("#lib-more-menu");
    const moreBtn = $("#lib-more-btn");
    const sub = $("#lib-card-display-submenu");
    const subBtn = $("#lib-card-display-btn");
    if (moreMenu) moreMenu.hidden = true;
    if (moreBtn) moreBtn.setAttribute("aria-expanded", "false");
    if (sub) sub.hidden = true;
    if (subBtn) subBtn.setAttribute("aria-expanded", "false");
  }
  const CARD_META_LABELS = { purpose: "用处", tag: "标签", domain: "领域" };
  function renderCardDisplaySubmenu() {
    const sub = $("#lib-card-display-submenu");
    const btn = $("#lib-card-display-btn");
    if (!sub || !btn) return;
    sub.hidden = !S.libCardDisplayOpen;
    btn.setAttribute("aria-expanded", String(S.libCardDisplayOpen));
    if (!S.libCardDisplayOpen) return;
    sub.innerHTML = S.libCardMetaOrder.map((key) => {
      const enabled = Boolean(S.libCardMetaVisible[key]);
      return `<button class="lib-card-display-item ${enabled ? "is-enabled" : ""}" type="button" draggable="true" data-act="lib-card-meta-toggle" data-card-meta-field="${key}" aria-pressed="${enabled}">
        <svg class="ico lib-card-display-item__grip" aria-hidden="true"><use href="#i-grip"/></svg>
        <span class="lib-card-display-item__label">${CARD_META_LABELS[key] || key}</span>
        <span class="lib-card-display-item__check" aria-hidden="true">✓</span>
      </button>`;
    }).join("");
    sub.classList.remove("is-left");
    const rect = sub.getBoundingClientRect();
    if (rect.right > window.innerWidth - 12) sub.classList.add("is-left");
  }
  function closeLibraryFilterPanel() {
    if (!S.libFilterOpen) return;
    S.libFilterOpen = false;
    S.libFilterDimension = null;
    renderFilterPanel();
    $("#lib-filter-btn").setAttribute("aria-expanded", "false");
  }
  function renderLibraryGroups() {
    const list = $("#lib-tag-list");
    list.innerHTML = S.tags.length ? S.tags.map((group) => `<div class="lib-group-row"><span class="lib-group-row__name">${esc(group.name)}</span><small class="lib-group-row__count">${group.content_count ?? 0}</small><div class="lib-group-row__tools"><button class="icon-btn icon-btn--sm" type="button" data-act="lib-group-more" data-kind="tag" data-id="${esc(group.id)}" aria-label="标签 ${esc(group.name)} 的更多操作" title="更多操作"><svg class="ico"><use href="#i-more"/></svg></button></div></div>`).join("") : '<p class="lib-group-list__empty">暂无标签</p>';
  }
  const LIBRARY_BATCH_SIZE = 200;
  async function runLibraryBatches(ids, submit) {
    const report = { succeeded: [], skipped: [], failed: [] };
    for (let offset = 0; offset < ids.length; offset += LIBRARY_BATCH_SIZE) {
      const batch = ids.slice(offset, offset + LIBRARY_BATCH_SIZE);
      try {
        const result = await submit(batch);
        report.succeeded.push(...result.succeeded);
        report.skipped.push(...result.skipped);
        report.failed.push(...result.failed);
      } catch (error) {
        report.failed.push(...batch.map((id) => ({ id, reason: error.message || "请求失败" })));
      }
    }
    return report;
  }
  async function applyLibraryStarOperation(starred) {
    const ids = Array.from(S.selectedContents);
    if (!ids.length) return;
    const operation = starred ? "set_starred" : "unset_starred";
    const report = await runLibraryBatches(ids, (batchIds) => post("/contents/batch-organize", {
      ids: batchIds, operation,
    }));
    if (report.succeeded.length) {
      invalidateContentSnapshots(report.succeeded, "batch-starred");
      await refresh("history");
    }
    S.selectedContents.clear();
    report.failed.forEach((item) => S.selectedContents.add(item.id));
    S.libraryBatchRetry = report.failed.length ? { ids: report.failed.map((item) => item.id), operation, failures: report.failed } : null;
    renderLibrary();
    toast(`已更新 ${report.succeeded.length} 条，跳过 ${report.skipped.length} 条，失败 ${report.failed.length} 条`);
  }
  async function retryLibraryBatch() {
    const retry = S.libraryBatchRetry;
    if (!retry?.ids?.length) return;
    const report = await runLibraryBatches(retry.ids, (batchIds) => post("/contents/batch-organize", {
      ids: batchIds, operation: retry.operation,
    }));
    if (report.succeeded.length) {
      invalidateContentSnapshots(report.succeeded, "batch-organize-retry");
      await refresh("history");
    }
    S.selectedContents.clear();
    report.failed.forEach((item) => S.selectedContents.add(item.id));
    S.libraryBatchRetry = report.failed.length ? { ...retry, ids: report.failed.map((item) => item.id), failures: report.failed } : null;
    renderLibrary();
    toast(`已重试 ${report.succeeded.length} 条，跳过 ${report.skipped.length} 条，仍失败 ${report.failed.length} 条`);
  }
  function renderLibraryToolbar() {
    const editing = S.libEditMode;
    const sizeInput = $("#lib-cover-size");
    const coverLayout = activeCoverLayout();
    sizeInput.hidden = editing || !coverLayout || Boolean(S.libCollection);
    if (coverLayout) sizeInput.value = S.libCoverSizes[coverLayout];
    const hasCategoryFilters = S.activeDomainIds.length > 0 || S.activeTagIds.length > 0
      || S.activePurposeCodes.length > 0 || S.starredOnly;
    const hasFilters = hasCategoryFilters || Object.values(S.libFilters).some(Boolean);
    const refreshButton = $("#lib-refresh-btn");
    if (refreshButton) {
      refreshButton.disabled = S.libraryRefreshing;
      refreshButton.setAttribute("aria-busy", String(S.libraryRefreshing));
    }
    const moreAnchor = $("#lib-more-anchor");
    if (moreAnchor) moreAnchor.hidden = editing;
    const moreMenu = $("#lib-more-menu");
    const moreBtn = $("#lib-more-btn");
    if (moreMenu && moreBtn) {
      moreMenu.hidden = editing || !S.libMoreOpen;
      moreBtn.setAttribute("aria-expanded", String(!moreMenu.hidden));
    }
    renderCardDisplaySubmenu();
    $("#lib-filter-btn").hidden = editing;
    const editBtn = $("#lib-edit-btn");
    editBtn.textContent = editing ? "退出多选" : "多选";
    editBtn.classList.toggle("btn--primary", editing);
    editBtn.classList.toggle("btn--neutral", !editing);
    const viewSwitch = $("#lib-view-switch");
    if (viewSwitch) {
      viewSwitch.hidden = editing;
      $$(".lib-view-switch__btn", viewSwitch).forEach((btn) => {
        const active = btn.dataset.arg === S.libView;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", String(active));
      });
    }
    const viewButton = $("#lib-view-menu");
    if (viewButton) {
      viewButton.hidden = true;
      viewButton.textContent = `视图：${S.libView === "intro" ? "简介" : "封面"} ▾`;
    }
    const visibleIds = visibleLibraryContentIds();
    const visibleIdSet = new Set(visibleIds);
    const selCount = S.selectedContents.size;
    const visibleSelectedCount = Array.from(S.selectedContents).filter((id) => visibleIdSet.has(id)).length;
    const hiddenSelectedCount = Math.max(0, selCount - visibleSelectedCount);
    const selectedText = hiddenSelectedCount > 0
      ? `已选 ${selCount} 条（${hiddenSelectedCount} 条不在当前筛选）`
      : `已选 ${selCount} 条`;
    const dock = $("#lib-floating-dock");
    if (dock) {
      dock.hidden = !(editing && selCount > 0);
      const dockCount = $("#lib-dock-count");
      if (dockCount) dockCount.textContent = selectedText;
      const selectedEntries = S.history.filter((entry) => S.selectedContents.has(idOf(entry)));
      const allStarred = selCount > 0 && selectedEntries.every((entry) => contentOf(entry).starred);
      const dockStar = $("#lib-dock-star");
      const dockUnstar = $("#lib-dock-unstar");
      if (dockStar) dockStar.hidden = allStarred;
      if (dockUnstar) dockUnstar.hidden = !allStarred;
    }
    const allVisibleSelected = visibleIds.length > 0 && visibleIds.every((id) => S.selectedContents.has(id));
    $("#lib-select-all").hidden = !editing;
    $("#lib-select-all").textContent = allVisibleSelected ? "取消全选" : "全选当前结果";
    $("#lib-selected-count").hidden = !editing;
    $("#lib-selected-count").textContent = selectedText;
    const triageSelected = $("#ai-triage-open-selected");
    triageSelected.hidden = true;
    triageSelected.disabled = selCount === 0;
    triageSelected.textContent = `AI 分拣 (${selCount})`;
    $('[data-act="ai-triage-open"]').hidden = editing;
    $("#lib-batch-edit").hidden = true;
    $("#lib-batch-edit").disabled = selCount === 0;
    $("#lib-set-starred").hidden = true;
    $("#lib-unset-starred").hidden = true;
    $("#lib-set-starred").disabled = selCount === 0;
    $("#lib-unset-starred").disabled = selCount === 0;
    $("#lib-batch-retry").hidden = !editing || !S.libraryBatchRetry?.ids?.length;
    $("#lib-batch-retry").textContent = `重试失败 (${S.libraryBatchRetry?.ids?.length || 0})`;
    const failureDetails = $("#lib-batch-failures");
    if (failureDetails) {
      failureDetails.hidden = !editing || !S.libraryBatchRetry?.failures?.length;
      failureDetails.innerHTML = failureDetails.hidden ? "" : renderBatchFailures(S.libraryBatchRetry.failures);
    }
    $("#lib-delete-btn").hidden = true;
    $("#lib-filter-btn").classList.toggle("is-active", Object.values(S.libFilters).some(Boolean));
    $("#lib-filter-panel").hidden = !S.libFilterOpen;
    $("#lib-filter-btn").setAttribute("aria-expanded", String(!$("#lib-filter-panel").hidden));
    $("#lib-filter-clear-all").hidden = !hasFilters;
    const total = $('[data-act="lib-total"]');
    const totalSelected = !hasCategoryFilters && !Object.values(S.libFilters).some(Boolean);
    total.setAttribute("aria-pressed", String(totalSelected));
    total.classList.toggle("is-current", totalSelected);
    $$('#lib-group-toolbar [data-dim="platform"]').forEach((button) => {
      button.setAttribute("aria-pressed", String(S.libFilters.platform === button.dataset.value));
    });
    $("#lib-grid").classList.toggle("is-editing", editing);
  }
  function syncLibrarySelectionUi() {
    const grid = $("#lib-grid");
    if (!grid) return;
    $$("[data-content-pick]", grid).forEach((input) => {
      const selected = S.selectedContents.has(input.dataset.contentPick);
      input.checked = selected;
      input.closest(".tile")?.classList.toggle("is-selected", selected);
    });
    const groups = libraryGroups();
    $$("[data-collection-pick]", grid).forEach((input) => {
      const group = groups.collections.find((item) => item.id === input.dataset.collectionPick);
      if (!group) return;
      const count = group.entries.length;
      const selectedCount = group.entries.filter((entry) => S.selectedContents.has(idOf(entry))).length;
      input.dataset.selectedCount = String(selectedCount);
      input.dataset.totalCount = String(count);
      input.checked = selectedCount === count;
      input.indeterminate = selectedCount > 0 && selectedCount < count;
      input.closest(".tile--collection")?.classList.toggle("is-selected", selectedCount > 0);
    });
    renderLibraryToolbar();
  }

  const FILTER_DIMENSIONS = [
    ["platform", "来源平台"], ["kind", "内容形态"],
    ["duration", "时长"], ["introduction", "简介是否缺失"],
  ];
  const FILTER_VALUES = {
    platform: [["bilibili", "B站"], ["xiaohongshu", "小红书"], ["zhihu", "知乎"],
      ["douyin", "抖音"], ["wechat", "微信"], ["youtube", "YouTube"],
      ["web", "网页"], ["local", "本地"]],
    kind: [["video", "视频"], ["article", "图文"], ["web", "网页（规划中）", true]],
    duration: [["short", "5 分钟内"], ["medium", "5-15 分钟"],
      ["long", "15-30 分钟"], ["xl", "30 分钟以上"]],
    introduction: [["missing", "简介缺失"]],
  };
  function renderFilterPanel() {
    const panel = $("#lib-filter-panel");
    panel.hidden = !S.libFilterOpen;
    if (!S.libFilterOpen) { panel.innerHTML = ""; return; }
    const clear = `<button class="link-btn" type="button" data-act="lib-filter-clear">清除</button>`;
    if (!S.libFilterDimension) {
      panel.innerHTML = `<div class="lib-filter-panel__row">${FILTER_DIMENSIONS.map(([key, label]) =>
        `<button class="lib-filter-panel__item ${S.libFilters[key] ? "is-current" : ""}" type="button" data-act="lib-filter-dim" data-dim="${key}">${label}</button>`).join("")}${clear}</div>`;
      return;
    }
    const dim = S.libFilterDimension;
    const label = FILTER_DIMENSIONS.find(([key]) => key === dim)?.[1] || "";
    panel.innerHTML = `<div class="lib-filter-panel__row"><button class="link-btn" type="button" data-act="lib-filter-back">‹ ${label}</button>${FILTER_VALUES[dim].map(([value, text, disabled]) =>
      `<button class="lib-filter-panel__item ${!disabled && S.libFilters[dim] === value ? "is-current" : ""}" type="button" ${disabled ? 'disabled aria-disabled="true"' : ""} data-act="lib-filter-value" data-dim="${dim}" data-value="${value}">${text}</button>`).join("")}${clear}</div>`;
  }
  function renderTrash() {
    const items = S.trash || [];
    const list = $("#trash-list");
    const hasItems = !S.trashLoading && !S.trashLoadFailed && items.length > 0;
    const trashBusy = Boolean(S.trashBusyAction || S.trashBusyItem);
    const restoreAllBtn = $("[data-act='trash-restore-all']");
    const purgeAllBtn = $("[data-act='trash-purge-all']");
    if (restoreAllBtn) {
      restoreAllBtn.hidden = !hasItems;
      restoreAllBtn.disabled = !hasItems || trashBusy;
      restoreAllBtn.textContent = S.trashBusyAction === "restore" ? "恢复中…" : "全部恢复";
    }
    if (purgeAllBtn) {
      purgeAllBtn.hidden = !hasItems;
      purgeAllBtn.disabled = !hasItems || trashBusy;
      purgeAllBtn.textContent = S.trashBusyAction === "purge" ? "删除中…" : "全部删除";
    }
    if (S.trashLoading) {
      list.innerHTML = '<p role="status">正在读取…</p>';
      return;
    }
    if (S.trashLoadFailed) {
      list.innerHTML = '<p role="status">读取失败</p><button class="link-btn link-btn--primary" type="button" data-act="trash-refresh">重试</button>';
      return;
    }
    list.innerHTML = items.length ? items.map((entry) => {
      const content = contentOf(entry);
      const itemBusy = S.trashBusyItem?.id === content.id ? S.trashBusyItem.action : null;
      return `<div class="trash-row" role="listitem">${coverHtml(content, true)}<span class="trash-row__title">${esc(content.title || "未命名内容")}</span><div class="trash-row__tools"><button class="link-btn" type="button" data-act="trash-restore" data-id="${esc(content.id)}" ${trashBusy ? "disabled" : ""}>${itemBusy === "restore" ? "恢复中…" : "恢复"}</button><button class="link-btn link-btn--danger" type="button" data-act="trash-purge" data-id="${esc(content.id)}" ${trashBusy ? "disabled" : ""}>${itemBusy === "purge" ? "删除中…" : "彻底删除"}</button></div></div>`;
    }).join("") : `<p style="color:var(--ink-3)">回收站为空</p>`;
  }
  async function withTrashItemBusy(id, action, operation) {
    if (S.trashBusyAction || S.trashBusyItem) return;
    const busyItem = { id, action };
    S.trashBusyItem = busyItem;
    renderTrash();
    try {
      return await operation();
    } finally {
      if (S.trashBusyItem === busyItem) S.trashBusyItem = null;
      renderTrash();
    }
  }

  /* ------------------------- 图四：AI 问答 ------------------------- */
  function renderAskSessionList() {
    $("#ask-sessions").innerHTML = S.sessions.length ? S.sessions.map((session) => {
      const current = S.sessionId === session.id;
      const busyAction = S.askSessionBusy.get(session.id);
      const title = esc(session.title || "新会话");
      return `<div class="session-row"><button class="session ${current ? "is-current" : ""}" type="button" data-session="${esc(session.id)}" title="${title}">${title}</button>
        <button class="session__del" type="button" data-act="ask-session-archive" data-session-id="${esc(session.id)}" data-tip="${busyAction ? "归档中…" : "归档会话"}" aria-label="${busyAction ? "归档中…" : "归档会话"}"${busyAction ? " disabled" : ""}><svg class="ico"><use href="#i-archive"/></svg></button></div>`;
    }).join("") : `<p style="color:var(--ink-3)">暂无会话</p>`;
  }
  function renderAsk() {
    const newButton = $('[data-act="ask-new"]');
    if (newButton) {
      if (newButton.dataset.askIdleLabel === undefined) newButton.dataset.askIdleLabel = newButton.textContent.trim();
      newButton.disabled = S.askCreating;
      updateSettingsActionLabel(newButton, S.askCreating ? "创建中…" : newButton.dataset.askIdleLabel);
    }
    const askConfigSignature = JSON.stringify([
      S.settings?.enable_ai_ask, S.settings?.ai_ask_cloud_configured,
      S.settings?.ai_ask_cloud_key_status,
    ]);
    const configChanged = askConfigSignature !== askIndexConfigSignature;
    const indexActive = ["running", "pending"].includes(S.askIndexStatus?.status);
    const statusDue = Date.now() - askIndexStatusLoadedAt >= 4000;
    if (S.route === "ask" && S.settings?.ai_ask_cloud_configured
      && !S.askIndexStatusLoading && (configChanged || indexActive || statusDue)) {
      askIndexConfigSignature = askConfigSignature;
      askIndexStatusLoadedAt = Date.now();
      S.askIndexStatusLoading = true;
      api("/ask/index/status").then((status) => {
        S.askIndexStatus = status;
        updateScopeSummary();
      }).catch(() => {}).finally(() => { S.askIndexStatusLoading = false; });
    }
    // C10/图三：只显示会话标题，去掉日期前缀与重复信息；删除键仅当前选中会话显示。
    renderAskSessionList();
    renderScopeList();
    updateScopeSummary();
    renderAskStream();
  }
  function scopeFilterMatches(content, scope) {
    const dimensions = [
      { ids: scope.domains || new Set(), values: content.domain_ids || [], empty: "other" },
      { ids: scope.tags || new Set(), values: content.tag_ids || [], empty: "other" },
      { ids: scope.purposes || new Set(), values: content.purposes || [], empty: "other" },
    ];
    return dimensions.every(({ ids, values, empty }) => !ids.size
      || (ids.has(empty) && !values.length) || values.some((id) => ids.has(id)));
  }
  function scopeEntries() {
    return S.history.filter((entry) => scopeFilterMatches(contentOf(entry), {
      domains: S.scopeDomains, tags: S.scopeTags, purposes: S.scopePurposes,
    }));
  }
  function scopeGroups(kind) {
    const groups = kind === "domain" ? S.topics
      : kind === "tag" ? S.tags : PURPOSE_OPTIONS;
    const field = kind === "domain" ? "domain_ids" : kind === "tag" ? "tag_ids" : "purposes";
    const counts = new Map(groups.map((item) => [item.id, 0]));
    let emptyCount = 0;
    S.history.forEach((entry) => {
      const values = contentOf(entry)[field] || [];
      if (!values.length) emptyCount += 1;
      values.forEach((id) => counts.set(id, (counts.get(id) || 0) + 1));
    });
    return [...groups.map((item) => ({ ...item, count: counts.get(item.id) || 0 })),
      { id: "other", name: "未分配", count: emptyCount }];
  }
  function renderScopeList() {
    const box = $("#ask-scope-list");
    const title = $("#ask-scope-title");
    if (!box || !title) return;
    if (S.route !== "ask" || S.askState === "collapsed" || box.closest("[hidden]")) {
      box.innerHTML = "";
      delete box.dataset.renderSignature;
      return;
    }
    const signature = JSON.stringify([
      S.scopeKind,
      S.historyVersion,
      (S.topics || []).map((item) => [item.id, item.name]),
      (S.tags || []).map((item) => [item.id, item.name]),
      [...S.scopeDomains].sort(), [...S.scopeTags].sort(), [...S.scopePurposes].sort(),
      [...S.scopeContents].sort(),
    ]);
    if (box.dataset.renderSignature === signature) return;
    box.dataset.renderSignature = signature;
    const filterable = ["domain", "tag", "purpose"].includes(S.scopeKind);
    const groups = filterable ? scopeGroups(S.scopeKind) : [];
    const selected = S.scopeKind === "domain" ? S.scopeDomains
      : S.scopeKind === "tag" ? S.scopeTags : S.scopePurposes;
    const entries = scopeEntries();
    const controls = filterable ? `<div class="scope-groups">${groups.map((group) => {
      const active = selected.has(group.id);
      return `<button class="scope-group ${active ? "is-current" : ""}" type="button" data-scope-group="${esc(group.id)}" aria-pressed="${active}"><span>${esc(group.name)}</span><span>${group.count}</span></button>`;
    }).join("")}</div>` : "";
    title.textContent = `${S.scopeKind === "all" ? "全部内容" : "筛选内容"} · ${entries.length} 条`;
    box.innerHTML = controls + (entries.length ? entries.map((entry) => {
      const content = contentOf(entry);
      const label = esc(content.title || "未命名内容");
      return `<label class="scope-item"><input type="checkbox" data-scope-content="${esc(content.id)}" ${S.scopeContents.has(content.id) ? "checked" : ""} /><span title="${label}">${label}</span></label>`;
    }).join("") : `<p class="scope-empty">该范围下暂无内容</p>`);
  }
  function scopePayload() {
    const contents = Array.from(S.applied.contents || []);
    const domainIds = [...(S.applied.domains || [])].filter((id) => id !== "other");
    const tagIds = [...(S.applied.tags || [])].filter((id) => id !== "other");
    const purposes = [...(S.applied.purposes || [])].filter((id) => id !== "other");
    const unassignedDomain = Boolean(S.applied.domains?.has("other"));
    const untagged = Boolean(S.applied.tags?.has("other"));
    const unassignedPurpose = Boolean(S.applied.purposes?.has("other"));
    const kind = S.applied.kind;
    return {
      kind, material_scope: "full",
      content_ids: contents,
      domain_ids: contents.length ? [] : domainIds,
      tag_ids: contents.length ? [] : tagIds,
      purposes: contents.length ? [] : purposes,
      unassigned_domain: contents.length ? false : unassignedDomain,
      untagged: contents.length ? false : untagged,
      unassigned_purpose: contents.length ? false : unassignedPurpose,
    };
  }
  function scopeDraftKind() {
    if (S.scopeSelectingContents) return S.scopeContents.size ? "selected" : null;
    if (S.scopeDomains.size || S.scopeTags.size || S.scopePurposes.size) return "filtered";
    return S.scopeKind === "all" ? "all" : null;
  }
  function updateScopeSummary() {
    $("#ask-scope-summary").textContent = `已选 ${S.scopeContents.size} 条 · 共 ${S.history.length} 条`;
    const stable = (scope) => JSON.stringify([
      [...(scope.domains || [])].sort(), [...(scope.tags || [])].sort(),
      [...(scope.purposes || [])].sort(), [...(scope.contents || [])].sort(),
    ]);
    const pending = stable({ domains: S.scopeDomains, tags: S.scopeTags,
      purposes: S.scopePurposes, contents: S.scopeContents })
      !== stable(S.applied);
    const applyButton = $('[data-act="ask-apply"]');
    if (applyButton) applyButton.disabled = !scopeDraftKind();
    applyButton?.classList.toggle("is-pending", pending);
    applyButton?.setAttribute("data-pending", String(pending));

    const detailId = S.sessionDetail?.id || S.sessionDetail?.session_id;
    const override = S.sessionId ? S.askScopeOverrides.get(S.sessionId) : null;
    const saved = detailId === S.sessionId ? S.sessionDetail?.scope : null;
    const payload = S.sessionId ? override || saved : scopePayload();
    const count = !payload ? null : !override && saved && Array.isArray(saved.content_ids)
      ? saved.content_ids.length
      : payload.kind === "selected" ? payload.content_ids.length
        : S.history.filter((entry) => scopeFilterMatches(contentOf(entry), {
          domains: new Set([...(payload.domain_ids || []), ...(payload.unassigned_domain ? ["other"] : [])]),
          tags: new Set([...(payload.tag_ids || []), ...(payload.untagged ? ["other"] : [])]),
          purposes: new Set([...(payload.purposes || []), ...(payload.unassigned_purpose ? ["other"] : [])]),
        })).length;
    const label = !payload ? "会话范围待载入"
      : payload.kind === "favorites" || payload.favorite_folder_ids?.length
        ? (payload.legacy_favorite_folder_names?.length
          ? `旧收藏夹 · ${payload.legacy_favorite_folder_names.join("、")}` : "旧收藏夹范围")
        : payload.kind === "selected" ? "已选内容"
        : payload.kind === "filtered" || payload.tag_ids?.length || payload.untagged ? "筛选范围" : "全库";
    const index = S.askIndexStatus?.status === "running" && S.askIndexStatus.total > 0
      ? ` · 补建索引 ${S.askIndexStatus.processed}/${S.askIndexStatus.total}` : "";
    $("#ask-scope-note").textContent = `当前生效 · ${label}${count === null ? "" : ` · ${count} 条`}${index}`;
  }
  /* C8：真实回答时间取自消息自身持久化的时间字段，重开同一会话值不变。 */
  function answerTime(query, detail) {
    return query?.updated_at || query?.created_at || detail?.updated_at || detail?.created_at || "";
  }
  const ASK_ACTIVE_STATUSES = new Set(["queued", "running", "cancelling"]);
  const ASK_TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled", "paused"]);
  const askQueryWatchers = new Map();
  let askQueryUpdateSeq = 0;
  function askMessagesForCurrentSession() {
    const sessionId = S.sessionId;
    const detailId = S.sessionDetail?.id || S.sessionDetail?.session_id;
    const messages = detailId === sessionId ? [...(S.sessionDetail.messages || [])] : [];
    const seen = new Set(messages.map((item) => String(item.id || item.query_id || "")));
    S.askQueries.forEach((query) => {
      if (query.session_id === sessionId && !seen.has(String(query.id || query.query_id || ""))) {
        messages.push(query);
      }
    });
    if (S.askPending && (!S.askPending.session_id || S.askPending.session_id === sessionId)) {
      messages.push(S.askPending);
    }
    return messages;
  }
  function renderAskControls() {
    const input = $("#ask-input");
    const clear = $('[data-act="ask-clear"]');
    const stop = $('[data-act="ask-stop"]');
    const resume = $('[data-act="ask-continue"], [data-act="ask-retry"]');
    const send = $('[data-act="ask-send"]');
    if (!input || !clear || !stop || !resume || !send) return;
    const messages = askMessagesForCurrentSession();
    const active = [...messages].reverse().find((item) => ASK_ACTIVE_STATUSES.has(item.status));
    const recoverable = active ? null : [...messages].reverse().find((item) => ["paused", "failed"].includes(item.status));
    const idOfQuery = (item) => String(item?.id || item?.query_id || "");
    clear.disabled = S.askSubmitting;
    send.disabled = S.askSubmitting || Boolean(active);
    send.textContent = S.askSubmitting ? "发送中…" : "发送";
    stop.hidden = !active;
    stop.disabled = Boolean(active?.status === "cancelling" || active?.cancelSubmitting);
    stop.textContent = active?.status === "cancelling" ? "正在停止…" : "停止生成";
    stop.dataset.queryId = idOfQuery(active);
    resume.hidden = !recoverable;
    resume.disabled = Boolean(recoverable?.continuing);
    resume.dataset.act = recoverable?.status === "failed" ? "ask-retry" : "ask-continue";
    resume.dataset.queryId = idOfQuery(recoverable);
    resume.textContent = recoverable?.status === "failed" ? "重试问题" : "继续生成";
    S.lastQueryId = idOfQuery(active || recoverable || messages.at(-1));
  }
  function askStatusHtml(query) {
    const labels = {
      submitting: "正在发送", queued: "排队中", running: "正在生成回答",
      cancelling: "正在停止", paused: "已暂停", failed: "回答失败",
      cancelled: "已停止", completed: "已完成",
    };
    const label = query.readError ? "状态读取失败" : (labels[query.command] || labels[query.status] || "");
    if (!label || (query.status === "completed" && !query.readError && query.result?.answer)) return "";
    const retry = query.readError && query.id
      ? `<button class="link-btn link-btn--primary" type="button" data-act="ask-query-refresh" data-query-id="${esc(query.id)}">重试读取</button>` : "";
    return `<div class="ask-query-status${query.readError ? " is-error" : ""}" role="status">${esc(label)}${retry}</div>`;
  }
  function renderAskStream() {
    const stream = $("#ask-stream");
    const detail = S.sessionDetail;
    const messages = askMessagesForCurrentSession();
    if (!messages.length) {
      // 图三/四：空会话铺一屏对话骨架。骨架没有真实回答，故不伪造时间（C8）。
      sourceRefs.set("skel", S.history.map(idOf));
      $("#ask-talk-head").textContent = "今天 · AI 产品拆解";
      stream.innerHTML = `<div class="bubble">按当前范围里的内容，帮我拆解一个 AI 产品的核心模块</div>
        <div class="answer"><div class="answer__label"><svg class="ico"><use href="#i-spark"/></svg> AI 回答</div>
          <div class="answer__body">${mdToHtml("1. 内容接入：链接与本地文件统一进入任务队列\n2. 知识库：按领域、标签与用途整理归档，并用星标标记重点\n3. AI 问答：限定范围后回答并附来源")}</div>
          <button class="answer__sources" type="button" data-act="answer-sources" data-source-key="skel">来源：所选范围 · ${S.history.length} 条内容<svg class="ico"><use href="#i-chev-right"/></svg></button></div>`;
      stream._askRenderHtml = "";
      if (stream.dataset) stream.dataset.askSessionId = String(S.sessionId || "");
      renderAskControls();
      return;
    }
    const sessionKey = String(S.sessionId || "");
    const sessionSwitched = Boolean(stream.dataset && stream.dataset.askSessionId !== sessionKey);
    const wasNearBottom = !stream.scrollHeight || (stream.scrollHeight - stream.scrollTop - stream.clientHeight < 80);
    const prevScrollTop = stream.scrollTop || 0;
    $("#ask-talk-head").textContent = detail?.title ? `今天 · ${detail.title}` : "今天 · 新会话";
    const nextHtml = messages.flatMap((source, index) => {
      const queryId = String(source.id || source.query_id || "");
      const query = { ...source, ...(S.askQueries.get(queryId) || {}) };
      const blocks = [`<div class="bubble">${esc(query.question || query.text || "")}</div>`];
      const status = askStatusHtml(query);
      const result = query.result || {};
      const answer = result.answer || query.answer_markdown || query.answer || query.response || "";
      if (!answer && query.status === "running" && query.answer_preview) {
        blocks.push(`<div class="answer"><div class="answer__label"><svg class="ico"><use href="#i-spark"/></svg> AI 回答</div>
          <div class="answer__body" style="white-space: pre-wrap">${esc(query.answer_preview)}</div></div>`);
      }
      if (answer) {
        const time = fmtDateTime(answerTime(query, detail));
        const citations = Array.isArray(result.citations) ? result.citations : [];
        const citedIds = [...new Set(citations.map((item) =>
          typeof item === "string" ? item : (item?.content_id || item?.id)).filter(Boolean))];
        const answerHtml = mdToHtml(answer).replace(
          /\[\[source:[1-9]\d*\]\](?:[ \t]*\[\[source:[1-9]\d*\]\])*/g,
          (cluster) => {
            const seen = new Set();
            return [...cluster.matchAll(/\[\[source:([1-9]\d*)\]\]/g)].map(([, number]) => {
              if (seen.has(number)) return "";
              seen.add(number);
              const id = citedIds[Number(number) - 1];
              return id ? `<sup><button class="answer__sources" type="button" data-act="source-open" data-arg="${esc(id)}" aria-label="打开来源 ${number}">${number}</button></sup>` : "";
            }).join("");
          },
        );
        const key = `q${index}`;
        if (citedIds.length) sourceRefs.set(key, citedIds);
        const sourceBtnHtml = citedIds.length
          ? `<button class="answer__sources" type="button" data-act="answer-sources" data-source-key="${key}">引用来源：${citedIds.length} 条内容<svg class="ico"><use href="#i-chev-right"/></svg></button>`
          : "";
        blocks.push(`<div class="answer"><div class="answer__label"><svg class="ico"><use href="#i-spark"/></svg> AI 回答</div>
          <div class="answer__body">${answerHtml}</div>
          ${sourceBtnHtml}
          ${time ? `<div class="answer__time">${esc(time)}</div>` : ""}</div>`);
      }
      const saved = result.saved_article;
      if (saved?.content_id) {
        const location = saved.folder_path?.join(" / ") || "知识库";
        const details = [location, ...(saved.tags || [])].join(" · ");
        blocks.push(`<div class="answer">
          <button class="answer__sources" type="button" data-act="source-open" data-arg="${esc(saved.content_id)}">${esc(saved.title)}</button>
          <div>${esc(details)}</div>
          ${saved.index_status === "indexed" ? "" : "<div>已保存，索引待更新</div>"}
        </div>`);
      }
      if (result.save_error) blocks.push(`<div class="answer">${esc(result.save_error)}</div>`);
      if (status) blocks.push(status);
      return blocks;
    }).join("");
    if (stream._askRenderHtml !== nextHtml) {
      stream.innerHTML = nextHtml;
      stream._askRenderHtml = nextHtml;
      stream.scrollTop = (sessionSwitched || wasNearBottom) ? stream.scrollHeight : prevScrollTop;
    }
    if (stream.dataset) stream.dataset.askSessionId = sessionKey;
    renderAskControls();
  }
  function updateAskQuery(query, sessionId, { keepReadError = false, requestSeq = null, render = true } = {}) {
    const id = String(query.id || query.query_id || "");
    if (!id) return null;
    const previous = S.askQueries.get(id) || {};
    if (requestSeq !== null && Number(previous._updateSeq || 0) > requestSeq) return previous;
    const updateSeq = requestSeq === null ? ++askQueryUpdateSeq : requestSeq;
    const record = { ...previous, ...query, id, session_id: query.session_id || previous.session_id || sessionId,
      _updateSeq: updateSeq };
    if (!keepReadError) record.readError = null;
    S.askQueries.set(id, record);
    if (render && S.sessionId === record.session_id) {
      const detailId = S.sessionDetail?.id || S.sessionDetail?.session_id;
      const detail = detailId === record.session_id ? S.sessionDetail : { id: record.session_id, messages: [] };
      const messages = [...(detail.messages || [])];
      const index = messages.findIndex((item) => String(item.id || item.query_id || "") === id);
      if (index < 0) messages.push(record);
      else messages[index] = { ...messages[index], ...record };
      S.sessionDetail = { ...detail, messages };
      renderAskStream();
    }
    return record;
  }
  async function watchAskQuery(queryId, sessionId) {
    if (askQueryWatchers.has(queryId)) return askQueryWatchers.get(queryId);
    const watching = (async () => {
      while (true) {
        let query;
        const requestSeq = ++askQueryUpdateSeq;
        try {
          query = await api(`/ask/queries/${encodeURIComponent(queryId)}`);
        } catch (error) {
          const current = S.askQueries.get(queryId);
          if (current) {
            current.readError = error.message;
            updateAskQuery(current, sessionId, { keepReadError: true });
          }
          return;
        }
        const record = updateAskQuery(query, sessionId, { requestSeq });
        if (!record || ASK_TERMINAL_STATUSES.has(record.status)) return;
        await new Promise((resolve) => setTimeout(resolve, 500));
      }
    })();
    askQueryWatchers.set(queryId, watching);
    try { await watching; }
    finally {
      if (askQueryWatchers.get(queryId) === watching) askQueryWatchers.delete(queryId);
    }
  }
  async function loadAskSession(sessionId) {
    if (!sessionId) return;
    const sessionLoadSeq = ++askSessionLoadSeq;
    const requestSeq = ++askQueryUpdateSeq;
    try {
      const detail = await api(`/ask/sessions/${encodeURIComponent(sessionId)}`);
      if (S.sessionId !== sessionId || sessionLoadSeq !== askSessionLoadSeq) return;
      const messages = detail.messages || detail.queries || detail.items || [];
      messages.forEach((query) => {
        const id = String(query.id || query.query_id || "");
        if (!id) return;
        updateAskQuery({ ...query, id, session_id: query.session_id || sessionId }, sessionId,
          { requestSeq, render: false });
      });
      const mergedMessages = messages.map((query) =>
        S.askQueries.get(String(query.id || query.query_id || "")) || query);
      S.sessionDetail = { ...detail, messages: mergedMessages };
      updateScopeSummary();
      S.lastQueryId = String(mergedMessages.at(-1)?.id || mergedMessages.at(-1)?.query_id || "") || null;
      renderAskStream();
      mergedMessages.filter((query) => ASK_ACTIVE_STATUSES.has(query.status)).forEach((query) => {
        void watchAskQuery(String(query.id || query.query_id), sessionId);
      });
    } catch (error) {
      if (S.sessionId === sessionId && sessionLoadSeq === askSessionLoadSeq) {
        toast(`会话读取失败：${error.message}`);
      }
    }
  }
  function requireAskCloudKey() {
    if (S.settings?.ai_ask_cloud_configured || S.askIndexStatus?.retrieval_configured) return true;
    toast("尚未配置可用的嵌入模型密钥，无法使用 AI 问答。请前往设置 → 模型。");
    return false;
  }
  async function askSend() {
    const input = $("#ask-input");
    const question = input.value.trim();
    if (!question) return toast("请输入问题");
    if (!requireAskCloudKey()) return;
    if (S.askSubmitting) return;
    if (askMessagesForCurrentSession().some((item) => ASK_ACTIVE_STATUSES.has(item.status))) {
      return toast("当前回答仍在生成中");
    }
    const sessionBeforeSend = S.sessionId;
    const isFollowup = askMessagesForCurrentSession().length > 0;
    const override = sessionBeforeSend ? S.askScopeOverrides.get(sessionBeforeSend) : null;
    const scope = sessionBeforeSend ? override : scopePayload();
    S.askPending = { id: `pending-${Date.now()}`, session_id: sessionBeforeSend,
      question, scope, status: "submitting" };
    S.askSubmitting = true;
    renderAskStream();
    try {
      const result = await post("/ask/queries", {
        question, session_id: sessionBeforeSend, ...(scope ? { confirmed_scope: scope } : {}),
      });
      const queryId = String(result.query_id || result.id || "");
      const sessionId = result.session_id || sessionBeforeSend;
      if (!queryId || !sessionId) throw new Error("服务未返回问答任务编号");
      if (override && S.askScopeOverrides.get(sessionBeforeSend) === override) {
        S.askScopeOverrides.delete(sessionBeforeSend);
      }
      const askCounters = { ask_queries_total: 1 };
      if (isFollowup) askCounters.ask_followup_queries = 1;
      if (S.applied?.contents?.size > 0) askCounters.ask_scope_items_count = 1;
      else if (S.applied?.domains?.size || S.applied?.tags?.size || S.applied?.purposes?.size) askCounters.ask_scope_filtered_count = 1;
      else askCounters.ask_scope_all_count = 1;
      trackUsage(askCounters);
      if (S.sessionId === sessionBeforeSend) S.sessionId = sessionId;
      if (input.value.trim() === question) input.value = "";
      S.askPending = null;
      updateAskQuery({ id: queryId, session_id: sessionId, question, scope,
        status: result.status || "queued" }, sessionId);
      void refresh("sessions").then(() => { if (S.route === "ask") renderAsk(); });
      if (S.sessionId === sessionId) {
        if (scope && (S.sessionDetail?.id || S.sessionDetail?.session_id) === sessionId) {
          S.sessionDetail = { ...S.sessionDetail, scope: null };
        }
        updateScopeSummary();
        void loadAskSession(sessionId);
      }
      void watchAskQuery(queryId, sessionId);
    } catch (error) {
      S.askPending = null;
      toast(`发送失败：${error.message}`);
    } finally {
      S.askSubmitting = false;
      renderAskStream();
    }
  }
  async function stopAskQuery(queryId) {
    const current = S.askQueries.get(queryId);
    if (!current || !ASK_ACTIVE_STATUSES.has(current.status) || current.cancelSubmitting) return;
    const sessionId = current.session_id;
    updateAskQuery({ id: queryId, status: "cancelling", cancelSubmitting: true }, sessionId);
    try {
      await post(`/ask/queries/${encodeURIComponent(queryId)}/cancel`, {});
      const latest = S.askQueries.get(queryId);
      const changes = { id: queryId, cancelSubmitting: false };
      if (latest && !ASK_TERMINAL_STATUSES.has(latest.status)) changes.status = "cancelling";
      updateAskQuery(changes, sessionId);
      void watchAskQuery(queryId, sessionId);
    } catch (error) {
      updateAskQuery({ id: queryId, cancelSubmitting: false }, sessionId);
      toast(`停止失败：${error.message}`);
      void watchAskQuery(queryId, sessionId);
    }
  }
  async function continueAskQuery(queryId) {
    const current = S.askQueries.get(queryId);
    if (!current || !["paused", "failed"].includes(current.status) || current.continuing) return;
    if (!requireAskCloudKey()) return;
    const previousStatus = current.status;
    const sessionId = current.session_id;
    updateAskQuery({ id: queryId, continuing: true, command: "continuing" }, sessionId);
    let accepted;
    try {
      accepted = await post(`/ask/queries/${encodeURIComponent(queryId)}/continue`, {});
    } catch (error) {
      updateAskQuery({ id: queryId, continuing: false, command: null }, sessionId);
      toast(`继续失败：${error.message}`);
      return;
    }
    const latest = S.askQueries.get(queryId);
    const changes = { id: queryId, continuing: false, command: null };
    if (latest?.status === previousStatus) changes.status = accepted.status || "queued";
    updateAskQuery(changes, sessionId);
    const requestSeq = ++askQueryUpdateSeq;
    try {
      const latest = await api(`/ask/queries/${encodeURIComponent(queryId)}`);
      updateAskQuery(latest, sessionId, { requestSeq });
    } catch (error) {
      const latest = S.askQueries.get(queryId);
      if (latest) {
        latest.readError = error.message;
        updateAskQuery(latest, sessionId, { keepReadError: true });
      }
    }
    const finalState = S.askQueries.get(queryId)?.status;
    toast(finalState === "running" ? "已开始处理" : "已重新排队");
    void watchAskQuery(queryId, sessionId);
  }

  /* ------------------------- 图五：设置（左侧分区，右侧面板） ------------------------- */
  const PLATFORM_LABELS = { bilibili: "B站", xiaohongshu: "小红书" };
  const SECTION_TITLES = { platform: "平台", model: "模型", storage: "存储", appearance: "外观", access: "访问", about: "关于" };
  function applyUiSkin(skin) {
    document.documentElement.dataset.uiSkin = ["warm-blue", "sky-magazine"].includes(skin) ? skin : "default";
  }
  function applyUiTheme(theme) {
    const prev = S.uiTheme;
    S.uiTheme = theme === "night" ? "night" : "light";
    localStorage.setItem("kb.theme", S.uiTheme);
    document.documentElement.dataset.theme = S.uiTheme;
    if (typeof window !== "undefined" && window.chrome?.webview?.postMessage) {
      try {
        window.chrome.webview.postMessage({ platform: "system", action: "set_theme", theme: S.uiTheme });
      } catch {}
    }
    if (prev !== S.uiTheme && typeof document !== "undefined") {
      if (S.route === "library") renderLibrary();
      else if (S.route === "tasks") renderJobs();
    }
  }
  const SUMMARY_PROVIDER_PRESETS = [
    { provider: "deepseek", label: "DeepSeek", url: "https://api.deepseek.com/v1" },
    { provider: "siliconflow", label: "硅基流动", url: "https://api.siliconflow.cn/v1" },
    { provider: "bailian", label: "阿里云百炼", url: "https://dashscope.aliyuncs.com/compatible-mode/v1" },
    { provider: "zhipu", label: "智谱 GLM", url: "https://open.bigmodel.cn/api/paas/v4" },
    { provider: "openai", label: "OpenAI", url: "https://api.openai.com/v1" },
    { provider: "ark", label: "火山引擎方舟", url: "https://ark.cn-beijing.volces.com/api/v3", extension: true },
    { provider: "xai", label: "xAI Grok", url: "https://api.x.ai/v1", extension: true },
  ];
  const ASR_PROVIDER_PRESETS = [
    { provider: "siliconflow", label: "硅基流动", url: "https://api.siliconflow.cn/v1/audio/transcriptions" },
    { provider: "groq", label: "Groq", url: "https://api.groq.com/openai/v1/audio/transcriptions" },
    { provider: "openai", label: "OpenAI", url: "https://api.openai.com/v1/audio/transcriptions" },
    { provider: "bailian", label: "阿里云百炼", url: "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions", extension: true },
    { provider: "zhipu", label: "智谱 GLM", url: "https://open.bigmodel.cn/api/paas/v4/audio/transcriptions", extension: true },
    { provider: "xai", label: "xAI Grok", url: "https://api.x.ai/v1/stt", extension: true },
  ];
  const RETRIEVAL_PROVIDER_PRESETS = {
    rerank: [
      { provider: "siliconflow", label: "硅基流动", url: "https://api.siliconflow.cn/v1", model: "Qwen/Qwen3-Reranker-8B" },
      { provider: "bailian", label: "阿里云百炼", url: "https://dashscope.aliyuncs.com/compatible-api/v1", model: "qwen3-rerank" },
      { provider: "zhipu", label: "智谱 GLM", url: "https://open.bigmodel.cn/api/paas/v4", model: "rerank" },
      { provider: "custom", label: "自定义", url: "", model: "" },
    ],
    embedding: [
      { provider: "siliconflow", label: "硅基流动", url: "https://api.siliconflow.cn/v1", model: "Qwen/Qwen3-Embedding-8B", dimensions: "1024" },
      { provider: "bailian", label: "阿里云百炼", url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen3.7-text-embedding" },
      { provider: "zhipu", label: "智谱 GLM", url: "https://open.bigmodel.cn/api/paas/v4", model: "embedding-3" },
      { provider: "ark", label: "火山引擎方舟", url: "https://ark.cn-beijing.volces.com/api/v3", model: "doubao-embedding-vision-250615", dimensions: "1024" },
      { provider: "openai", label: "OpenAI", url: "https://api.openai.com/v1", model: "text-embedding-3-small" },
      { provider: "custom", label: "自定义", url: "", model: "" },
    ],
  };
  const MODEL_PROVIDER_ALIASES = {
    asr: { qwen: "bailian", glm: "zhipu", grok: "xai" },
    summary: { qwen: "bailian", glm: "zhipu", grok: "xai", volcengine: "ark" },
  };
  function canonicalModelProvider(category, provider) {
    return MODEL_PROVIDER_ALIASES[category]?.[provider] || provider || "";
  }
  function normalizePresetUrl(value) {
    let url = String(value || "").trim().toLowerCase().replace(/\/+$/, "");
    for (const suffix of [
      "/chat/completions", "/responses",
      "/audio/transcriptions", "/audio/transcription",
      "/transcriptions", "/models",
    ]) {
      if (url.endsWith(suffix)) {
        url = url.slice(0, -suffix.length).replace(/\/+$/, "");
        break;
      }
    }
    return url;
  }
  function providerPresetsHtml(targetKey, presets, currentUrl, currentProvider = "") {
    const normalized = normalizePresetUrl(currentUrl);
    const hasCurrentProvider = presets.some((preset) => preset.provider === currentProvider);
    return `<div class="set-presets" data-preset-group="${esc(targetKey)}">${presets.map((preset) => {
      const active = hasCurrentProvider
        ? currentProvider === preset.provider
        : normalized && normalized === normalizePresetUrl(preset.url);
      return `<button class="set-preset${active ? " is-current" : ""}" type="button" data-act="settings-preset" data-target="${esc(targetKey)}" data-url="${esc(preset.url)}"${preset.provider ? ` data-provider="${esc(preset.provider)}"` : ""}${preset.model !== undefined ? ` data-model="${esc(preset.model)}"` : ""}${preset.dimensions !== undefined ? ` data-dimensions="${esc(preset.dimensions)}"` : ""}>${esc(preset.label)}</button>`;
    }).join("")}</div>`;
  }
  function syncPresetHighlight(pane, targetKey, value) {
    const group = $(`[data-preset-group='${targetKey}']`, pane);
    if (!group) return;
    const normalized = normalizePresetUrl(value);
    $$("[data-act='settings-preset']", group).forEach((button) => {
      button.classList.toggle("is-current", Boolean(normalized && normalized === normalizePresetUrl(button.dataset.url)));
    });
  }
  function isSummaryModelReady() {
    return Boolean(String(S.settings?.summary_model || "").trim() && S.settings?.summary_api_key_configured);
  }
  function isAsrReady() {
    return S.settings?.asr_engine === "local"
      ? Boolean(S.settings?.asr_local_configured)
      : Boolean(S.settings?.asr_cloud_configured);
  }
  function connectedPlatformNames() {
    return (S.connections || [])
      .filter((conn) => PLATFORM_LABELS[conn.platform] && conn.status === "CONNECTED")
      .map((conn) => conn.display_name || PLATFORM_LABELS[conn.platform]);
  }
  function syncSetupGuide() {
    const modelReady = isSummaryModelReady();
    $(".rail__item[data-route='settings']")?.classList.toggle("has-attention", !modelReady);
    $(".set-nav__item[data-section='model']")?.classList.toggle("has-attention", !modelReady);
    const guide = $("#setup-guide");
    if (!guide) return;
    if (modelReady || S.setupGuideDismissed) {
      guide.hidden = true;
      return;
    }
    const asrReady = isAsrReady();
    const connected = connectedPlatformNames();
    const items = [
      {
        section: "model",
        name: "大语言模型",
        state: "必需 · 未配置",
        stateClass: "is-required",
        action: "去配置",
      },
      {
        section: "model",
        modelTab: "speech",
        name: "语音模型",
        state: asrReady ? "已配置" : "未配置",
        stateClass: asrReady ? "is-ready" : "",
        action: "去配置",
      },
      {
        section: "platform",
        name: "平台账号",
        state: connected.length ? connected.join(" · ") : "未连接",
        stateClass: connected.length ? "is-ready" : "",
        action: "去连接",
      },
    ];
    guide.innerHTML = `<div class="setup-guide__head">
      <h2 class="setup-guide__title">初始化配置</h2>
      <button class="link-btn" type="button" data-act="setup-guide-dismiss">跳过</button>
    </div>
    <div class="setup-guide__grid">${items.map((item) => `<div class="setup-guide__item">
      <div class="setup-guide__meta">
        <span class="setup-guide__name">${esc(item.name)}</span>
        <span class="setup-guide__state${item.stateClass ? ` ${item.stateClass}` : ""}">${esc(item.state)}</span>
      </div>
      <button class="btn btn--mini btn--outline" type="button" data-act="setup-guide-go" data-section="${esc(item.section)}"${item.modelTab ? ` data-model-tab="${esc(item.modelTab)}"` : ""}>${esc(item.action)}</button>
    </div>`).join("")}</div>`;
    guide.hidden = false;
  }
  function setField(label, body) {
    return `<div class="set-field"><span class="set-field__label">${esc(label)}</span>${body}</div>`;
  }
  function settingInput(key, value, attrs = "") {
    const placeholder = value ? "" : ' placeholder="未填写"';
    const targetCategory = key === "summary_api_url" ? "summary"
      : key === "asr_api_url" ? "asr"
        : key === "api_url" && ["rerank", "embedding"].includes(S.modelTab) ? S.modelTab : "";
    const targetAttrs = targetCategory
      ? ` data-target-category="${targetCategory}" data-last-value="${esc(value ?? "")}"` : "";
    return `<input class="set-input"${placeholder}${attrs}${targetAttrs} data-setting-key="${esc(key)}" value="${esc(value ?? "")}" />`;
  }
  function modelPickerInput(key, value) {
    const id = key.replaceAll("_", "-");
    return `<div class="model-picker">
      ${settingInput(key, value, `id="${id}-input" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${id}-options" data-model-picker="${key}"`)}
      <div class="model-picker__options" id="${id}-options" role="listbox" hidden></div>
    </div>`;
  }
  function modelPickerOptions(input) {
    const list = $(`#${input.id.replace(/-input$/, "-options")}`);
    return list ? $$('[data-act="model-candidate"]', list) : [];
  }
  function closeModelCandidates(input) {
    if (!input) return;
    const list = $(`#${input.id.replace(/-input$/, "-options")}`);
    if (!list) return;
    list.hidden = true;
    list.replaceChildren();
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    delete input.dataset.modelActiveIndex;
  }
  function closeAllModelCandidates() {
    $$('[data-model-picker]').forEach(closeModelCandidates);
  }
  function renderModelCandidates(input, showAll = false) {
    const list = $(`#${input.id.replace(/-input$/, "-options")}`);
    if (!list) return;
    const models = {
      summary_model: S.summaryModels,
      asr_model: S.asrModels,
      retrieval_model: S.retrievalModels?.[S.modelTab] || [],
    }[input.dataset.modelPicker] || [];
    const query = showAll ? "" : input.value.trim().toLocaleLowerCase();
    const candidates = models.filter((model) => String(model).toLocaleLowerCase().includes(query));
    if (!candidates.length) return closeModelCandidates(input);
    list.innerHTML = candidates.map((model, index) => `<button class="model-picker__option" type="button" tabindex="-1" role="option" id="${list.id}-option-${index}" aria-selected="false" data-act="model-candidate" data-setting-key="${esc(input.dataset.settingKey)}" data-model-value="${esc(model)}">${esc(model)}</button>`).join("");
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    input.dataset.modelActiveIndex = "-1";
    input.removeAttribute("aria-activedescendant");
  }
  function moveModelCandidate(input, direction) {
    if (input.getAttribute("aria-expanded") !== "true") renderModelCandidates(input);
    const options = modelPickerOptions(input);
    if (!options.length) return;
    const current = Number(input.dataset.modelActiveIndex ?? -1);
    const next = current < 0 ? (direction > 0 ? 0 : options.length - 1)
      : (current + direction + options.length) % options.length;
    options.forEach((option, index) => option.setAttribute("aria-selected", String(index === next)));
    input.dataset.modelActiveIndex = String(next);
    input.setAttribute("aria-activedescendant", options[next].id);
    options[next].scrollIntoView?.({ block: "nearest" });
  }
  function selectModelCandidate(input, value) {
    if (!input) return;
    input.value = value;
    closeModelCandidates(input);
    input.focus();
  }
  function enhanceProductSelect(select) {
    if (!select || select.dataset.productSelectEnhanced) return;
    const oldWrap = select.parentElement?.classList.contains("select-wrap") ? select.parentElement : null;
    const host = oldWrap || document.createElement("span");
    if (oldWrap) {
      oldWrap.classList.remove("select-wrap");
      oldWrap.classList.add("product-select");
      $(".ico", oldWrap)?.remove();
    } else {
      host.className = "product-select";
      select.before(host);
      host.appendChild(select);
    }
    select.dataset.productSelectEnhanced = "true";
    select.classList.add("product-select__native");
    select.hidden = true;
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");

    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "input product-select__trigger";
    trigger.id = `${select.id}-trigger`;
    trigger.dataset.productSelectTrigger = "";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-controls", `${select.id}-options`);
    const fieldLabel = select.closest(".field")?.querySelector(".field__label")
      || select.closest(".set-field, .set-inline")?.querySelector(".set-field__label");
    if (fieldLabel) {
      if (!fieldLabel.id) fieldLabel.id = `${select.id}-label`;
      trigger.setAttribute("aria-labelledby", fieldLabel.id);
    } else {
      trigger.setAttribute("aria-label", select.getAttribute("aria-label") || select.id);
    }
    const selectedLabel = document.createElement("span");
    selectedLabel.className = "product-select__label";
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.classList.add("ico");
    icon.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "#i-down");
    icon.appendChild(use);
    trigger.append(selectedLabel, icon);

    const menu = document.createElement("div");
    menu.className = "model-picker__options product-select__options";
    menu.id = `${select.id}-options`;
    menu.setAttribute("role", "listbox");
    menu.setAttribute("aria-labelledby", trigger.id);
    menu.hidden = true;
    Array.from(select.options).forEach((nativeOption, index) => {
      const option = document.createElement("button");
      option.type = "button";
      option.className = "model-picker__option product-select__option";
      option.id = `${select.id}-product-option-${index}`;
      option.dataset.productSelectOption = String(index);
      option.tabIndex = -1;
      option.setAttribute("role", "option");
      option.textContent = nativeOption.textContent.trim();
      menu.appendChild(option);
    });
    host.append(trigger, menu);

    const update = () => {
      selectedLabel.textContent = select.selectedOptions[0]?.textContent.trim() || "";
      Array.from(menu.children).forEach((option, index) =>
        option.setAttribute("aria-selected", String(index === select.selectedIndex)));
    };
    select.addEventListener("change", update);
    update();
  }
  function closeProductSelect(host) {
    if (!host) return;
    const menu = $(".product-select__options", host);
    const trigger = $("[data-product-select-trigger]", host);
    if (menu) menu.hidden = true;
    trigger?.setAttribute("aria-expanded", "false");
  }
  function closeProductSelects(except = null) {
    $$(".product-select").forEach((host) => {
      if (host !== except) closeProductSelect(host);
    });
  }
  function openProductSelect(trigger, focusIndex = null) {
    const host = trigger.closest(".product-select");
    const select = $("select", host);
    const menu = $(".product-select__options", host);
    closeProductSelects(host);
    menu.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    if (focusIndex !== null) {
      const options = $$('[data-product-select-option]', menu);
      const index = Math.max(0, Math.min(focusIndex, options.length - 1));
      options[index]?.focus();
    }
    if (!select) closeProductSelect(host);
  }
  function moveProductSelectOption(host, direction) {
    const options = $$('[data-product-select-option]', host);
    if (!options.length) return;
    const current = options.indexOf(document.activeElement);
    const select = $("select", host);
    const selected = select?.selectedIndex ?? 0;
    const next = current < 0 ? selected
      : (current + direction + options.length) % options.length;
    options[next]?.focus();
  }
  function chooseProductSelectOption(option) {
    const host = option.closest(".product-select");
    const select = $("select", host);
    const trigger = $("[data-product-select-trigger]", host);
    if (!select || !trigger) return;
    select.selectedIndex = Number(option.dataset.productSelectOption);
    select.dispatchEvent(new Event("change", { bubbles: true }));
    closeProductSelect(host);
    trigger.focus();
  }
  function secretInput(key, configured, value = "") {
    const placeholder = configured ? "已保存，留空不修改" : "未填写";
    const input = `<input class="set-input" type="password" autocomplete="off" data-setting-key="${esc(key)}" value="${esc(value)}" placeholder="${placeholder}" />`;
    if (!configured) return input;
    /* R4：显式清除入口，与「留空不修改」区分；清除密钥时同步清已选模型。 */
    const provider = key === "summary_api_key" ? "summary" : "asr";
    return input + `<div class="set-field__actions">
         <button class="btn btn--mini" type="button" data-act="clear-secret" data-provider="${provider}">清除密钥与模型</button>
       </div>`;
  }
  function settingValue(key) {
    return $(`[data-setting-key='${key}']`, $("#set-pane"))?.value.trim() || "";
  }
  // 服务器凭证有效 5 分钟，本地提前 1 分钟失效以留出保存时间。
  const SUMMARY_VALIDATION_CACHE_TTL_MS = 4 * 60 * 1000;
  function summaryValidationIdentity(apiUrl, model, apiKey) {
    const settings = S.settings || {};
    const provider = canonicalModelProvider("summary", S.modelDrafts?.llm?.provider || settings.summary_provider || "openai-compatible");
    const effectiveUrl = apiUrl || settings.summary_api_url || "";
    const key = String(apiKey || "").trim();
    const savedKeyStillMatches = settings.summary_api_key_configured
      && effectiveUrl === (settings.summary_api_url || "");
    const apiKeySource = key ? "entered" : (savedKeyStillMatches ? "saved" : "none");
    return JSON.stringify({
      provider,
      apiUrl: effectiveUrl,
      apiMode: settings.summary_api_mode || "chat_completions",
      model: model || settings.summary_model || "",
      apiKeySource,
      apiKeyValue: apiKeySource === "entered" ? key : "",
    });
  }
  function cacheSummaryValidation(identity, token) {
    S.summaryValidation = token
      ? { identity, token, expiresAt: Date.now() + SUMMARY_VALIDATION_CACHE_TTL_MS }
      : null;
  }
  function cachedSummaryValidationToken(identity) {
    const cached = S.summaryValidation;
    if (!cached) return null;
    if (cached.identity !== identity || cached.expiresAt <= Date.now()) {
      S.summaryValidation = null;
      return null;
    }
    return cached.token;
  }
  function platformPane() {
    return S.connections.filter((conn) => PLATFORM_LABELS[conn.platform]).map((conn) => {
      const checking = S.connectionChecks.has(conn.platform);
      const on = conn.status === "CONNECTED";
      const isXhs = conn.platform === "xiaohongshu";
      const label = !isXhs ? on ? "已连接" : "未连接"
        : conn.status === "NOT_CONNECTED" ? "未连接"
          : conn.status === "EXPIRED" ? "登录已失效"
            : conn.status === "REAUTH_REQUIRED" ? "暂无法确认"
              : conn.status === "RISK_CONTROLLED" ? "需要验证"
                : on ? "已连接" : "未连接";
      const stateClass = on ? "is-on"
        : isXhs && ["NOT_CONNECTED", "EXPIRED"].includes(conn.status) ? "is-error"
          : isXhs && conn.status === "REAUTH_REQUIRED" ? "is-unknown" : "is-off";
      return `<div class="conn-row">
        <div class="conn-row__name">${esc(conn.display_name || PLATFORM_LABELS[conn.platform])}</div>
        <div class="conn-row__right">
          <span class="conn-row__state ${stateClass}"${checking ? ' role="status"' : ""}>${checking ? "检查中…" : label}</span>
          <button class="btn btn--mini ${on ? "btn--quiet" : "btn--primary"}" type="button" data-act="conn-toggle" data-platform="${esc(conn.platform)}" data-on="${on}" ${checking ? "disabled" : ""}>${on ? "断开" : "连接"}</button>
        </div></div>`;
    }).join("");
  }
  const MODEL_TABS = [
    { id: "speech", label: "语音模型" },
    { id: "llm", label: "大语言模型" },
    { id: "rerank", label: "重排模型" },
    { id: "embedding", label: "嵌入模型" },
  ];
  function modelDraftValue(tab, key, fallback = "") {
    const draft = S.modelDrafts?.[tab] || {};
    return Object.prototype.hasOwnProperty.call(draft, key) ? draft[key] : fallback;
  }
  function resetModelDrafts(tab = "") {
    if (tab) S.modelDrafts[tab] = {};
    else S.modelDrafts = { speech: {}, llm: {}, rerank: {}, embedding: {} };
  }
  function captureModelTabDraft() {
    if (S.settingsSection !== "model") return;
    const tab = S.modelTab;
    const panel = $(`[data-model-panel="${tab}"]`, $("#set-pane"));
    if (!panel) return;
    const values = {};
    $$('[data-setting-key]', panel).forEach((input) => {
      values[input.dataset.settingKey] = input.type === "checkbox" ? input.checked : input.value;
    });
    if (tab === "speech") {
      values.asr_engine = $("input[name='asr-engine']:checked", panel)?.value || S.settings.asr_engine || "cloud";
      values.asr_local_model = $("#asr-local-model", panel)?.value || S.settings.asr_local_model || "";
      values.asr_download_root = $("#asr-download-root", panel)?.value || S.asrLocalModels?.asr_root || "";
    } else if (["rerank", "embedding"].includes(tab)) {
      values.model = values.retrieval_model || "";
      delete values.retrieval_model;
      if (values.dimensions !== undefined) values.dimensions = String(values.dimensions);
    }
    S.modelDrafts[tab] = { ...(S.modelDrafts[tab] || {}), ...values };
  }
  function modelDraftBaseline(tab, key) {
    if (tab === "speech") {
      return ({
        asr_engine: S.settings.asr_engine || "cloud",
        provider: canonicalModelProvider("asr", S.settings.asr_provider || S.settings.asr_cloud_provider)
          || providerForUrl("asr", S.settings.asr_cloud_api_url || ""),
        asr_local_model: S.settings.asr_local_model || "",
        asr_download_root: S.asrLocalModels?.asr_root || "",
        asr_api_url: S.settings.asr_cloud_api_url || "",
        asr_api_key: "",
        asr_model: S.settings.asr_cloud_model || "",
      })[key] ?? "";
    }
    if (tab === "llm") {
      return ({
        summary_api_url: S.settings.summary_api_url || "",
        provider: canonicalModelProvider("summary", S.settings.summary_provider)
          || providerForUrl("summary", S.settings.summary_api_url || ""),
        summary_api_key: "",
        summary_model: S.settings.summary_model || "",
        summary_prompt: S.settings.summary_prompt || "",
      })[key] ?? "";
    }
    const config = S.retrievalSettings?.[tab] || {};
    if (key === "api_key") return "";
    if (key === "dimensions") return config.dimensions == null ? "" : String(config.dimensions);
    return config[key] == null ? "" : String(config[key]);
  }
  function modelFormIsDirty() {
    captureModelTabDraft();
    return Object.entries(S.modelDrafts || {}).some(([tab, draft]) =>
      Object.entries(draft || {}).some(([key, value]) => String(value ?? "") !== String(modelDraftBaseline(tab, key) ?? "")));
  }
  function providerForUrl(category, apiUrl) {
    const presets = category === "asr" ? ASR_PROVIDER_PRESETS : SUMMARY_PROVIDER_PRESETS;
    const normalized = normalizePresetUrl(apiUrl);
    const exact = presets.find((preset) => normalized && normalized === normalizePresetUrl(preset.url));
    if (exact) return exact.provider || "";
    try {
      const hostname = new URL(apiUrl).hostname.toLowerCase();
      return presets.find((preset) => new URL(preset.url).hostname.toLowerCase() === hostname)?.provider || "";
    } catch { return ""; }
  }
  function modelProvider(category, apiUrl = "") {
    if (category === "asr") {
      const configured = canonicalModelProvider("asr", S.modelDrafts?.speech?.provider || S.settings.asr_cloud_provider || S.settings.asr_provider);
      return ASR_PROVIDER_PRESETS.some((preset) => preset.provider === configured)
        ? configured : providerForUrl("asr", apiUrl || S.settings.asr_cloud_api_url || "");
    }
    if (category === "summary") {
      const configured = canonicalModelProvider("summary", S.modelDrafts?.llm?.provider || S.settings.summary_provider);
      return SUMMARY_PROVIDER_PRESETS.some((preset) => preset.provider === configured)
        ? configured : providerForUrl("summary", apiUrl || S.settings.summary_api_url || "");
    }
    const config = S.retrievalSettings?.[category] || {};
    return S.modelDrafts?.[category]?.provider || config.provider
      || providerForUrl("summary", apiUrl || config.api_url || "");
  }
  function modelExtensionProvider(category, apiUrl = "") {
    const provider = modelProvider(category, apiUrl);
    const presets = category === "asr" ? ASR_PROVIDER_PRESETS : SUMMARY_PROVIDER_PRESETS;
    return presets.some((preset) => preset.provider === provider && preset.extension) ? provider : "";
  }
  function requireModelApiKey(category, apiUrl, apiKey, keyInput, provider = "") {
    const savedUrl = category === "asr" ? S.settings.asr_cloud_api_url || "" : S.settings.summary_api_url || "";
    const savedProvider = category === "asr"
      ? canonicalModelProvider("asr", S.settings.asr_provider || S.settings.asr_cloud_provider)
        || providerForUrl("asr", savedUrl)
      : canonicalModelProvider("summary", S.settings.summary_provider) || providerForUrl("summary", savedUrl);
    const keyConfigured = category === "asr"
      ? Boolean(S.settings.asr_api_key_configured ?? S.settings.asr_cloud_api_key_configured ?? S.settings.asr_cloud_configured)
      : Boolean(S.settings.summary_api_key_configured);
    const effectiveUrl = apiUrl || savedUrl;
    const providerChanged = Boolean(provider && savedProvider && provider !== savedProvider);
    if ((effectiveUrl !== savedUrl || providerChanged) && !apiKey) {
      keyInput?.focus();
      toast("更改服务商或接口地址后，请填写新密钥");
      return false;
    }
    if (!apiKey && !keyConfigured) {
      keyInput?.focus();
      toast("请先填写密钥");
      return false;
    }
    return true;
  }
  function retrievalConfig(category) {
    return S.retrievalSettings?.[category] || {};
  }
  function retrievalHasKey(config) {
    return Boolean(config.has_api_key);
  }
  function requireRetrievalApiKey(category, draft) {
    const saved = retrievalConfig(category);
    const keyInput = $(`[data-setting-key='api_key']`, $(`[data-model-panel="${category}"]`, $("#set-pane")));
    if (((draft.api_url || "") !== (saved.api_url || "") || (draft.provider || "") !== (saved.provider || "")) && !draft.api_key) {
      keyInput?.focus();
      toast("更改服务商或接口地址后，请填写新密钥");
      return false;
    }
    if (!draft.api_key && !retrievalHasKey(saved)) {
      keyInput?.focus();
      toast("请先填写密钥");
      return false;
    }
    return true;
  }
  function retrievalProvider(category, provider) {
    return RETRIEVAL_PROVIDER_PRESETS[category]?.find((item) => item.provider === provider);
  }
  function retrievalStatus(config) {
    return config.configured || (config.model && config.api_url && retrievalHasKey(config));
  }
  function retrievalRebuildState() {
    return S.retrievalSettings?.rebuild || {};
  }
  function retrievalTargetLabel(target) {
    if (!target) return "—";
    if (typeof target === "string") return target;
    return [target.provider, target.api_url, target.model, target.profile_id, target.id].filter(Boolean).join(" · ");
  }
  async function loadRetrievalSettings({ quiet = false } = {}) {
    if (S.retrievalSettingsLoading) return;
    S.retrievalSettingsLoading = true;
    try {
      S.retrievalSettings = await api("/settings/retrieval");
      S.retrievalSettingsError = null;
    } catch (error) {
      S.retrievalSettingsError = error.message;
      if (!quiet) toast(error.message);
    } finally {
      S.retrievalSettingsLoading = false;
      if (S.route === "settings" && S.settingsSection === "model") renderSettingsPane(false);
    }
  }
  function retrievalDraft(category) {
    captureModelTabDraft();
    const current = S.modelDrafts[category] || {};
    const saved = retrievalConfig(category);
    return {
      provider: current.provider || saved.provider || RETRIEVAL_PROVIDER_PRESETS[category][0].provider,
      api_url: current.api_url ?? saved.api_url ?? "",
      api_key: current.api_key || "",
      model: current.model ?? saved.model ?? "",
      dimensions: current.dimensions ?? (saved.dimensions == null ? "" : String(saved.dimensions)),
    };
  }
  function retrievalRequestBody(draft, includeModel = true) {
    const body = { provider: draft.provider, api_url: draft.api_url, api_key: draft.api_key || "" };
    if (includeModel) body.model = draft.model;
    if (includeModel && draft.dimensions) body.dimensions = Number(draft.dimensions);
    return body;
  }
  async function saveRetrievalCategory(category) {
    const draft = retrievalDraft(category);
    if (!draft.provider || !draft.api_url || !draft.model) return toast("请填写服务商、接口地址和模型");
    if (category === "embedding" && draft.dimensions && (!Number.isInteger(Number(draft.dimensions)) || Number(draft.dimensions) < 1)) {
      return toast("请填写有效维度");
    }
    if (!requireRetrievalApiKey(category, draft)) return;
    try {
      if (category === "embedding") {
        const test = S.retrievalTests.embedding;
        const testedDimensions = Number(test?.dimensions ?? test?.result?.dimensions);
        if (test?.ok === false || !Number.isInteger(testedDimensions) || testedDimensions < 1) {
          return toast("请先成功测试嵌入模型");
        }
        draft.dimensions = String(testedDimensions);
      }
      await api(`/settings/retrieval/${category}`, {
        method: "PUT", body: retrievalRequestBody(draft),
      });
      resetModelDrafts(category);
      S.retrievalSettings = await api("/settings/retrieval");
      S.retrievalSettingsError = null;
      if (S.route === "settings" && S.settingsSection === "model") renderSettingsPane(false);
      toast("设置已保存");
    } catch (error) { toast(error.message); }
  }
  function retrievalRebuildConfirmation() {
    const rebuild = retrievalRebuildState();
    if (!["awaiting_confirmation", "failed"].includes(rebuild.state)) return;
    const active = retrievalTargetLabel(rebuild.active);
    const pending = retrievalTargetLabel(rebuild.pending);
    requestConfirmation(
      `确认将嵌入模型从 ${active} 切换到 ${pending}？确认后会向待切换服务发送全库归档文本切片，可能产生费用。重建开始后暂停 AI 问答，新索引就绪后恢复。`,
      "确认并开始重建",
      async () => {
        try {
          const revision = rebuild.pending?.revision ?? rebuild.revision;
          if (revision == null) return toast("无法确认，缺少重建版本");
          await post("/settings/retrieval/embedding/rebuild/confirm", { revision });
          toast("已确认重建");
          void watchRetrievalRebuild(revision);
        } catch (error) { toast(error.message); }
      },
    );
  }
  async function watchRetrievalRebuild(revision) {
    while (true) {
      const settings = await api("/settings/retrieval").catch(() => null);
      if (settings) {
        const rebuild = settings.rebuild;
        if (rebuild?.revision !== revision) return;
        const stateChanged = retrievalRebuildState().state !== rebuild.state;
        S.retrievalSettings = settings;
        S.retrievalSettingsError = null;
        if (stateChanged && S.route === "settings" && S.settingsSection === "model" && S.modelTab === "embedding") {
          renderSettingsPane();
        }
        if (rebuild.state === "complete") {
          await refresh("settings", { quiet: true });
          toast("索引重建成功，AI 问答已恢复");
          return;
        }
        if (!["building", "verifying", "awaiting_confirmation"].includes(rebuild.state)) return;
      }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  }
  function asrPane() {
    const engine = modelDraftValue("speech", "asr_engine", S.settings.asr_engine || "cloud");
    const models = (S.asrLocalModels?.models || []).filter((item) => item.installed !== false);
    const current = modelDraftValue("speech", "asr_local_model", S.settings.asr_local_model || "");
    const apiUrl = modelDraftValue("speech", "asr_api_url", S.settings.asr_cloud_api_url || "");
    const apiKey = modelDraftValue("speech", "asr_api_key", "");
    const apiModel = modelDraftValue("speech", "asr_model", S.settings.asr_cloud_model || "");
    const downloadRoot = modelDraftValue("speech", "asr_download_root", S.asrLocalModels?.asr_root || "");
    const keyConfigured = Boolean(S.settings.asr_api_key_configured ?? S.settings.asr_cloud_api_key_configured ?? S.settings.asr_cloud_configured);
    const provider = modelProvider("asr", apiUrl);
    const asrResult = S.asrTestResult;
    const asrResultText = asrResult?.result == null ? asrResult?.message || ""
      : typeof asrResult.result === "string" ? asrResult.result : JSON.stringify(asrResult.result);
    const downloadOptions = (S.asrLocalModels?.models || []).map((model) =>
      `<option value="${esc(model.id)}"${model.id === current ? " selected" : ""}>${esc(model.label)} · ${esc(model.size)}</option>`).join("");
    const installing = Boolean(S.asrSetupProgress);
    const download = downloadOptions ? `
      ${setField("保存位置", `<input class="set-input" id="asr-download-root" value="${esc(downloadRoot)}" ${installing ? "disabled" : ""} />
          <div class="set-field__actions"><button class="btn btn--mini" type="button" data-act="asr-root-save" ${installing ? "disabled" : ""}>更换保存位置</button></div>`)}
      ${setField("下载模型", `<select class="set-input" id="asr-download-model" ${installing ? "disabled" : ""}>${downloadOptions}</select>
        <div class="set-field__actions"><button class="btn btn--mini" type="button" data-act="asr-download" ${installing ? "disabled" : ""}>下载并启用</button></div>
        <div id="asr-setup-progress" role="status">${esc(S.asrSetupProgress || "")}</div>`)}
    ` : "";
    const modelBody = S.asrLocalModelsError
      ? `<div class="set-value set-value--error">加载失败：${esc(S.asrLocalModelsError)}</div>
           <div class="set-field__actions"><button class="btn btn--mini" type="button" data-act="asr-retry">重试</button></div>`
      : S.asrLocalModelsLoading || S.asrLocalModels === null
        ? `<div class="set-value" role="status">加载中…</div>`
        : models.length
      ? `<select class="set-input" id="asr-local-model">${models.map((item) =>
          `<option value="${esc(item.id)}"${item.id === current ? " selected" : ""}>${esc(item.label || item.id)}</option>`).join("")}</select>`
      : `<div class="set-value">未安装</div>`;
    return `<div class="set-inline"><span class="set-field__label">转写方式</span>
        <div class="set-choice">
          <label class="radio"><input type="radio" name="asr-engine" value="local"${engine === "local" ? " checked" : ""} /><span>本地</span></label>
          <label class="radio"><input type="radio" name="asr-engine" value="cloud"${engine === "cloud" ? " checked" : ""} /><span>云端</span></label>
        </div></div>
      <div class="set-branch" data-branch="local"${engine === "local" ? "" : " hidden"}>
        ${setField("模型", modelBody + (models.length ? `
          <div class="set-field__actions"><button class="link-btn link-btn--danger" type="button" data-act="asr-remove" ${installing || S.asrRemoving ? "disabled" : ""}>${S.asrRemoving ? "移除中…" : "移除模型"}</button></div>` : ""))}
        ${setField("状态", `<div class="set-value">${S.settings.asr_local_configured ? "已就绪" : "未就绪"}</div>`)}
        ${download}
      </div>
      <div class="set-branch" data-branch="cloud"${engine === "cloud" ? "" : " hidden"}>
        ${setField("状态", `<div class="set-value">${S.settings.asr_cloud_configured ? "已配置" : "未配置"}</div>`)}
        ${setField("接口地址", providerPresetsHtml("asr_api_url", ASR_PROVIDER_PRESETS, apiUrl, provider)
          + settingInput("asr_api_url", apiUrl))}
        ${setField("密钥", secretInput("asr_api_key", keyConfigured, apiKey))}
        ${setField("模型", modelPickerInput("asr_model", apiModel)
          + `<div class="set-field__actions">
               <button class="btn btn--mini" type="button" data-act="asr-models">发现模型</button>
               <button class="btn btn--mini" type="button" data-act="asr-test">测试连接</button>
             </div>`)}
        ${asrResult ? setField("测试结果", `<div class="set-value${asrResult.ok === false ? " set-value--error" : ""}">${esc(asrResultText)}</div>`) : ""}
      </div>`;
  }
  function llmPane() {
    const apiUrl = modelDraftValue("llm", "summary_api_url", S.settings.summary_api_url || "");
    const apiKey = modelDraftValue("llm", "summary_api_key", "");
    const model = modelDraftValue("llm", "summary_model", S.settings.summary_model || "");
    const prompt = modelDraftValue("llm", "summary_prompt", S.settings.summary_prompt || "");
    const provider = modelProvider("summary", apiUrl);
    return setField("状态", `<div class="set-value">${isSummaryModelReady() ? "已配置" : "未配置"}</div>`)
      + setField("接口地址", providerPresetsHtml("summary_api_url", SUMMARY_PROVIDER_PRESETS, apiUrl, provider)
        + settingInput("summary_api_url", apiUrl))
      + setField("密钥", secretInput("summary_api_key", S.settings.summary_api_key_configured, apiKey))
      + setField("模型", modelPickerInput("summary_model", model)
        + `<div class="set-field__actions">
             <button class="btn btn--mini" type="button" data-act="summary-models">发现模型</button>
             <button class="btn btn--mini" type="button" data-act="summary-test">测试连接</button>
           </div>`)
      + (S.settings.summary_prompt_editable === false ? "" : setField("总结 Prompt",
        `<textarea class="set-input" rows="10" data-setting-key="summary_prompt" placeholder="未填写">${esc(prompt)}</textarea>`));
  }
  function retrievalPane(category) {
    const saved = retrievalConfig(category);
    const provider = modelDraftValue(category, "provider", saved.provider || RETRIEVAL_PROVIDER_PRESETS[category][0].provider);
    const preset = retrievalProvider(category, provider);
    const apiUrl = modelDraftValue(category, "api_url", saved.api_url || preset?.url || "");
    const apiKey = modelDraftValue(category, "api_key", "");
    const model = modelDraftValue(category, "model", saved.model || preset?.model || "");
    const dimensions = modelDraftValue(category, "dimensions", saved.dimensions == null ? preset?.dimensions || "" : String(saved.dimensions));
    const configured = retrievalStatus(saved);
    const rebuild = retrievalRebuildState();
    const rebuildLabels = {
      awaiting_confirmation: "待确认", building: "构建中", verifying: "校验中",
      ready: "已就绪", complete: "重建成功", failed: "失败", cancelled: "已取消",
    };
    const loadStatus = S.retrievalSettingsError
      ? `<div class="set-value set-value--error">${esc(S.retrievalSettingsError)}</div><div class="set-field__actions"><button class="btn btn--mini" type="button" data-act="retrieval-retry">重试</button></div>`
      : S.retrievalSettingsLoading || !S.retrievalSettings ? `<div class="set-value" role="status">加载中…</div>` : "";
    const dimensionsField = category === "embedding"
      ? setField("维度", `<input class="set-input" type="number" min="1" step="1" data-setting-key="dimensions" value="${esc(dimensions)}" placeholder="自动" />`) : "";
    const rebuildState = category === "embedding" && rebuild.state
      ? ` · ${esc(rebuildLabels[rebuild.state] || rebuild.state)}` : "";
    const confirmRebuild = category === "embedding" && ["awaiting_confirmation", "failed"].includes(rebuild.state)
      ? `<div class="set-field__actions"><button class="btn btn--mini" type="button" data-act="retrieval-rebuild-confirm">${rebuild.state === "failed" ? "重试重建" : "确认并开始重建"}</button></div>` : "";
    return loadStatus
      + setField("状态", `<div class="set-value">${configured ? "已配置" : "未配置"}${rebuildState}</div>`)
      + setField("服务商", providerPresetsHtml("api_url", RETRIEVAL_PROVIDER_PRESETS[category], apiUrl, provider))
      + setField("接口地址", settingInput("api_url", apiUrl))
      + setField("密钥", `<input class="set-input" type="password" autocomplete="off" data-setting-key="api_key" value="${esc(apiKey)}" placeholder="${retrievalHasKey(saved) ? "已保存，留空不修改" : "未填写"}" />`)
      + setField("模型", modelPickerInput("retrieval_model", model)
        + `<div class="set-field__actions"><button class="btn btn--mini" type="button" data-act="retrieval-models" data-category="${category}">发现模型</button><button class="btn btn--mini" type="button" data-act="retrieval-test" data-category="${category}">测试连接</button></div>`)
      + dimensionsField
      + (category === "rerank" ? setField("请求数据", `<div class="set-value">问答时，当前问题与候选资料片段会发送至所选服务地址</div>`) : "")
      + (S.retrievalTests[category]?.message ? setField("测试结果", `<div class="set-value">${esc(S.retrievalTests[category].message)}</div>`) : "")
      + (rebuild.active || rebuild.pending || S.retrievalSettings?.active_profile_id ? setField("索引", `<div class="set-value">当前：${esc(retrievalTargetLabel(rebuild.active || S.retrievalSettings?.active_profile_id))}<br />待切换：${esc(retrievalTargetLabel(rebuild.pending))}</div>`) : "")
      + confirmRebuild;
  }
  function modelPane() {
    const tab = MODEL_TABS.some((item) => item.id === S.modelTab) ? S.modelTab : "speech";
    const panel = tab === "speech" ? asrPane()
      : tab === "llm" ? llmPane()
        : retrievalPane(tab);
    const tabs = MODEL_TABS.map((item) => `<button class="model-tabs__item${item.id === tab ? " is-current" : ""}" type="button" role="tab" aria-selected="${item.id === tab}" data-model-tab="${item.id}">${item.label}</button>`).join("");
    return `<div class="model-tabs" role="tablist" aria-label="模型">${tabs}</div><section class="model-panel" data-model-panel="${tab}" role="tabpanel">${panel}</section>`;
  }
  function storagePane() {
    return setField("归档目录", settingInput("archive_root", S.settings.archive_root))
      + setField("已归档会话", '<div class="set-field__actions"><button class="btn btn--outline btn--mini" type="button" data-act="ask-archive-open">管理</button></div>');
  }
  function appearancePane() {
    const current = ["warm-blue", "sky-magazine"].includes(S.uiSkin) ? S.uiSkin : "default";
    const theme = S.uiTheme === "night" ? "night" : "light";
    return setField("色彩模式", `<div class="set-field__actions">
      <button class="btn btn--mini${theme === "light" ? " is-current" : ""}" type="button" data-act="ui-theme-set" data-theme="light" aria-pressed="${theme === "light"}">浅色</button>
      <button class="btn btn--mini${theme === "night" ? " is-current" : ""}" type="button" data-act="ui-theme-set" data-theme="night" aria-pressed="${theme === "night"}">深色</button>
    </div>`)
      + setField("配色", `<div class="set-field__actions">
      <button class="btn btn--mini${current === "default" ? " is-current" : ""}" type="button" data-act="ui-skin-set" data-skin="default">默认</button>
      <button class="btn btn--mini${current === "warm-blue" ? " is-current" : ""}" type="button" data-act="ui-skin-set" data-skin="warm-blue">晴空米白</button>
      <button class="btn btn--mini${current === "sky-magazine" ? " is-current" : ""}" type="button" data-act="ui-skin-set" data-skin="sky-magazine">晴空杂志</button>
    </div>`)
      + setField("视图切换", `<div class="set-field__actions">${[
        ["classic", "经典"], ["masonry", "瀑布流"], ["justified", "等高自适应"],
      ].map(([layout, label]) => `<button class="btn btn--mini${S.libCoverLayout === layout ? " is-current" : ""}" type="button" data-act="lib-cover-layout-set" data-layout="${layout}" aria-pressed="${S.libCoverLayout === layout}">${label}</button>`).join("")}</div>`);
  }

  function renderArchivedSessionsList(sessions) {
    const list = $("#ask-archive-list");
    const deleteAllBtn = $("#ask-archive-delete-all");
    if (deleteAllBtn) {
      deleteAllBtn.hidden = !sessions.length;
      deleteAllBtn.disabled = Boolean(S.askArchiveDeletingAll);
      deleteAllBtn.textContent = S.askArchiveDeletingAll ? "删除中…" : "全部删除";
    }
    list.innerHTML = sessions.length ? sessions.map((session) => {
      const busyAction = S.askSessionBusy.get(session.id);
      const disabled = Boolean(busyAction || S.askArchiveDeletingAll);
      return `<div class="ask-archive-row">
        <div><strong>${esc(session.title)}</strong><div>${esc(fmtDateTime(session.archived_at))}</div></div>
        <div class="ask-archive-row__actions">
          <button class="btn btn--mini" type="button" data-act="ask-archive-restore" data-session-id="${esc(session.id)}"${disabled ? " disabled" : ""}>${busyAction === "restore" ? "恢复中…" : "取消归档"}</button>
          <button class="link-btn link-btn--danger" type="button" data-act="ask-archive-delete" data-session-id="${esc(session.id)}"${disabled ? " disabled" : ""}>${busyAction === "delete" ? "删除中…" : "删除"}</button>
        </div>
      </div>`;
    }).join("") : "暂无归档会话";
  }
  async function renderArchivedSessions() {
    const list = $("#ask-archive-list");
    list.textContent = "正在加载…";
    try {
      const sessions = await api("/ask/sessions?archived=true");
      S.askArchivedSessions = sessions;
      renderArchivedSessionsList(sessions);
    } catch (error) {
      list.textContent = error.message;
    }
  }
  async function withAskSessionBusy(sessionId, action, operation) {
    if (S.askSessionBusy.has(sessionId)) return;
    S.askSessionBusy.set(sessionId, action);
    if (S.route === "ask") renderAskSessionList();
    if (!$("#ask-archive-dialog").hidden) renderArchivedSessionsList(S.askArchivedSessions);
    try {
      return await operation();
    } finally {
      S.askSessionBusy.delete(sessionId);
      if (S.route === "ask") renderAskSessionList();
      if (!$("#ask-archive-dialog").hidden) renderArchivedSessionsList(S.askArchivedSessions);
    }
  }
  function environmentCheckPane() {
    const report = S.environmentCheck;
    const statusLabel = { ok: "正常", warning: "待处理", error: "异常" };
    const checkLabel = { ok: "正常", warning: "待处理", error: "异常" };
    const checks = report?.checks || [];
    return `<section class="environment-check" aria-live="polite">
      ${S.environmentChecking ? `<div class="environment-check__progress">检查中…</div>` : ""}
      ${S.environmentCheckError ? `<div class="environment-check__error">环境自检失败：${esc(S.environmentCheckError)}</div>` : ""}
      ${report ? `<h3 class="environment-check__title">${esc(statusLabel[report.status] || report.status)}</h3>
        <ul class="environment-check__list">${checks.map((check) => `<li class="environment-check__item is-${esc(check.status)}">
          <strong>${esc(check.label)}</strong><span>${esc(check.message)}</span>
          ${check.action ? `<span class="environment-check__action">${esc(check.action)}</span>` : ""}
          ${check.blocking ? `<span class="environment-check__blocking">阻断</span>` : ""}
        </li>`).join("")}</ul>` : ""}
    </section>`;
  }
  /* 11-25 R15：远程访问令牌。只在本机打开时显示（接口只接受本机请求）。 */
  function accessPane() {
    const info = S.accessInfo;
    if (!info) return "";
    const token = S.accessToken ? `<code class="set-input">${esc(S.accessToken)}</code>` : "<span>••••••••</span>";
    const hosts = info.addresses || [];
    const host = hosts.includes(S.accessHost) ? S.accessHost : hosts[0];
    const hostButtons = hosts.map((item) =>
      `<button class="btn btn--mini${item === host ? " is-current" : ""}" type="button" data-act="access-host" data-host="${esc(item)}">${esc(`http://${item}:${info.port}`)}</button>`).join(" ");
    const qr = host
      ? `<img width="180" height="180" alt="" src="${API}/access/qrcode?host=${encodeURIComponent(host)}&v=${S.accessTokenVersion}" />`
      : "";
    return setField("访问令牌", `${token}
        <div class="set-field__actions">
          <button class="btn btn--mini" type="button" data-act="access-token-reveal">显示</button>
          <button class="btn btn--mini" type="button" data-act="access-token-reset">重置</button>
        </div>`)
      + (hosts.length ? setField("手机连接", `<div class="set-field__actions">${hostButtons}</div>${qr}`) : "");
  }
  async function loadAccessInfo() {
    try { S.accessInfo = await api("/access/info"); }
    catch (_) { S.accessInfo = null; /* 远程打开或未启用访问控制时不显示该分区 */ }
    const nav = $(".set-nav__item[data-section='access']");
    if (nav) nav.hidden = !S.accessInfo;
  }
  function aboutPane() {
    const version = S.appMeta?.version ? `v${S.appMeta.version}` : "—";
    const platform = /Windows/i.test(navigator.userAgent || "") ? "Windows" : "";
    const metaText = platform ? `${version} · ${platform}` : version;
    return `<div class="about-pane">
      <div class="about-brand">
        <div class="about-brand__head">
          <img class="about-brand__icon" src="/ui/product-icon.png" alt="不吃灰收藏" width="38" height="38" />
          <h3 class="about-brand__title">不吃灰收藏</h3>
        </div>
        <p class="about-brand__slogan">你的跨平台收藏补完计划</p>
      </div>
      <div class="about-footer">
        <div class="about-footer__info">
          <div class="about-footer__label">版本与更新</div>
          <div class="about-footer__meta">${esc(metaText)}</div>
        </div>
        <div class="about-footer__actions">
          <button class="btn btn--mini" type="button" data-act="export-diagnostics">导出诊断包</button>
        </div>
      </div>
    </div>`;
  }
  const SETTINGS_PANES = {
    platform: platformPane, model: modelPane, storage: storagePane, appearance: appearancePane, access: accessPane, about: aboutPane,
  };
  function currentSettingsFormSnapshot() {
    const pane = $("#set-pane");
    const values = {};
    if (!pane) return values;
    $$('[data-setting-key]', pane).forEach((input) => {
      const key = `setting:${input.dataset.settingKey}`;
      values[key] = input.type === "checkbox" ? input.checked : input.value;
    });
    if (S.settingsSection === "model" && S.modelTab === "speech") {
      values["asr:engine"] = $("input[name='asr-engine']:checked", pane)?.value || S.settings.asr_engine || "cloud";
      values["asr:model"] = $("#asr-local-model", pane)?.value || S.settings.asr_local_model || "";
      values["asr:download-root"] = $("#asr-download-root", pane)?.value || S.asrLocalModels?.asr_root || "";
    }
    return Object.fromEntries(Object.entries(values).sort(([left], [right]) => left.localeCompare(right)));
  }
  function settingsFormIsDirty() {
    if (S.settingsSection === "model") return modelFormIsDirty();
    if (S.settingsSection !== "storage" || !S.settingsFormSnapshot) return false;
    return JSON.stringify(currentSettingsFormSnapshot()) !== JSON.stringify(S.settingsFormSnapshot);
  }
  function acceptSettingsSnapshotValue(key, value) {
    if (!S.settingsFormSnapshot) return;
    S.settingsFormSnapshot[key] = value;
  }
  function renderSettingsPane(captureModelDraft = true) {
    const pane = $("#set-pane");
    if (!pane) return;
    if (captureModelDraft && S.settingsSection === "model") captureModelTabDraft();
    if (S.settingsSection === "asr") {
      S.settingsSection = "model";
      S.modelTab = "speech";
    }
    if (!MODEL_TABS.some((item) => item.id === S.modelTab)) S.modelTab = "speech";
    $$(".set-nav__item").forEach((item) =>
      item.classList.toggle("is-current", item.dataset.section === S.settingsSection));
    const build = SETTINGS_PANES[S.settingsSection];
    const selfCheck = S.settingsSection === "platform"
      ? `<button class="btn btn--mini" type="button" data-act="export-diagnostics">导出诊断包</button>
         <button class="btn btn--mini" type="button" data-act="conn-check-all">检查连接</button>
         <button class="btn btn--mini" type="button" data-act="conn-check"${S.environmentChecking ? " disabled" : ""}>${S.environmentChecking ? "检查中…" : "环境自检"}</button>` : "";
    const saveLabel = S.settingsSection === "model"
      ? ({ speech: "保存语音模型", llm: "保存大语言模型", rerank: "保存重排模型", embedding: "保存嵌入模型" }[S.modelTab] || "保存")
      : "保存更改";
    const save = ["platform", "access", "appearance", "about"].includes(S.settingsSection)
      ? "" : `<button class="btn btn--primary" type="button" data-act="settings-save">${saveLabel}</button>`;
    const guideBack = S.setupGuideOrigin && isSummaryModelReady() && ["model", "platform"].includes(S.settingsSection)
      ? `<button class="btn btn--outline" type="button" data-act="settings-back">返回内容接入</button>` : "";
    const toolsHtml = (selfCheck || save || guideBack)
      ? `<div class="set-pane__tools">${selfCheck}${save}${guideBack}</div>` : "";
    pane.innerHTML = `<h2 class="set-pane__title">${esc(SECTION_TITLES[S.settingsSection] || "")}</h2>
      <div class="set-pane__divider"></div>${build ? build() : ""}${toolsHtml}
      ${S.settingsSection === "platform" ? environmentCheckPane() : ""}`;
    S.settingsFormSnapshot = currentSettingsFormSnapshot();
    syncSettingsActionState(pane);
    syncSetupGuide();
    enhanceProductSelect($("#asr-local-model", pane));
    if (S.settingsSection === "model" && S.modelTab === "speech" && S.asrLocalModels === null && !S.asrLocalModelsLoading && !S.asrLocalModelsError) {
      void loadAsrLocalModels({ localBranchOnly: true });
    }
    if (S.settingsSection === "model" && S.retrievalSettings === null && !S.retrievalSettingsLoading && !S.retrievalSettingsError) {
      void loadRetrievalSettings({ quiet: true });
    }
  }
  async function installAsrModel() {
    if (S.asrSetupProgress) return;
    const modelId = $("#asr-download-model").value;
    const path = $("#asr-download-root").value.trim();
    if (!path) return toast("请输入保存位置");
    const setProgress = (message) => {
      S.asrSetupProgress = message;
      const status = $("#asr-setup-progress");
      if (status) status.textContent = message;
    };
    const pause = () => new Promise((resolve) => setTimeout(resolve, 1500));
    const modelEndpoint = `/asr/local-models/${encodeURIComponent(modelId)}`;
    setProgress("正在准备…");
    renderSettingsPane();
    try {
      if (path !== S.asrLocalModels.asr_root) {
        await api("/asr/root", { method: "PUT", body: { path } });
      }
      let catalog = await api("/asr/local-models");
      if (!catalog.runtime_available) {
        await post("/asr/local-runtime/install", {});
        do {
          await pause();
          catalog = await api("/asr/local-models");
          setProgress(`本地 ASR 组件 ${catalog.runtime_install_progress}%`);
        } while (catalog.runtime_installing);
        if (!catalog.runtime_available) throw new Error(catalog.runtime_install_error || catalog.runtime_install_message);
      }
      let model = await post(`${modelEndpoint}/download`, {});
      while (model.status === "downloading") {
        setProgress(`模型下载 ${model.progress}%`);
        await pause();
        catalog = await api("/asr/local-models");
        model = catalog.models.find((item) => item.id === modelId);
      }
      if (!model.model_ready) throw new Error(model.error || model.progress_message || "模型下载未完成");
      setProgress("正在自检…");
      await post(`${modelEndpoint}/self-test`, {});
      await api("/settings", { method: "PUT", body: { asr_engine: "local", asr_local_model: modelId } });
      await refresh("settings");
      toast("本地 ASR 模型已启用");
    } catch (error) {
      toast(error.message);
    } finally {
      S.asrSetupProgress = "";
      await loadAsrLocalModels();
    }
  }
  async function loadAsrLocalModels({ localBranchOnly = false } = {}) {
    S.asrLocalModelsLoading = true;
    if (!localBranchOnly) renderSettingsPane();
    try { S.asrLocalModels = await api("/asr/local-models"); }
    catch (error) { S.asrLocalModelsError = error.message; }
    finally {
      S.asrLocalModelsLoading = false;
      if (S.route === "settings" && S.settingsSection === "model" && S.modelTab === "speech") {
        if (localBranchOnly) {
          const pane = $("#set-pane");
          const local = $('[data-branch="local"]', pane);
          const template = document.createElement("template");
          template.innerHTML = asrPane();
          const updated = template.content.querySelector('[data-branch="local"]');
          updated.hidden = local.hidden;
          local.replaceWith(updated);
          enhanceProductSelect($("#asr-local-model", updated));
          acceptSettingsSnapshotValue("asr:model", $("#asr-local-model", updated)?.value || S.settings.asr_local_model || "");
          acceptSettingsSnapshotValue("asr:download-root", $("#asr-download-root", updated)?.value || "");
          syncSettingsActionState(pane);
        } else renderSettingsPane();
      }
    }
  }

  /* ------------------------- 图七：内容详情 ------------------------- */
  function quickEntries() {
    const query = S.quickQuery.trim().toLowerCase();
    const ctx = S.quickContext;
    if (ctx && Array.isArray(ctx.ids)) {
      const byId = new Map(S.history.map((entry) => [idOf(entry), entry]));
      return ctx.ids
        .map((id) => byId.get(id))
        .filter(Boolean)
        .filter((entry) => {
          const content = contentOf(entry);
          return !query || String(content.title || "").toLowerCase().includes(query);
        });
    }
    return S.history.filter((entry) => {
      const content = contentOf(entry);
      if (ctx && !contentMatchesFilters(content, ctx)) return false;
      return !query || String(content.title || "").toLowerCase().includes(query);
    });
  }
  /* 11-18 R4：按最新成功任务的 collection_id 归并父级，保持首次出现顺序；
     只有一个成员的集合退化为普通单条，避免出现无意义的下拉。 */
  function quickGroups() {
    const jobMap = archivedJobByContent();
    const buckets = new Map();
    const result = [];
    quickEntries().forEach((entry) => {
      const content = contentOf(entry);
      const id = idOf(entry);
      const info = collectionInfoOf(entry, jobMap);
      if (!info.collectionId) {
        result.push({ type: "single", key: `s:${id}`, content, items: [{ id, content }] });
        return;
      }
      let group = buckets.get(info.collectionId);
      if (!group) {
        group = {
          type: "group", key: info.collectionId,
          title: info.title || content.title || "未命名合集",
          content, items: [],
        };
        buckets.set(info.collectionId, group);
        result.push(group);
      }
      group.items.push({ id, content });
    });
    result.forEach((item) => {
      if (item.type === "group" && item.items.length < 2) {
        item.type = "single";
        item.content = item.items[0].content;
      }
    });
    return result;
  }
  function quickItemHtml(content, current) {
    const thumb = thumbImg(content.id, "quick-item__thumb");
    const duration = contentDurationLabel(content);
    return `<button class="quick-item ${current ? "is-current" : ""}" type="button" data-quick="${esc(content.id)}">
        ${thumb}<span class="quick-item__body"><span class="quick-item__title">${esc(content.title || "未命名内容")}</span>
        <span class="quick-item__meta"><span>${esc(categoryOf(content))}</span>${content.starred ? '<span class="quick-item__star" aria-label="星标" title="星标">★</span>' : ""}${duration ? `<span>${duration}</span>` : ""}</span></span></button>`;
  }
  function renderQuickList() {
    const groups = quickGroups();
    $("#doc-quick-list").innerHTML = groups.length ? groups.map((group) => {
      if (group.type === "single") return quickItemHtml(group.content, S.contentId === group.content.id);
      const open = S.quickOpen === group.key;
      const current = group.items.some((item) => item.id === S.contentId);
      const thumb = thumbImg(group.content.id, "quick-item__thumb");
      const main = `<button class="quick-item__main" type="button" data-quick-group="${esc(group.key)}" aria-expanded="${open}" aria-label="展开合集：${esc(group.title)}">
        ${thumb}<span class="quick-item__body"><span class="quick-item__title">${esc(group.title)}</span>
        <span class="quick-item__meta quick-item__meta--count">合集 · ${group.items.length} 项</span></span></button>`;
      const toggle = `<button class="quick-item__toggle ${open ? "is-open" : ""}" type="button" data-quick-group="${esc(group.key)}" aria-expanded="${open}" aria-label="${open ? "收起合集列表" : "展开合集列表"}"><svg class="ico"><use href="#i-down"/></svg></button>`;
      const panel = open
        ? `<div class="quick-group__panel" role="list">${group.items.map((item) => quickItemHtml(item.content, S.contentId === item.id)).join("")}</div>` : "";
      return `<div class="quick-group" data-quick-group-key="${esc(group.key)}"><div class="quick-item quick-item--group ${current ? "is-current" : ""}">${main}${toggle}</div>${panel}</div>`;
    }).join("") : `<p style="color:var(--ink-3);font-size:11px">没有匹配的内容</p>`;
    renderDocPager();
  }
  function syncQuickGroup(groupKey) {
    const list = $("#doc-quick-list");
    if (!list) return;
    const groups = quickGroups();
    $$(".quick-group[data-quick-group-key]", list).forEach((box) => {
      const key = box.dataset.quickGroupKey;
      const group = groups.find((item) => item.key === key);
      if (!group) return;
      const open = S.quickOpen === key;
      const mainBtn = $(".quick-item__main", box);
      const toggleBtn = $(".quick-item__toggle", box);
      if (mainBtn) mainBtn.setAttribute("aria-expanded", String(open));
      if (toggleBtn) {
        toggleBtn.classList.toggle("is-open", open);
        toggleBtn.setAttribute("aria-expanded", String(open));
        toggleBtn.setAttribute("aria-label", open ? "收起合集列表" : "展开合集列表");
      }
      const panel = $(".quick-group__panel", box);
      if (!open) {
        if (panel) panel.remove();
      } else if (!panel) {
        box.insertAdjacentHTML("beforeend", `<div class="quick-group__panel" role="list">${group.items.map((item) => quickItemHtml(item.content, S.contentId === item.id)).join("")}</div>`);
      }
    });
  }
  function syncQuickItemStar(contentId) {
    const list = $("#doc-quick-list");
    if (!list) return;
    const starred = contentOf(S.historyById.get(contentId)).starred === true;
    $$(`[data-quick="${CSS.escape(contentId)}"] .quick-item__meta`, list).forEach((meta) => {
      const existing = $(".quick-item__star", meta);
      if (starred && !existing) {
        const first = meta.firstElementChild;
        if (first) first.insertAdjacentHTML("afterend", '<span class="quick-item__star" aria-label="星标" title="星标">★</span>');
        else meta.insertAdjacentHTML("beforeend", '<span class="quick-item__star" aria-label="星标" title="星标">★</span>');
      } else if (!starred && existing) {
        existing.remove();
      }
    });
  }
  function locateQuickContent(contentId) {
    const group = quickGroups().find((item) => item.type === "group"
      && item.items.some((member) => member.id === contentId));
    if (group) {
      S.quickOpen = group.key;
      renderQuickList();
    }
    const target = $("#doc-quick-list .quick-item.is-current[data-quick]");
    if (!target || target.dataset.quick !== contentId) return;
    const sidebar = $(".doc-quick");
    const itemRect = target.getBoundingClientRect();
    const sidebarRect = sidebar.getBoundingClientRect();
    sidebar.scrollTop += itemRect.top - sidebarRect.top - (sidebar.clientHeight - itemRect.height) / 2;
  }
  function renderDocPager() {
    const list = quickEntries();
    const index = list.findIndex((entry) => idOf(entry) === S.contentId);
    const prev = $("#doc-prev"), next = $("#doc-next");
    if (!prev || !next) return;
    prev.disabled = index <= 0;
    next.disabled = index < 0 || index >= list.length - 1;
    const backLabel = S.contentReturn?.route === "tasks" ? "返回任务"
      : S.contentReturn?.route === "ask" ? "返回 AI 问答"
      : S.contentReturn?.route === "ai-triage" ? "返回 AI 分拣台" : "返回知识库";
    $("#doc-back-bottom").textContent = backLabel;
    const backTop = $("#doc-back-top");
    if (backTop) backTop.textContent = `‹ ${backLabel}`;
  }
  function renderOutline() {
    const headings = String(S.markdown || "").split(/\r?\n/)
      .map((line) => /^(#{2,3})\s+(.*)$/.exec(line.trim()))
      .filter(Boolean).map((match) => match[2]);
    const items = headings.length ? headings : ["正文"];
    $("#doc-outline").innerHTML = items.map((title, index) =>
      `<button class="outline-item ${index === 0 ? "is-current" : ""}" type="button" data-outline="${index}">${index + 1} ${esc(title)}</button>`).join("");
  }
  function watchResummarizeJob(jobId) {
    if (S.restylePollTimer) clearTimeout(S.restylePollTimer);
    S.restylePollTimer = null;
    if (!jobId) return;
    const contentId = S.restylePendingContentId;
    const poll = async () => {
      if (S.restyleJobId !== jobId || S.restylePendingContentId !== contentId) return;
      try { await refresh("jobs"); } catch (_) {}
      if (S.restyleJobId !== jobId || S.restylePendingContentId !== contentId) return;
      renderResummarizeStatus();
      const job = S.jobs.find((item) => item.id === jobId);
      const state = job ? jobState(job)?.key : null;
      if (state === "completed") {
        invalidateContentSnapshots([contentId], "resummarize-completed");
        if (S.route === "content" && S.contentId === contentId) void openContent(contentId);
        return;
      }
      if (["failed", "cancelled"].includes(state)) return;
      S.restylePollTimer = setTimeout(poll, 2000);
    };
    void poll();
  }
  function renderResummarizeStatus() {
    const status = $("#doc-resummarize-status");
    if (!status) return;
    const pendingHere = S.restylePendingContentId && S.restylePendingContentId === S.contentId;
    const job = pendingHere && S.restyleJobId
      ? S.jobs.find((item) => item.id === S.restyleJobId) : null;
    const state = job ? jobState(job) : null;
    if (!pendingHere || state?.key === "completed" || state?.key === "cancelled") {
      const warnings = S.versionIndex === 0 && !S.contentLoading
        ? xhsVideoMaterialWarnings(S.content?.xhs_video_material) : {};
      status.textContent = [warnings.vision, warnings.asr].filter(Boolean).join(" · ");
      status.hidden = !status.textContent;
      return;
    }
    status.hidden = false;
    status.textContent = state?.key === "running" || state?.key === "switching" ? "正在重新总结"
      : state?.key === "paused" ? "重新总结已暂停"
        : state?.key === "failed" ? "重新总结失败"
          : "重新总结已提交";
  }
  async function findOrCreateContentTag(name, tags) {
    const findTag = (items) => items.find((item) => String(item.name || "").trim().toLowerCase() === name.toLowerCase());
    const existing = findTag(tags);
    if (existing) return existing;
    let tag;
    try {
      tag = await post("/tags", { name });
    } catch (error) {
      if (error.status !== 409) throw error;
      tag = findTag(await api("/tags"));
      if (!tag) throw error;
    }
    tags.push(tag);
    return tag;
  }
  function renderDocPropertyEditor(content) {
    const editor = $("#doc-property-editor");
    if (!editor) return;
    editor.hidden = !S.docPropertiesEditing;
    if (editor.hidden) return;
    const selectedDomains = new Set(content.domain_ids || []);
    const selectedTags = new Set(content.tag_ids || []);
    const selectedPurposes = new Set(content.purposes || []);
    const autoDomains = !["manual", "cleared"].includes(content.domain_override_state);
    editor.innerHTML = `<fieldset class="doc-property-editor__group"><legend>用处</legend>
        <div class="doc-property-editor__options">${PURPOSE_OPTIONS.map((item) => `<label class="doc-property-editor__option"><input type="checkbox" data-doc-purpose="${esc(item.id)}" ${selectedPurposes.has(item.id) ? "checked" : ""}>${esc(item.name)}</label>`).join("")}</div>
      </fieldset>
      <fieldset class="doc-property-editor__group"><legend>标签</legend>
        <input class="input" id="doc-tag-input" placeholder="新增标签" />
        <div class="doc-property-editor__options">${(S.tags || []).map((item) => `<label class="doc-property-editor__option"><input type="checkbox" data-doc-tag="${esc(item.id)}" ${selectedTags.has(item.id) ? "checked" : ""}>${esc(item.name)}</label>`).join("")}</div>
      </fieldset>
      <fieldset class="doc-property-editor__group"><legend>领域</legend>
        <label class="doc-property-editor__option"><input id="doc-domain-auto" type="checkbox" ${autoDomains ? "checked" : ""}>自动</label>
        <div class="doc-property-editor__options">${(S.topics || []).map((item) => `<label class="doc-property-editor__option"><input type="checkbox" data-doc-domain="${esc(item.id)}" ${selectedDomains.has(item.id) ? "checked" : ""} ${autoDomains ? "disabled" : ""}>${esc(item.name)}</label>`).join("")}</div>
      </fieldset>
      <div class="doc-property-editor__actions"><button class="btn" type="button" data-act="doc-cancel-properties">取消</button><button class="btn btn--primary" type="button" data-act="doc-save-properties">保存</button></div>`;
  }
  function renderContentBody() {
    const content = S.content || {};
    $("#doc-title").textContent = content.title || (S.contentLoading ? "正在读取…" : "未命名内容");
    $("#doc-time").textContent = fmtDate(S.versions[S.versionIndex]?.created_at || content.created_at);
    $("#doc-intro").textContent = content.introduction || "暂无简介";
    renderResummarizeStatus();
    const editBtn = $("#doc-edit-btn");
    if (editBtn) editBtn.textContent = S.editing ? "取消" : "编辑简介";
    $("#doc-tags").innerHTML = (content.tag_names || []).filter(Boolean)
      .map((name) => `<span class="chip--tag">${esc(name)}</span>`).join("");
    const domainNames = (content.domain_names || []).length ? content.domain_names
      : (content.domain_ids || []).map((id) => S.topics.find((item) => item.id === id)?.name || id);
    const purposeNames = (content.purposes || []).map((id) => PURPOSE_OPTIONS.find((item) => item.id === id)?.name || id);
    const organizationGroup = (label, values) => values.length
      ? `<div class="doc-organization__group"><span class="doc-organization__label">${esc(label)}</span><div class="doc-organization__items">${values.map((name) => `<span class="doc-organization__chip">${esc(name)}</span>`).join("")}</div></div>`
      : "";
    $("#doc-organization").innerHTML = `${organizationGroup("用处", purposeNames)}${organizationGroup("领域", domainNames)}`;
    renderDocPropertyEditor(content);
    const starButton = $("#doc-star-btn");
    if (starButton) {
      starButton.dataset.contentId = S.contentId || "";
      if (S.contentId) syncContentStarButtons(S.contentId);
    }
    const article = $("#doc-article");
    const articleHtml = mdToHtml(S.markdown, { tables: true }).replace(
      /\[\[article-source:([1-9]\d*)\]\]/g, (_, number) => {
        const id = S.articleSources?.[Number(number) - 1]?.content_id;
        return id ? `<button class="link-btn link-btn--primary" type="button" data-act="source-open" data-arg="${esc(id)}">打开来源</button>` : "";
      },
    ).replace(
      /\[\[source:(\d+)\]\]/g, (_, number) => {
        const id = S.articleSources?.[Number(number) - 1]?.content_id;
        return id ? `<sup><button class="answer__sources" type="button" data-act="source-open" data-arg="${esc(id)}" aria-label="打开来源 ${number}">${number}</button></sup>` : "";
      },
    );
    article.setAttribute("aria-busy", String(S.contentLoading));
    article.innerHTML = S.contentLoading
      ? '<p role="status">正在读取…</p>'
      : S.contentError
        ? '<p role="status">内容读取失败</p><button class="btn btn--mini btn--outline" type="button" data-act="doc-retry">重试</button>'
        : articleHtml || `<p style="color:var(--ink-3)">暂无正文</p>`;
    const card = $("#doc-source");
    const sourceUrl = content.access_url || content.canonical_url || "";
    // R12：来源卡只留标题与元信息，不再重复放缩略图；R13：URL 交给系统浏览器。
    card.hidden = !sourceUrl;
    card.dataset.url = sourceUrl;
    $("#doc-source-title").firstChild.textContent = content.title || "未命名内容";
    $("#doc-source-badge").textContent = platformLabel(content.platform);
    $("#doc-source-time").textContent = [fmtDate(content.published_at), contentDurationLabel(content)].filter(Boolean).join(" · ");
    const version = S.versions[S.versionIndex];
    $(".version").firstChild.textContent = `v${version?.version_number || 1} `;
    renderOutline();
    renderDocPager();
  }
  function contentLoadTargetIsCurrent(contentId, loaded) {
    return loaded.requestSequence === contentLoadSequence
      && S.route === "content" && S.contentId === contentId;
  }
  function contentLoadEpochsAreCurrent(contentId, epochs) {
    return getContentEpoch(contentId) === epochs.content && globalCacheEpoch === epochs.global;
  }
  async function requestContentSnapshot(contentId, {
    force = false, requestSequence = ++contentLoadSequence,
  } = {}) {
    const epochs = { content: getContentEpoch(contentId), global: globalCacheEpoch };
    if (!force) {
      const cached = getValidContentSnapshot(contentId);
      if (cached) return { snapshot: cached, requestSequence, epochs, cacheHit: true };
    }
    let result;
    try {
      result = await api(`/contents/${contentId}/result`);
    } catch (error) {
      if (error.status !== 409
        || !["result_not_ready", "archive_not_available"].includes(error.detail)) throw error;
      const [versions, content] = await Promise.all([
        api(`/contents/${contentId}/summary-versions`), api(`/contents/${contentId}`),
      ]);
      if (requestSequence !== contentLoadSequence || !contentLoadEpochsAreCurrent(contentId, epochs)) {
        return { snapshot: null, requestSequence, epochs, cacheHit: false };
      }
      const snapshot = putContentSnapshot(contentId, {
        content, versions, markdown: versions[0]?.markdown || "", articleSources: [],
        activeVersionId: versions[0]?.id || content?.active_version_id || null,
      }, epochs);
      return { snapshot, requestSequence, epochs, cacheHit: false };
    }
    const versions = Array.isArray(result.versions)
      ? result.versions : await api(`/contents/${contentId}/summary-versions`);
    if (requestSequence !== contentLoadSequence || !contentLoadEpochsAreCurrent(contentId, epochs)) {
      return { snapshot: null, requestSequence, epochs, cacheHit: false };
    }
    const snapshot = putContentSnapshot(contentId, {
      content: {
        ...result.content,
        xhs_video_note: result.job?.xhs_video_note === true,
        xhs_video_material: result.xhs_video_material,
        has_reusable_storyboard: result.has_reusable_storyboard === true,
        has_summary_image: result.has_summary_image === true,
      },
      versions,
      markdown: result.markdown || "",
      articleSources: result?.record?.source_contents || [],
      activeVersionId: versions[0]?.id || result.content?.active_version_id || null,
    }, epochs);
    return { snapshot, requestSequence, epochs, cacheHit: false };
  }
  async function openContent(contentId) {
    if (!contentId) return;
    const loadSequence = ++contentLoadSequence;
    const cachedEntry = S.historyById.get(contentId);
    const cachedContent = cachedEntry ? contentOf(cachedEntry) : null;
    S.contentId = contentId;
    S.editing = false;
    S.docPropertiesEditing = false;
    S.content = cachedContent;
    S.markdown = "";
    S.articleSources = [];
    S.versions = [];
    S.versionIndex = 0;
    S.contentLoading = true;
    S.contentError = false;
    if (S.quickQuery && !quickEntries().some((entry) => idOf(entry) === contentId)) {
      S.quickQuery = "";
      $("#doc-quick-search").value = "";
    }
    renderQuickList();
    locateQuickContent(contentId);
    renderContentBody();
    const url = new URL(window.location.href);
    url.searchParams.set("content_id", contentId);
    window.history.replaceState({}, "", url);
    const fromLibrary = (S.contentReturn?.route || S.previous) === "library";
    const isFilteredFind = Boolean(
      fromLibrary && (
        S.libQuery.trim()
        || S.activeDomainIds.length
        || S.activeTagIds.length
        || S.activePurposeCodes.length || S.starredOnly
        || Object.values(S.libFilters || {}).some(Boolean)
      )
    );
    try {
      const loaded = await requestContentSnapshot(contentId, { requestSequence: loadSequence });
      if (!contentLoadTargetIsCurrent(contentId, loaded)) return;
      if (!contentLoadEpochsAreCurrent(contentId, loaded.epochs) || !loaded.snapshot) {
        void openContent(contentId);
        return;
      }
      const snapshot = loaded.snapshot;
      S.content = snapshot.content || {};
      S.articleSources = snapshot.articleSources;
      S.versions = snapshot.versions;
      const selectedIndex = S.versions.findIndex((version) => version.id === snapshot.activeVersionId);
      S.versionIndex = selectedIndex >= 0 ? selectedIndex : 0;
      S.markdown = S.versions[S.versionIndex]?.markdown || snapshot.markdown || "";
      S.contentError = !S.content?.id;
      S.contentLoading = false;
      if (S.contentError) toast("读取内容失败，请重试");
      else trackUsage({}, { content_opened_id: contentId, is_filtered_find: isFilteredFind });
    } catch (error) {
      if (loadSequence !== contentLoadSequence || S.route !== "content" || S.contentId !== contentId) return;
      S.content = {}; S.markdown = ""; S.versions = [];
      S.contentError = true;
      toast(`读取内容失败：${error.message}`);
    }
    if (S.route !== "content" || S.contentId !== contentId) return;
    S.contentLoading = false;
    renderContentBody();
    renderQuickList();
  }
  function neighbour(step) {
    const list = quickEntries();
    const index = list.findIndex((entry) => idOf(entry) === S.contentId);
    const nextIndex = index + step;
    if (index < 0 || nextIndex < 0 || nextIndex >= list.length) return;
    trackUsage({ doc_quick_switch_count: 1 });
    openContent(idOf(list[nextIndex]));
  }
  function setDocQuickCollapsed(collapsed) {
    $(".doc-quick").hidden = collapsed;
    $(".doc-columns").classList.toggle("is-quick-collapsed", collapsed);
    $("#doc-restore-btn").hidden = !collapsed;
  }
  function setDocOutlineCollapsed(collapsed) {
    $(".doc-outline").hidden = collapsed;
    $(".doc-columns").classList.toggle("is-outline-collapsed", collapsed);
    $("#outline-restore-btn").hidden = !collapsed;
  }
  function returnFromContent() {
    const context = S.contentReturn || { route: "library" };
    if (context.route === "ai-triage") {
      const url = new URL(window.location.href);
      url.searchParams.delete("content_id");
      window.history.replaceState({}, "", url);
      go("library");
      aiTriageRestoreReturn();
      return;
    }
    if (context.route === "ask") {
      const url = new URL(window.location.href);
      url.searchParams.delete("content_id");
      window.history.replaceState({}, "", url);
      go("ask");
      const stream = $("#ask-stream");
      if (stream && context.scrollTop != null) stream.scrollTop = context.scrollTop;
      return;
    }
    if (context.route === "tasks") {
      S.jobFilter = context.jobFilter || "all";
      go("tasks");
      $("#jobs-list").scrollTop = context.scrollTop || 0;
      return;
    }
    S.libGridScrollTop = context.scrollTop || 0;
    go("library");
    $("#lib-grid").scrollTop = S.libGridScrollTop;
  }
  async function refreshCurrentContent() {
    if (!S.contentId || S.contentRefreshing) return;
    const contentId = S.contentId;
    const currentVersionId = S.versions[S.versionIndex]?.id;
    const button = $("#doc-refresh-btn");
    S.contentRefreshing = true;
    if (button) {
      button.disabled = true;
      button.textContent = "刷新中…";
    }
    S.contentLoading = true;
    S.contentError = false;
    renderContentBody();
    let loadSequence = 0;
    try {
      invalidateContentSnapshots([contentId], "manual-refresh");
      loadSequence = ++contentLoadSequence;
      const loaded = await requestContentSnapshot(contentId, { force: true, requestSequence: loadSequence });
      if (!contentLoadTargetIsCurrent(contentId, loaded)) return;
      if (!contentLoadEpochsAreCurrent(contentId, loaded.epochs) || !loaded.snapshot) {
        void openContent(contentId);
        return;
      }
      const historyRefreshed = await refresh("history", { quiet: true });
      if (!contentLoadTargetIsCurrent(contentId, loaded)) return;
      if (!contentLoadEpochsAreCurrent(contentId, loaded.epochs)) {
        void openContent(contentId);
        return;
      }
      const versions = loaded.snapshot.versions;
      const currentVersionIndex = versions.findIndex((version) => version.id === currentVersionId);
      S.versionIndex = currentVersionIndex >= 0 ? currentVersionIndex : 0;
      const activeVersionId = versions[S.versionIndex]?.id || null;
      const snapshot = putContentSnapshot(contentId, {
        ...loaded.snapshot, activeVersionId,
      }, loaded.epochs);
      if (!snapshot) {
        void openContent(contentId);
        return;
      }
      S.content = snapshot.content;
      S.articleSources = snapshot.articleSources;
      S.versions = snapshot.versions;
      S.markdown = S.versions[S.versionIndex]?.markdown || snapshot.markdown || "";
      S.contentError = !S.content?.id;
      S.contentLoading = false;
      renderContentBody();
      renderQuickList();
      toast(historyRefreshed ? "笔记已刷新" : "笔记已刷新，列表未能更新");
    } catch (error) {
      if (loadSequence === contentLoadSequence && S.route === "content" && S.contentId === contentId) {
        S.contentLoading = false;
        S.contentError = true;
        S.markdown = "";
        S.versions = [];
        renderContentBody();
        toast(`笔记刷新失败：${error.message}`);
      }
    } finally {
      S.contentRefreshing = false;
      if (button) {
        button.disabled = false;
        button.textContent = "刷新笔记";
      }
    }
  }
  /* R5：重新总结先选风格与强度；取消不建任务，提交中禁重复提交，失败保留选择。 */
  function openRestyle() {
    if (!S.contentId) return toast("请先选择内容");
    const content = S.content;
    const visionControl = $("#restyle-vision-control");
    const showVision = content?.kind === "video"
      || content?.kind === "image"
      || content?.xhs_video_note === true
      || content?.platform === "xiaohongshu"
      || content?.has_summary_image === true;
    visionControl.hidden = !showVision;
    $("#restyle-vision-enabled").checked = false;
    const visionHint = $("#restyle-vision-hint");
    if (visionHint) {
      visionHint.hidden = true;
      visionHint.textContent = "";
    }
    $("#restyle-sheet").hidden = false;
    $("#restyle-error").hidden = true;
    $("#restyle-extra-instruction").value = "";
    $("#restyle-submit").disabled = false;
    $("#restyle-submit").textContent = "提交";
  }
  function closeRestyle() {
    if (S.restyleSubmitting) return;
    $("#restyle-sheet").hidden = true;
  }
  function needsXhsVisionRefetch(content) {
    if (content?.platform !== "xiaohongshu") return false;
    if (content?.kind === "video" || content?.xhs_video_note === true) {
      return content?.has_reusable_storyboard !== true;
    }
    return content?.has_summary_image !== true && content?.has_reusable_storyboard !== true;
  }
  function renderRestyleVisionHint() {
    const hint = $("#restyle-vision-hint");
    if (!hint) return;
    const enabled = !$("#restyle-vision-control")?.hidden && $("#restyle-vision-enabled")?.checked === true;
    if (!enabled) {
      hint.hidden = true;
      hint.textContent = "";
      return;
    }
    const content = S.content;
    let message = "";
    if (content?.platform === "xiaohongshu") {
      if (needsXhsVisionRefetch(content)) {
        const hasUrl = Boolean(content?.access_url || content?.canonical_url);
        if (!hasUrl) {
          message = "缺少原帖链接，无法补抓画面；若继续提交将使用现有文字重新总结。";
        } else if (window.chrome?.webview?.postMessage) {
          message = "当前归档暂无画面，提交时将自动重新读取原小红书笔记并识别画面。";
        } else {
          message = "当前归档暂无画面，需在桌面应用中补抓原帖画面；若直接提交将使用现有文字。";
        }
      } else {
        message = "将直接使用已归档画面重新总结，无需重新抓取。";
      }
    } else if (content?.kind === "video") {
      message = content?.has_reusable_storyboard
        ? "将复用已归档抽帧重新总结，无需重新下载视频。"
        : "当前归档暂无抽帧，提交时将重新读取原视频画面，耗时可能较长。";
    } else if (content?.kind === "image" || content?.has_summary_image) {
      message = "将使用已归档图片重新总结。";
    }
    hint.textContent = message;
    hint.hidden = !message;
  }
  async function fetchXhsSourceForResummarize(content) {
    const url = content?.access_url || content?.canonical_url || "";
    if (!url || !window.chrome?.webview?.postMessage) return null;
    try {
      const read = await requestDesktopShell("xiaohongshu", "read_note_link", null, {
        url, operationId: xhsOperationId(), intakePreRead: true,
      }, { accepted: ["CONNECTED", "INACCESSIBLE"], timeoutMs: 45000 });
      if (read.status === "INACCESSIBLE") {
        throw new Error(read.message || "原小红书笔记不可访问，无法补抓画面");
      }
      const note = read.note;
      if (!note || !["video", "image", "article"].includes(note.media_type)
        || (note.media_type === "video" && !String(note.video_url || "").trim())) {
        throw new Error("无法读取原小红书笔记画面，请重试");
      }
      return {
        url: note.url || url,
        title: note.title || content.title || "",
        author: note.author || content.author || null,
        text: note.text || "",
        thumbnail_url: note.thumbnail_url || content.thumbnail_url || null,
        image_urls: Array.isArray(note.image_urls) ? note.image_urls : [],
        video_url: note.video_url || null,
        media_type: note.media_type || "unknown",
      };
    } catch (error) {
      if (["VERIFY_REQUIRED", "RISK_CONTROLLED"].includes(error?.status)) {
        throw new Error("请在小红书窗口完成验证后重试");
      }
      throw error;
    }
  }
  async function submitRestyle() {
    if (S.restyleSubmitting || !S.contentId) return;
    const contentId = S.contentId;
    const button = $("#restyle-submit");
    const errorLine = $("#restyle-error");
    const visionRequested = !$("#restyle-vision-control")?.hidden
      && $("#restyle-vision-enabled")?.checked === true;
    S.restyleSubmitting = true;
    button.disabled = true;
    button.textContent = "提交中…";
    errorLine.hidden = true;
    try {
      let refetchedXhsSource = null;
      if (visionRequested && needsXhsVisionRefetch(S.content) && window.chrome?.webview?.postMessage) {
        button.textContent = "读取画面中…";
        refetchedXhsSource = await fetchXhsSourceForResummarize(S.content);
        button.textContent = "提交中…";
      }
      const payload = {
        summary_style: $("#restyle-style").value,
        strength: $("#restyle-strength").value,
        extra_instruction: $("#restyle-extra-instruction").value.slice(0, 2000),
        vision_enabled: $("#restyle-vision-enabled")?.checked === true,
        reuse_content: true,
      };
      if (refetchedXhsSource) payload.xiaohongshu_source = refetchedXhsSource;
      const result = await post(`/contents/${contentId}/resummarize`, payload);
      invalidateContentSnapshots([contentId], "resummarize-submitted");
      S.restylePendingContentId = contentId;
      S.restyleJobId = result?.job?.id || null;
      $("#restyle-sheet").hidden = true;
      trackUsage({ resummarize_submit_count: 1 });
      const visionUnavailable = result?.job?.xhs_video_material?.vision_status === "unavailable"
        || result?.job?.vision_status === "unavailable";
      toast(visionUnavailable
        ? "没有可用画面，请重新导入。已用现有文字提交重新总结"
        : refetchedXhsSource
          ? "已重新读取原帖画面并提交重新总结"
          : "已提交重新总结");
      await refresh("jobs");
      renderResummarizeStatus();
      watchResummarizeJob(S.restyleJobId);
    } catch (error) {
      errorLine.textContent = `提交失败：${error.message}`;
      errorLine.hidden = false;
    } finally {
      S.restyleSubmitting = false;
      button.disabled = false;
      button.textContent = "提交";
    }
  }
  /* R13：来源链接交系统默认浏览器；远程浏览器直接用 window.open，失败时复制链接。 */
  async function openSourceUrl(url) {
    const target = url || S.content?.access_url || S.content?.canonical_url || "";
    if (!target) return toast("该内容没有来源链接");
    const isRemoteBrowser = !["localhost", "127.0.0.1", "::1", "[::1]"].includes(location.hostname)
      && !window.chrome?.webview;
    if (isRemoteBrowser) {
      const opened = window.open?.(target, "_blank", "noopener,noreferrer");
      if (opened) {
        trackUsage({ reuse_open_source_url: 1 }, { reused_content_id: S.contentId });
        return;
      }
      try {
        await copyToClipboard(target);
        toast("浏览器拦截了弹窗；链接已复制");
      } catch (copyError) {
        toast(`打开失败；链接复制失败：${copyError.message}`);
      }
      return;
    }
    try {
      await post("/system/open-url", { url: target });
      trackUsage({ reuse_open_source_url: 1 }, { reused_content_id: S.contentId });
    } catch (error) {
      if (error?.status === 403) {
        const opened = window.open?.(target, "_blank", "noopener,noreferrer");
        if (opened) {
          trackUsage({ reuse_open_source_url: 1 }, { reused_content_id: S.contentId });
          return;
        }
      }
      try {
        await copyToClipboard(target);
        toast(`打开失败：${error.message}；链接已复制`);
      } catch (copyError) {
        toast(`打开失败：${error.message}；链接复制失败：${copyError.message}`);
      }
    }
  }

  /* ------------------------- 图八：导出 ------------------------- */
  function closeSheet() {
    $("#export-sheet").hidden = true;
    $("#doc-export-btn")?.classList.remove("is-active");
    $("#doc-export-btn")?.setAttribute("aria-expanded", "false");
  }
  function closePopmenu() {
    const menu = $("#popmenu");
    menu.hidden = true;
    menu.classList.remove("is-sources", "is-library-actions", "is-card-meta");
    libraryCardMetaAnchor?.setAttribute("aria-expanded", "false");
    libraryCardMetaAnchor = null;
  }
  function openSheet(anchor) {
    const sheet = $("#export-sheet");
    sheet.hidden = false;
    const rect = anchor.getBoundingClientRect();
    const outline = $(".doc-outline")?.getBoundingClientRect();
    const width = sheet.getBoundingClientRect().width;
    const maxRight = outline ? outline.left - 8 : window.innerWidth - 8;
    const left = Math.max(8, Math.min(rect.left - 40, maxRight - width));
    sheet.style.left = `${left}px`;
    sheet.style.top = `${rect.bottom + 8}px`;
    $("#doc-export-btn").classList.add("is-active");
    $("#doc-export-btn").setAttribute("aria-expanded", "true");
    $("#export-path").textContent = S.exportSubdir
      ? `${S.settings.archive_root || "归档根"}\\${S.exportSubdir}`
      : (S.settings.archive_root || "未设置归档目录");
  }
  function downloadBlob(content, filename, type) {
    const blob = content instanceof Blob ? content : new Blob([content], { type: type || "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url; anchor.download = filename;
    document.body.append(anchor); anchor.click(); anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  }
  function docHtml(title, html) {
    return `<!doctype html><html><head><meta charset="utf-8"><title>${esc(title)}</title>
      <style>body{font-family:"Microsoft YaHei",sans-serif;line-height:1.9;padding:32px;color:#1d1d1f}
      h1{font-size:22px}h2{font-size:17px;margin-top:24px}h3{font-size:14px}p{margin:8px 0}</style>
      </head><body><h1>${esc(title)}</h1>${html}</body></html>`;
  }
  function printAsPdf(title, html) {
    const win = window.open("", "_blank");
    if (!win) return toast("浏览器拦截了打印窗口，请允许弹出窗口后重试");
    win.document.write(docHtml(title, html));
    win.document.close();
    win.focus();
    setTimeout(() => win.print(), 350);
    toast("在打印窗口选择「另存为 PDF」");
  }
  async function writeArchive(filename, content, subdir) {
    return post(`/contents/${S.contentId}/export/write`,
      { filename, content, subdir: subdir || "" });
  }
  function renderExportSubmitButton() {
    const button = $('[data-act="export-submit"]');
    if (!button) return;
    button.disabled = S.exportSubmitting;
    button.textContent = S.exportSubmitting ? "导出中…" : "导出";
  }
  async function submitExport() {
    if (S.exportSubmitting) return;
    if (!S.contentId) return toast("请先选择内容");
    const format = $("input[name='export-format']:checked").value;
    const where = $("input[name='export-where']:checked").value;
    const title = S.content?.title || "内容导出";
    const bodyHtml = mdToHtml(S.markdown);
    const subdir = where === "custom" ? S.exportSubdir : "";
    S.exportSubmitting = true;
    renderExportSubmitButton();
    try {
      if (format === "markdown" || format === "text") {
        const ext = format === "markdown" ? "md" : "txt";
        const filename = `content-${S.contentId}.${ext}`;
        const text = format === "text" ? plainText(S.markdown) : S.markdown;
        if (where === "download") {
          downloadBlob(text, filename, format === "markdown" ? "text/markdown;charset=utf-8" : "text/plain;charset=utf-8");
          toast(`已导出 ${filename}`);
        } else {
          const result = await writeArchive(filename, text, subdir);
          toast(`已导出到 ${result.path}`);
        }
      } else if (format === "word") {
        const html = docHtml(title, bodyHtml);
        if (where === "download") downloadBlob(html, `content-${S.contentId}.doc`, "application/msword;charset=utf-8");
        else {
          const result = await writeArchive(`content-${S.contentId}.doc`, html, subdir);
          toast(`已导出到 ${result.path}`);
        }
      } else if (format === "pdf") {
        printAsPdf(title, bodyHtml);
      }
      trackUsage({ reuse_export_file: 1 }, { reused_content_id: S.contentId });
      closeSheet();
    } catch (error) { toast(`导出失败：${error.message}`); }
    finally {
      S.exportSubmitting = false;
      renderExportSubmitButton();
    }
  }
  function openPopmenu(anchor, items) {
    const menu = $("#popmenu");
    menu.classList.remove("is-sources", "is-library-actions");
    menu.innerHTML = items.map((item) => {
      if (item.divider) return `<div class="popmenu__divider"></div>`;
      const iconHtml = item.icon ? `<svg class="ico" aria-hidden="true"><use href="#${esc(item.icon)}"/></svg>` : "";
      if (Array.isArray(item.submenu)) {
        const subHtml = item.submenu.map((sub) => {
          const dotHtml = sub.dot ? `<i class="tile__dot tile__dot--${esc(sub.dot)}" aria-hidden="true"></i>` : "";
          return `<button type="button" class="popmenu__sub-item ${sub.selected ? "is-selected" : ""}" data-act="${sub.act}" ${sub.arg ? `data-arg="${esc(sub.arg)}"` : ""} aria-pressed="${Boolean(sub.selected)}">${dotHtml}<span class="popmenu__sub-label">${esc(sub.label)}</span><span class="popmenu__sub-check" aria-hidden="true">✓</span></button>`;
        }).join("");
        return `<div class="popmenu__sub-wrap" data-popmenu-sub><button type="button" class="popmenu__sub-trigger" aria-haspopup="menu">${iconHtml}<span>${esc(item.label)}</span><svg class="ico popmenu__arrow" aria-hidden="true"><use href="#i-chev-right"/></svg></button><div class="popmenu__submenu" role="menu">${subHtml}</div></div>`;
      }
      return `<button type="button" class="${item.danger ? "is-danger" : ""}" data-act="${item.act}" ${item.disabled ? "disabled" : ""} ${item.arg ? `data-arg="${esc(item.arg)}"` : ""}>${iconHtml}<span>${esc(item.label)}</span></button>`;
    }).join("");
    menu.hidden = false;
    const rect = anchor.getBoundingClientRect();
    const mw = menu.offsetWidth || 152;
    const mh = menu.offsetHeight || 112;
    const left = Math.max(8, Math.min(rect.right - mw, window.innerWidth - mw - 8));
    const top = rect.bottom + 6 + mh > window.innerHeight - 8
      ? Math.max(8, rect.top - mh - 6)
      : rect.bottom + 6;
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    const flipLeft = left + mw + 150 > window.innerWidth - 8;
    $$(".popmenu__submenu", menu).forEach((sub) => sub.classList.toggle("is-left", flipLeft));
  }

  /* ------------------------- 事件委托 ------------------------- */
  const SETTINGS_ACTION_BUSY_LABELS = {
    "settings-save": "保存中…",
    "conn-check-all": "检查中…",
    "conn-check": "自检中…",
    "conn-toggle": "处理中…",
    "clear-secret": "清除中…",
    "access-token-reveal": "读取中…",
    "access-token-reset": "重置中…",
    "asr-retry": "重试中…",
    "summary-models": "识别中…",
    "summary-test": "测试中…",
    "asr-models": "识别中…",
    "asr-test": "测试中…",
    "export-diagnostics": "导出中…",
  };
  function updateSettingsActionLabel(button, label) {
    const textNode = Array.from(button.childNodes || [])
      .find((node) => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
    if (textNode) textNode.textContent = label;
    else if (button.childNodes) {
      let labelNode = button.querySelector("[data-settings-action-label]");
      if (!labelNode) {
        labelNode = document.createElement("span");
        labelNode.dataset.settingsActionLabel = "";
        button.appendChild(labelNode);
      }
      labelNode.textContent = label;
    } else button.textContent = label;
  }
  function syncSettingsActionButton(button) {
    const action = button.dataset.act;
    const busyLabel = action === "conn-toggle"
      ? (button.dataset.on === "true" ? "断开中…" : "连接中…")
      : SETTINGS_ACTION_BUSY_LABELS[action];
    if (!busyLabel) return;
    if (button.dataset.settingsIdleLabel === undefined) {
      button.dataset.settingsIdleLabel = button.textContent.trim();
      button.dataset.settingsIdleDisabled = String(button.disabled);
    }
    const key = action === "conn-toggle" ? `${action}:${button.dataset.platform}` : action;
    const backfillBusy = action === "settings-save" && S.settingsBusyActions.has("ask-index-backfill");
    const busy = S.settingsBusyActions.has(key) || backfillBusy;
    const allPlatforms = (S.connections || []).filter((item) => PLATFORM_LABELS[item.platform]);
    const platformBlocked = action === "conn-check-all"
      && allPlatforms.length > 0
      && allPlatforms.every((item) => S.platformConnectionBusy.has(item.platform))
      && !busy;
    button.disabled = busy || platformBlocked || button.dataset.settingsIdleDisabled === "true";
    updateSettingsActionLabel(button, backfillBusy ? "补建中…" : busy ? busyLabel : platformBlocked ? "连接中…" : button.dataset.settingsIdleLabel);
  }
  function syncSettingsActionState(pane) {
    $$('button[data-act]', pane).forEach(syncSettingsActionButton);
  }
  async function withSettingsBusy(act, operation, key = act) {
    if (!SETTINGS_ACTION_BUSY_LABELS[act]) return operation();
    if (S.settingsBusyActions.has(key)) return;
    S.settingsBusyActions.add(key);
    syncSettingsActionState($("#set-pane"));
    try {
      return await operation();
    } finally {
      S.settingsBusyActions.delete(key);
      if (S.route === "settings") syncSettingsActionState($("#set-pane"));
    }
  }
  async function runSettingsAction(act, target) {
    const key = act === "conn-toggle" ? `${act}:${target.dataset.platform}` : act;
    return withSettingsBusy(act, () => onAction(act, target), key);
  }
  async function onAction(act, target) {
    switch (act) {
      /* 图一 */
      case "account-import-start": {
        const source = target.dataset.source;
        return startAccountImport(source);
      }
      case "account-import-folder": {
        const state = S.accountImport;
        if (state?.source === "xiaohongshu") return startXhsAlbumScan(state, target.dataset.folderId);
        return startFavoriteScan({ id: target.dataset.folderId, title: target.dataset.folderTitle });
      }
      case "account-import-back-folders": {
        const state = S.accountImport;
        if (!state || state.source !== "xiaohongshu" || !state.folders.length) return;
        state.activeAlbumId = null;
        state.step = "folders";
        state.selected.clear();
        state.onlyNew = false;
        state.contentType = "";
        return renderAccountImport();
      }
      case "account-import-close": return closeAccountImport();
      case "account-import-close-cancel":
        $("#account-import-close-confirm").hidden = true;
        return;
      case "account-import-terminate": return terminateAccountImport();
      case "account-import-background": return backgroundAccountImport();
      case "account-import-task-toggle": return toggleXhsTask(target.dataset.taskId || null);
      case "account-import-task-check": return checkXhsTaskSession(target.dataset.taskId || null);
      case "account-import-bili-stop": {
        const batch = S.accountImportBatches.get(target.dataset.source);
        if (batch?.source !== "xiaohongshu" && batch.phase === "importing") {
          batch.stopRequested = true;
          renderAccountImportProgress();
        }
        return;
      }
      case "account-import-xhs-stop": {
        const batch = findXhsImportBatch(target.dataset.taskId);
        if (!batch?.items || !["importing", "cooling", "pausing"].includes(batch.phase)) return;
        batch.stopRequested = true;
        renderAccountImportProgress();
        return;
      }
      case "account-import-xhs-end": {
        const batch = xhsImportReminder?.batch || findXhsImportBatch(target.dataset.taskId);
        if (!batch?.items || !["paused", "needs_verification", "needs_login", "platform_limit", "consecutive_failures"].includes(batch.phase)) return;
        closeXhsImportReminder();
        cancelXhsRescan(batch);
        batch.stopRequested = true;
        batch.phase = "stopped";
        batch.reason = "已结束，未提交条目未导入";
        for (const item of (batch.retryItems || batch.items).slice(batch.nextIndex)) {
          if (["pending", "not_submitted"].includes(item.status)) {
            item.status = "not_submitted";
            item.reason = "已结束，未提交";
            item.sourceItem.duplicate_status = item.originalDuplicateStatus;
          }
        }
        syncXhsTaskStatus(batch, "stopped", { reason: batch.reason });
        if (S.accountImport === batch.state || S.accountImport?.rescanBatch === batch) S.accountImport = null;
        renderAccountImport();
        renderAccountImportProgress();
        return;
      }
      case "account-import-wave-continue": {
        const state = xhsImportReminder?.state;
        const count = xhsImportReminder?.count;
        if (!state || !count) return;
        state.waveConfirmedCount = count;
        closeXhsImportReminder();
        return submitAccountImport();
      }
      case "account-import-intervention-close": return closeXhsImportReminder();
      case "account-import-intervention-show": return reopenXhsImportReminder(target.dataset.taskId || null);
      case "account-import-intervention-open":
        closeXhsImportReminder();
        return sendXhsShellCommand("set_window_mode", { mode: "full" });
      case "account-import-intervention-resume": return resumeXhsImportIntervention();
      case "account-import-intervention-later": {
        closeXhsImportReminder();
        return toast("已保留导入进度");
      }
      case "account-import-intervention-skip": {
        const batch = xhsImportReminder?.batch || findXhsImportBatch(target.dataset.taskId);
        const item = (batch?.retryItems || batch?.items)?.[batch.nextIndex];
        if (batch?.phase !== "needs_verification" || !item || batch.interventionObservation !== "phone_qr_prompt") return;
        item.status = "failed";
        item.reason = "该笔记仅支持在小红书 App 查看";
        item.importError = { stage: "笔记读取失败", label: "仅限 App 查看", message: item.reason };
        const sourceItem = item.sourceItem || item;
        sourceItem.importError = item.importError;
        sourceItem.duplicate_status = "failed";
        batch.failures.push({ candidateId: item.candidateId, key: item.key, url: item.url, title: item.title, message: item.reason });
        batch.nextIndex += 1;
        if (!batch.retryRun) batch.processed += 1;
        batch.pauseRequested = false;
        batch.pendingVerification = false;
        batch.phase = "paused";
        closeXhsImportReminder();
        sendXhsShellCommand("set_window_mode", { mode: "retracted" });
        stateImportResume(batch);
        return;
      }
      case "account-import-intervention-next": {
        const batch = xhsImportReminder?.batch || findXhsImportBatch(target.dataset.taskId);
        if (!batch || batch.phase !== "consecutive_failures") return;
        batch.pauseRequested = false;
        batch.consecutiveReadFailures = 0;
        batch.phase = "paused";
        closeXhsImportReminder();
        stateImportResume(batch);
        return;
      }
      case "account-import-xhs-retry": {
        const batch = findXhsImportBatch(target.dataset.taskId);
        if (!batch?.items || !["failed", "partial"].includes(batch.phase) || !batch.failures.length) return;
        batch.retryRequested = true;
        S.accountImport = batch.state;
        return stateImportResume(batch);
      }
      case "account-import-bili-continue": {
        const batch = S.accountImportBatches.get(target.dataset.source);
        if (!batch || batch.source === "xiaohongshu") return;
        S.accountImport = batch.state;
        return submitAccountImport();
      }
      case "account-import-bili-retry": {
        const batch = S.accountImportBatches.get(target.dataset.source);
        if (!batch || batch.source === "xiaohongshu" || batch.phase !== "failed" || !batch.failures.length) return;
        batch.retryRequested = true;
        S.accountImport = batch.state;
        return submitAccountImport();
      }
      case "account-import-bili-end": {
        const batch = S.accountImportBatches.get(target.dataset.source);
        if (!batch || batch.source === "xiaohongshu" || !["paused", "needs_login", "needs_verification", "platform_limit"].includes(batch.phase)) return;
        batch.phase = "stopped";
        batch.reason = "已结束，未提交条目未导入";
        for (const item of batch.items.slice(batch.nextIndex)) {
          if (item.status === "not_submitted" || item.status === "pending") {
            item.status = "not_submitted";
            item.sourceItem.duplicate_status = item.originalDuplicateStatus;
          }
        }
        renderAccountImportProgress();
        return;
      }
      case "account-import-reconcile":
        return target.dataset.source === "xiaohongshu"
          ? reconcileXhsUnknown(target.dataset.candidateId)
          : reconcileBilibiliUnknown(target.dataset.source, target.dataset.candidateId);
      case "account-import-rescan": {
        const source = target.dataset.source;
        if (source === "xiaohongshu") {
          const batch = findXhsImportBatch(target.dataset.taskId || xhsImportReminder?.batch?.taskId);
          if (batch) {
            if (batch.rescanInProgress) return;
            if (xhsImportReminder?.batch === batch) closeXhsImportReminder();
            S.accountImportRescanBatch = batch;
          } else {
            const task = findXhsTask(target.dataset.taskId);
            if (task) {
              S.accountImportBatches.delete(xhsTaskKey(task));
              const batch = findXhsImportBatch();
              if (batch) {
                if (batch.rescanInProgress) return;
                S.accountImportRescanBatch = batch;
              }
            }
          }
        } else {
          S.accountImportBatches.delete(source);
        }
        S.accountImport = null;
        return startAccountImport(source);
      }
      case "account-import-batch-confirm": {
        const batch = target.dataset.taskId && target.dataset.source === "xiaohongshu"
          ? findXhsTask(target.dataset.taskId) : S.accountImportBatches.get(target.dataset.source);
        if (batch?.completedTimer) clearTimeout(batch.completedTimer);
        if (batch?.source === "xiaohongshu") S.accountImportBatches.delete(xhsTaskKey(batch));
        else S.accountImportBatches.delete(target.dataset.source);
        return renderAccountImportProgress();
      }
      case "account-import-view-tasks":
        $("#account-import-progress-dialog").hidden = true;
        return go("tasks");
      case "account-import-xhs-open-browser":
        return sendXhsShellCommand("set_window_mode", { mode: "full" });
      case "open-xhs-browser":
        return withButtonBusy("open-xhs-browser", target, "正在打开…", async () => {
          try {
            const result = await requestDesktopShell("xiaohongshu", "open_browser", null, {}, { accepted: XHS_SESSION_STATUSES });
            await saveXhsScanSession(result, { phase: "checking_login" });
          } catch (error) {
            toast(error.message);
          }
        });
      case "account-import-select-visible": {
        const state = S.accountImport;
        const canSelect = state && (state.step === "candidates"
          || (state.source !== "xiaohongshu" && state.step === "scanning" && (state.candidates || []).length > 0));
        if (!canSelect) return;
        const visible = visibleAccountImportCandidates(state).filter(
          (item) => item.selectable !== false && (!state.onlyNew || item.duplicate_status === "new"),
        );
        const ids = visible.map((item) => accountImportCandidateKey(state, item)).filter(Boolean);
        const allSelected = ids.length > 0 && ids.every((id) => state.selected.has(id));
        ids.forEach((id) => allSelected ? state.selected.delete(id) : state.selected.add(id));
        return syncAccountImportSelectionUi();
      }
      case "account-import-progress-open":
        $("#account-import-progress-dialog").hidden = false;
        S.accountImportBatches.forEach((batch) => {
          if (batch.completedTimer) clearTimeout(batch.completedTimer);
          batch.completedTimer = null;
        });
        renderAccountImportProgress();
        return $("#account-import-progress-close").focus();
      case "account-import-progress-close":
        $("#account-import-progress-dialog").hidden = true;
        return $("#account-import-progress").focus();
      case "account-import-reopen": {
        const batch = target.dataset.source === "xiaohongshu"
          ? findXhsTask(target.dataset.taskId) : S.accountImportBatches.get(target.dataset.source);
        if (!batch) return;
        S.accountImport = batch.state;
        if (batch.phase === "scan_complete") S.accountImportBatches.delete(xhsTaskKey(batch));
        $("#account-import-progress-dialog").hidden = true;
        renderAccountImportProgress();
        return renderAccountImport();
      }
      case "account-import-submit": return submitAccountImport();
      case "intake-query": return intakeQuery();
      case "intake-clear":
        $("#intake-links").value = ""; invalidateIntakePreview(); renderIntakeCount(); renderIntakeControls();
        return toast("已清空");
      case "intake-submit": return intakeSubmit();
      case "import-settings-confirm": finishImportSettings(true); return;
      case "import-settings-cancel": finishImportSettings(false); return;
      case "confirm-cancel": closeConfirmation(); return;
      case "access-token-reveal":
        return requestConfirmation("显示访问令牌？持有令牌的设备都能读写知识库。", "显示", async () => {
          await withSettingsBusy("access-token-reveal", async () => {
            try { S.accessToken = (await api("/access/token")).token; renderSettingsPane(); }
            catch (error) { toast(error.message); }
          });
        });
      case "access-token-reset":
        return requestConfirmation("重置后所有远程设备需要重新输入令牌，确定重置？", "重置", async () => {
          await withSettingsBusy("access-token-reset", async () => {
            try {
              const result = await post("/access/token/reset");
              S.accessToken = S.accessToken ? result.token : null;
              S.accessTokenVersion += 1;
              renderSettingsPane();
              toast("访问令牌已重置");
            } catch (error) { toast(error.message); }
          });
        });
      case "access-host":
        S.accessHost = target.dataset.host;
        return renderSettingsPane();
      case "confirm-submit": {
        const action = S.confirmAction;
        const value = S.confirmPrompt ? $("#confirm-dialog-input").value : undefined;
        closeConfirmation();
        if (action) await action(value);
        return;
      }
      case "model-candidate": {
        const input = $(`[data-model-picker='${target.dataset.settingKey}']`, $("#set-pane"));
        selectModelCandidate(input, target.dataset.modelValue);
        if (S.settingsSection === "model") {
          if (["rerank", "embedding"].includes(S.modelTab)) S.retrievalTests[S.modelTab] = null;
          captureModelTabDraft();
        }
        return;
      }
      /* 11-22 R5：双主动作——先关弹窗再执行分流；dismiss 不执行任何分流。 */
      case "triage-import": {
        const action = S.triageImportAction;
        closeTriageConfirmation();
        trackUsage({ triage_continue_count: 1 });
        if (action) await action();
        return;
      }
      case "triage-discard": {
        const action = S.triageDiscardAction;
        closeTriageConfirmation();
        trackUsage({ triage_discard_count: 1 });
        if (action) await action();
        return;
      }
      case "triage-dismiss": dismissTriage(); return;
      /* 图二 */
      case "jobs-refresh": {
        const refreshed = await syncJobsAfterMutation({ quiet: true });
        return toast(refreshed ? "任务列表已刷新" : "任务列表刷新失败，保留现有数据");
      }
      case "jobs-edit":
        S.jobEditMode = !S.jobEditMode;
        if (!S.jobEditMode) S.selectedJobs.clear();
        return syncJobsSelectionUi();
      case "jobs-pause": return jobAction("pause");
      case "jobs-resume": return jobAction("resume");
      case "jobs-retry": return jobAction("retry");
      case "jobs-delete": return jobAction("delete");
      case "job-delete":
        return requestConfirmation("确认删除这条任务？", "删除", () => jobAction("delete", target.dataset.jobId));
      case "jobs-select-all": {
        // R10：范围 = 当前筛选结果（去重后的代表任务）；父集子项一并计入，不重复计数。
        const visible = visibleJobIds();
        const allPicked = visible.length > 0 && visible.every((id) => S.selectedJobs.has(id));
        visible.forEach((id) => (allPicked ? S.selectedJobs.delete(id) : S.selectedJobs.add(id)));
        return syncJobsSelectionUi();
      }
      case "job-expand": {
        // R3：展开父集只补前 4 条，已展开数量在状态刷新后不回缩。
        const key = target.dataset.groupKey;
        if (expandedCollections.has(key)) expandedCollections.delete(key);
        else {
          expandedCollections.add(key);
          if (!jobViewLimit.has(key)) jobViewLimit.set(key, JOB_PAGE_SIZE);
        }
        return syncJobCollectionGroup(key);
      }
      case "job-expand-more": {
        const key = target.dataset.groupKey;
        jobViewLimit.set(key, (jobViewLimit.get(key) || JOB_PAGE_SIZE) + JOB_PAGE_SIZE);
        return syncJobCollectionGroup(key);
      }
      case "job-group-pause": {
        const key = target.dataset.groupKey;
        if (jobsBatchBusy || !jobCollections().some((item) => item.key === key)) return;
        jobsBatchBusy = true;
        jobGroupBusyAction = { key, action: "pause" };
        syncJobGroupPending(key);
        try {
          const result = await post(`/job-collections/${encodeURIComponent(key)}/pause`);
          await syncJobsAfterMutation();
          toast(`已暂停 ${result.paused} 项${result.skipped ? `，跳过 ${result.skipped} 项` : ""}`);
        } catch (error) { toast(error.message); }
        finally {
          jobsBatchBusy = false;
          jobGroupBusyAction = null;
          syncJobGroupPending(key);
        }
        return;
      }
      case "job-group-delete": {
        const key = target.dataset.groupKey;
        const group = jobCollections().find((item) => item.key === key);
        if (!group) return;
        return requestConfirmation(
          `确认删除整个合集（${group.jobs.length} 项任务）？已生成的知识库内容与归档会保留`,
          "删除",
          async () => {
            if (jobsBatchBusy) return;
            jobsBatchBusy = true;
            jobGroupBusyAction = { key, action: "delete" };
            syncJobGroupPending(key);
            try {
              const result = await post(`/job-collections/${encodeURIComponent(key)}/delete`);
              await syncJobsAfterMutation();
              toast(`已删除 ${result.deleted} 项${result.cancelled ? `，其中 ${result.cancelled} 项先取消` : ""}`);
            } catch (error) { toast(error.message); }
            finally {
              jobsBatchBusy = false;
              jobGroupBusyAction = null;
              syncJobGroupPending(key);
            }
          });
      }
      case "job-stage": {
        // R6：展开才拉真实阶段事件，不预先伪造阶段。
        const id = target.dataset.jobId;
        if (expandedJobs.has(id)) { expandedJobs.delete(id); return syncJobRowStage(id); }
        expandedJobs.add(id);
        if (jobEvents.has(id)) return syncJobRowStage(id);
        syncJobRowStage(id);
        return loadJobStages(id);
      }
      case "job-open": {
        const job = S.jobs.find((item) => item.id === target.dataset.jobId);
        const contentId = job?.content_id || idOf(S.history.find((entry) => entry?.job?.id === job?.id) || {});
        if (contentId) {
          S.contentReturn = { route: "tasks", jobFilter: S.jobFilter, scrollTop: $("#jobs-list").scrollTop };
          S.quickContext = null;
          go("content"); return openContent(contentId);
        }
        return toast("该任务还没有生成可查看的内容");
      }
      case "job-settings":
        S.settingsSection = target.dataset.section === "asr" ? "model" : target.dataset.section;
        if (target.dataset.section === "asr") S.modelTab = "speech";
        return go("settings");
      case "job-pause":
        return runJobRowAction(target.dataset.jobId, "正在暂停…",
          async () => {
            const r = await post(`/jobs/${target.dataset.jobId}/pause`, {});
            trackUsage({ job_pause_resume_count: 1 });
            return r;
          },
          ({ state }) => state === "paused" ? "已暂停" : `当前状态：${JOB_STATE_LABEL[state] || state}`);
      case "job-start":
        return runJobRowAction(target.dataset.jobId, "正在切换…",
          async () => {
            const r = await post(`/jobs/${target.dataset.jobId}/switch`, {});
            trackUsage({ job_preempt_switch_count: 1 });
            return r;
          },
          ({ state, activeBefore, queue }) => {
            const message = state === "waiting" ? "已移到队首"
              : state === "running" ? "已开始处理"
                : `当前状态：${JOB_STATE_LABEL[state] || state}`;
            const oldJobReturned = activeBefore && activeBefore !== target.dataset.jobId
              && queue?.items?.some((item) => item.job_id === activeBefore);
            return oldJobReturned ? `${message}，原任务已回队列` : message;
          });
      case "job-resume":
        return runJobRowAction(target.dataset.jobId, "正在恢复…",
          async () => {
            const r = await post(`/jobs/${target.dataset.jobId}/resume`, {});
            trackUsage({ job_pause_resume_count: 1 });
            return r;
          },
          ({ state }) => state === "waiting" ? "已重新排队"
            : state === "running" ? "已开始处理"
              : `当前状态：${JOB_STATE_LABEL[state] || state}`);
      case "job-retry":
        return runJobRowAction(target.dataset.jobId, "正在重试…",
          async () => {
            const r = await post(`/jobs/${target.dataset.jobId}/retry`, {});
            trackUsage({ job_manual_retry_count: 1 });
            return r;
          },
          ({ result }) => {
            const retriedId = result?.job?.id;
            const retried = (S.jobs || []).find((item) => item.id === retriedId);
            if (!retried) return "状态刷新成功，但新任务未出现在列表中";
            const state = jobState(retried).key;
            return state === "waiting" ? "已重新排队"
              : state === "running" ? "已开始处理"
                : `当前状态：${JOB_STATE_LABEL[state] || state}`;
          });
      /* 图三 */
      case "lib-collection-back": S.libCollection = null; return renderLibrary();
      case "lib-refresh": {
        closeLibraryMoreMenu();
        const refreshed = await syncLibraryData({ quiet: true });
        return toast(refreshed ? "知识库已刷新" : "知识库刷新失败，保留现有数据");
      }
      case "lib-more-menu":
        S.libMoreOpen = !S.libMoreOpen;
        if (!S.libMoreOpen) S.libCardDisplayOpen = false;
        closeLibraryGroupMenu();
        closeLibraryFilterPanel();
        return renderLibraryToolbar();
      case "lib-card-display-toggle":
        S.libCardDisplayOpen = !S.libCardDisplayOpen;
        return renderCardDisplaySubmenu();
      case "lib-card-meta-toggle": {
        const field = target.dataset.cardMetaField;
        if (!field || !(field in S.libCardMetaVisible)) return;
        S.libCardMetaVisible[field] = !S.libCardMetaVisible[field];
        localStorage.setItem("kb.libCardMetaVisible", JSON.stringify(S.libCardMetaVisible));
        return renderLibrary();
      }
      case "lib-domain-others-toggle":
        S.libDomainShowOthers = !S.libDomainShowOthers;
        return renderLibraryGroupFilters();
      case "lib-view-menu":
        openPopmenu(target, [
          { label: "封面", act: "lib-view-set", arg: "cover" },
          { label: "简介", act: "lib-view-set", arg: "intro" },
        ]);
        return;
      case "lib-view-set":
        if (S.libView !== (target.dataset.arg === "intro" ? "intro" : "cover")) S.libCoverResetPending = true;
        if (S.libView !== (target.dataset.arg === "intro" ? "intro" : "cover")) S.libCoverResetPending = true;
        S.libView = target.dataset.arg === "intro" ? "intro" : "cover";
        localStorage.setItem("kb.libView", S.libView);
        closePopmenu();
        return renderLibrary();
      case "lib-trash": case "trash-refresh": {
        closeLibraryMoreMenu();
        const loadSequence = ++trashLoadSequence;
        S.trashLoading = true;
        S.trashLoadFailed = false;
        go("trash");
        return (async () => {
          try {
            const trash = await api("/trash");
            if (loadSequence !== trashLoadSequence) return;
            S.trash = trash;
            S.trashLoading = false;
            if (S.route === "trash") renderTrash();
          } catch (error) {
            if (loadSequence !== trashLoadSequence) return;
            S.trashLoading = false;
            S.trashLoadFailed = true;
            if (S.route === "trash") renderTrash();
            toast(`回收站读取失败：${error.message}`);
          }
        })();
      }
      case "lib-total":
        S.starredOnly = false;
        S.libCollection = null;
        closeLibraryGroupMenu();
        return renderLibrary();
      case "lib-group-menu-toggle":
        if (S.libGroupMenu === target.dataset.kind) closeLibraryGroupMenu();
        else {
          closeLibraryGroupMenu();
          S.libGroupMenu = target.dataset.kind;
        }
        return renderLibraryGroupFilters();
      case "lib-group-select": {
        const selectedIds = target.dataset.kind === "domain" ? S.activeDomainIds
          : target.dataset.kind === "tag" ? S.activeTagIds : S.activePurposeCodes;
        const index = selectedIds.indexOf(target.dataset.id);
        if (index >= 0) selectedIds.splice(index, 1);
        else {
          selectedIds.push(target.dataset.id);
          const counter = {
            domain: "lib_filter_domain_count", tag: "lib_filter_tag_count",
            purpose: "lib_filter_purpose_count",
          }[target.dataset.kind];
          if (counter) trackUsage({ [counter]: 1 });
        }
        S.libCollection = null;
        return renderLibrary();
      }
      case "lib-group-clear":
        if (target.dataset.kind === "domain") S.activeDomainIds = [];
        else if (target.dataset.kind === "tag") S.activeTagIds = [];
        else S.activePurposeCodes = [];
        S.libCollection = null;
        return renderLibrary();
      case "lib-filter-clear-all":
        S.activeDomainIds = []; S.activeTagIds = []; S.activePurposeCodes = [];
        S.starredOnly = false;
        S.libFilters = { platform: null, kind: null, duration: null, introduction: null };
        S.libFilterDimension = null; S.libFilterOpen = false; S.libCollection = null;
        closeLibraryGroupMenu();
        return renderLibrary();
      case "lib-groups-open":
        closeLibraryMoreMenu();
        S.libManageScrollTop = $("#lib-grid").scrollTop;
        S.libManageOpen = true;
        closeLibraryGroupMenu();
        closePopmenu();
        return renderLibrary();
      case "lib-groups-back":
        S.libManageOpen = false;
        renderLibrary();
        $("#lib-grid").scrollTop = S.libManageScrollTop;
        S.libGridScrollTop = S.libManageScrollTop;
        return;
      case "lib-filter":
        S.libFilterOpen = !S.libFilterOpen;
        if (!S.libFilterOpen) S.libFilterDimension = null;
        renderFilterPanel();
        return renderLibraryToolbar();
      case "lib-edit":
        S.libEditMode = !S.libEditMode;
        if (!S.libEditMode) S.selectedContents.clear();
        return syncLibrarySelectionUi();
      case "lib-select-all": {
        const visibleIds = visibleLibraryContentIds();
        const allSelected = visibleIds.length > 0 && visibleIds.every((id) => S.selectedContents.has(id));
        visibleIds.forEach((id) => (allSelected ? S.selectedContents.delete(id) : S.selectedContents.add(id)));
        return syncLibrarySelectionUi();
      }
      case "lib-batch-copy": {
        const ids = Array.from(S.selectedContents);
        if (!ids.length) return;
        closePopmenu();
        return openGroupPick(ids);
      }
      case "lib-delete": {
        const ids = Array.from(S.selectedContents);
        if (!ids.length) return toast("请先勾选内容");
        const visibleSet = new Set(visibleLibraryContentIds());
        const hiddenCount = ids.filter((id) => !visibleSet.has(id)).length;
        const message = hiddenCount > 0
          ? `确认将 ${ids.length} 条内容移入回收站？（其中 ${hiddenCount} 条不在当前筛选范围）`
          : `确认将 ${ids.length} 条内容移入回收站？`;
        return requestConfirmation(message, "移入回收站", async () => {
          await withContentDeleteBusy(ids, $("#lib-delete-btn"), "删除中…", async () => {
            toast(`正在将 ${ids.length} 条内容移入回收站…`, { sticky: true });
            const report = await runLibraryBatches(ids, (batchIds) =>
              post("/contents/batch-delete", { ids: batchIds }));
            invalidateContentSnapshots(report.succeeded, "batch-delete");
            S.selectedContents.clear();
            report.failed.forEach((item) => S.selectedContents.add(item.id));
            await Promise.all([refresh("history"), refresh("trash")]);
            renderLibrary();
            toast(`已移入回收站 ${report.succeeded.length} 条，跳过 ${report.skipped.length} 条，失败 ${report.failed.length} 条`);
          });
        });
      }
      case "lib-group-create": {
        return requestProductPrompt("新标签名称", "名称", "", async (name) => {
          if (!name.trim()) return;
          try {
            await post("/tags", { name: name.trim() });
            await refresh("tags");
            renderLibrary();
            toast("已创建");
          } catch (error) { toast(error.message); }
        });
      }
      case "lib-group-rename": {
        closePopmenu();
        const [kind, id] = (target.dataset.arg || "").split(":", 2);
        const groups = S.tags;
        const group = groups.find((item) => item.id === id);
        if (!group) return;
        return requestProductPrompt("重命名标签", "名称", group.name, async (name) => {
          if (!name.trim()) return;
          try {
            await patch(`/tags/${group.id}`, { name: name.trim() });
            await Promise.all([refresh("history"), refresh("tags")]);
            renderLibrary();
            toast("已重命名");
          } catch (error) { toast(error.message); }
        });
      }
      case "lib-group-delete": {
        closePopmenu();
        const [kind, id] = (target.dataset.arg || "").split(":", 2);
        const groups = S.tags;
        const group = groups.find((item) => item.id === id);
        if (!group) return;
        return requestConfirmation(
          `确认删除标签「${group.name}」？内容会保留在总库。`,
          "删除分组",
          async () => {
            try {
              await del(`/tags/${group.id}`);
              S.activeTagIds = S.activeTagIds.filter((id) => id !== group.id);
              await Promise.all([refresh("history"), refresh("tags")]);
              renderLibrary();
              toast("已删除");
            } catch (error) { toast(error.message); }
          });
      }
      case "lib-group-more": {
        const kind = target.dataset.kind;
        const groupId = target.dataset.id;
        openPopmenu(target, [
          { label: "重命名", act: "lib-group-rename", arg: `${kind}:${groupId}` },
          { label: "删除", act: "lib-group-delete", arg: `${kind}:${groupId}` },
        ]);
        return;
      }
      case "group-pick-close":
        return closeGroupPickModal();
      case "group-pick-kind":
        if (S.groupPick) {
          const allowed = S.groupPick.allowedKinds || ["purpose", "tag", "domain"];
          S.groupPick.kind = allowed.includes(target.dataset.kind)
            ? target.dataset.kind : allowed[0];
          renderGroupPickModal();
        }
        return;
      case "group-pick-submit":
        return submitGroupPick();
      case "group-pick-reset-domains":
        if (S.groupPick) {
          S.groupPick.resetDomains = !S.groupPick.resetDomains;
          if (S.groupPick.resetDomains) S.groupPick.changes.domain.clear();
          renderGroupPickModal();
        }
        return;
      case "lib-batch-edit":
        return openGroupPick(Array.from(S.selectedContents));
      case "lib-set-starred":
        return applyLibraryStarOperation(true);
      case "lib-unset-starred":
        return applyLibraryStarOperation(false);
      case "lib-batch-retry":
        return retryLibraryBatch();
      case "lib-starred-filter":
        S.starredOnly = !S.starredOnly;
        S.libCollection = null;
        return renderLibrary();
      case "ai-triage-open": {
        const ids = visibleLibraryContentIds();
        const hasFilter = ids.length !== S.history.length;
        return openAiTriage(ids, !hasFilter);
      }
      case "ai-triage-open-selected":
        return openAiTriage(Array.from(S.selectedContents), false);
      case "lib-ask-selected":
        return startAskWithContents(Array.from(S.selectedContents));
      case "doc-ask":
        return startAskWithContents(S.contentId ? [S.contentId] : []);
      case "ai-triage-exit":
        return aiTriageExit();
      case "ai-triage-scope-toggle":
        S.aiTriage.scopeExpanded = !S.aiTriage.scopeExpanded;
        return renderAiTriage();
      case "ai-triage-scope-mode":
        return aiTriageApplyScopeMode(target.dataset.aiTriageMode);
      case "ai-triage-scope-group": {
        const id = target.dataset.aiTriageGroupId;
        if (S.aiTriage.scopeGroupIds.has(id)) S.aiTriage.scopeGroupIds.delete(id);
        else S.aiTriage.scopeGroupIds.add(id);
        return renderAiTriage();
      }
      case "ai-triage-scope-all":
        aiTriageScopeEntries().forEach((entry) => S.aiTriage.scopeContents.add(idOf(entry)));
        return renderAiTriageSetup();
      case "ai-triage-scope-clear":
        S.aiTriage.scopeContents.clear();
        return renderAiTriageSetup();
      case "ai-triage-kind-switch":
        return aiTriageSetKind(target.dataset.aiTriageKind);
      case "ai-triage-domain-mode":
        if (["append", "replace"].includes(target.dataset.mode)) {
          S.aiTriage.domainMode = target.dataset.mode;
          renderAiTriage();
        }
        return;
      case "ai-triage-targets-all":
        return aiTriageSelectAllExistingGroups();
      case "ai-triage-targets-clear": {
        const draft = aiTriageCurrentDraft();
        draft.existingIds.clear();
        draft.newGroups = [];
        draft.candidates.forEach((candidate) => { candidate.selected = false; });
        return renderAiTriage();
      }
      case "ai-triage-existing-toggle":
        return aiTriageToggleExistingGroup(target.dataset.aiTriageGroupId);
      case "ai-triage-target-remove":
        return aiTriageRemoveTarget(target.dataset.aiTriageTargetId);
      case "ai-triage-create-open": {
        const draft = aiTriageCurrentDraft();
        draft.creating = true;
        renderAiTriage();
        return $("#ai-triage-create-name").focus();
      }
      case "ai-triage-create-confirm":
        return aiTriageCreateGroup();
      case "ai-triage-create-cancel": {
        const draft = aiTriageCurrentDraft();
        draft.creating = false;
        draft.createName = "";
        return renderAiTriage();
      }
      case "ai-triage-suggest":
        return aiTriageSuggest();
      case "ai-triage-suggest-cancel":
        return aiTriageCancelSuggest();
      case "ai-triage-cand-edit": {
        const draft = aiTriageCurrentDraft();
        const candidateId = target.dataset.aiTriageCandidateId;
        const candidate = draft.candidates.find((item) => item.id === candidateId);
        if (candidate && !candidate._savedName && String(candidate.name || "").trim()) {
          candidate._savedName = String(candidate.name).trim().slice(0, 120);
        }
        draft.editingCandidateId = candidateId;
        return renderAiTriage();
      }
      case "ai-triage-cand-save": {
        const draft = aiTriageCurrentDraft();
        const candidateId = target.dataset.aiTriageCandidateId || draft.editingCandidateId;
        const candidate = draft.candidates.find((item) => item.id === candidateId);
        if (candidate) {
          const cleanName = String(candidate.name || "").trim().slice(0, 120);
          if (!cleanName) return toast("组名不能为空");
          candidate.name = cleanName;
          candidate._savedName = cleanName;
          candidate.criterion = String(candidate.criterion || "").trim().slice(0, 120);
        }
        draft.editingCandidateId = null;
        return renderAiTriage();
      }
      case "ai-triage-cand-remove": {
        const draft = aiTriageCurrentDraft();
        const candidateId = target.dataset.aiTriageCandidateId;
        const candidate = draft.candidates.find((item) => item.id === candidateId);
        if (candidate?.selected) setAiTriageCandidateSelected(candidateId, false);
        draft.candidates = draft.candidates.filter((item) => item.id !== candidateId);
        return renderAiTriage();
      }
      case "ai-triage-preview-start":
        return aiTriageStartPreview();
      case "ai-triage-back":
        return aiTriageBackToSetup();
      case "ai-triage-stop":
        return aiTriageStop();
      case "ai-triage-bucket":
        return aiTriageActivateBucket(target.dataset.aiTriageBucket);
      case "ai-triage-group-all": case "ai-triage-group-none": {
        const review = S.aiTriage.review;
        if (review.applying || review.applyPending) return;
        const groupId = String(review.activeBucket || "").slice("group:".length);
        const matches = review.matchesByGroup.get(groupId);
        const assignments = review.assignments.get(groupId);
        matches.forEach((_match, id) => {
          review.assignmentOverrides.add(`${groupId}\u0000${id}`);
          if (act === "ai-triage-group-all") assignments.add(id);
          else assignments.delete(id);
        });
        $$("input[data-act='ai-triage-item-pick']", aiTriagePanel(review.activeBucket)).forEach((input) => {
          input.checked = assignments.has(input.dataset.aiTriageContentId);
        });
        return renderAiTriageReviewStats();
      }
      case "ai-triage-manual-add": {
        const groupId = String(S.aiTriage.review.activeBucket || "").slice("group:".length);
        return aiTriageOpenManualMenu(target, groupId);
      }
      case "ai-triage-manual-add-item": case "ai-triage-assign-item": {
        const assignment = S.aiTriage.popmenuAssignments.get(target.dataset.arg);
        if (!assignment) return;
        return aiTriageAssignContent(assignment.groupId, assignment.contentId);
      }
      case "ai-triage-quick-assign":
        return aiTriageAssignContent(target.dataset.aiTriageGroupId, target.dataset.aiTriageContentId);
      case "ai-triage-assign-menu":
        return aiTriageOpenAssignMenu(target, target.dataset.aiTriageContentId);
      case "ai-triage-retry-failed":
        return aiTriageRetryFailed();
      case "ai-triage-continue":
        return aiTriageContinue();
      case "ai-triage-apply":
        return aiTriageApply();
      case "ai-triage-apply-check":
        return aiTriageCheckApply();
      case "ai-triage-settings":
        return aiTriageOpenSettings();
      case "ai-triage-view-applied":
        return aiTriageViewApplied(target.dataset.aiTriageKind, target.dataset.aiTriageGroupId);
      case "ai-triage-continue-direct": {
        const action = S.aiTriage?.confirmContinueDirect;
        closeConfirmation();
        if (action) action();
        return;
      }
      case "ai-triage-content-open":
        return aiTriageOpenContent(target.dataset.aiTriageContentId);
      case "lib-filter-dim":
        S.libFilterDimension = target.dataset.dim;
        return renderFilterPanel();
      case "lib-filter-back":
        S.libFilterDimension = null;
        return renderFilterPanel();
      case "lib-filter-value": {
        if (target.disabled || (target.dataset.dim === "kind" && target.dataset.value === "web")) return;
        const activating = S.libFilters[target.dataset.dim] !== target.dataset.value;
        S.libFilters[target.dataset.dim] = activating ? target.dataset.value : null;
        S.libCollection = null;
        if (activating) {
          trackUsage({
            [target.closest("#lib-group-toolbar") ? "lib_filter_platform_icon_count" : "lib_filter_4d_count"]: 1,
          });
        }
        return renderLibrary();
      }
      case "lib-filter-clear":
        S.libFilters = { platform: null, kind: null, duration: null, introduction: null };
        S.libFilterDimension = null;
        S.libCollection = null;
        return renderLibrary();
      case "trash-back": return go("library");
      case "job-embedding-retry": {
        const id = target.dataset.id;
        if (jobsBatchBusy || jobActionsInFlight.has(id)) return;
        jobActionsInFlight.set(id, "提交中…");
        syncJobRowPending(id);
        try {
          await post(`/jobs/${id}/embedding/retry`, {});
          await refresh("jobs");
          syncJobRowStage(id);
          toast("已重新提交嵌入");
        } catch (error) {
          toast(error.message);
        } finally {
          jobActionsInFlight.delete(id);
          syncJobRowPending(id);
        }
        return;
      }
      case "trash-restore-all": {
        if (S.trashBusyAction || S.trashBusyItem || !(S.trash || []).length) return;
        S.trashBusyAction = "restore";
        renderTrash();
        try {
          const result = await post("/trash/restore-all", {});
          invalidateContentSnapshots("all", "trash-restore-all");
          await Promise.all([refresh("history"), refresh("trash")]);
          const succeeded = Number(result?.succeeded || 0);
          const failedCount = Array.isArray(result?.failed) ? result.failed.length : 0;
          toast(failedCount ? `已恢复 ${succeeded} 条，失败 ${failedCount} 条` : `已恢复 ${succeeded} 条`);
        } catch (error) {
          toast(error.message);
        } finally {
          S.trashBusyAction = null;
          renderTrash();
        }
        return;
      }
      case "trash-purge-all": {
        if (S.trashBusyAction || S.trashBusyItem || !(S.trash || []).length) return;
        return requestConfirmation("确认彻底删除回收站全部内容？对应归档文件也会一并删除，且无法恢复", "全部删除", async () => {
          if (S.trashBusyAction || S.trashBusyItem) return;
          S.trashBusyAction = "purge";
          renderTrash();
          try {
            const result = await post("/trash/purge-all", {});
            invalidateContentSnapshots("all", "trash-purge-all");
            await Promise.all([refresh("history"), refresh("trash")]);
            const succeeded = Number(result?.succeeded || 0);
            const failedCount = Array.isArray(result?.failed) ? result.failed.length : 0;
            toast(failedCount ? `已彻底删除 ${succeeded} 条，失败 ${failedCount} 条` : `已彻底删除 ${succeeded} 条`);
          } catch (error) {
            toast(error.message);
          } finally {
            S.trashBusyAction = null;
            renderTrash();
          }
        });
      }
      case "trash-restore": {
        const id = target.dataset.id;
        await withTrashItemBusy(id, "restore", async () => {
          try {
            await post(`/contents/${id}/restore`, {});
            invalidateContentSnapshots([id], "content-restore");
            await Promise.all([refresh("history"), refresh("trash")]);
            toast("已恢复");
          } catch (error) { toast(error.message); }
        });
        return;
      }
      case "trash-purge": {
        if (S.trashBusyAction || S.trashBusyItem) return;
        const id = target.dataset.id;
        const title = contentOf((S.trash || []).find((item) => idOf(item) === id))?.title || "这条内容";
        return requestConfirmation(`确认彻底删除「${title}」？归档文件也会一并删除，且无法恢复`, "彻底删除", async () => {
          await withTrashItemBusy(id, "purge", async () => {
            try {
              await del(`/contents/${id}/purge`);
              invalidateContentSnapshots([id], "content-purge");
              await Promise.all([refresh("history"), refresh("trash")]);
              toast("已彻底删除");
            } catch (error) { toast(error.message); }
          });
        });
      }
      case "tag-delete": {
        const item = S.tags.find((entry) => entry.id === target.dataset.arg);
        return requestConfirmation(`确认删除${item?.name ? `「${item.name}」` : "标签"}？`, "删除", async () => {
          try {
            await del(`/tags/${target.dataset.arg}`);
            await Promise.all([refresh("history"), refresh("tags")]); renderLibrary();
            toast("已删除");
          } catch (error) { toast(error.message); }
        });
      }
      case "tag-more": return toast(`共 ${S.tags.length} 个标签`);
      case "tile-more": {
        const contentId = target.dataset.contentId;
        const currentPurposes = contentOf(S.historyById.get(contentId)).purposes || [];
        return openPopmenu(target, [
          {
            label: "选择用处",
            icon: "i-purpose-pick",
            submenu: PURPOSE_OPTIONS.map((opt) => ({
              label: opt.name,
              act: "tile-toggle-purpose",
              arg: `${contentId}:${opt.id}`,
              dot: opt.id,
              selected: currentPurposes.includes(opt.id),
            })),
          },
          { label: "选择分组", act: "tile-edit-groups", arg: contentId, icon: "i-folder-pick" },
          { label: "复制来源链接", act: "tile-copy", arg: contentId, icon: "i-link" },
          { divider: true },
          { label: "删除", act: "tile-delete", arg: contentId, icon: "i-trash", danger: true },
        ]);
      }
      case "tile-toggle-purpose": {
        const raw = target.dataset.arg || "";
        const sep = raw.lastIndexOf(":");
        if (sep <= 0) return;
        return toggleContentPurpose(raw.slice(0, sep), raw.slice(sep + 1), target);
      }
      case "tile-edit-groups":
        closePopmenu();
        return openGroupPick([target.dataset.arg], { scope: "group" });
      case "tile-star":
        return toggleContentStar(target.dataset.contentId);
      case "doc-star":
        return toggleContentStar(S.contentId);
      case "tile-open":
        S.quickContext = currentQuickContext();
        go("content");
        return openContent(target.dataset.arg);
      case "tile-copy": {
        const entry = S.history.find((item) => idOf(item) === target.dataset.arg);
        const url = contentOf(entry).access_url || contentOf(entry).canonical_url || "";
        if (!url) return toast("该内容没有来源链接");
        try {
          await copyToClipboard(url);
          toast("已复制来源链接");
        } catch (error) {
          toast(`复制来源链接失败：${error.message}`);
        }
        return;
      }
      case "tile-delete": {
        const deletedId = target.dataset.arg;
        return requestConfirmation("确认移入回收站？", "移入回收站", async () => {
          await withContentDeleteBusy([deletedId], target, "删除中…", async () => {
            try {
              await del(`/contents/${deletedId}`);
              invalidateContentSnapshots([deletedId], "content-delete");
              S.selectedContents.delete(deletedId);
              await refresh("history");
              renderLibrary();
              toast("已移入回收站");
            } catch (error) { toast(error.message); }
          });
        });
      }
      /* 图四 */
      case "answer-sources": {
        const ids = sourceRefs.get(target.dataset.sourceKey) || [];
        const items = ids.map((id) => {
          const matched = S.history.find((entry) => idOf(entry) === id);
          return { label: matched ? (contentOf(matched).title || id) : `内容 · ${String(id).slice(-8)}`, act: "source-open", arg: id };
        });
        openPopmenu(target, items.length ? items : [{ label: "暂无来源内容", act: "noop" }]);
        $("#popmenu").classList.add("is-sources");
        return;
      }
      case "source-open": {
        const contentId = target.dataset.arg;
        if (!contentId) return;
        closePopmenu();
        S.contentReturn = S.route === "ask"
          ? { route: "ask", sessionId: S.sessionId, scrollTop: $("#ask-stream")?.scrollTop || 0 }
          : { route: "library", scrollTop: S.libGridScrollTop };
        S.quickContext = null;
        S.quickQuery = "";
        $("#doc-quick-search").value = "";
        setDocQuickCollapsed(false);
        trackUsage({ reuse_ask_citation_open: 1 }, { reused_content_id: contentId });
        const opening = go("content", { contentId });
        const loadSequence = contentLoadSequence;
        await opening;
        if (S.route !== "content" || loadSequence !== contentLoadSequence) return;
        if (!S.contentError && !S.history.some((entry) => idOf(entry) === contentId)) {
          await refresh("history", { quiet: true });
          if (S.route !== "content" || loadSequence !== contentLoadSequence) return;
          renderQuickList();
          return locateQuickContent(contentId);
        }
        return;
      }
      case "ask-expand": return setAskState("expanded");
      case "ask-collapse": return setAskState("collapsed");
      case "ask-toggle-scope": return setAskState(S.askState === "expanded" ? "collapsed" : "expanded");
      case "ask-open-settings": return go("settings");
      case "ask-new":
        if (S.askCreating) return;
        S.askCreating = true;
        renderAsk();
        try {
          const session = await post("/ask/sessions", { title: "新会话", scope: scopePayload() });
          S.sessionId = session.id; S.sessionDetail = null; S.lastQueryId = null;
          $("#ask-talk-head").textContent = "今天 · 新会话";
          renderAskStream(); await refresh("sessions"); renderAsk(); toast("已创建新会话");
        } catch (error) { toast(error.message); }
        finally {
          S.askCreating = false;
          if (S.route === "ask") renderAsk();
        }
        return;
      case "ask-send": return askSend();
      case "ask-clear": $("#ask-input").value = ""; return;
      case "ask-stop":
        trackUsage({ ask_stop_clicked_count: 1 });
        return stopAskQuery(target.dataset.queryId);
      case "ask-continue": case "ask-retry":
        if (act === "ask-retry") trackUsage({ ask_retry_clicked_count: 1 });
        return continueAskQuery(target.dataset.queryId || S.lastQueryId);
      case "ask-query-refresh": {
        const queryId = target.dataset.queryId;
        const query = S.askQueries.get(queryId);
        if (query) void watchAskQuery(queryId, query.session_id);
        return;
      }
      case "ask-apply": {
        const kind = scopeDraftKind();
        if (!kind) return;
        S.applied = { kind, domains: new Set(S.scopeDomains), tags: new Set(S.scopeTags),
          purposes: new Set(S.scopePurposes), contents: new Set(S.scopeContents) };
        if (S.sessionId) S.askScopeOverrides.set(S.sessionId, scopePayload());
        const n = S.applied.contents.size;
        updateScopeSummary();
        return toast(n ? `已应用 ${n} 条内容` : "范围已应用");
      }
      case "ask-session-archive": {
        const id = target.dataset.sessionId;
        await withAskSessionBusy(id, "archive", async () => {
          try {
            await api(`/ask/sessions/${encodeURIComponent(id)}/archive?archived=true`, { method: "PUT" });
            if (S.sessionId === id) {
              S.sessionId = null;
              S.sessionDetail = null;
              renderAskStream();
            }
            await refresh("sessions");
            renderAsk();
            toast("已归档");
          } catch (error) { toast(error.message); }
        });
        return;
      }
      case "ask-archive-open":
        $("#ask-archive-dialog").hidden = false;
        return renderArchivedSessions();
      case "ask-archive-close":
        $("#ask-archive-dialog").hidden = true;
        return;
      case "ask-archive-restore":
        await withAskSessionBusy(target.dataset.sessionId, "restore", async () => {
          try {
            await api(`/ask/sessions/${encodeURIComponent(target.dataset.sessionId)}/archive?archived=false`, { method: "PUT" });
            await refresh("sessions");
            await renderArchivedSessions();
          } catch (error) { toast(error.message); }
        });
        return;
      case "ask-archive-delete":
        return requestConfirmation("确认删除这个会话？删除后无法恢复。", "删除", async () => {
          await withAskSessionBusy(target.dataset.sessionId, "delete", async () => {
            try {
              await del(`/ask/sessions/${encodeURIComponent(target.dataset.sessionId)}`);
              await renderArchivedSessions();
            } catch (error) { toast(error.message); }
          });
        });
      case "ask-archive-delete-all":
        if (S.askArchiveDeletingAll || !(S.askArchivedSessions || []).length) return;
        return requestConfirmation("确认删除全部已归档会话？删除后无法恢复。", "全部删除", async () => {
          S.askArchiveDeletingAll = true;
          renderArchivedSessionsList(S.askArchivedSessions || []);
          try {
            await del("/ask/sessions/archived");
            await renderArchivedSessions();
          } catch (error) {
            toast(error.message);
          } finally {
            S.askArchiveDeletingAll = false;
            if (!$("#ask-archive-dialog").hidden) renderArchivedSessionsList(S.askArchivedSessions || []);
          }
        });
      case "scope-select-all": {
        const boxes = $$("[data-scope-content]");
        if (!boxes.length) return;
        S.scopeSelectingContents = true;
        const allOn = boxes.every((box) => box.checked);
        boxes.forEach((box) => {
          box.checked = !allOn;
          if (!allOn) S.scopeContents.add(box.dataset.scopeContent);
          else S.scopeContents.delete(box.dataset.scopeContent);
        });
        return updateScopeSummary();
      }
      case "clear-secret": {
        /* R4：显式清除密钥，后端同步清掉该 provider 已选模型；不经过连通性测试。 */
        const provider = target.dataset.provider;
        if (!["summary", "asr"].includes(provider)) return;
        try {
          const body = { clear_secret_provider: provider };
          if (provider === "summary") body.summary_api_key = "";
          else body.asr_api_key = "";
          await api("/settings", { method: "PUT", body });
          if (provider === "summary") {
            S.summaryValidation = null;
            S.summaryModels = [];
          }
          else S.asrModels = [];
          await refresh("settings");
          await renderSettingsPane();
          syncSetupGuide();
          toast("已清除密钥与模型");
        } catch (error) { toast(error.message); }
        return;
      }
      case "settings-save": {
        if (S.settingsSection === "model" && ["rerank", "embedding"].includes(S.modelTab)) {
          return saveRetrievalCategory(S.modelTab);
        }
        const pane = $("#set-pane");
        const saved = S.settings;
        const field = (key) => $(`[data-setting-key='${key}']`, pane);
        const body = {};
        const archive = field("archive_root")?.value.trim();
        if (archive && archive !== (saved.archive_root || "")) body.archive_root = archive;
        let asrTouched = false;
        if (S.settingsSection === "model" && S.modelTab === "speech") {
          const engine = $("input[name='asr-engine']:checked", pane)?.value || saved.asr_engine || "cloud";
          if (engine === "local") {
            const model = $("#asr-local-model", pane)?.value || "";
            if (engine !== saved.asr_engine || model !== (saved.asr_local_model || "")) {
              body.asr_engine = "local";
              if (model) body.asr_model = model;
              asrTouched = true;
            }
          } else {
            if (engine !== saved.asr_engine) { body.asr_engine = "cloud"; asrTouched = true; }
            const apiUrl = field("asr_api_url")?.value.trim() || "";
            const asrModel = field("asr_model")?.value.trim() || "";
            const asrKey = field("asr_api_key")?.value.trim() || "";
            const asrProvider = modelProvider("asr", apiUrl);
            const savedAsrProvider = saved.asr_provider || saved.asr_cloud_provider || "";
            const savedAsrIdentityProvider = canonicalModelProvider("asr", savedAsrProvider)
              || providerForUrl("asr", saved.asr_cloud_api_url || "");
            if (field("asr_model") && !asrModel && (asrKey || apiUrl)) {
              return toast("请先选择或填写云端 ASR 模型");
            }
            if (apiUrl && apiUrl !== (saved.asr_cloud_api_url || "")) { body.asr_api_url = apiUrl; asrTouched = true; }
            if (asrModel && asrModel !== (saved.asr_cloud_model || "")) { body.asr_model = asrModel; asrTouched = true; }
            if (asrKey) { body.asr_api_key = asrKey; asrTouched = true; }
            if (asrProvider && asrProvider !== savedAsrIdentityProvider) { body.asr_provider = asrProvider; asrTouched = true; }
            if (asrTouched && !requireModelApiKey("asr", apiUrl, asrKey, field("asr_api_key"), asrProvider)) return;
          }
        }
        const summaryUrl = S.modelTab === "llm" ? field("summary_api_url")?.value.trim() || "" : "";
        const summaryModel = S.modelTab === "llm" ? field("summary_model")?.value.trim() || "" : "";
        const summaryKey = S.modelTab === "llm" ? field("summary_api_key")?.value.trim() || "" : "";
        const summaryProvider = S.modelTab === "llm" ? modelProvider("summary", summaryUrl) : "";
        const savedSummaryIdentityProvider = canonicalModelProvider("summary", saved.summary_provider)
          || providerForUrl("summary", saved.summary_api_url || "");
        const summaryPrompt = S.modelTab === "llm" ? field("summary_prompt") : null;
        if (summaryPrompt && summaryPrompt.value !== (saved.summary_prompt || "")) body.summary_prompt = summaryPrompt.value;
        const summaryChanged = S.settingsSection === "model" && S.modelTab === "llm"
          && ((summaryUrl && summaryUrl !== (saved.summary_api_url || ""))
            || (summaryModel && summaryModel !== (saved.summary_model || ""))
            || Boolean(summaryKey)
            || Boolean(summaryProvider && summaryProvider !== savedSummaryIdentityProvider));
        const summaryIdentity = summaryValidationIdentity(summaryUrl, summaryModel, summaryKey);
        if (summaryChanged) {
          if (!summaryUrl || !summaryModel) return toast("请填写总结接口地址和模型");
          if (!requireModelApiKey("summary", summaryUrl, summaryKey, field("summary_api_key"), summaryProvider)) return;
          if (summaryUrl) body.summary_api_url = summaryUrl;
          if (summaryModel) body.summary_model = summaryModel;
          if (summaryKey) body.summary_api_key = summaryKey;
          if (summaryProvider && summaryProvider !== savedSummaryIdentityProvider) body.summary_provider = summaryProvider;
        }
        if (!Object.keys(body).length) return toast("没有需要保存的修改");
        const save = async () => {
          if (summaryChanged) {
            try {
              body.summary_validation_token = cachedSummaryValidationToken(summaryIdentity);
              if (!body.summary_validation_token) {
                const tested = await post("/settings/summary/test", {
                  summary_provider: summaryProvider || undefined,
                  summary_api_url: summaryUrl || undefined,
                  summary_api_key: summaryKey || undefined,
                  summary_model: summaryModel || undefined,
                });
                body.summary_validation_token = tested.validation_token;
              }
            } catch (error) { return toast(error.message); }
            if (S.summaryValidation?.token === body.summary_validation_token) S.summaryValidation = null;
          }
          // 11-25 R2：切换归档目录时后端会迁移现有归档，可能需要一段时间。
          if (body.archive_root) toast("正在迁移归档，请勿关闭窗口…", { sticky: true });
          try {
            const result = await api("/settings", { method: "PUT", body });
            S.settings = result;
            if (S.settingsSection === "model") resetModelDrafts(S.modelTab);
            await renderSettingsPane(false);
            syncSetupGuide();
            if (result?.archive_migration_note) return toast(result.archive_migration_note);
            if (asrTouched && S.settings.asr_engine === "cloud" && !S.settings.asr_cloud_configured) {
              return toast(S.settings.asr_local_configured
                ? "云端 ASR 未配置，已按本地识别"
                : "云端 ASR 未配置完整，本地 ASR 未就绪");
            }
            if (summaryChanged && isSummaryModelReady()) return toast("大语言模型已保存");
            toast("设置已保存");
          } catch (error) { toast(error.message); }
        };
        if (body.archive_root) {
          return requestConfirmation(
            "切换归档目录会把现有归档迁移到新目录，并删除旧目录中已迁移的文件。新目录必须为空，迁移期间请勿关闭窗口。",
            "迁移并保存", () => withSettingsBusy("settings-save", save),
          );
        }
        return save();
      }
      case "summary-models": {
        try {
          const summaryUrl = settingValue("summary_api_url");
          const summaryKey = settingValue("summary_api_key");
          const summaryProvider = modelProvider("summary", summaryUrl);
          const keyInput = $("[data-setting-key='summary_api_key']", $("#set-pane"));
          if (!requireModelApiKey("summary", summaryUrl, summaryKey, keyInput, summaryProvider)) return;
          const result = await post("/settings/summary/models", {
            summary_provider: summaryProvider || undefined,
            summary_api_url: summaryUrl || undefined,
            summary_api_key: summaryKey || undefined,
          });
          const models = result.models || [];
          if (!models.length) return toast(result.message || "未获取到模型");
          S.summaryModels = models.map(String);
          const input = $("#summary-model-input");
          if (input) renderModelCandidates(input, true);
          toast(`已获取 ${models.length} 个模型`);
        } catch (error) { toast(error.message); }
        return;
      }
      case "summary-test": {
        try {
          const summaryUrl = settingValue("summary_api_url");
          const summaryKey = settingValue("summary_api_key");
          const summaryModel = settingValue("summary_model");
          const summaryProvider = modelProvider("summary", summaryUrl);
          const identity = summaryValidationIdentity(summaryUrl, summaryModel, summaryKey);
          if (!summaryModel) return toast("请填写模型");
          if (!requireModelApiKey("summary", summaryUrl, summaryKey, $("[data-setting-key='summary_api_key']", $("#set-pane")), summaryProvider)) return;
          S.summaryValidation = null;
          const result = await post("/settings/summary/test", {
            summary_provider: summaryProvider || undefined,
            summary_api_url: summaryUrl || undefined,
            summary_api_key: summaryKey || undefined,
            summary_model: summaryModel || undefined,
          });
          cacheSummaryValidation(identity, result.validation_token);
          toast(result.message || "连接成功");
        } catch (error) { toast(error.message); }
        return;
      }
      case "asr-models": {
        try {
          const asrUrl = settingValue("asr_api_url");
          const asrKey = settingValue("asr_api_key");
          const asrProvider = modelProvider("asr", asrUrl);
          if (!requireModelApiKey("asr", asrUrl, asrKey, $("[data-setting-key='asr_api_key']", $("#set-pane")), asrProvider)) return;
          const extensionProvider = modelExtensionProvider("asr", asrUrl);
          const result = extensionProvider
            ? await post(`/settings/model-extensions/asr/${encodeURIComponent(extensionProvider)}/models`, {
              api_url: asrUrl, ...(asrKey ? { api_key: asrKey } : {}),
              ...(settingValue("asr_model") ? { model: settingValue("asr_model") } : {}),
            })
            : await post("/settings/asr/models", {
              asr_api_url: asrUrl || undefined,
              asr_api_key: asrKey || undefined,
            });
          const models = result.models || [];
          if (result.ok === false) return toast(result.message || "模型发现失败");
          if (!models.length) return toast(result.message || (result.models_supported === false ? "模型目录不可用，可手动填写" : "未获取到模型"));
          S.asrModels = models.map(String);
          const input = $("#asr-model-input");
          if (input) renderModelCandidates(input, true);
          toast(`已获取 ${models.length} 个模型`);
        } catch (error) { toast(error.message); }
        return;
      }
      case "asr-test": {
        try {
          const asrUrl = settingValue("asr_api_url");
          const asrKey = settingValue("asr_api_key");
          const asrModel = settingValue("asr_model");
          const asrProvider = modelProvider("asr", asrUrl);
          if (!asrModel) return toast("请填写模型");
          if (!requireModelApiKey("asr", asrUrl, asrKey, $("[data-setting-key='asr_api_key']", $("#set-pane")), asrProvider)) return;
          const extensionProvider = modelExtensionProvider("asr", asrUrl);
          const result = extensionProvider
            ? await post(`/settings/model-extensions/asr/${encodeURIComponent(extensionProvider)}/test`, {
              api_url: asrUrl, ...(asrKey ? { api_key: asrKey } : {}), model: asrModel,
            })
            : await post("/settings/asr/test", {
              asr_api_url: asrUrl || undefined,
              asr_api_key: asrKey || undefined,
              asr_model: asrModel || undefined,
            });
          if (extensionProvider) {
            S.asrTestResult = result;
            if (S.route === "settings" && S.settingsSection === "model") renderSettingsPane(false);
            toast(result.ok === false ? result.message || "连接失败" : result.message || "测试完成");
          } else toast(result.message || "连接成功");
        } catch (error) { toast(error.message); }
        return;
      }
      case "retrieval-models": {
        const category = target.dataset.category;
        if (!["rerank", "embedding"].includes(category)) return;
        const draft = retrievalDraft(category);
        if (!draft.provider || !draft.api_url) return toast("请填写服务商和接口地址");
        if (!requireRetrievalApiKey(category, draft)) return;
        try {
          const result = await post(`/settings/retrieval/${category}/models`, retrievalRequestBody(draft, false));
          const models = result.models || [];
          if (!models.length) return toast(result.message || "未获取到模型");
          S.retrievalModels[category] = models.map(String);
          const input = $("#retrieval-model-input");
          if (input) renderModelCandidates(input, true);
          toast(`已获取 ${models.length} 个模型`);
        } catch (error) { toast(error.message); }
        return;
      }
      case "retrieval-test": {
        const category = target.dataset.category;
        if (!["rerank", "embedding"].includes(category)) return;
        const draft = retrievalDraft(category);
        if (!draft.model) return toast("请填写模型");
        if (!requireRetrievalApiKey(category, draft)) return;
        try {
          const result = await post(`/settings/retrieval/${category}/test`, retrievalRequestBody(draft));
          S.retrievalTests[category] = result || {};
          const testedDimensions = Number(result?.dimensions ?? result?.result?.dimensions);
          if (category === "embedding" && result?.ok !== false && Number.isInteger(testedDimensions) && testedDimensions > 0) {
            S.modelDrafts.embedding = { ...(S.modelDrafts.embedding || {}), dimensions: String(testedDimensions) };
          }
          if (S.route === "settings" && S.settingsSection === "model") renderSettingsPane(false);
          toast(result?.message || "测试完成");
        } catch (error) { toast(error.message); }
        return;
      }
      case "retrieval-retry":
        S.retrievalSettingsError = null;
        return loadRetrievalSettings();
      case "retrieval-rebuild-confirm":
        return retrievalRebuildConfirmation();
      case "asr-download": return installAsrModel();
      case "asr-root-save": {
        if (S.asrSetupProgress) return;
        const path = $("#asr-download-root")?.value.trim();
        if (!path) return toast("请输入保存位置");
        if (path === S.asrLocalModels.asr_root) return;
        S.asrSetupProgress = "正在迁移…";
        renderSettingsPane();
        try {
          await api("/asr/root", { method: "PUT", body: { path } });
          await refresh("settings");
          toast("保存位置已更新");
        } catch (error) {
          toast(error.message);
        } finally {
          S.asrSetupProgress = "";
          await loadAsrLocalModels();
        }
        return;
      }
      case "asr-remove": {
        const select = $("#asr-local-model");
        if (!select?.value || S.asrSetupProgress) return;
        const id = select.value;
        const label = select.selectedOptions[0]?.textContent || id;
        return requestConfirmation(`移除「${label}」？再次使用时需要重新下载。`, "移除", async () => {
          if (S.asrRemoving) return;
          S.asrRemoving = true;
          if (S.route === "settings") renderSettingsPane();
          try {
            await del(`/asr/local-models/${encodeURIComponent(id)}`);
            await refresh("settings");
            await loadAsrLocalModels();
          } catch (error) { toast(error.message); }
          finally {
            S.asrRemoving = false;
            if (S.route === "settings") renderSettingsPane();
          }
        });
      }
      case "asr-retry":
        S.asrLocalModels = null;
        S.asrLocalModelsError = null;
        return loadAsrLocalModels();
      /* 图五 */
      case "setup-guide-dismiss":
        S.setupGuideDismissed = true;
        syncSetupGuide();
        return;
      case "setup-guide-go":
        S.setupGuideOrigin = true;
        S.settingsSection = target.dataset.section === "asr" ? "model" : (target.dataset.section || "model");
        if (S.settingsSection === "model") {
          S.modelTab = target.dataset.modelTab || (target.dataset.section === "asr" ? "speech" : "llm");
        }
        return go("settings");
      case "settings-preset": {
        const targetKey = target.dataset.target;
        const presetUrl = target.dataset.url || "";
        const pane = $("#set-pane");
        const input = $(`[data-setting-key='${targetKey}']`, pane);
        if (!input) return;
        const provider = target.dataset.provider || "";
        const category = targetKey === "summary_api_url" ? "summary"
          : targetKey === "asr_api_url" ? "asr"
            : ["rerank", "embedding"].includes(S.modelTab) ? S.modelTab : "";
        const draftTab = category === "summary" ? "llm" : category === "asr" ? "speech" : category;
        const currentProvider = category === "summary" || category === "asr"
          ? modelProvider(category, input.value)
          : (S.modelDrafts[draftTab]?.provider || retrievalConfig(draftTab).provider || "");
        const changedTarget = input.value !== presetUrl || Boolean(provider && provider !== currentProvider);
        input.value = presetUrl;
        if (input.dataset) input.dataset.lastValue = presetUrl;
        if (provider && draftTab) S.modelDrafts[draftTab] = { ...(S.modelDrafts[draftTab] || {}), provider };
        if (changedTarget) {
          const keyName = category === "summary" ? "summary_api_key" : category === "asr" ? "asr_api_key" : "api_key";
          const keyInput = $(`[data-setting-key='${keyName}']`, pane);
          if (keyInput) keyInput.value = "";
          if (draftTab) S.modelDrafts[draftTab] = { ...(S.modelDrafts[draftTab] || {}), [keyName]: "" };
        }
        if (target.dataset.model !== undefined && draftTab) {
          const modelInput = $(category === "rerank" || category === "embedding"
            ? "[data-setting-key='retrieval_model']" : `[data-setting-key='${category === "asr" ? "asr_model" : "summary_model"}']`, pane);
          if (modelInput) modelInput.value = target.dataset.model;
        }
        if (target.dataset.dimensions !== undefined && draftTab === "embedding") {
          const dimensionInput = $("[data-setting-key='dimensions']", pane);
          if (dimensionInput) dimensionInput.value = target.dataset.dimensions;
        }
        if (provider) {
          const group = $(`[data-preset-group='${targetKey}']`, pane);
          $$('[data-act="settings-preset"]', group).forEach((button) =>
            button.classList.toggle("is-current", button.dataset.provider === provider));
        } else syncPresetHighlight(pane, targetKey, presetUrl);
        if (targetKey === "summary_api_url") {
          S.summaryModels = [];
          S.summaryValidation = null;
          if (!S.settings.summary_api_key_configured) {
            const keyInput = $("[data-setting-key='summary_api_key']", pane);
            if (keyInput && !keyInput.value.trim()) keyInput.focus();
          }
        } else if (targetKey === "api_url" && draftTab) {
          S.retrievalModels[draftTab] = [];
          S.retrievalTests[draftTab] = null;
        }
        if (draftTab === "llm") captureModelTabDraft();
        else if (draftTab === "speech") captureModelTabDraft();
        else if (["rerank", "embedding"].includes(draftTab)) captureModelTabDraft();
        if (targetKey === "asr_api_url") {
          S.asrModels = [];
          S.asrTestResult = null;
          if (!S.settings.asr_cloud_configured) {
            const keyInput = $("[data-setting-key='asr_api_key']", pane);
            if (keyInput && !keyInput.value.trim()) keyInput.focus();
          }
        }
        return;
      }
      case "settings-back":
        return go(S.settingsReturnRoute || "intake");
      case "conn-toggle": {
        const platform = target.dataset.platform;
        if (S.platformConnectionBusy.has(platform)) return;
        S.platformConnectionBusy.add(platform);
        try {
          try {
            if (target.dataset.on === "true") {
              if (platform === "xiaohongshu") {
                const activeXhs = [...S.accountImportBatches.values()].find(
                  (batch) => batch.source === "xiaohongshu"
                    && !["completed", "failed", "stopped", "cancelled", "scan_expired"].includes(batch.phase),
                );
                if (activeXhs) {
                  toast("请先结束当前小红书扫描或导入任务后再断开");
                  return;
                }
                if (window.chrome?.webview?.postMessage) {
                  const cleared = await requestDesktopShell("xiaohongshu", "disconnect_session", null, {}, {
                    accepted: XHS_SESSION_STATUSES,
                  });
                  if (cleared.status !== "NOT_CONNECTED") {
                    throw new Error(cleared.message || "小红书会话未能清除，连接记录已保留");
                  }
                }
              }
              await del(`/platform-connections/${platform}`);
            } else if (platform === "xiaohongshu") {
              await connectXiaohongshu();
              renderSettingsPane();
              return;
            } else if (platform === "bilibili") {
              trackUsage({ platform_connect_bilibili_count: 1 });
              return await openBilibiliQrDialog();
            } else {
              await post(`/platform-connections/${platform}/connect`, {});
            }
            await refresh("connections"); renderSettingsPane(); toast("连接状态已更新");
          } catch (error) { toast(error.message); }
        } finally {
          S.platformConnectionBusy.delete(platform);
          if (S.route === "settings") renderSettingsPane();
        }
        return;
      }
      case "bili-qr-close":
        closeBilibiliQrDialog();
        return;
      case "bili-qr-regen":
        await openBilibiliQrDialog(bilibiliQrAttempt?.onConnected);
        return;
      case "conn-check-all":
        trackUsage({ platform_check_clicked_count: 1 });
        return checkAllConnections();
      case "export-diagnostics": {
        const clickSecond = Math.floor(Date.now() / 1000);
        if (clickSecond === S.diagnosticExportClickSecond) return;
        S.diagnosticExportClickSecond = clickSecond;
        toast("诊断包已加入下载队列", { sticky: true });
        S.diagnosticExportQueue = S.diagnosticExportQueue.then(async () => {
          try {
            const response = await fetch(`${API}/diagnostics/export`, { method: "POST" });
            if (!response.ok) {
              let payload = {};
              try { payload = await response.json(); } catch (_) { /* noop */ }
              if (typeof payload?.error_ref === "string") {
                throw new Error(`服务遇到问题，请导出诊断包并提供错误编号 ${payload.error_ref}`);
              }
              throw new Error(humanizeApiError(payload?.detail || `HTTP ${response.status}`));
            }
            const blob = await response.blob();
            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.href = url;
            link.download = `diagnostic-${new Date().toISOString().replace(/[:.]/g, "-")}.zip`;
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.setTimeout(() => URL.revokeObjectURL(url), 1000);
            toast("诊断包已交给下载");
          } catch (error) {
            toast(error.message || "导出失败");
          }
        });
        return S.diagnosticExportQueue;
      }
      case "conn-check": {
        if (S.environmentChecking) return;
        S.environmentChecking = true;
        S.environmentCheckError = null;
        renderSettingsPane();
        try {
          S.environmentCheck = await api("/environment/check?check_network=false");
          toast(S.environmentCheck.status === "ok" ? "环境自检完成：正常"
            : S.environmentCheck.status === "warning" ? "环境自检完成：有待处理项" : "环境自检完成：存在异常");
        } catch (error) {
          S.environmentCheckError = error.message;
          toast("环境自检失败，保留上次结果");
        } finally {
          S.environmentChecking = false;
          renderSettingsPane();
        }
        return;
      }
      /* 图七 */
      case "doc-back": case "doc-back-bottom": return returnFromContent();
      case "doc-collapse": return setDocQuickCollapsed(true);
      case "doc-restore": return setDocQuickCollapsed(false);
      case "outline-collapse": return setDocOutlineCollapsed(true);
      case "outline-restore": return setDocOutlineCollapsed(false);
      case "doc-refresh": return refreshCurrentContent();
      case "doc-retry": return openContent(S.contentId);
      case "doc-copy":
        try {
          await copyToClipboard(plainText(S.markdown));
          trackUsage({ reuse_copy_markdown: 1 }, { reused_content_id: S.contentId });
          toast("已复制正文");
        }
        catch (error) { toast(`复制正文失败：${error.message}`); }
        return;
      case "doc-export": {
        if (!$("#export-sheet").hidden) return closeSheet();
        openSheet(target);
        renderExportSubmitButton();
        return;
      }
      case "doc-delete": {
        const deletedId = S.contentId;
        if (!deletedId) return;
        return requestConfirmation("确认删除这条内容？", "删除", async () => {
          await withContentDeleteBusy([deletedId], target, null, async () => {
            try {
              await del(`/contents/${deletedId}`);
              invalidateContentSnapshots([deletedId], "content-delete");
              S.selectedContents.delete(deletedId);
              await refresh("history");
              toast("已删除");
              if (S.contentId === deletedId) {
                S.contentId = null;
                S.content = null;
                const url = new URL(window.location.href);
                url.searchParams.delete("content_id");
                window.history.replaceState({}, "", url);
                go("library");
              }
            } catch (error) { toast(error.message); }
          });
        });
      }
      case "doc-more": return openPopmenu(target, [
        { label: "重新总结", act: "doc-regenerate" },
        { label: "复制来源链接", act: "doc-copy-link" },
        { label: "刷新笔记", act: "doc-refresh" },
        { divider: true },
        { label: "切换外观", act: "doc-theme" },
        { divider: true },
        { label: "移入回收站", act: "doc-delete", danger: true },
      ]);
      case "doc-copy-link":
        {
          const url = S.content?.access_url || S.content?.canonical_url || "";
          if (!url) return toast("该内容没有来源链接");
          try {
            await copyToClipboard(url);
            toast("已复制来源链接");
          } catch (error) {
            toast(`复制来源链接失败：${error.message}`);
          }
          return;
        }
      case "doc-versions": return openPopmenu(target, S.versions.length
        ? S.versions.map((version, index) => ({ label: `v${version.version_number}`, act: "doc-version-pick", arg: String(index) }))
        : [{ label: "仅有一个版本", act: "noop" }]);
      case "doc-version-pick":
        S.versionIndex = Number(target.dataset.arg) || 0;
        S.markdown = S.versions[S.versionIndex]?.markdown || "";
        {
          const snapshot = getValidContentSnapshot(S.contentId);
          if (snapshot) putContentSnapshot(S.contentId, {
            ...snapshot, activeVersionId: S.versions[S.versionIndex]?.id || null,
          }, { content: getContentEpoch(S.contentId), global: globalCacheEpoch });
        }
        trackUsage({ doc_version_switch_count: 1 });
        renderContentBody(); return toast("已切换版本");
      case "doc-version": {
        const items = S.versions.length
          ? S.versions.map((version, index) => ({
            label: `${index === S.versionIndex ? "✓ " : ""}v${version.version_number}`,
            act: "doc-version-pick",
            arg: String(index),
          }))
          : [{ label: "仅有一个版本", act: "noop" }];
        items.push({ divider: true }, { label: "+ 重新总结", act: "doc-regenerate" });
        return openPopmenu(target, items);
      }
      case "doc-theme": {
        const next = S.uiTheme === "night" ? "light" : "night";
        applyUiTheme(next);
        return toast(`已切换为${next === "night" ? "深色" : "浅色"}`);
      }
      case "lib-cover-layout-set": {
        const layout = ["masonry", "justified"].includes(target.dataset.layout) ? target.dataset.layout : "classic";
        if (layout === S.libCoverLayout) return;
        S.libCoverLayout = layout;
        S.libCoverResetPending = true;
        S.libGridScrollTop = 0;
        $("#lib-grid").scrollTop = 0;
        localStorage.setItem("kb.libCoverLayout", layout);
        renderSettingsPane();
        return;
      }
      case "lib-card-meta-more":
        return toggleLibraryCoverMetadata(target);
      case "ui-theme-set": {
        const next = target.dataset.theme === "night" ? "night" : "light";
        applyUiTheme(next);
        renderSettingsPane();
        return toast(`已切换为${next === "night" ? "深色" : "浅色"}`);
      }
      case "ui-skin-set": {
        const skin = ["warm-blue", "sky-magazine"].includes(target.dataset.skin) ? target.dataset.skin : "default";
        S.uiSkin = skin;
        localStorage.setItem("kb.uiSkin", skin);
        applyUiSkin(skin);
        renderSettingsPane();
        return toast(`已切换为${skin === "warm-blue" ? "晴空米白" : skin === "sky-magazine" ? "晴空杂志" : "默认外观"}`);
      }
      case "doc-edit-properties": {
        S.docPropertiesEditing = !S.docPropertiesEditing;
        renderDocPropertyEditor(S.content || {});
        return;
      }
      case "doc-cancel-properties":
        S.docPropertiesEditing = false;
        renderDocPropertyEditor(S.content || {});
        return;
      case "doc-save-properties": {
        const targetContentId = S.contentId;
        if (!targetContentId) return;
        return withButtonBusy(`doc-save-properties:${targetContentId}`, target, "保存中…", async () => {
        const rawNames = ($("#doc-tag-input")?.value || "").split(/[,，]/).map((v) => v.trim()).filter((v) => v && v !== "未分类");
        const seenNames = new Set();
        const names = [];
        for (const name of rawNames) {
          const key = name.toLowerCase();
          if (!seenNames.has(key)) {
            seenNames.add(key);
            names.push(name);
          }
        }
        try {
          let allTags = Array.isArray(S.tags) ? [...S.tags] : [];
          const tagIds = $$('[data-doc-tag]:checked', $("#doc-property-editor"))
            .map((input) => input.dataset.docTag);
          for (const name of names) {
            const tag = await findOrCreateContentTag(name, allTags);
            if (!tagIds.includes(tag.id)) tagIds.push(tag.id);
          }
          const domainAuto = $("#doc-domain-auto")?.checked === true;
          const domainIds = $$('[data-doc-domain]:checked', $("#doc-property-editor"))
            .map((input) => input.dataset.docDomain);
          if (!domainAuto && domainIds.length > 5) {
            toast("单条内容最多设置 5 个领域");
            return;
          }
          const purposes = $$('[data-doc-purpose]:checked', $("#doc-property-editor"))
            .map((input) => input.dataset.docPurpose);
          const payload = { tag_ids: tagIds, purposes };
          if (domainAuto) payload.domain_reset_to_auto = true;
          else payload.domain_ids = domainIds;
          const nextContent = await patch(`/contents/${targetContentId}`, payload);
          const nextDomainIds = nextContent?.domain_ids ?? (domainAuto ? S.content?.domain_ids || [] : domainIds);
          const nextDomainNames = nextContent?.domain_names ?? (domainAuto ? S.content?.domain_names || []
            : domainIds.map((id) => S.topics.find((item) => item.id === id)?.name || id));
          const partialContent = {
            tag_ids: [...(nextContent?.tag_ids || tagIds)],
            tag_names: [...(nextContent?.tag_names || tagIds.map((id) => allTags.find((item) => item.id === id)?.name).filter(Boolean))],
            purposes: [...(nextContent?.purposes || purposes)],
            domain_ids: [...nextDomainIds],
            domain_names: [...nextDomainNames],
            domain_override_state: nextContent?.domain_override_state || (domainAuto ? "auto" : domainIds.length ? "manual" : "cleared"),
          };
          const savedContent = patchContentInMemory(targetContentId, partialContent);
          try { S.tags = await api("/tags"); } catch (_) { S.tags = allTags; }
          if (S.contentId === targetContentId) {
            if (S.content) Object.assign(S.content, savedContent);
            S.docPropertiesEditing = false;
            renderContentBody();
            renderQuickList();
          }
          renderLibrary();
          toast("已保存");
        } catch (error) { toast(humanizeApiError(error.message)); }
        });
      }
      case "doc-edit": {
        S.editing = !S.editing;
        if (S.editing) {
          const current = String(S.content?.introduction || "");
          $("#doc-intro").innerHTML = `<div class="doc-intro-editor"><textarea class="input" id="doc-intro-input" rows="2" maxlength="${MAX_INTRODUCTION_CHARS}">${esc(current)}</textarea><div class="doc-intro-editor__bar"><span class="doc-intro-editor__count" id="doc-intro-count">${current.length}/${MAX_INTRODUCTION_CHARS}</span><button class="btn" type="button" data-act="doc-edit-cancel">取消</button><button class="btn btn--primary" type="button" data-act="doc-save">保存</button></div></div>`;
          const input = $("#doc-intro-input");
          const count = $("#doc-intro-count");
          const editBtn = $("#doc-edit-btn");
          if (editBtn) editBtn.textContent = "取消";
          if (input) {
            input.focus();
            input.setSelectionRange(input.value.length, input.value.length);
            input.addEventListener("input", () => {
              if (count) count.textContent = `${input.value.length}/${MAX_INTRODUCTION_CHARS}`;
            });
            input.addEventListener("keydown", (event) => {
              if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
                event.preventDefault();
                $("[data-act='doc-save']")?.click();
              } else if (event.key === "Escape") {
                event.preventDefault();
                S.editing = false;
                $("#doc-intro").textContent = S.content?.introduction || "暂无简介";
                if (editBtn) editBtn.textContent = "编辑简介";
              }
            });
          }
        } else {
          $("#doc-intro").textContent = S.content?.introduction || "暂无简介";
          const editBtn = $("#doc-edit-btn");
          if (editBtn) editBtn.textContent = "编辑简介";
        }
        return;
      }
      case "doc-edit-cancel": {
        S.editing = false;
        $("#doc-intro").textContent = S.content?.introduction || "暂无简介";
        const editBtn = $("#doc-edit-btn");
        if (editBtn) editBtn.textContent = "编辑简介";
        return;
      }
      case "doc-save": {
        const targetContentId = S.contentId;
        if (!targetContentId) return;
        return withButtonBusy(`doc-save:${targetContentId}`, target, "保存中…", async () => {
        const value = String($("#doc-intro-input")?.value || "").trim().slice(0, MAX_INTRODUCTION_CHARS);
        try {
          const updated = await patch(`/contents/${targetContentId}`, { introduction: value });
          const nextIntro = updated?.introduction ?? value;
          patchContentInMemory(targetContentId, { introduction: nextIntro });
          if (S.contentId === targetContentId) {
            if (S.content) S.content.introduction = nextIntro;
            S.editing = false;
            renderContentBody();
          }
          renderLibrary();
          toast("已保存");
        } catch (error) { toast(humanizeApiError(error.message)); }
        });
      }
      case "doc-regenerate": return openRestyle();
      case "restyle-close": return closeRestyle();
      case "restyle-submit": return submitRestyle();
      case "doc-open-source": return openSourceUrl(target.dataset.url);
      case "doc-prev": return neighbour(-1);
      case "doc-next": return neighbour(1);
      case "doc-top": $("#doc-scroll").scrollTop = 0; return;
      /* 图八 */
      case "export-close": return closeSheet();
      case "export-change": {
        return requestProductPrompt("自定义位置", "子文件夹", S.exportSubdir || "导出", (value) => {
          S.exportSubdir = value.trim().replace(/[\\/:*?"<>|]/g, "");
          $("input[name='export-where'][value='custom']").checked = true;
          $("#export-path").textContent = `${S.settings.archive_root || "归档根"}\\${S.exportSubdir}`;
          return toast("已更新导出位置");
        });
      }
      case "export-submit": return submitExport();
      case "noop": return;
      default:
        // 40 个 data-act 已逐一核对有分支；真正的未知 action 给可见反馈，不做静默死按钮。
        console.warn("[unhandled action]", act);
        return toast(`未接线的操作：${act}`);
    }
  }

  /* ------------------------- 图三/四：问答两态 + 双分隔线拖动（C10） ------------------------- */
  const ASK_RESIZER_RANGES = {
    sessions: { varName: "--sess-w", min: 180, max: 360, dir: 1 },
    settings: { varName: "--set-w", min: 260, max: 420, dir: -1 },
  };
  const ASK_MIN_CENTER = 420;   // 中央对话最小可读宽度
  const ASK_GUTTER = 12;        // 两条分隔线各占 12px 列
  function askColumns() { return $("#ask-columns"); }
  function askVar(name) {
    const columns = askColumns();
    if (!columns) return 0;
    const value = parseFloat(getComputedStyle(columns).getPropertyValue(name));
    return Number.isFinite(value) ? value : 0;
  }
  function initAskState() {
    const columns = askColumns();
    if (!columns) return;
    if (!columns.dataset.askState) columns.dataset.askState = S.askState;
    S.askState = columns.dataset.askState;
  }
  function setAskState(state) {
    const columns = askColumns();
    if (!columns) return;
    const next = state === "expanded" ? "expanded" : "collapsed";
    S.askState = next;
    columns.dataset.askState = next;
    // C10：折叠只切构图、把宽度释放给对话区；内联宽度保持不动，
    // 再次展开回填折叠前宽度。绝不清空范围选择 / 已应用范围 / 当前会话 / 会话详情。
    if (S.askWidths.sessions != null) {
      columns.style.setProperty("--sess-w", `${S.askWidths.sessions}px`);
    }
    if (S.askWidths.settings != null) {
      columns.style.setProperty("--set-w", `${S.askWidths.settings}px`);
    }
    renderScopeList();
  }
  async function startAskWithContents(contentIds) {
    const ids = Array.from(new Set((contentIds || []).filter(Boolean)));
    if (!ids.length) return toast("请先选择内容");
    S.scopeKind = "all";
    S.scopeSelectingContents = true;
    S.scopeDomains = new Set();
    S.scopeTags = new Set();
    S.scopePurposes = new Set();
    S.scopeContents = new Set(ids);
    S.applied = {
      kind: "selected",
      domains: new Set(),
      tags: new Set(),
      purposes: new Set(),
      contents: new Set(ids),
    };
    const url = new URL(window.location.href);
    url.searchParams.delete("content_id");
    window.history.replaceState({}, "", url);
    go("ask");
    updateScopeSummary();
    if (!S.askCreating) {
      S.askCreating = true;
      renderAsk();
      try {
        const session = await post("/ask/sessions", { title: "新会话", scope: scopePayload() });
        S.sessionId = session.id;
        S.sessionDetail = null;
        S.lastQueryId = null;
        S.askScopeOverrides.set(session.id, scopePayload());
        $("#ask-talk-head").textContent = "今天 · 新会话";
        renderAskStream();
        await refresh("sessions");
        renderAsk();
      } catch (error) {
        toast(error.message);
      } finally {
        S.askCreating = false;
        if (S.route === "ask") renderAsk();
      }
    }
    $("#ask-input")?.focus();
    toast(`已选定 ${ids.length} 条内容作为问答范围`);
  }
  function initAskResizers() {
    const columns = askColumns();
    if (!columns) return;
    $$(".ask-resizer").forEach((resizer) => {
      resizer.addEventListener("pointerdown", (event) => {
        const cfg = ASK_RESIZER_RANGES[resizer.dataset.resizer];
        if (!cfg) return;
        const startX = event.clientX;
        const startW = askVar(cfg.varName);
        const totalW = columns.getBoundingClientRect().width;
        const expanded = columns.dataset.askState !== "collapsed";
        const otherSess = askVar("--sess-w");
        const otherSet = askVar("--set-w");
        // 中央 >= 420px：窗口不足时收紧可拖上限，不能把对话挤成窄条。
        const maxByCenter = cfg.dir === 1
          ? (expanded ? totalW - otherSet - ASK_GUTTER * 2 - ASK_MIN_CENTER
                      : totalW - ASK_GUTTER - ASK_MIN_CENTER)
          : totalW - otherSess - ASK_GUTTER * 2 - ASK_MIN_CENTER;
        const upper = Math.max(cfg.min, Math.min(cfg.max, maxByCenter));
        resizer.classList.add("is-dragging");
        event.preventDefault();

        const onMove = (moveEvent) => {
          let width = startW + (moveEvent.clientX - startX) * cfg.dir;
          width = Math.max(cfg.min, Math.min(upper, width));
          const rounded = Math.round(width);
          columns.style.setProperty(cfg.varName, `${rounded}px`);
          S.askWidths[resizer.dataset.resizer] = rounded;
        };
        const onUp = () => {
          resizer.classList.remove("is-dragging");
          document.removeEventListener("pointermove", onMove);
          document.removeEventListener("pointerup", onUp);
          document.removeEventListener("pointercancel", onUp);
        };
        document.addEventListener("pointermove", onMove);
        document.addEventListener("pointerup", onUp);
        document.addEventListener("pointercancel", onUp);
      });
    });
  }

  function bindEvents() {
    const cardDisplaySub = $("#lib-card-display-submenu");
    if (cardDisplaySub) {
      let dragField = null;
      cardDisplaySub.addEventListener("dragstart", (event) => {
        const item = event.target.closest?.("[data-card-meta-field]");
        if (!item) return;
        dragField = item.dataset.cardMetaField;
        item.classList.add("is-dragging");
        if (event.dataTransfer) {
          event.dataTransfer.effectAllowed = "move";
          event.dataTransfer.setData("text/plain", dragField);
        }
      });
      cardDisplaySub.addEventListener("dragover", (event) => {
        const item = event.target.closest?.("[data-card-meta-field]");
        if (!item || !dragField || item.dataset.cardMetaField === dragField) return;
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
        $$(".lib-card-display-item.is-drag-over", cardDisplaySub).forEach((el) => el.classList.remove("is-drag-over"));
        item.classList.add("is-drag-over");
      });
      cardDisplaySub.addEventListener("dragleave", (event) => {
        const item = event.target.closest?.("[data-card-meta-field]");
        if (item) item.classList.remove("is-drag-over");
      });
      cardDisplaySub.addEventListener("drop", (event) => {
        const item = event.target.closest?.("[data-card-meta-field]");
        if (!item || !dragField) return;
        event.preventDefault();
        const targetField = item.dataset.cardMetaField;
        if (targetField && targetField !== dragField) {
          const next = S.libCardMetaOrder.filter((key) => key !== dragField);
          const idx = next.indexOf(targetField);
          next.splice(idx >= 0 ? idx : next.length, 0, dragField);
          S.libCardMetaOrder = next;
          localStorage.setItem("kb.libCardMetaOrder", JSON.stringify(S.libCardMetaOrder));
          renderLibrary();
        }
        dragField = null;
      });
      cardDisplaySub.addEventListener("dragend", () => {
        dragField = null;
        $$(".lib-card-display-item", cardDisplaySub).forEach((el) => el.classList.remove("is-dragging", "is-drag-over"));
      });
    }
    $("#lib-grid").addEventListener("scroll", () => {
      S.libGridScrollTop = $("#lib-grid").scrollTop;
      if ($("#popmenu").classList.contains("is-card-meta")) closePopmenu();
    }, { passive: true });
    const libGrid = $("#lib-grid");
    libGrid.addEventListener("load", (event) => {
      if (event.target.matches(".library-cover-card .cover__img")) rememberLibraryCover(event.target);
    }, true);
    new ResizeObserver(() => {
      if (activeCoverLayout() && libGrid.clientWidth !== libCoverWidth) scheduleLibraryCover();
    }).observe(libGrid);
    const libCoverSize = $("#lib-cover-size");
    libCoverSize.addEventListener("input", () => {
      const layout = activeCoverLayout();
      if (!layout) return;
      S.libCoverSizes[layout] = libCoverSize.valueAsNumber;
      scheduleLibraryCover();
    });
    libCoverSize.addEventListener("change", () => {
      const layout = activeCoverLayout();
      if (layout) localStorage.setItem(layout === "masonry" ? "kb.libMasonryColWidth" : "kb.libJustifiedRowHeight", S.libCoverSizes[layout]);
    });
    window.addEventListener("resize", () => {
      if ($("#popmenu").classList.contains("is-card-meta")) closePopmenu();
      if (activeCoverLayout()) scheduleLibraryCover();
      if (S.route === "library" && !S.libManageOpen && !S.aiTriage && S.libView !== "intro"
          && currentLibCols() !== S.libRenderedCols) {
        renderLibrary();
      }
    });
    /* 等待中的任务可拖拽换位：只改队列顺序，不改任务状态。 */
    document.addEventListener("dragstart", (event) => {
      if (queueMoveBusy) { event.preventDefault(); return; }
      const card = event.target.closest?.("[data-drag-job]");
      if (!card) return;
      dragJobId = card.dataset.dragJob;
      card.classList.add("is-dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", dragJobId);
    });
    document.addEventListener("dragend", () => {
      dragJobId = null;
      $$("#jobs-list .is-dragging, #jobs-list .is-drop-target").forEach((el) =>
        el.classList.remove("is-dragging", "is-drop-target"));
      $("#intake-drop")?.classList.remove("is-drag-over");
    });
    document.addEventListener("dragover", (event) => {
      const dropzone = event.target.closest?.("#intake-drop");
      if (dropzone && Array.from(event.dataTransfer?.types || []).includes("Files")) {
        event.preventDefault();
        dropzone.classList.add("is-drag-over");
        return;
      }
      const card = event.target.closest?.("[data-drag-job]");
      if (!dragJobId || !card || card.dataset.dragJob === dragJobId) return;
      event.preventDefault();
      $$("#jobs-list .is-drop-target").forEach((el) => el.classList.remove("is-drop-target"));
      card.classList.add("is-drop-target");
    });
    document.addEventListener("drop", async (event) => {
      const dropzone = event.target.closest?.("#intake-drop");
      if (dropzone) {
        event.preventDefault();
        dropzone.classList.remove("is-drag-over");
        if (S.localUploading || !event.dataTransfer?.files?.length) return;
        const transfer = new DataTransfer();
        Array.from(event.dataTransfer.files).forEach((file) => transfer.items.add(file));
        $("#intake-file").files = transfer.files;
        renderLocalFileList();
        return renderIntakeControls();
      }
      if (queueMoveBusy) return;
      const card = event.target.closest?.("[data-drag-job]");
      if (!dragJobId || !card || card.dataset.dragJob === dragJobId) return;
      event.preventDefault();
      const moving = dragJobId;
      dragJobId = null;
      const visibleIds = $$("#jobs-list [data-drag-job]").map((el) => el.dataset.dragJob);
      const target = Array.isArray(S.queue?.items)
        ? S.queue.items.findIndex((item) => String(item.job_id || item.id) === String(card.dataset.dragJob))
        : visibleIds.indexOf(card.dataset.dragJob);
      if (target < 0) return;
      queueMoveBusy = true;
      renderJobs();
      try {
        await post("/queue/move", { job_id: moving, target_index: target });
        await syncJobsAfterMutation();
      } catch (error) { toast(`调整顺序失败：${error.message}`); }
      finally {
        queueMoveBusy = false;
        renderJobs();
      }
    });
    document.addEventListener("click", async (event) => {
      const target = event.target;
      const action = target.closest?.("[data-act]");
      if (["ai-triage-scope-item", "ai-triage-cand-toggle", "ai-triage-item-pick", "ai-triage-scope-filter"]
        .includes(action?.dataset?.act)) return;
      const candidateCard = !action && !target.closest?.("input, textarea, select, button, a, label")
        ? target.closest?.("[data-ai-triage-candidate-card]") : null;
      if (candidateCard && !candidateCard.classList.contains("is-editing")) {
        const candidateId = candidateCard.dataset.aiTriageCandidateCard;
        const candidate = aiTriageCurrentDraft()?.candidates.find((item) => item.id === candidateId);
        if (candidate) return setAiTriageCandidateSelected(candidateId, !candidate.selected);
      }
      if (S.libGroupMenu && !target.closest?.(".lib-group-filter")) closeLibraryGroupMenu();
      if (S.libFilterOpen && !target.closest?.(".lib-filter-anchor")) closeLibraryFilterPanel();
      if (S.libMoreOpen && !target.closest?.(".lib-more-anchor")) closeLibraryMoreMenu();
      if (!target.closest?.(".model-picker")) closeAllModelCandidates();
      if (!target.closest?.(".product-select")) closeProductSelects();
      const selectTrigger = target.closest?.("[data-product-select-trigger]");
      if (selectTrigger) {
        const menu = $(".product-select__options", selectTrigger.closest(".product-select"));
        if (menu.hidden) openProductSelect(selectTrigger);
        else closeProductSelect(selectTrigger.closest(".product-select"));
        return;
      }
      const selectOption = target.closest?.("[data-product-select-option]");
      if (selectOption) return chooseProductSelectOption(selectOption);
      const route = target.closest?.("[data-route]");
      if (route) return go(route.dataset.route);
      const tab = target.closest?.("[data-intake-tab]");
      if (tab) {
        S.intakeTab = tab.dataset.intakeTab;
        $$("[data-intake-tab]").forEach((item) => {
          const current = item === tab;
          item.classList.toggle("is-current", current);
          item.setAttribute("aria-selected", String(current));
        });
        $$("[data-intake-panel]").forEach((panel) => { panel.hidden = panel.dataset.intakePanel !== S.intakeTab; });
        return renderIntakeControls();
      }
      const filter = target.closest?.("[data-job-filter]");
      if (filter) {
        S.jobFilter = filter.dataset.jobFilter;
        $$("[data-job-filter]").forEach((item) => {
          const current = item === filter;
          item.classList.toggle("is-current", current);
          item.setAttribute("aria-selected", String(current));
        });
        return renderJobs();
      }
      const modelTab = target.closest?.("[data-model-tab]");
      if (modelTab && S.settingsSection === "model") {
        if (modelTab.dataset.modelTab === S.modelTab) return;
        captureModelTabDraft();
        S.modelTab = modelTab.dataset.modelTab;
        return renderSettingsPane(false);
      }
      const section = target.closest?.(".set-nav__item[data-section]");
      if (section) {
        const nextSection = section.dataset.section === "asr" ? "model" : section.dataset.section;
        if (nextSection === S.settingsSection) return;
        const changeSection = () => {
          if (S.settingsSection === "model") resetModelDrafts();
          S.settingsSection = nextSection;
          if (section.dataset.section === "asr") S.modelTab = "speech";
          return renderSettingsPane(false);
        };
        if (settingsFormIsDirty()) {
          return requestSettingsDiscard(() => {
            S.settingsFormSnapshot = currentSettingsFormSnapshot();
            changeSection();
          });
        }
        return changeSection();
      }
      const kind = target.closest?.("[data-scope-kind]");
      if (kind) {
        S.scopeKind = kind.dataset.scopeKind;
        S.scopeSelectingContents = false;
        if (S.scopeKind === "all") {
          S.scopeDomains.clear(); S.scopeTags.clear(); S.scopePurposes.clear(); S.scopeContents.clear();
        } else S.scopeContents.clear();
        $$("[data-scope-kind]").forEach((item) => item.classList.toggle("is-current", item === kind));
        renderScopeList(); return updateScopeSummary();
      }
      const group = target.closest?.("[data-scope-group]");
      if (group) {
        const groupId = group.dataset.scopeGroup;
        const selected = S.scopeKind === "domain" ? S.scopeDomains
          : S.scopeKind === "tag" ? S.scopeTags : S.scopePurposes;
        if (selected.has(groupId)) selected.delete(groupId); else selected.add(groupId);
        S.scopeSelectingContents = false;
        S.scopeContents.clear();
        renderScopeList(); return updateScopeSummary();
      }
      const collectionTile = target.closest?.("[data-collection-id]");
      if (collectionTile && !target.closest("[data-act]")) {
        if (target.closest("[data-collection-pick]")) return;
        if (S.libEditMode) {
          const group = libraryGroups().collections.find((item) => item.id === collectionTile.dataset.collectionId);
          if (!group) return;
          const selected = S.selectedContents;
          const allSelected = group.entries.every((entry) => selected.has(idOf(entry)));
          group.entries.forEach((entry) => {
            if (allSelected) selected.delete(idOf(entry));
            else selected.add(idOf(entry));
          });
          return syncLibrarySelectionUi();
        }
        S.libCollection = collectionTile.dataset.collectionId;
        trackUsage({ collection_drilldown_open: 1 });
        return renderLibrary();
      }
      const tile = target.closest?.(".tile[data-content-id]");
      if (tile && !target.closest("[data-act]") && !target.closest(".tile__pick")) {
        if (S.libEditMode) {
          const id = tile.dataset.contentId;
          if (S.selectedContents.has(id)) S.selectedContents.delete(id);
          else S.selectedContents.add(id);
          return syncLibrarySelectionUi();
        }
        S.contentReturn = { route: "library", scrollTop: $("#lib-grid").scrollTop };
        S.quickContext = currentQuickContext();
        go("content");
        await openContent(tile.dataset.contentId);
        return;
      }
      /* 11-18 R4：父集合先展开子集选择面板，不默认进入内容界面；选中子集才走 data-quick。 */
      const quickGroup = target.closest?.("[data-quick-group]");
      if (quickGroup) {
        const key = quickGroup.dataset.quickGroup;
        S.quickOpen = S.quickOpen === key ? null : key;
        return syncQuickGroup(key);
      }
      const quick = target.closest?.("[data-quick]");
      if (quick) {
        trackUsage({ doc_quick_switch_count: 1 });
        return openContent(quick.dataset.quick);
      }
      const session = target.closest?.("[data-session]");
      if (session) {
        S.sessionId = session.dataset.session;
        S.sessionDetail = null;
        renderAsk();
        await loadAskSession(S.sessionId);
        return;
      }
      const outline = target.closest?.("[data-outline]");
      if (outline) {
        $$(".outline-item").forEach((item) => item.classList.toggle("is-current", item === outline));
        const heading = $("#doc-article")?.querySelectorAll("h2, h3")[Number(outline.dataset.outline)];
        trackUsage({ doc_outline_jump_count: 1 });
        return heading?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      if (action) {
        if (!target.closest("#popmenu")) closePopmenu();
        /* 11-21 R1（v2）：批量操作未走完（含刷新窗口期），改状态的入口一律不接。 */
        if (jobsBatchBusy && JOB_MUTATING_ACTS.has(action.dataset.act)) {
          return toast("上一批操作还在进行中，请稍候");
        }
        try { await runSettingsAction(action.dataset.act, action); }
        catch (error) { toast(error.message || "操作失败"); }
        return;
      }
      const jobRow = S.jobEditMode && target.closest?.("[data-job-row]");
      if (jobRow && !jobsBatchBusy && !target.closest("button, input, label, a")) {
        const id = jobRow.dataset.jobRow;
        if (S.selectedJobs.has(id)) S.selectedJobs.delete(id);
        else S.selectedJobs.add(id);
        return syncJobsSelectionUi();
      }
      if (!target.closest("#confirm-dialog") && !target.closest("#export-sheet") && !target.closest("#doc-export-btn")) closeSheet();
      if (!target.closest("#popmenu")) closePopmenu();
    });
    document.addEventListener("change", (event) => {
      const target = event.target;
      if (S.settingsSection === "model" && target.closest?.("[data-model-panel]")) captureModelTabDraft();
      if (target.id === "doc-domain-auto") {
        $$("[data-doc-domain]", $("#doc-property-editor")).forEach((input) => {
          input.disabled = target.checked;
        });
        return;
      }
      if (target.id === "restyle-vision-enabled") {
        renderRestyleVisionHint();
        return;
      }
      if (target.id === "intake-file") {
        renderLocalFileList();
        return renderIntakeControls();
      }
      const groupPickId = target.dataset?.groupPickId;
      if (groupPickId && S.groupPick) {
        const state = S.groupPick;
        const count = state.counts[state.kind].get(groupPickId) || 0;
        const changes = state.changes[state.kind];
        const matchesAll = target.checked ? count === state.contentIds.length : count === 0;
        if (matchesAll) changes.delete(groupPickId);
        else changes.set(groupPickId, target.checked);
        return syncGroupPickSummary();
      }
      const importedPick = target.dataset?.importPick;
      if (importedPick && S.accountImport) {
        if (target.checked) S.accountImport.selected.add(importedPick);
        else S.accountImport.selected.delete(importedPick);
        return syncAccountImportSelectionUi();
      }
      if (target.hasAttribute?.("data-import-new-only") && S.accountImport) {
        S.accountImport.onlyNew = target.checked;
        if (target.checked) trackUsage({ intake_new_only_filter_used: 1 });
        return renderAccountImport();
      }
      if (target.hasAttribute?.("data-import-content-type") && S.accountImport?.source === "xiaohongshu") {
        S.accountImport.contentType = target.value;
        return renderAccountImport();
      }
      const groupPick = target.dataset?.jobGroup;
      if (groupPick) {
        // R10/裁定 D：勾父集 = 勾其全部子项；子项部分选中时父集半选。
        const group = jobCollections().find((item) => item.key === groupPick);
        if (group) {
          const allPicked = group.jobs.every((job) => S.selectedJobs.has(job.id));
          group.jobs.forEach((job) =>
            (allPicked ? S.selectedJobs.delete(job.id) : S.selectedJobs.add(job.id)));
        }
        return syncJobsSelectionUi();
      }
      const pick = target.dataset?.jobPick;
      if (pick) {
        if (target.checked) S.selectedJobs.add(pick); else S.selectedJobs.delete(pick);
        return syncJobsSelectionUi();
      }
      const collectionPick = target.dataset?.collectionPick;
      if (collectionPick) {
        const group = libraryGroups().collections.find((item) => item.id === collectionPick);
        if (group) {
          const selected = S.selectedContents;
          group.entries.forEach((entry) =>
            (target.checked ? selected.add(idOf(entry)) : selected.delete(idOf(entry))));
        }
        return syncLibrarySelectionUi();
      }
      const triageFilter = target.dataset?.aiTriageFilter;
      if (triageFilter && S.aiTriage) {
        S.aiTriage.scopeFilters[triageFilter] = target.value;
        return renderAiTriageScopeList();
      }
      const contentCheck = target.dataset?.scopeContent;
      if (contentCheck) {
        S.scopeSelectingContents = true;
        if (target.checked) S.scopeContents.add(contentCheck); else S.scopeContents.delete(contentCheck);
        return updateScopeSummary();
      }
      const contentPick = target.dataset?.contentPick;
      if (contentPick) {
        if (target.checked) S.selectedContents.add(contentPick); else S.selectedContents.delete(contentPick);
        return syncLibrarySelectionUi();
      }
      if (target.dataset?.act === "ai-triage-scope-item") {
        const id = target.dataset.aiTriageContentId;
        if (target.checked) S.aiTriage.scopeContents.add(id); else S.aiTriage.scopeContents.delete(id);
        return syncAiTriageScopeStats();
      }
      if (target.dataset?.act === "ai-triage-cand-toggle") {
        return setAiTriageCandidateSelected(target.dataset.aiTriageCandidateId, target.checked);
      }
      if (target.dataset?.act === "ai-triage-item-pick") {
        const review = S.aiTriage.review;
        const groupId = target.dataset.aiTriageGroupId;
        const contentId = target.dataset.aiTriageContentId;
        const ids = review.assignments.get(groupId);
        review.assignmentOverrides.add(`${groupId}\u0000${contentId}`);
        if (target.checked) ids.add(contentId);
        else ids.delete(contentId);
        return renderAiTriageReviewStats();
      }
      if (target.id === "restyle-vision-enabled") {
        renderRestyleVisionHint();
        return;
      }
      if (target.id === "intake-file") {
        $("#intake-local-count").textContent = `识别 ${target.files.length} 个`;
        renderIntakeControls();
      }
      if (target.name === "export-where") {
        const row = $("#export-path-row");
        row.hidden = target.value === "download";
        if (target.value === "archive") $("#export-path").textContent = S.settings.archive_root || "未设置归档目录";
        if (target.value === "custom") $("#export-path").textContent = `${S.settings.archive_root || "归档根"}\\${S.exportSubdir || "—"}`;
      }
      if (target.name === "asr-engine") {
        $$(".set-branch", $("#set-pane")).forEach((branch) => {
          branch.hidden = branch.dataset.branch !== target.value;
        });
      }
    });
    document.addEventListener("input", (event) => {
      if (event.target.id === "group-pick-new-tag" && S.groupPick) {
        S.groupPick.newTag = event.target.value;
        return syncGroupPickSummary();
      }
      const modelPanel = event.target.closest?.("[data-model-panel]");
      if (modelPanel) {
        const targetCategory = event.target.dataset?.targetCategory;
        if (["rerank", "embedding"].includes(S.modelTab)
          && ["api_key", "retrieval_model", "dimensions"].includes(event.target.dataset?.settingKey)) {
          S.retrievalTests[S.modelTab] = null;
        }
        if (targetCategory && event.target.value !== event.target.dataset.lastValue) {
          const keyName = targetCategory === "summary" ? "summary_api_key"
            : targetCategory === "asr" ? "asr_api_key" : "api_key";
          const keyInput = $(`[data-setting-key='${keyName}']`, modelPanel);
          if (keyInput) keyInput.value = "";
          if (targetCategory === "summary") {
            S.summaryModels = [];
            S.summaryValidation = null;
          } else if (targetCategory === "asr") {
            S.asrModels = [];
            S.asrTestResult = null;
          }
          else {
            S.retrievalModels[targetCategory] = [];
            S.retrievalTests[targetCategory] = null;
          }
          if (targetCategory === "summary" || targetCategory === "asr") {
            const provider = providerForUrl(targetCategory, event.target.value);
            const draftTab = targetCategory === "summary" ? "llm" : "speech";
            if (provider) S.modelDrafts[draftTab].provider = provider;
          }
          event.target.dataset.lastValue = event.target.value;
        }
        captureModelTabDraft();
      }
      const groupSearch = event.target.closest?.("[data-lib-group-search]");
      if (groupSearch) {
        const kind = groupSearch.dataset.libGroupSearch;
        const query = groupSearch.value.trim().toLowerCase();
        S.libGroupSearch[kind] = groupSearch.value;
        const menu = groupSearch.closest(".lib-group-filter__menu");
        let visible = 0;
        menu.querySelectorAll(".lib-group-filter__option").forEach((option) => {
          option.hidden = !String(option.dataset.filterLabel || "").toLowerCase().includes(query);
          if (!option.hidden) visible += 1;
        });
        const empty = menu.querySelector(".lib-group-filter__empty-search");
        if (empty) empty.hidden = visible > 0;
        return;
      }
      if (event.target.id === "ai-triage-scope-title-filter" && S.aiTriage) {
        S.aiTriage.scopeTitleFilter = event.target.value;
        return renderAiTriageScopeList();
      }
      if (event.target.id === "ai-triage-goal" && S.aiTriage) {
        aiTriageCurrentDraft().goal = event.target.value;
        return;
      }
      if (event.target.id === "ai-triage-create-name" && S.aiTriage) {
        aiTriageCurrentDraft().createName = event.target.value;
        return;
      }
      const candidateField = event.target.dataset?.aiTriageCandidateField;
      if (candidateField && S.aiTriage) {
        const candidate = aiTriageCurrentDraft().candidates.find((item) => item.id === event.target.dataset.aiTriageCandidateId);
        if (candidate) candidate[candidateField] = String(event.target.value || "").slice(0, 120);
        return;
      }
      const modelPicker = event.target.closest?.("[data-model-picker]");
      if (modelPicker) renderModelCandidates(modelPicker);
      if (event.target.matches?.("[data-setting-key='summary_api_url'], [data-setting-key='asr_api_url']")) {
        syncPresetHighlight($("#set-pane"), event.target.dataset.settingKey, event.target.value);
      }
      if (event.target.id === "intake-links") {
        invalidateIntakePreview();
        renderIntakeCount();
        renderIntakeControls();
        clearTimeout(intakeProbeTimer);
        if (intakeRows().length) intakeProbeTimer = setTimeout(() => intakeQuery(), 350);
      }
      if (event.target.id === "lib-search") {
        S.libQuery = event.target.value;
        S.libCollection = null;
        clearTimeout(libSearchTrackTimer);
        clearTimeout(libSearchFetchTimer);
        const seq = ++libSearchSeq;
        const query = S.libQuery.trim();
        S.libSearchRemoteQuery = "";
        S.libSearchRemoteIds = null;
        if (query) {
          libSearchTrackTimer = setTimeout(() => trackUsage({ lib_search_count: 1 }), 800);
          libSearchFetchTimer = setTimeout(async () => {
            const entries = await api(`/history?archived_only=true&compact=true&limit=2000&q=${encodeURIComponent(query)}`).catch(() => null);
            const normalizedQuery = query.toLowerCase();
            if (!entries || seq !== libSearchSeq || normalizedQuery !== S.libQuery.trim().toLowerCase()) return;
            S.libSearchRemoteIds = new Set(entries.map((entry) => contentOf(entry).id));
            S.libSearchRemoteQuery = normalizedQuery;
            renderLibrary();
          }, 180);
        }
        renderLibrary();
      }
      if (event.target.id === "doc-quick-search") { S.quickQuery = event.target.value; renderQuickList(); }
    });
    document.addEventListener("focusin", (event) => {
      const modelPicker = event.target.closest?.("[data-model-picker]");
      if (modelPicker) renderModelCandidates(modelPicker);
    });
    document.addEventListener("focusout", (event) => {
      const modelPicker = event.target.closest?.("[data-model-picker]");
      if (modelPicker) window.setTimeout(() => {
        if (!modelPicker.closest(".model-picker")?.contains(document.activeElement)) closeModelCandidates(modelPicker);
      }, 0);
    });
    document.addEventListener("pointerdown", (event) => {
      if (event.target.closest?.('[data-act="model-candidate"]')) event.preventDefault();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !$("#import-settings-dialog").hidden) {
        event.preventDefault();
        finishImportSettings(false);
        return;
      }
      if (event.key === "Escape" && !$("#xhs-import-reminder").hidden) {
        event.preventDefault();
        closeXhsImportReminder();
        return;
      }
      if (event.key === "Escape" && !$("#account-import-close-confirm").hidden) {
        event.preventDefault();
        $("#account-import-close-confirm").hidden = true;
        return;
      }
      if (event.key === "Escape" && !$("#account-import-progress-dialog").hidden) {
        event.preventDefault();
        $("#account-import-progress-close").click();
        return;
      }
      if (event.key === "Escape" && !$("#account-import-modal").hidden) {
        event.preventDefault();
        const state = S.accountImport;
        const batch = state && (S.accountImportBatches.get(state.source)
          || S.accountImportBatches.get(`${state.source}:import`));
        if (state && (state.submitting || state.step === "scanning" || batch?.phase === "scanning"))
          backgroundAccountImport();
        else closeAccountImport();
        return;
      }
      if (event.target.id === "ai-triage-create-name" && event.key === "Enter") {
        event.preventDefault();
        return aiTriageCreateGroup();
      }
      if (event.key === "Escape" && S.groupPick) {
        event.preventDefault();
        return closeGroupPickModal();
      }
      if (event.key === "Escape" && S.libGroupMenu) {
        event.preventDefault();
        const trigger = $(`[data-act="lib-group-menu-toggle"][data-kind="${S.libGroupMenu}"]`);
        closeLibraryGroupMenu();
        trigger?.focus();
        return;
      }
      if (event.key === "Escape" && S.libMoreOpen) {
        event.preventDefault();
        if (S.libCardDisplayOpen) {
          S.libCardDisplayOpen = false;
          renderCardDisplaySubmenu();
          $("#lib-card-display-btn")?.focus();
        } else {
          closeLibraryMoreMenu();
          $("#lib-more-btn")?.focus();
        }
        return;
      }
      if (event.key === "Escape" && S.libFilterOpen) {
        event.preventDefault();
        closeLibraryFilterPanel();
        $("#lib-filter-btn")?.focus();
        return;
      }
      if (event.target.id === "confirm-dialog-input" && event.key === "Enter") {
        event.preventDefault();
        $("#confirm-dialog-submit").click();
        return;
      }
      const selectTrigger = event.target.closest?.("[data-product-select-trigger]");
      if (selectTrigger) {
        const host = selectTrigger.closest(".product-select");
        const menu = $(".product-select__options", host);
        const select = $("select", host);
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          const direction = event.key === "ArrowDown" ? 1 : -1;
          if (menu.hidden) {
            const count = $$('[data-product-select-option]', menu).length;
            const selected = select?.selectedIndex ?? 0;
            openProductSelect(selectTrigger, (selected + direction + count) % count);
          } else moveProductSelectOption(host, direction);
          return;
        }
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          if (menu.hidden) openProductSelect(selectTrigger, select?.selectedIndex ?? 0);
          else closeProductSelect(host);
          return;
        }
        if (event.key === "Escape" && !menu.hidden) {
          event.preventDefault();
          closeProductSelect(host);
          return;
        }
      }
      const selectOption = event.target.closest?.("[data-product-select-option]");
      if (selectOption) {
        const host = selectOption.closest(".product-select");
        const options = $$('[data-product-select-option]', host);
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          moveProductSelectOption(host, event.key === "ArrowDown" ? 1 : -1);
          return;
        }
        if (event.key === "Home" || event.key === "End") {
          event.preventDefault();
          options[event.key === "Home" ? 0 : options.length - 1]?.focus();
          return;
        }
        if (event.key === "Escape") {
          event.preventDefault();
          closeProductSelect(host);
          $("[data-product-select-trigger]", host)?.focus();
          return;
        }
      }
      const modelPicker = event.target.closest?.("[data-model-picker]");
      if (modelPicker && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
        event.preventDefault();
        moveModelCandidate(modelPicker, event.key === "ArrowDown" ? 1 : -1);
        return;
      }
      if (modelPicker && event.key === "Enter" && modelPicker.getAttribute("aria-expanded") === "true") {
        const selected = $('[aria-selected="true"]', $(`#${modelPicker.id.replace(/-input$/, "-options")}`));
        if (selected) {
          event.preventDefault();
          selectModelCandidate(modelPicker, selected.dataset.modelValue);
          return;
        }
      }
      if (modelPicker && event.key === "Escape" && modelPicker.getAttribute("aria-expanded") === "true") {
        event.preventDefault();
        closeModelCandidates(modelPicker);
        return;
      }
      if (event.key === "Escape") { closeAccountImport(); closeSheet(); closePopmenu(); closeRestyle(); closeConfirmation(); dismissTriage(); hideTip(); }
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter" && S.route === "ask") askSend();
    });
    window.addEventListener("popstate", () => {
      const id = new URL(window.location.href).searchParams.get("content_id");
      if (!id && S.route === "content" && S.contentReturn?.route === "ai-triage") {
        returnFromContent();
        return;
      }
      if (id) { go("content"); openContent(id); } else go("intake");
    });
    const previousKbBack = window.__kbBack;
    window.__kbBack = () => {
      if (S.route === "content" && S.contentReturn?.route === "ai-triage") {
        returnFromContent();
        return true;
      }
      return typeof previousKbBack === "function" ? previousKbBack() : false;
    };
    window.addEventListener("pagehide", () => flushUsageTelemetry({ keepalive: true }));
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flushUsageTelemetry({ keepalive: true });
    });
  }

  /* ------------------------- 启动 ------------------------- */
  async function boot() {
    applyUiSkin(S.uiSkin);
    applyUiTheme(S.uiTheme);
    initTooltip();
    bindEvents();
    ["import-settings-style", "import-settings-strength", "restyle-style", "restyle-strength"]
      .forEach((id) => enhanceProductSelect(document.getElementById(id)));
    initAskState();
    initAskResizers();
    renderIntakeCount();
    $("#export-path-row").hidden = false;
    try {
      const [health, meta] = await Promise.all([api("/health", { absolute: true }), api("/api/v1/meta", { absolute: true })]);
      S.appMeta = meta;
      // 11-25 R18：占位符未被替换说明脚本没有经过服务端注入，按版本不一致处理。
      if (health.api_contract_version === CONTRACT) {
        console.info("[boot] 本地服务已连接", meta.version);
      } else {
        toast("本地服务版本与前端不一致，请刷新页面");
      }
    } catch (error) {
      toast("本地服务未连接，请启动产品服务");
    }
    await loadBase();
    syncSetupGuide();
    void loadAccessInfo();
    // 默认选中首个会话：与图三「选中会话蓝底 + 仅该条显示删除键」一致。
    // 详情取真实接口数据，回答时间由 renderAskStream 从消息字段渲染。
    if (!S.sessionId && S.sessions.length) {
      S.sessionId = S.sessions[0].id;
      try { S.sessionDetail = await api(`/ask/sessions/${S.sessionId}`); }
      catch (error) { S.sessionDetail = null; }
    }
    const params = new URL(window.location.href).searchParams;
    const contentId = params.get("content_id");
    if (contentId) { go("content"); await openContent(contentId); }
    else if (S.route === "intake") go("intake");
    renderLibrary(); renderJobs(); renderAsk(); renderAskStream(); renderSettingsPane();
    syncSetupGuide();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
