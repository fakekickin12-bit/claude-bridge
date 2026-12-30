"use strict";

(() => {
  const CLIENT_VERSION = '__BRIDGE_BUILD__';
  const storageKey = "claude-bridge.mobile.v1";
  const draftsKey = "claude-bridge.mobile.drafts.v1";
  const draftLimit = 10;
  const themeKey = "claude-bridge.theme.v1";
  const themePackKey = "claude-bridge.theme-pack.v1";
  // Where each shared icon lives in the page, for theme packs that redraw icons.
  const iconSymbols = {mic: "mic-icon", paperclip: "paperclip", refresh: "refresh-icon"};
  const packVariables = new Set(["--canvas", "--rail", "--ink", "--heading", "--blue", "--blue-dark", "--line", "--muted", "--reply",
    "--white", "--inset", "--on-accent", "--accent-text", "--danger", "--success"]);
  let themePacks = [];
  let themesLoaded = false;
  const originalIcons = new Map();
  const defaultAccent = "#286db7";
  const updateAttemptsKey = "claude-bridge.auto-update-targets.v1";
  const terminalStates = new Set(["translated", "pasted", "submitted", "failed", "unknown"]);
  const stateLabels = {
    queued: "等待处理", running: "正在处理", translated: "已翻译", pasted: "已载入草稿",
    submitted: "已提交", failed: "尚未发送", unknown: "结果未确认"
  };
  const actionLabels = {
    translate: "翻译指令", send: "发送英文稿", translate_send: "翻译并发送",
    new: "新建对话", translate_reply: "翻译回复", open_project: "打开项目", switch_project: "切换会话", match_current: "匹配当前对话"
  };
  const navigationActions = new Set(["new", "open_project", "switch_project", "match_current"]);
  const deliveryActions = new Set(["send", "translate_send"]);
  const byId = id => document.getElementById(id);
  const ui = {
    login: byId("login-view"), app: byId("app-view"), startup: byId("startup-state"),
    loginForm: byId("login-form"), deviceLabel: byId("device-label"), pairingCode: byId("pairing-code"),
    loginButton: byId("login-button"),
    loginError: byId("login-error"), logout: byId("logout-button"), connection: byId("connection-state"),
    mobileMenu: byId("mobile-menu-button"), connectionPanel: byId("connection-panel") || document.querySelector(".connection-strip"),
    updateBanner: byId("update-banner"), updateDescription: byId("update-description"),
    updatePage: byId("update-page-button"),
    profile: byId("profile-select"), model: byId("profile-model"), targetState: byId("target-state"),
    targetTitle: byId("target-title"), targetDetail: byId("target-detail"), newButton: byId("new-button"),
    matchCurrent: byId("match-current-button"), projectsButton: byId("projects-button"), projectsPanel: byId("projects-panel"),
    projectsStatus: byId("projects-status"), project: byId("project-select"),
    refreshProjects: byId("projects-refresh-button"),
    sessionPicker: byId("session-picker"), session: byId("session-select"),
    enterSession: byId("enter-session-button"),
    desktopOpen: byId("desktop-open-button"), windowsDesktop: byId("windows-desktop-button"),
    themeMode: byId("theme-mode"), themeAccent: byId("theme-accent"), themeReset: byId("theme-reset"),
    source: byId("source"), english: byId("english"), draftState: byId("draft-state"), copyEnglish: byId("english-copy-button"),
    draftSelect: byId("draft-select"), newDraft: byId("new-draft-button"), voice: byId("voice-button"),
    attach: byId("attach-button"), fileInput: byId("file-input"), attachments: byId("attachment-list"),
    attachmentHint: byId("attachment-hint"), autoEnter: byId("auto-enter"),
    translate: byId("translate-button"), send: byId("send-button"), translateSend: byId("translate-send-button"),
    jobStatus: byId("job-status"), jobTitle: byId("job-title"), jobDetail: byId("job-detail"),
    jobSpinner: byId("job-spinner"), checkedUbuntu: byId("checked-ubuntu-button"),
    notice: byId("notice"), workspace: document.querySelector(".workspace"),
    recovery: byId("request-recovery"), recoveryDescription: byId("recovery-description"),
    retryRequest: byId("retry-request-button"), abandonRequest: byId("abandon-request-button"),
    replyHeading: byId("reply-heading"), replyToggle: byId("translate-reply-button"), replySound: byId("reply-sound-button"),
    refresh: byId("refresh-button"), replyStatus: byId("reply-status"), replyText: byId("reply-text"),
    replyEmpty: byId("reply-empty"), replyUpdated: byId("reply-updated"), replyNew: byId("reply-new"),
    history: byId("history-list"), historyEmpty: byId("history-empty"),
    historyRefresh: byId("history-refresh-button"), saved: byId("saved-state")
  };

  let authenticated = false;
  let hadAuthenticatedSession = false;
  let connected = false;
  let csrf = "";
  let serverState = null;
  let selectedProfile = "";
  let boundSource = null;
  let draftRevision = 0;
  let draftId = "";
  let parkedDrafts = [];
  let draftOrder = 0;
  let draftListDirty = false;
  let pendingRelease = [];
  let releaseRequest = null;
  let releaseRetryAt = 0;
  let releaseUnsupported = false;
  const trackedUploads = new Set();
  const voiceRate = 16000;
  const voiceMaxSeconds = 120;
  let voiceCapture = null;
  let voiceBusy = false;
  // Reply notice: the last reply the user was told about, and whether one still waits to be seen.
  const pageTitle = document.title || "Claude Bridge";
  let replySound = true;
  let replyAnnounced = null;
  let replyUnseen = false;
  let chimeContext = null;
  let alertIcon;
  let attachmentItems = [];
  let uploadCount = 0;
  let pendingJob = null;
  let composeResultShown = false;
  let pendingReplyJob = null;
  let lastUncertain = null;
  let posting = false;
  let copyingEnglish = false;
  let stateRequest = null;
  let jobRequest = null;
  let historyRequest = null;
  let projectsRequest = null;
  let projectsLoading = false;
  let projectsTimer = null;
  let projectCatalog = null;
  let chosenProjectId = "";
  let chosenSessionId = "";
  let replyNavigation = null;
  let stateTimer = null;
  let jobTimer = null;
  let updateTimer = null;
  let versionRequest = null;
  let availableVersion = "";
  let reloading = false;
  let updateSaveFailed = false;
  let automaticUpdateBlocked = false;
  let mobileMenuExpanded = false;
  let replyTranslated = false;
  let activeTab = "compose";
  let lastReplyHash = "";
  const handledJobs = new Map();
  const receiptJobs = new Map();
  const receiptChecks = new Map();
  const translatedReplies = new Map();
  const replyStreams = new Map();
  const replyStreamFailures = new Map();
  const replyFailures = new Map();
  const requestedReplies = new Set();
  const retryReplyKeys = new Set();
  const missingJobs = new Set();
  const postingIds = new Set();

  class ApiError extends Error {
    constructor(message, status = 0) {
      super(message);
      this.status = status;
    }
  }

  function readStored() {
    try {
      const stored = JSON.parse(localStorage.getItem(storageKey) || "{}");
      return stored && typeof stored === "object" ? stored : {};
    } catch (_) {
      return {};
    }
  }

  // Appearance is a choice of this browser: light (white) by default, dark, and an optional theme colour.
  function readTheme() {
    let saved = {};
    try {
      saved = JSON.parse(localStorage.getItem(themeKey) || "{}") || {};
    } catch (_) {
      saved = {};
    }
    return {mode: saved.mode === "dark" ? "dark" : "light",
      accent: typeof saved.accent === "string" && /^#[0-9a-f]{6}$/i.test(saved.accent) ? saved.accent.toLowerCase() : defaultAccent,
      pack: typeof saved.pack === "string" && /^[a-z0-9][a-z0-9-]{0,39}$/.test(saved.pack) ? saved.pack : "",
      // This browser's own colour inside the glass of a glass-style theme; empty means the theme's.
      glass: typeof saved.glass === "string" && /^#[0-9a-f]{6}$/i.test(saved.glass) ? saved.glass.toLowerCase() : ""};
  }

  function luminanceOf(colour) {
    const [red, green, blue] = [1, 3, 5].map(index => parseInt(colour.slice(index, index + 2), 16) / 255)
      .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
  }

  function hexColour(value) {
    return typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value) ? value.toLowerCase() : "";
  }

  // A theme pack as the PC described it, reduced to values that are safe to put into the page's style.
  function cleanPack(value) {
    if (!value || typeof value !== "object" || typeof value.id !== "string" || !/^[a-z0-9][a-z0-9-]{0,39}$/.test(value.id)) return null;
    const variables = {};
    for (const [name, colour] of Object.entries(value.variables && typeof value.variables === "object" ? value.variables : {})) {
      if (packVariables.has(name) && typeof colour === "string" && /^#[0-9a-f]{6}$/i.test(colour)) variables[name] = colour;
    }
    const icons = {};
    for (const [name, path] of Object.entries(value.icons && typeof value.icons === "object" ? value.icons : {})) {
      if (/^[a-z-]{1,24}$/.test(name) && typeof path === "string" && /^[MmLlHhVvCcSsQqTtAaZz0-9eE .,+-]{1,6000}$/.test(path)) icons[name] = path;
    }
    const chime = (Array.isArray(value.chime) ? value.chime : []).filter(note => Array.isArray(note) && note.length === 2
      && note.every(Number.isFinite) && note[0] >= 100 && note[0] <= 4000 && note[1] >= 0.03 && note[1] <= 0.6).slice(0, 12);
    const strength = Number(value.glass?.opacity);
    return {id: value.id, name: typeof value.name === "string" ? value.name.slice(0, 40) : value.id, mode: value.mode === "dark" ? "dark" : "light",
      variables, icons, chime, background: value.background === true, style: value.style === "glass" ? "glass" : "flat",
      glass: {tint: hexColour(value.glass?.tint) || "#ffffff", second: hexColour(value.glass?.second) || "#22a391",
        glow: Array.isArray(value.glass?.glow) && value.glass.glow.length === 3 && value.glass.glow.every(hexColour)
          ? value.glass.glow.map(hexColour) : ["#f7b9cc", "#b7a6f6", "#8fe1d8"],
        opacity: Number.isFinite(strength) && strength >= 10 && strength <= 95 ? Math.round(strength) : 22},
      revision: typeof value.revision === "string" && /^[0-9a-f]{1,32}$/.test(value.revision) ? value.revision : "0"};
  }

  function savedPack(id) {
    if (!id) return null;
    const listed = themePacks.find(pack => pack.id === id);
    // Once the PC has answered, its list decides; before that, the copy remembered from the last visit.
    if (listed || themesLoaded === "listed") return listed || null;
    try {
      const stored = cleanPack(JSON.parse(localStorage.getItem(themePackKey) || "null"));
      return stored && stored.id === id ? stored : null;
    } catch (_) {
      return null;
    }
  }

  function applyPackIcons(pack) {
    if (typeof document.getElementById !== "function") return;
    for (const [id, path] of originalIcons) path.node.setAttribute("d", path.d);
    originalIcons.clear();
    for (const [name, d] of Object.entries(pack?.icons || {})) {
      const node = document.getElementById(iconSymbols[name] || `i-${name}`)?.querySelector?.("path");
      if (!node?.getAttribute) continue;
      originalIcons.set(name, {node, d: node.getAttribute("d")});
      node.setAttribute("d", d);
    }
  }

  let activePack = null;
  let packProperties = [];

  function applyTheme(theme, save = false) {
    const root = document.documentElement;
    const pack = savedPack(theme.pack);
    if (!pack) theme = {...theme, pack: ""};
    activePack = pack;
    if (root?.style && root.dataset) {
      for (const name of packProperties) root.style.removeProperty(name);
      packProperties = [];
      delete root.dataset.backdrop;
      delete root.dataset.style;
      root.style.removeProperty("--backdrop");
      applyPackIcons(pack);
    }
    const glass = pack?.style === "glass";
    if (pack && root?.style && root.dataset) {
      // A theme pack from the PC: its colours, redrawn icons and background replace the basic look.
      const tint = glass ? theme.glass || pack.glass.tint : "";
      // A dark colour in the glass of a light theme (or the reverse) takes the other side's text and controls.
      const dark = glass ? luminanceOf(tint) < 0.179 : pack.mode === "dark";
      const flipped = dark !== (pack.mode === "dark");
      if (dark) root.dataset.theme = "dark";
      else delete root.dataset.theme;
      root.dataset.accent = "custom";
      const set = (name, value) => {
        root.style.setProperty(name, value);
        packProperties.push(name);
      };
      for (const [name, colour] of Object.entries(pack.variables)) {
        if (!flipped || name === "--blue" || name === "--blue-dark" || name === "--on-accent") set(name, colour);
      }
      if (glass) {
        root.dataset.style = "glass";
        set("--glass", tint);
        set("--glass-strength", `${pack.glass.opacity}%`);
        set("--second", pack.glass.second);
        // White on the second colour only where it can be read; otherwise dark.
        set("--on-second", 1.05 / (luminanceOf(pack.glass.second) + 0.05) >= 3 ? "#ffffff" : "#10202f");
        pack.glass.glow.forEach((colour, index) => set(`--glow-${index + 1}`, colour));
        if (flipped) set("--glass-back", "color-mix(in srgb, var(--canvas) 60%, transparent)");
      }
      if (pack.background) {
        root.dataset.backdrop = "1";
        root.style.setProperty("--backdrop", `url("/api/themes/${pack.id}/background?v=${pack.revision}")`);
      }
      const bar = typeof document.querySelector === "function" ? document.querySelector('meta[name="theme-color"]') : null;
      if (bar?.setAttribute) bar.setAttribute("content", pack.variables["--canvas"] || (pack.mode === "dark" ? "#0f1722" : "#edf3f8"));
    } else if (root?.style && root.dataset) {
      if (theme.mode === "dark") root.dataset.theme = "dark";
      else delete root.dataset.theme;
      if (theme.accent === defaultAccent) {
        delete root.dataset.accent;
        root.style.removeProperty("--blue");
        root.style.removeProperty("--on-accent");
      } else {
        // Dark text on a light theme colour, white text on a dark one.
        const [red, green, blue] = [1, 3, 5].map(index => parseInt(theme.accent.slice(index, index + 2), 16) / 255)
          .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
        const luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue;
        root.dataset.accent = "custom";
        root.style.setProperty("--blue", theme.accent);
        root.style.setProperty("--on-accent", 1.05 / (luminance + 0.05) >= 3 ? "#ffffff" : "#10202f");
      }
      const bar = typeof document.querySelector === "function" ? document.querySelector('meta[name="theme-color"]') : null;
      if (bar?.setAttribute) bar.setAttribute("content", theme.mode === "dark" ? "#0f1722" : "#edf3f8");
    }
    if (ui.themeMode) ui.themeMode.value = pack ? `pack:${pack.id}` : theme.mode;
    if (ui.themeAccent) {
      // In a glass-style theme the colour box chooses the colour inside the glass.
      ui.themeAccent.value = glass ? theme.glass || pack.glass.tint : theme.accent;
      ui.themeAccent.disabled = Boolean(pack) && !glass;
      ui.themeAccent.title = glass ? "玻璃颜色：玻璃里面的颜色，深色会让文字自动变浅" : "自定义主题色：按钮、选中项和图标的颜色";
      ui.themeAccent.setAttribute?.("aria-label", glass ? "玻璃颜色" : "主题色");
    }
    if (save) {
      try {
        localStorage.setItem(themeKey, JSON.stringify(theme));
        if (pack) localStorage.setItem(themePackKey, JSON.stringify(pack));
      } catch (_) {
        // The look still applies to this visit.
      }
    }
  }

  function readPairingCodeFromUrl() {
    const fragment = new URLSearchParams(window.location.hash.slice(1));
    if (!fragment.has("pair")) return;
    const code = fragment.get("pair");
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    if (code && code.length <= 200) ui.pairingCode.value = code;
  }

  function restoreDraft() {
    const stored = readStored();
    ui.source.value = typeof stored.source === "string" ? stored.source : "";
    ui.english.value = typeof stored.english === "string" ? stored.english : "";
    boundSource = typeof stored.boundSource === "string" ? stored.boundSource : null;
    draftRevision = Number.isSafeInteger(stored.revision) ? stored.revision : 0;
    selectedProfile = typeof stored.profile === "string" ? stored.profile : "";
    attachmentItems = Array.isArray(stored.attachments) ? stored.attachments.filter(item =>
      item && typeof item.id === "string" && typeof item.name === "string"
    ) : [];
    pendingJob = validPending(stored.pendingJob) ? stored.pendingJob : null;
    pendingReplyJob = validPending(stored.pendingReplyJob) ? stored.pendingReplyJob : null;
    lastUncertain = validPending(stored.lastUncertain) && deliveryActions.has(stored.lastUncertain.action) ? stored.lastUncertain : null;
    replyNavigation = stored.replyNavigation && /^[a-f0-9]{32}$/.test(stored.replyNavigation.id) ? stored.replyNavigation : null;
    if (!replyNavigation && pendingJob && navigationActions.has(pendingJob.action)) {
      replyNavigation = {id: pendingJob.id, context: "", show_reply: pendingJob.action !== "new", action: pendingJob.action};
    }
    for (const job of Array.isArray(stored.receiptJobs) ? stored.receiptJobs : []) {
      if (validPending(job) && deliveryActions.has(job.action)) receiptJobs.set(job.id, job);
    }
    if (lastUncertain && !receiptJobs.has(lastUncertain.id)) receiptJobs.set(lastUncertain.id, lastUncertain);
    ui.autoEnter.checked = stored.autoEnter !== false;
    replyTranslated = stored.replyTranslated === true;
    replySound = stored.replySound !== false;
    restoreDraftList(stored);
    renderAttachments();
    renderDraftState();
    if (lastUncertain) renderJob({id: lastUncertain.id, action: lastUncertain.action, state: "unknown", error: "请先查看 Ubuntu，再确认是否需要继续发送。"});
  }

  function validDraftId(value) {
    return typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
  }

  // The draft being edited lives in the main record, exactly as before. Other
  // recent drafts are parked in their own record; together they never exceed
  // the limit, also right after loading data written by an older page.
  function restoreDraftList(stored) {
    draftId = validDraftId(stored.draftId) ? stored.draftId : makeId();
    let saved = {};
    try {
      saved = JSON.parse(localStorage.getItem(draftsKey) || "{}") || {};
    } catch (_) {
      saved = {};
    }
    const seen = new Set([draftId]);
    parkedDrafts = (Array.isArray(saved.drafts) ? saved.drafts : []).filter(draft =>
      draft && typeof draft === "object" && validDraftId(draft.id) && Number.isSafeInteger(draft.order) &&
      typeof draft.source === "string" && typeof draft.english === "string" && Array.isArray(draft.attachments)
    ).map(draft => ({...draft, attachments: draft.attachments.filter(item =>
      item && typeof item.id === "string" && typeof item.name === "string")}))
      .sort((left, right) => right.order - left.order)
      .filter(draft => !seen.has(draft.id) && seen.add(draft.id));
    draftOrder = parkedDrafts.reduce((highest, draft) => Math.max(highest, draft.order), 0);
    pendingRelease = (Array.isArray(saved.release) ? saved.release : []).filter(validDraftId);
    for (const draft of parkedDrafts) for (const item of draft.attachments) trackedUploads.add(item.id);
    if (enforceDraftLimit() || collectUnusedUploads()) {
      draftListDirty = true;
      saveDraft();
    }
    renderDraftList();
  }

  function currentDraftEmpty() {
    return !ui.source.value.trim() && !ui.english.value.trim() && !attachmentItems.length;
  }

  function enforceDraftLimit() {
    // Once it has content, the draft being edited is the most recent one.
    const evicted = parkedDrafts.splice(Math.max(0, draftLimit - (currentDraftEmpty() ? 0 : 1)));
    for (const draft of evicted) forgetRecovery(draft);
    return evicted.length > 0;
  }

  function forgetRecovery(draft) {
    // A discarded draft keeps only the request number needed to read its receipt.
    const ids = JSON.stringify(draft.attachments.map(item => item.id));
    for (const job of [...receiptJobs.values(), lastUncertain]) {
      const snapshot = job?.snapshot;
      if (snapshot && snapshot.source === draft.source && snapshot.english === draft.english &&
          JSON.stringify(snapshot.attachment_ids || []) === ids) {
        delete job.snapshot;
        delete job.payload;
      }
    }
  }

  function collectUnusedUploads() {
    // Attachment copies on Windows that no retained draft or pending request uses.
    const used = new Set(attachmentItems.map(item => item.id));
    for (const id of used) trackedUploads.add(id);
    for (const draft of parkedDrafts) for (const item of draft.attachments) used.add(item.id);
    for (const id of pendingJob?.payload?.attachment_ids || []) used.add(id);
    let added = false;
    for (const id of trackedUploads) {
      if (used.has(id)) continue;
      trackedUploads.delete(id);
      if (validDraftId(id) && !pendingRelease.includes(id)) {
        pendingRelease.push(id);
        added = true;
      }
    }
    if (added) {
      pendingRelease = pendingRelease.slice(-500);
      releaseRetryAt = 0;
    }
    return added;
  }

  function saveDraftList() {
    localStorage.setItem(draftsKey, JSON.stringify({drafts: parkedDrafts, release: pendingRelease}));
    draftListDirty = false;
  }

  async function flushReleases() {
    if (!pendingRelease.length || releaseRequest || releaseUnsupported || !authenticated || !connected ||
        Date.now() < releaseRetryAt) return;
    const ids = pendingRelease.slice(0, 200);
    releaseRequest = (async () => {
      try {
        const result = await api("/api/uploads/release", {method: "POST", body: {ids}});
        const released = new Set(Array.isArray(result.released) ? result.released : []);
        pendingRelease = pendingRelease.filter(id => !released.has(id));
        try {
          saveDraftList();
        } catch (_) {
          draftListDirty = true;
        }
      } catch (error) {
        // Best effort. A backend without this route keeps the files until it is updated.
        if (error.status === 404 || error.status === 405) releaseUnsupported = true;
      } finally {
        releaseRequest = null;
        if (pendingRelease.length) releaseRetryAt = Date.now() + 30000;
      }
    })();
    return releaseRequest;
  }

  function parkCurrentDraft() {
    if (currentDraftEmpty()) return;
    draftOrder += 1;
    parkedDrafts.unshift({id: draftId, order: draftOrder, savedAt: Date.now(), source: ui.source.value,
      english: ui.english.value, boundSource, attachments: attachmentItems.map(item => ({...item}))});
    draftListDirty = true;
  }

  function showDraft(draft) {
    draftId = draft?.id || makeId();
    ui.source.value = draft?.source || "";
    ui.english.value = draft?.english || "";
    boundSource = typeof draft?.boundSource === "string" ? draft.boundSource : null;
    attachmentItems = draft ? draft.attachments.map(item => ({...item})) : [];
    draftRevision += 1;
    if (!pendingJob && !posting && composeResultShown) {
      ui.jobStatus.hidden = true;
      composeResultShown = false;
    }
    renderAttachments();
    saveDraft();
    renderDraftList();
    renderControls();
  }

  function draftSwitchBlocked() {
    return Boolean(pendingJob || posting || uploadCount || voiceActive());
  }

  // Voice input: the browser records, the user's own Windows PC recognizes the
  // speech offline, and the text is appended to the Chinese instruction.
  function voiceActive() {
    return Boolean(voiceCapture || voiceBusy);
  }

  function releaseVoiceCapture(capture) {
    try {
      capture.processor.onaudioprocess = null;
      capture.input.disconnect();
      capture.processor.disconnect();
    } catch (_) {
      // Already disconnected.
    }
    for (const track of capture.stream.getTracks()) track.stop();
    capture.context.close?.();
  }

  function voiceWav(capture) {
    let samples = new Float32Array(capture.length);
    let offset = 0;
    for (const chunk of capture.chunks) {
      samples.set(chunk, offset);
      offset += chunk.length;
    }
    if (capture.rate !== voiceRate) {
      // Browsers that ignore the requested rate: resample by linear interpolation.
      const ratio = capture.rate / voiceRate;
      const resampled = new Float32Array(Math.floor(samples.length / ratio));
      for (let index = 0; index < resampled.length; index += 1) {
        const position = index * ratio;
        const left = Math.floor(position);
        const right = Math.min(left + 1, samples.length - 1);
        resampled[index] = samples[left] + (samples[right] - samples[left]) * (position - left);
      }
      samples = resampled;
    }
    if (samples.length > voiceRate * voiceMaxSeconds) samples = samples.subarray(0, voiceRate * voiceMaxSeconds);
    const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
    const text = (position, value) => { for (let index = 0; index < value.length; index += 1) view.setUint8(position + index, value.charCodeAt(index)); };
    text(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    text(8, "WAVEfmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, voiceRate, true);
    view.setUint32(28, voiceRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    text(36, "data");
    view.setUint32(40, samples.length * 2, true);
    for (let index = 0; index < samples.length; index += 1) {
      const value = Math.max(-1, Math.min(1, samples[index]));
      view.setInt16(44 + index * 2, Math.round(value * 32767), true);
    }
    return new Blob([view.buffer], {type: "audio/wav"});
  }

  async function startVoice() {
    if (serverState?.capabilities?.voice_input !== true) {
      showNotice("Windows 尚未配置本机语音识别。请在桌面「设置 → 语音输入」选择识别程序和模型，再重启手机后台。", true);
      return;
    }
    const Context = globalThis.AudioContext || globalThis.webkitAudioContext;
    if (typeof globalThis.navigator?.mediaDevices?.getUserMedia !== "function" || !Context) {
      showNotice("此浏览器不支持网页录音，可改用输入法自带的语音输入。", true);
      return;
    }
    voiceBusy = true;
    renderControls();
    let stream = null;
    try {
      stream = await globalThis.navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}});
      let context;
      try {
        context = new Context({sampleRate: voiceRate});
      } catch (_) {
        context = new Context();
      }
      await context.resume?.();
      const input = context.createMediaStreamSource(stream);
      const processor = context.createScriptProcessor(4096, 1, 1);
      const capture = {stream, context, input, processor, chunks: [], length: 0, rate: context.sampleRate, draftId};
      processor.onaudioprocess = event => {
        const data = event.inputBuffer.getChannelData(0);
        capture.chunks.push(new Float32Array(data));
        capture.length += data.length;
        if (voiceCapture === capture && capture.length >= capture.rate * voiceMaxSeconds) stopVoice();
      };
      input.connect(processor);
      processor.connect(context.destination);
      voiceCapture = capture;
      showNotice(`正在录音，再点一次麦克风结束（最长 ${voiceMaxSeconds / 60} 分钟）。`);
    } catch (error) {
      for (const track of stream?.getTracks() || []) track.stop();
      showNotice(error?.name === "NotAllowedError" || error?.name === "SecurityError" ?
        "浏览器未允许使用麦克风，请在网站权限中开启后重试。" : "无法开始录音，请检查麦克风。", true);
    } finally {
      voiceBusy = false;
      renderControls();
    }
  }

  async function stopVoice() {
    const capture = voiceCapture;
    if (!capture || voiceBusy) return;
    voiceCapture = null;
    voiceBusy = true;
    releaseVoiceCapture(capture);
    renderControls();
    showNotice("正在 Windows 本机识别语音…");
    try {
      if (capture.length < capture.rate * 0.3) throw new ApiError("录音太短，请多说一点再结束。");
      const result = await api("/api/voice", {method: "POST", body: voiceWav(capture), timeout: 180000});
      const spoken = typeof result.text === "string" ? result.text.trim() : "";
      if (!spoken) throw new ApiError("没有识别到语音内容，请靠近麦克风再试一次。");
      if (capture.draftId !== draftId) {
        // The message this was spoken for has been sent meanwhile; keep the words, do not mix drafts silently.
        showNotice(`草稿已变化，语音文字未自动加入：${spoken}`, true);
        return;
      }
      const existing = ui.source.value;
      const glue = existing && !/\s$/.test(existing) && /[A-Za-z0-9]$/.test(existing) && /^[\x00-\x7f]/.test(spoken) ? " " : "";
      ui.source.value = existing + glue + spoken;
      draftChanged();
      showNotice("语音文字已加入中文指令，请检查后翻译。");
    } catch (error) {
      if (error.status !== 401) showNotice(error.message || "语音识别未完成，请重试。", true);
    } finally {
      voiceBusy = false;
      renderControls();
    }
  }

  function toggleVoice() {
    if (voiceCapture) stopVoice();
    else if (!voiceBusy) startVoice();
  }

  function newDraft() {
    if (draftSwitchBlocked()) return;
    if (currentDraftEmpty()) {
      showNotice("当前已是空白草稿。");
      return;
    }
    parkCurrentDraft();
    showDraft(null);
    showNotice("已开始新草稿，之前的草稿可在“最近草稿”中恢复。");
  }

  function openDraft(id) {
    const index = draftSwitchBlocked() ? -1 : parkedDrafts.findIndex(draft => draft.id === id);
    if (index < 0) {
      renderDraftList();
      return;
    }
    const [draft] = parkedDrafts.splice(index, 1);
    parkCurrentDraft();
    draftListDirty = true;
    showDraft(draft);
    showNotice("已恢复草稿，可继续编辑。");
  }

  function renderDraftList() {
    if (!ui.draftSelect) return;
    ui.draftSelect.replaceChildren(
      makeChoice("", parkedDrafts.length ? `当前草稿（另有 ${parkedDrafts.length} 份可恢复）` : "当前草稿"),
      ...parkedDrafts.map(draft => {
        const text = (draft.source || draft.english).trim().replace(/\s+/g, " ").slice(0, 24) || "（仅附件）";
        const files = draft.attachments.length ? ` [附件 ${draft.attachments.length}]` : "";
        return makeChoice(draft.id, `${formatTime(draft.savedAt)} · ${text}${files}`);
      }));
    ui.draftSelect.value = "";
  }

  function validPending(job) {
    return job && typeof job === "object" && /^[a-f0-9]{32}$/.test(job.id) && typeof job.action === "string";
  }

  function missingPending() {
    return [pendingJob, pendingReplyJob].find(job => job && missingJobs.has(job.id));
  }

  function hasOriginalRequest(job) {
    return job?.payload && job.payload.id === job.id && job.payload.action === job.action;
  }

  function renderRecovery() {
    const missing = missingPending();
    ui.recovery.hidden = !missing;
    if (!missing) return;
    ui.recoveryDescription.textContent = hasOriginalRequest(missing) ?
      "尚未查询到这次操作。重试会使用完全相同的编号和内容，已接收的操作会自动去重。" :
      "尚未查询到这次操作，浏览器中也没有完整的原始请求。请查看 Ubuntu 后结束跟踪。";
    ui.retryRequest.disabled = posting || !hasOriginalRequest(missing);
    ui.abandonRequest.disabled = posting;
  }

  function saveDraft() {
    try {
      const listChanged = enforceDraftLimit() | collectUnusedUploads() | draftListDirty;
      localStorage.setItem(storageKey, JSON.stringify({
        source: ui.source.value, english: ui.english.value, boundSource, revision: draftRevision, draftId,
        profile: selectedProfile, attachments: attachmentItems, autoEnter: ui.autoEnter.checked,
        replyTranslated, replySound, pendingJob, pendingReplyJob, lastUncertain, receiptJobs: [...receiptJobs.values()], replyNavigation
      }));
      if (listChanged) {
        draftListDirty = true;
        saveDraftList();
        renderDraftList();
      }
      flushReleases();
      ui.saved.textContent = "草稿已保存在此浏览器";
      return true;
    } catch (_) {
      ui.saved.textContent = "浏览器未能保存草稿，请保留当前页面";
      return false;
    }
  }

  function draftChanged(englishEdited = false) {
    if (englishEdited) boundSource = ui.source.value;
    draftRevision += 1;
    if (!pendingJob && !posting && composeResultShown) {
      ui.jobStatus.hidden = true;
      composeResultShown = false;
      showNotice("当前草稿尚未发送。");
    }
    saveDraft();
    renderDraftState();
    renderControls();
  }

  function renderDraftState() {
    const stale = Boolean(ui.english.value.trim()) && boundSource !== ui.source.value;
    const hasDraft = Boolean(ui.source.value.trim() || ui.english.value.trim() || attachmentItems.length);
    const activeDraft = pendingJob && sameSnapshot(pendingJob.snapshot);
    ui.draftState.textContent = activeDraft ? pendingJob.action === "translate" ? "正在翻译当前草稿" :
      deliveryActions.has(pendingJob.action) ? "正在发送当前草稿，等待 Ubuntu 确认" : "当前操作正在处理" :
      uncertainDraftMatches() ? "发送结果未确认，请勿重复提交" : stale ? "中文已修改，请重新翻译" :
      hasDraft ? ui.english.value.trim() ? "当前草稿尚未发送" : "当前草稿尚未翻译和发送" : "";
  }

  function showNotice(message, error = false) {
    ui.notice.textContent = message;
    ui.notice.hidden = !message;
    ui.notice.classList.toggle("error", error);
  }

  function showLogin(message = "") {
    authenticated = false;
    connected = false;
    csrf = "";
    stopPolling();
    stopProjectPolling();
    ui.startup.hidden = true;
    ui.app.hidden = true;
    ui.login.hidden = false;
    ui.loginError.textContent = message;
  }

  async function api(path, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), options.timeout || 20000);
    const headers = new Headers(options.headers || {});
    const method = options.method || "GET";
    if (method !== "GET" && csrf) headers.set("X-CSRF-Token", csrf);
    let body = options.body;
    if (typeof Blob !== "undefined" && body instanceof Blob) {
      headers.set("Content-Type", body.type || "application/octet-stream");
    } else if (body !== undefined && !(body instanceof FormData)) {
      headers.set("Content-Type", "application/json");
      body = JSON.stringify(body);
    }
    try {
      const response = await fetch(path, {
        method, body, headers, signal: controller.signal, credentials: "same-origin", cache: "no-store"
      });
      let data;
      try {
        data = await response.json();
      } catch (_) {
        throw new ApiError("服务未返回有效结果，请稍后重新查询。", response.status);
      }
      if (!response.ok) {
        const error = typeof data.error === "string" ? data.error :
          typeof data.detail === "string" ? data.detail : "请求未完成，请稍后重试。";
        if (response.status === 401 && path !== "/api/login") {
          showLogin(hadAuthenticatedSession ? "本设备凭证已失效，请用新的配对码重新登记。草稿已保留。" : "本浏览器尚未登记，请输入配对码。");
        }
        throw new ApiError(error, response.status);
      }
      return data;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      throw new ApiError(error.name === "AbortError" ? "连接超时，正在保留本次操作记录。" : "连接中断，请检查网络。草稿已保留。");
    } finally {
      clearTimeout(timeout);
    }
  }

  async function login(event) {
    event.preventDefault();
    ui.loginButton.disabled = true;
    ui.loginError.textContent = "";
    try {
      const result = await api("/api/login", {method: "POST", body: {
        code: ui.pairingCode.value.trim(), label: ui.deviceLabel.value.trim()
      }});
      csrf = result.csrf || "";
      hadAuthenticatedSession = true;
      ui.pairingCode.value = "";
      await loadState(true);
    } catch (error) {
      ui.loginError.textContent = error.message;
    } finally {
      ui.loginButton.disabled = false;
    }
  }

  async function logout() {
    ui.logout.disabled = true;
    try {
      await api("/api/logout", {method: "POST", body: {}});
      saveDraft();
      hadAuthenticatedSession = false;
      showLogin("本浏览器的设备凭证已撤销。重新登记需要新的配对码。");
    } catch (error) {
      showNotice(error.message, true);
    } finally {
      ui.logout.disabled = false;
    }
  }

  function startPolling() {
    if (!stateTimer) stateTimer = setInterval(() => {
      if (!document.hidden) loadState();
    }, 5000);
    if (!jobTimer) jobTimer = setInterval(() => {
      if (!document.hidden) refreshJobs();
    }, 1000);
    if (/^[a-f0-9]{64}$/.test(CLIENT_VERSION) && !updateTimer) {
      updateTimer = setInterval(() => {
        if (!document.hidden) checkForUpdates();
      }, 30000);
      checkForUpdates();
    }
  }

  function stopPolling() {
    clearInterval(stateTimer);
    clearInterval(jobTimer);
    clearInterval(updateTimer);
    stateTimer = null;
    jobTimer = null;
    updateTimer = null;
  }

  function mutationInFlight() {
    return posting || postingIds.size > 0 || uploadCount > 0;
  }

  function canUpdateAutomatically() {
    const active = serverState?.active_job;
    return connected && !serverState?.worker?.busy && (!active || terminalStates.has(active.state)) &&
      !ui.source.value && !ui.english.value && !attachmentItems.length &&
      !pendingJob && !pendingReplyJob && !lastUncertain && !mutationInFlight();
  }

  function renderAvailableUpdate() {
    if (!ui.updateBanner || !ui.updateDescription) {
      if (availableVersion && authenticated) showNotice(updateSaveFailed ?
        "发现新版本。浏览器未能保存草稿，请保留页面内容后再更新。" : "发现新版本，请在当前操作完成后刷新页面。");
      return;
    }
    ui.updateBanner.hidden = !availableVersion || !authenticated;
    ui.updateDescription.textContent = updateSaveFailed ? "浏览器未能保存草稿，请保留页面内容后再更新。" :
      automaticUpdateBlocked ? "页面仍待更新，请点击“更新页面”重试。" :
      mutationInFlight() ? "正在提交或上传，请完成后再更新页面。" : "草稿和本次操作记录会保留在此浏览器。";
  }

  function recordAutomaticUpdateAttempt() {
    try {
      const stored = window.sessionStorage.getItem(updateAttemptsKey);
      const versions = stored ? JSON.parse(stored) : [];
      if (!Array.isArray(versions) || versions.some(version => typeof version !== "string" || !/^[a-f0-9]{64}$/.test(version))) return false;
      if (versions.includes(availableVersion)) return false;
      window.sessionStorage.setItem(updateAttemptsKey, JSON.stringify([...versions, availableVersion]));
      return true;
    } catch (_) {
      return false;
    }
  }

  function updatePage(manual = false) {
    if (!availableVersion || reloading || !authenticated) return;
    if (mutationInFlight() || (!manual && (automaticUpdateBlocked || !canUpdateAutomatically()))) {
      renderAvailableUpdate();
      return;
    }
    if (!saveDraft()) {
      updateSaveFailed = true;
      renderAvailableUpdate();
      return;
    }
    updateSaveFailed = false;
    if (!manual && !recordAutomaticUpdateAttempt()) {
      automaticUpdateBlocked = true;
      renderAvailableUpdate();
      return;
    }
    reloading = true;
    try {
      window.location.reload();
    } catch (_) {
      reloading = false;
      if (ui.updateDescription) ui.updateDescription.textContent = "页面更新未完成，请稍后再试。";
      else showNotice("页面更新未完成，请稍后再试。");
    }
  }

  async function checkForUpdates() {
    if (!authenticated || document.hidden || reloading || !/^[a-f0-9]{64}$/.test(CLIENT_VERSION)) return;
    if (versionRequest) return versionRequest;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    versionRequest = (async () => {
      try {
        const response = await fetch("/manifest.webmanifest", {
          credentials: "same-origin", cache: "no-store", signal: controller.signal
        });
        if (!response.ok) return;
        const manifest = await response.json();
        const version = manifest.bridge_version;
        if (typeof version !== "string" || !/^[a-f0-9]{64}$/.test(version)) return;
        const nextVersion = version !== CLIENT_VERSION ? version : "";
        if (nextVersion !== availableVersion) automaticUpdateBlocked = false;
        availableVersion = nextVersion;
        renderAvailableUpdate();
        if (availableVersion) {
          await loadState();
          updatePage();
        }
      } catch (_) {
        // Version metadata is optional; an update-check failure must not affect the bridge.
      } finally {
        clearTimeout(timeout);
      }
    })().finally(() => {
      versionRequest = null;
    });
    return versionRequest;
  }

  function toggleMobileMenu() {
    if (!ui.mobileMenu || !ui.connectionPanel) return;
    mobileMenuExpanded = !mobileMenuExpanded;
    ui.mobileMenu.setAttribute("aria-expanded", String(mobileMenuExpanded));
    ui.connectionPanel.classList.toggle("is-open", mobileMenuExpanded);
  }

  async function loadState(initial = false) {
    if (stateRequest) return stateRequest;
    const navigationAwaitId = replyNavigation?.await_state ? replyNavigation.id : "";
    stateRequest = (async () => {
      try {
        const state = await api("/api/state");
        csrf = state.csrf || csrf;
        serverState = state;
        if (replyNavigation?.await_state && replyNavigation.id === navigationAwaitId) {
          replyNavigation.context = state.target?.context || "";
          replyNavigation.await_state = false;
        }
        const firstLogin = !authenticated;
        authenticated = true;
        hadAuthenticatedSession = true;
        connected = true;
        ui.pairingCode.value = "";
        ui.startup.hidden = true;
        ui.login.hidden = true;
        ui.app.hidden = false;
        renderProfiles();
        renderTarget();
        renderReply();
        renderControls();
        if (state.active_job && !terminalStates.has(state.active_job.state)) renderJob(state.active_job);
        startPolling();
        if (state.capabilities?.theme_packs === true) loadThemes();
        if (firstLogin) {
          loadHistory();
          refreshJobs();
        }
        ensureReplyTranslation();
        flushReleases();
        updatePage();
      } catch (error) {
        if (error.status === 401) return;
        if (initial && !authenticated) {
          showLogin(error.message);
        } else {
          connected = false;
          renderConnection(false, "连接中断");
          renderControls();
          showNotice(error.message, true);
        }
      } finally {
        stateRequest = null;
      }
    })();
    return stateRequest;
  }

  function renderProfiles() {
    const profiles = Array.isArray(serverState.profiles) ? serverState.profiles : [];
    if (!profiles.some(profile => profile.id === selectedProfile)) {
      selectedProfile = serverState.default_profile || profiles[0]?.id || "";
    }
    const oldOptions = Array.from(ui.profile.options, option => `${option.value}|${option.textContent}`).join("\n");
    const newOptions = profiles.map(profile => `${profile.id}|${profile.label}`).join("\n");
    if (oldOptions !== newOptions) {
      ui.profile.replaceChildren(...profiles.map(profile => {
        const option = document.createElement("option");
        option.value = profile.id;
        option.textContent = profile.label;
        return option;
      }));
    }
    ui.profile.value = selectedProfile;
    const current = profiles.find(profile => profile.id === selectedProfile);
    const effortLabels = {none: "关闭", minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Extra High", max: "Max"};
    const effort = current?.configuration_error ? " · 推理设置需检查" :
      current && Object.hasOwn(current, "reasoning_effort") ?
        ` · 推理 ${effortLabels[current.reasoning_effort] || current.reasoning_effort || "默认"}` : "";
    ui.model.textContent = current ? `${current.model || "默认模型"}${current.kind === "codex" ? " · Codex 额度" : ""}${effort}` : "尚未配置翻译连接";
  }

  function renderConnection(online, label) {
    ui.connection.className = `connection-state ${online ? "online" : "offline"}`;
    const dot = document.createElement("span");
    dot.className = "status-dot";
    ui.connection.replaceChildren(dot, document.createTextNode(label));
  }

  function targetCanSend(target = serverState?.target) {
    if (!target || target.awaiting_input === true || target.approval === true || target.locked === true ||
        target.window_visible === false || Number(target.draft_chars || 0) > 0) return false;
    return target.send_ready === true || (target.send_ready === undefined && target.ready === true);
  }

  const runningAttachmentReason = "Claude 正在运行，可追加文字；附件请在 Ubuntu 添加或等任务空闲后发送。";
  function runningAttachmentBlocked(target = serverState?.target) {
    return target?.mode === "Code" && target.busy === true && attachmentItems.length > 0 &&
      target.capabilities?.running_attachments !== true;
  }

  function renderTarget() {
    const target = serverState.target || {};
    const worker = serverState.worker || {};
    const online = Boolean(worker.online);
    const ready = online && target.ready;
    const sendReady = online && targetCanSend(target);
    renderConnection(online, online ? "已连接" : "电脑离线");
    const mode = target.mode === "Code" ? "Claude Code" : target.mode === "Chat" ? "Claude Chat" : "Claude";
    ui.targetState.textContent = !online ? "电脑离线" : target.awaiting_input === true ? "等待你选择" :
      sendReady && target.busy ? "正在运行 · 可追加" : sendReady ? "可以发送" : target.busy ? "正在执行任务" : "等待就绪";
    ui.targetState.className = `status-pill ${sendReady ? "ready" : "blocked"}`;
    ui.targetTitle.textContent = target.title ? `${mode} · ${target.project_title ? `${target.project_title} / ` : ""}${target.title}` : mode;
    const detail = !online ? "请确认 Windows 桥接服务正在运行" : sendReady && target.busy ? target.send_reason || "可向当前任务追加消息，不会点击停止。" :
      ready && sendReady ? target.workspace || "沿用 Ubuntu 当前打开的会话" : target.send_reason || target.reason || "请在 Ubuntu 打开目标会话";
    ui.targetDetail.textContent = detail;
    ui.attachmentHint.hidden = target.mode !== "Code";
    if (target.mode === "Code") ui.attachmentHint.textContent = supportsAttachments() ?
      "附件会随指令载入当前 Code 会话。" : "当前 Code 会话尚未开放附件载入，可点击回形针查看说明。";
  }

  function navigationBusy() {
    return Boolean(pendingJob || pendingReplyJob || mutationInFlight());
  }

  function renderProjectControls() {
    if (!ui.projectsButton || !ui.project || !ui.session || !ui.enterSession) return;
    const blocked = !authenticated || !connected || !serverState?.worker?.online || navigationBusy();
    const reading = projectsLoading || Boolean(projectsRequest);
    if (ui.matchCurrent) ui.matchCurrent.disabled = blocked;
    ui.projectsButton.disabled = blocked;
    if (ui.refreshProjects) ui.refreshProjects.disabled = blocked || reading;
    ui.project.disabled = blocked || reading || !projectCatalog?.projects?.length;
    ui.session.disabled = blocked || reading;
    const project = projectCatalog?.projects?.find(item => item.id === chosenProjectId);
    const session = project?.sessions?.find(item => item.id === chosenSessionId);
    ui.enterSession.disabled = blocked || reading || !project?.selectable || !session?.selectable || !projectCatalog?.session_catalog_id;
  }

  function makeChoice(value, title, selectable = true) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = title;
    option.disabled = !selectable;
    return option;
  }

  function renderProjects() {
    if (!ui.project || !ui.session || !ui.sessionPicker) return;
    const projects = Array.isArray(projectCatalog?.projects) ? projectCatalog.projects : [];
    ui.project.replaceChildren(makeChoice("", "请选择项目"), ...projects.map(project =>
      makeChoice(project.id, `${project.title}${project.active ? "（当前）" : ""}${!project.selectable && project.reason ? ` · ${project.reason}` : ""}`, project.selectable)));
    chosenProjectId = projectCatalog?.scope === "sessions" && projects.some(project => project.id === projectCatalog.selected_project_id) ?
      projectCatalog.selected_project_id : "";
    ui.project.value = chosenProjectId;
    const project = projects.find(item => item.id === chosenProjectId);
    const loaded = projectCatalog?.scope === "sessions" && project?.sessions_loaded === true;
    ui.sessionPicker.hidden = !loaded;
    const sessions = loaded && Array.isArray(project.sessions) ? project.sessions : [];
    ui.session.replaceChildren(makeChoice("", "请选择要进入的会话"), ...sessions.map(session =>
      makeChoice(session.id, `${session.title}${session.active ? "（当前）" : ""}${!session.selectable && session.reason ? ` · ${session.reason}` : ""}`, session.selectable)));
    chosenSessionId = sessions.some(session => session.id === projectCatalog?.active_session_id) ? projectCatalog.active_session_id : "";
    ui.session.value = chosenSessionId;
    renderProjectControls();
  }

  function stopProjectPolling() {
    clearTimeout(projectsTimer);
    projectsTimer = null;
  }

  function pollProjectCatalog() {
    stopProjectPolling();
    if (!authenticated || document.hidden || ui.projectsPanel?.hidden || !projectsLoading) return;
    projectsTimer = setTimeout(() => {
      projectsTimer = null;
      loadProjects();
    }, 1000);
  }

  async function loadProjects(refresh = false) {
    if (!ui.projectsPanel || !ui.projectsStatus || !authenticated) return;
    if (projectsRequest) return projectsRequest;
    stopProjectPolling();
    if (ui.sessionPicker) ui.sessionPicker.hidden = true;
    ui.projectsStatus.textContent = "正在读取 Ubuntu 项目…";
    projectsRequest = (async () => {
      try {
        const catalog = await api(refresh ? "/api/projects?refresh=true" : "/api/projects");
        projectsLoading = catalog.loading === true;
        if (projectsLoading) {
          ui.projectsStatus.textContent = catalog.reason || "正在读取 Ubuntu 项目…";
          return;
        }
        projectCatalog = catalog;
        if (catalog.reason) {
          ui.projectsStatus.textContent = catalog.reason;
        } else if (catalog.mode !== "Code") {
          ui.projectsStatus.textContent = "请在 Ubuntu 打开 Claude Code，再读取项目。";
        } else {
          ui.projectsStatus.textContent = catalog.projects?.length ? "选择项目后，会打开该项目最近的会话。" : "当前没有可选择的项目。";
        }
        renderProjects();
      } catch (error) {
        projectsLoading = false;
        if (error.status !== 401) ui.projectsStatus.textContent = error.message;
      }
    })().finally(() => {
      projectsRequest = null;
      renderProjectControls();
      pollProjectCatalog();
    });
    renderProjectControls();
    return projectsRequest;
  }

  function showProjects() {
    if (!ui.projectsPanel || !ui.projectsButton || navigationBusy()) return;
    const expanded = ui.projectsPanel.hidden;
    ui.projectsPanel.hidden = !expanded;
    ui.projectsButton.setAttribute("aria-expanded", String(expanded));
    if (expanded) loadProjects();
    else stopProjectPolling();
  }

  function chooseProject() {
    if (navigationBusy() || projectsLoading || projectsRequest) return;
    chosenProjectId = ui.project.value;
    chosenSessionId = "";
    const project = projectCatalog?.projects?.find(item => item.id === chosenProjectId);
    if (!project?.selectable) {
      if (project?.reason) ui.projectsStatus.textContent = project.reason;
      renderProjects();
      return;
    }
    createJob("open_project", {catalog_id: projectCatalog.catalog_id, project_id: project.id,
      expected_context: projectCatalog.context});
  }

  function switchProject(projectId, sessionId) {
    if (navigationBusy() || projectsLoading || projectsRequest || projectCatalog?.scope !== "sessions") return;
    const project = projectCatalog.projects?.find(item => item.id === projectId);
    const session = sessionId ? project?.sessions?.find(item => item.id === sessionId) : null;
    if (!project?.selectable || !session?.selectable || !projectCatalog.session_catalog_id) return;
    createJob("switch_project", {catalog_id: projectCatalog.catalog_id, project_id: projectId,
      session_id: sessionId, session_catalog_id: projectCatalog.session_catalog_id, expected_context: projectCatalog.context});
  }

  function supportsAttachments() {
    const target = serverState?.target;
    return target?.mode !== "Code" || target?.capabilities?.native_attachments === true;
  }

  function attachmentReason(fallback) {
    const reason = serverState?.target?.capabilities?.attachment_reason;
    return typeof reason === "string" && reason.trim() ? reason.trim().slice(0, 500) : fallback;
  }

  function chooseAttachments() {
    if (!supportsAttachments()) {
      showNotice(attachmentReason("当前 Code 会话尚未支持从手机载入附件。请在 Ubuntu 的 Code 窗口内添加并发送。"), true);
      return;
    }
    ui.fileInput.click();
  }

  function sameSnapshot(snapshot) {
    if (!snapshot) return false;
    return snapshot.source === ui.source.value && snapshot.english === ui.english.value &&
      JSON.stringify(snapshot.attachment_ids || []) === JSON.stringify(attachmentItems.map(item => item.id));
  }

  function composeSnapshot() {
    return {source: ui.source.value, english: ui.english.value, attachment_ids: attachmentItems.map(item => item.id)};
  }

  function uncertainDraftMatches() {
    return [...receiptJobs.values()].some(job => !job.acknowledged && sameSnapshot(job.snapshot));
  }

  function recoverDeliveryEnglish(job, tracked, unchanged) {
    const english = job.english || job.result?.english;
    if (!unchanged || !["unknown", "failed"].includes(job.state) || typeof english !== "string" || !english.trim()) return;
    if (ui.english.value === english && boundSource === tracked.snapshot.source) return;
    ui.english.value = english;
    boundSource = tracked.snapshot.source;
    draftRevision += 1;
    const snapshot = composeSnapshot();
    for (const pending of [tracked, pendingJob, lastUncertain, receiptJobs.get(job.id)]) {
      if (pending?.id === job.id) {
        pending.snapshot = snapshot;
        pending.revision = draftRevision;
      }
    }
  }

  function renderControls() {
    renderDraftState();
    const target = serverState?.target || {};
    const online = Boolean(serverState?.worker?.online);
    const localBusy = Boolean(pendingJob || posting || uploadCount);
    const ready = authenticated && connected && online && target.ready && !localBusy;
    const sendReady = authenticated && connected && online && targetCanSend(target) && !runningAttachmentBlocked(target) && !localBusy;
    const profileReady = Boolean(selectedProfile);
    const uncertainDraft = uncertainDraftMatches();
    ui.translate.disabled = !authenticated || !connected || !online || !profileReady || localBusy || !ui.source.value.trim();
    ui.send.disabled = !sendReady || !profileReady || !ui.english.value.trim() || boundSource !== ui.source.value || Boolean(uncertainDraft);
    ui.translateSend.disabled = !sendReady || !profileReady || !ui.source.value.trim() || Boolean(uncertainDraft);
    ui.newButton.disabled = !ready;
    if (ui.copyEnglish) ui.copyEnglish.disabled = copyingEnglish || !ui.english.value.trim();
    ui.attach.disabled = !authenticated || !connected || !online || Boolean(pendingJob || posting);
    ui.attach.title = supportsAttachments() ? "载入附件" : "查看 Code 会话的附件支持说明";
    if (target.mode === "Code") ui.attachmentHint.textContent = runningAttachmentBlocked(target) ? runningAttachmentReason :
      supportsAttachments() ? "附件会随指令载入当前 Code 会话。" : "当前 Code 会话尚未开放附件载入，可点击回形针查看说明。";
    ui.profile.disabled = Boolean(pendingJob || posting);
    ui.autoEnter.disabled = Boolean(pendingJob || posting);
    ui.replyToggle.setAttribute("aria-pressed", String(replyTranslated));
    ui.replySound?.setAttribute("aria-pressed", String(replySound));
    ui.checkedUbuntu.hidden = !lastUncertain;
    for (const button of ui.attachments.querySelectorAll("button")) button.disabled = Boolean(pendingJob || posting);
    if (ui.draftSelect) ui.draftSelect.disabled = localBusy || voiceActive() || !parkedDrafts.length;
    if (ui.newDraft) ui.newDraft.disabled = localBusy || voiceActive();
    if (ui.windowsDesktop) ui.windowsDesktop.hidden = serverState?.capabilities?.windows_desktop !== true;
    if (ui.voice) {
      // Shown only when this backend knows the feature; explained on tap when it is not set up yet.
      ui.voice.hidden = serverState?.capabilities?.voice_input === undefined;
      ui.voice.disabled = !authenticated || !connected || !online || voiceBusy || (Boolean(pendingJob || posting) && !voiceCapture);
      ui.voice.setAttribute("aria-pressed", String(Boolean(voiceCapture)));
    }
    renderRecovery();
    renderAvailableUpdate();
    renderProjectControls();
  }

  async function copyEnglish() {
    const text = ui.english.value;
    if (copyingEnglish || !text.trim()) return;
    copyingEnglish = true;
    renderControls();
    try {
      if (typeof globalThis.navigator?.clipboard?.writeText !== "function") throw new Error("Clipboard unavailable");
      await globalThis.navigator.clipboard.writeText(text);
      showNotice("已复制英文稿。");
    } catch (_) {
      showNotice("无法自动复制，请长按或选择英文稿，手动全选后复制。", true);
    } finally {
      copyingEnglish = false;
      renderControls();
    }
  }

  function makeId() {
    if (typeof crypto.randomUUID === "function") return crypto.randomUUID().replaceAll("-", "");
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  }

  function normaliseJob(result) {
    return result.job || result;
  }

  async function createJob(action, navigation = null) {
    const isNavigation = navigationActions.has(action);
    if (pendingJob || posting || uploadCount || (isNavigation && pendingReplyJob)) return;
    if (!connected || !serverState?.worker?.online) {
      showNotice("Windows 桥接服务离线，请连接后再操作。", true);
      return;
    }
    const sends = action === "send" || action === "translate_send";
    if (sends && uncertainDraftMatches()) {
      showNotice("这份草稿的发送结果仍未确认，正在查询 Ubuntu 回执，请先保留当前内容。", true);
      return;
    }
    if (action === "send" && boundSource !== ui.source.value) {
      showNotice("中文已修改，请重新翻译或编辑英文稿后再发送。", true);
      return;
    }
    if ((sends && !targetCanSend()) || (action === "new" && !serverState?.target?.ready)) {
      showNotice((sends ? serverState?.target?.send_reason : "") || serverState?.target?.reason || "请先在 Ubuntu 打开可接收指令的会话。", true);
      return;
    }
    if (sends && runningAttachmentBlocked()) {
      showNotice(runningAttachmentReason, true);
      return;
    }
    const snapshot = composeSnapshot();
    const id = makeId();
    const payload = action === "match_current" ? {id, action} : isNavigation ? {id, action, expected_context: serverState?.target?.context || "", ...navigation} : {
      id, action, profile: selectedProfile, source: snapshot.source, english: snapshot.english,
      auto_enter: ui.autoEnter.checked, expected_context: serverState?.target?.context || "",
      attachment_ids: snapshot.attachment_ids
    };
    pendingJob = {id, action, revision: draftRevision, snapshot, payload};
    if (isNavigation) {
      replyNavigation = {id, context: "", show_reply: action !== "new", action, requires_fresh: action === "match_current",
        origin_context: serverState?.target?.context || "", origin_updated_at: serverState?.reply?.updated_at,
        origin_hash: serverState?.reply?.source_hash || ""};
      lastReplyHash = "";
      ui.replyNew.hidden = true;
      renderReply();
    }
    posting = true;
    postingIds.add(id);
    saveDraft();
    renderControls();
    showNotice("");
    renderJob({id, action, state: "queued", phase: "正在连接"});
    try {
      const result = await api("/api/jobs", {method: "POST", body: payload});
      handleJob(normaliseJob(result));
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        handleJob({id, action, state: "failed", error: error.message});
      } else {
        showNotice(`${error.message} 正在按原编号查询结果。`, true);
      }
    } finally {
      posting = false;
      postingIds.delete(id);
      saveDraft();
      renderControls();
    }
  }

  async function refreshJobs() {
    if (!authenticated || document.hidden || jobRequest) return jobRequest;
    const jobs = [pendingJob, pendingReplyJob].filter(Boolean);
    for (const receipt of receiptJobs.values()) {
      const checked = receiptChecks.get(receipt.id);
      if (!jobs.some(job => job.id === receipt.id) && (checked === undefined || Date.now() - checked >= 5000)) jobs.push(receipt);
    }
    if (!jobs.length) {
      const active = serverState?.active_job;
      if (active && !terminalStates.has(active.state)) jobs.push({id: active.id});
    }
    const readableJobs = jobs.filter(pending => !postingIds.has(pending.id));
    if (!readableJobs.length) return;
    jobRequest = (async () => {
      for (const pending of readableJobs) {
        if (receiptJobs.has(pending.id)) receiptChecks.set(pending.id, Date.now());
        try {
          const result = await api(`/api/jobs/${encodeURIComponent(pending.id)}`);
          handleJob(normaliseJob(result));
        } catch (error) {
          if (error.status === 401) break;
          if (error.status === 404) {
            if (receiptJobs.has(pending.id)) {
              showNotice("原发送记录暂时无法查询，正在保留原编号。请查看 Ubuntu，避免重复发送。", true);
            } else {
              missingJobs.add(pending.id);
              renderRecovery();
            }
          } else {
            showNotice(error.message, true);
          }
        }
      }
    })().finally(() => {
      jobRequest = null;
    });
    return jobRequest;
  }

  function renderJob(job) {
    if (!job || job.action === "translate_reply") return;
    ui.jobStatus.hidden = false;
    const label = job.action === "match_current" && job.state === "submitted" ? "已匹配" : stateLabels[job.state] || "正在处理";
    ui.jobTitle.textContent = `${actionLabels[job.action] || "任务"} · ${label}`;
    ui.jobDetail.textContent = job.error || job.phase || "";
    ui.jobSpinner.hidden = terminalStates.has(job.state);
    composeResultShown = deliveryActions.has(job.action) && ["submitted", "pasted"].includes(job.state);
  }

  function handleJob(job) {
    if (!job || !job.id) return;
    missingJobs.delete(job.id);
    renderRecovery();
    const isReplyJob = job.action === "translate_reply" || pendingReplyJob?.id === job.id;
    if (!isReplyJob && (!pendingJob || pendingJob.id === job.id)) {
      renderJob(job);
    }
    if (!terminalStates.has(job.state)) return;
    const english = job.english || job.result?.english || "";
    const handled = handledJobs.get(job.id);
    if (handled?.state === job.state && handled.english === english) return;
    handledJobs.set(job.id, {state: job.state, english});

    if (isReplyJob) {
      const tracked = pendingReplyJob?.id === job.id ? pendingReplyJob : null;
      if (job.result?.incremental || tracked?.payload?.incremental) {
        const result = job.result;
        const scope = result?.incremental ? replyStreamScope(result.context, job.profile, result.translation_revision, result.connection_revision, result.turn_id || "") : tracked?.stream_scope;
        if (job.state === "translated" && result?.incremental && scope && typeof result.translated_source === "string" &&
            typeof result.translated_text === "string" && typeof result.source === "string" && result.source.startsWith(result.translated_source)) {
          replyStreams.set(scope, result);
          if (!result.next_ready || result.complete) {
            // Stable partial snapshots with no complete new sentence wait for
            // another native update instead of repeatedly posting paid work.
            requestedReplies.add(streamRequestKey(result, scope, result.translated_source.length));
          }
        } else if (scope) {
          replyStreamFailures.set(scope, {error: job.error || "分段翻译未完成，保留已有译文。", source: tracked?.reply_source || ""});
        }
        if (tracked) pendingReplyJob = null;
        saveDraft();
        renderReply();
        renderControls();
        ensureReplyTranslation();
        return;
      }
      // A settings save can happen while a translation is running. The result's
      // revision identifies what actually ran; never label it as the new effort.
      const resultRevision = job.result?.translation_revision;
      const key = job.result?.source_hash && job.profile && typeof resultRevision === "string" ?
        replyKey(job.result.source_hash, job.profile, resultRevision) :
        tracked?.key || (job.result?.source_hash && job.profile ? replyKey(job.result.source_hash, job.profile, "") : "");
      if (job.state === "translated" && job.result?.text && key) {
        translatedReplies.set(key, job.result.text);
      } else if (key) {
        replyFailures.set(key, job.error || "回复翻译未完成，当前显示原文。");
      }
      if (tracked) pendingReplyJob = null;
      saveDraft();
      renderReply();
      renderControls();
      ensureReplyTranslation();
      return;
    }

    const tracked = pendingJob?.id === job.id ? pendingJob : receiptJobs.get(job.id) ||
      (lastUncertain?.id === job.id ? lastUncertain : null);
    const receiptConfirmed = receiptJobs.has(job.id) && job.state !== "unknown";
    const unchanged = tracked && tracked.revision === draftRevision && sameSnapshot(tracked.snapshot);
    if (deliveryActions.has(job.action)) recoverDeliveryEnglish(job, tracked, unchanged);
    if (navigationActions.has(job.action)) {
      if (job.state === "submitted") {
        if (replyNavigation?.id === job.id) replyNavigation.context = job.result?.target?.context || job.result?.context || "";
        if (job.result?.target && serverState) serverState.target = {...serverState.target, ...job.result.target};
        if (job.result?.scope === "sessions") {
          projectCatalog = job.result;
          projectsLoading = false;
          renderProjects();
          if (ui.projectsStatus) ui.projectsStatus.textContent = "已打开项目会话，也可在下方选择其他会话。";
        }
        if (job.action === "match_current") {
          projectCatalog = null;
          renderProjects();
          if (ui.projectsPanel) ui.projectsPanel.hidden = true;
          ui.projectsButton?.setAttribute("aria-expanded", "false");
          stopProjectPolling();
        }
        showNotice(job.action === "match_current" ? "已匹配 Ubuntu 当前对话，正在读取当前任务回复。当前草稿和附件已保留。" :
          job.action === "new" ? "已打开新对话，当前草稿已保留。" : "已打开所选会话，正在读取当前任务回复。当前草稿和附件已保留。");
      } else {
        if (replyNavigation?.id === job.id) {
          if (job.state === "unknown") replyNavigation = {...replyNavigation, await_state: true, uncertain: true};
          else replyNavigation = null;
        }
        showNotice(job.state === "unknown" ? `${job.error || (job.action === "match_current" ? "读取结果未确认。" : "切换结果未确认。")} 请核对 Ubuntu 当前会话，草稿已保留。` :
          job.error || (job.action === "match_current" ? "匹配未完成，草稿已保留。" : "切换未完成，草稿已保留。"), true);
      }
      renderTarget();
      renderReply();
    } else if (job.state === "translated" && job.action === "translate") {
      if (unchanged) {
        ui.english.value = job.english || job.result?.text || "";
        boundSource = tracked.snapshot.source;
        draftRevision += 1;
        showNotice("已翻译，英文稿可继续编辑。");
      } else {
        showNotice("翻译已完成。当前草稿已有修改，可从发送记录查看译文。");
      }
    } else if (job.state === "submitted") {
      if (unchanged) {
        ui.source.value = "";
        ui.english.value = "";
        boundSource = null;
        attachmentItems = [];
        draftRevision += 1;
        // A submitted message is a send record now; the next text is a new draft.
        draftId = makeId();
        renderAttachments();
      }
      if (!unchanged) {
        // A set-aside copy of the submitted message must not invite a second send.
        const sent = tracked?.snapshot;
        const before = parkedDrafts.length;
        if (sent) parkedDrafts = parkedDrafts.filter(draft => !(draft.source === sent.source && draft.english === sent.english &&
          JSON.stringify(draft.attachments.map(item => item.id)) === JSON.stringify(sent.attachment_ids || [])));
        if (parkedDrafts.length !== before) draftListDirty = true;
        const newerPending = pendingJob && pendingJob.id !== job.id;
        if (!newerPending) ui.jobTitle.textContent = `上一条${actionLabels[job.action] || "发送"} · 已提交`;
        showNotice(newerPending ? "上一条请求已确认提交。当前请求仍在处理中，草稿已保留。" :
          "上一条请求已确认提交。当前草稿尚未发送，已保留。");
      } else {
        showNotice(receiptConfirmed ? "已通过 Ubuntu 回执确认提交，输入内容已清空。" :
          "已提交到 Ubuntu 当前会话，输入内容已清空。");
      }
    } else if (job.state === "pasted") {
      if (unchanged && job.english) {
        ui.english.value = job.english;
        boundSource = tracked.snapshot.source;
        draftRevision += 1;
      }
      showNotice("已载入 Ubuntu 当前会话的草稿，请在客户端检查后发送。");
    } else if (job.state === "unknown" && deliveryActions.has(job.action)) {
      if (tracked) {
        receiptJobs.set(job.id, tracked);
        receiptChecks.set(job.id, Date.now());
        if (!tracked.acknowledged) lastUncertain = tracked;
      }
      showNotice((job.error || "发送结果未确认。") + " 正在按原编号查询 Ubuntu 回执，请避免重复发送。", true);
    } else if (job.state === "failed") {
      showNotice(job.error || "任务未完成，草稿已保留。", true);
    }
    if (pendingJob?.id === job.id) pendingJob = null;
    if (job.state !== "unknown" || !deliveryActions.has(job.action)) {
      receiptJobs.delete(job.id);
      receiptChecks.delete(job.id);
      if (lastUncertain?.id === job.id) lastUncertain = [...receiptJobs.values()].reverse().find(item => !item.acknowledged) || null;
    }
    saveDraft();
    renderDraftState();
    renderControls();
    loadState();
    loadHistory();
    if (job.state === "unknown" && ["open_project", "switch_project"].includes(job.action) && ui.projectsPanel && !ui.projectsPanel.hidden) loadProjects();
  }

  function currentReply() {
    const reply = serverState?.reply;
    const targetContext = serverState?.target?.context;
    if (replyNavigation) {
      if (replyNavigation.await_state || !replyNavigation.context || reply?.context !== replyNavigation.context || targetContext !== replyNavigation.context || !reply.updated_at) return null;
      if ((replyNavigation.uncertain || replyNavigation.requires_fresh) && targetContext === replyNavigation.origin_context &&
          reply.updated_at === replyNavigation.origin_updated_at && (reply.source_hash || "") === replyNavigation.origin_hash) return null;
      const showReply = replyNavigation.show_reply;
      replyNavigation = null;
      saveDraft();
      if (showReply) selectTab("reply");
    }
    if (reply?.context && targetContext && reply.context !== targetContext) return null;
    return reply;
  }

  function replyKey(hash = serverState?.reply?.source_hash, profile = selectedProfile, revision = undefined) {
    if (revision === undefined) revision = serverState?.profiles?.find(item => item.id === profile)?.translation_revision || "";
    return hash && profile ? `${profile}|${revision ? `${revision}|` : ""}${hash}` : "";
  }

  function replyStreamScope(context = currentReply()?.context, profile = selectedProfile, revision = undefined, connection = serverState?.connection_revision || "", turn = currentReply()?.turn_id || "") {
    if (revision === undefined) revision = serverState?.profiles?.find(item => item.id === profile)?.translation_revision || "";
    return context && profile && revision ? JSON.stringify([context, turn, profile, revision, connection]) : "";
  }

  function streamRequestKey(reply, scope, consumed) {
    return `${scope}|${reply.source_hash}|${reply.generating ? 1 : 0}|${consumed}`;
  }

  function currentReplyStream(reply, scope) {
    const result = replyStreams.get(scope);
    return result && typeof reply?.text === "string" && reply.text.startsWith(result.translated_source) ? result : null;
  }

  function currentStreamFailure(reply, scope) {
    const failed = replyStreamFailures.get(scope);
    if (failed && failed.source && !reply.text.startsWith(failed.source) && !failed.source.startsWith(reply.text)) {
      replyStreamFailures.delete(scope);
      return null;
    }
    return failed;
  }

  function chimeNotes() {
    // The theme pack's notes when it has some, otherwise two short rising notes.
    if (!activePack?.chime?.length) return [[659.25, 0, 0.11], [987.77, 0.11, 0.2]];
    let offset = 0;
    return activePack.chime.map(([frequency, length]) => {
      const note = [frequency, offset, length];
      offset += length;
      return note;
    });
  }

  // The theme packs on the PC, offered in the appearance list after the first sign-in of this visit.
  async function loadThemes() {
    if (themesLoaded) return;
    themesLoaded = true;
    try {
      const listed = await api("/api/themes");
      themePacks = (Array.isArray(listed?.themes) ? listed.themes : []).map(cleanPack).filter(Boolean).slice(0, 60);
      themesLoaded = "listed";
    } catch (_) {
      themesLoaded = false;   // Offline or an older PC program: the basic looks still work; try again next time.
      return;
    }
    if (ui.themeMode?.append && typeof document.createElement === "function") {
      for (const pack of themePacks) {
        const option = document.createElement("option");
        option.value = `pack:${pack.id}`;
        option.textContent = `主题：${pack.name}`;
        ui.themeMode.append(option);
      }
    }
    const theme = readTheme();
    // Pick up a pack that was updated on the PC, or leave one that is no longer there.
    if (theme.pack) applyTheme(theme, true);
  }

  function playChime() {
    // Browsers only allow sound after the user has touched the page.
    try {
      const Context = globalThis.AudioContext || globalThis.webkitAudioContext;
      if (!Context) return;
      chimeContext = chimeContext || new Context();
      chimeContext.resume?.();
      const start = chimeContext.currentTime + 0.02;
      for (const [frequency, offset, length] of chimeNotes()) {
        const oscillator = chimeContext.createOscillator();
        const gain = chimeContext.createGain();
        oscillator.frequency.value = frequency;
        gain.gain.setValueAtTime(0.0001, start + offset);
        gain.gain.exponentialRampToValueAtTime(0.2, start + offset + 0.01);
        gain.gain.exponentialRampToValueAtTime(0.0001, start + offset + length);
        oscillator.connect(gain);
        gain.connect(chimeContext.destination);
        oscillator.start(start + offset);
        oscillator.stop(start + offset + length + 0.02);
      }
    } catch (_) {
      // Sound is optional; the title and icon still show the new reply.
    }
  }

  function replyInView() {
    // On a phone the reply is one of three tabs; on a wide screen it is always on the page.
    const narrow = typeof window.matchMedia === "function" && window.matchMedia("(max-width: 700px)").matches;
    return !document.hidden && (!narrow || activeTab === "reply");
  }

  async function showReplyAlert(alert) {
    document.title = alert ? `● 新回复 · ${pageTitle}` : pageTitle;
    const link = typeof document.querySelector === "function" ? document.querySelector('link[rel="icon"]') : null;
    if (!link) return;
    if (!alert) {
      link.href = "/icon.svg";
      return;
    }
    if (alertIcon === undefined) {
      try {
        // The same drawing as the normal icon, with the amber tile of the desktop alert icon.
        const drawing = await (await fetch("/icon.svg", {credentials: "same-origin"})).text();
        alertIcon = "data:image/svg+xml," + encodeURIComponent(drawing.replace("#3585dc", "#ffd24a").replace("#1a4c88", "#f0a012")
          .replaceAll("#ffffff", "#17355a").replaceAll("#cfe3fa", "#6b4a05"));
      } catch (_) {
        alertIcon = "";
      }
    }
    if (alertIcon && replyUnseen) link.href = alertIcon;
  }

  function clearReplyAlert() {
    if (!replyUnseen || !replyInView()) return;
    replyUnseen = false;
    showReplyAlert(false);
  }

  function noteReplyArrival(reply) {
    // Announce a finished reply or a waiting question once. The first read of a
    // conversation shows what was already there, and a growing reply stays quiet.
    if (!reply || reply.loading || reply.error || !reply.context) return;
    const settled = !reply.generating && Boolean(reply.text || reply.awaiting_input === true);
    const signature = `${reply.context}|` + (settled ? `${reply.turn_id || ""}|${reply.source_hash || ""}|${reply.awaiting_input === true}` : "");
    const previous = replyAnnounced;
    const sameConversation = previous !== null && previous.startsWith(`${reply.context}|`);
    if (settled || !sameConversation) replyAnnounced = signature;
    if (!sameConversation || !settled || signature === previous) return;
    if (replySound) playChime();
    if (!replyInView()) {
      replyUnseen = true;
      showReplyAlert(true);
    }
  }

  function renderReply() {
    const matched = currentReply();
    noteReplyArrival(matched);
    clearReplyAlert();
    const reply = matched || {};
    const reading = serverState?.reply || {};
    const readingContextMatches = (!replyNavigation?.context || reading.context === replyNavigation.context) &&
      (!reading.context || !serverState?.target?.context || reading.context === serverState.target.context);
    const rawReadError = readingContextMatches ? reading.error || (reading.read_status === "error" ? reading.read_reason : "") || "" : "";
    const readError = rawReadError && !/Ubuntu.*(?:查看|显示|操作)|(?:查看|显示|操作).*Ubuntu/.test(rawReadError) ?
      `${rawReadError} 请到 Ubuntu 查看当前任务。` : rawReadError;
    const key = replyKey();
    const translated = translatedReplies.get(key);
    const original = typeof reply.text === "string" ? reply.text : "";
    const streaming = serverState?.capabilities?.incremental_reply_translation === true;
    const scope = streaming ? replyStreamScope(reply.context) : "";
    const progress = scope ? currentReplyStream(reply, scope) : null;
    let content = original;
    let status = readError || (reply.loading ? "正在读取当前任务回复…" :
      matched ? "" : replyNavigation?.action === "match_current" ? "正在读取 Ubuntu 当前对话的任务回复…" : "正在读取所选会话的当前任务回复…");
    if (!readError && replyTranslated && original) {
      if (streaming && scope) {
        if (progress) content = progress.translated_text + original.slice(progress.translated_source.length);
        const failed = currentStreamFailure(reply, scope);
        if (failed) status = failed.error;
        else if (!serverState?.worker?.online) status = "电脑连接恢复后继续翻译";
        else if (pendingReplyJob?.stream_scope === scope) status = "正在实时翻译新内容…";
        else if (progress?.translated_source.length === original.length) status = reply.generating ? "已实时翻译，等待新内容…" : "";
        else status = reply.generating ? "实时翻译已开启，等待完整语句…" : "等待翻译新内容…";
      }
      else if (translated) content = translated;
      else if (!serverState?.worker?.online) status = "电脑连接恢复后翻译";
      else if (reply.generating) status = "回复完成后自动翻译";
      else if (replyFailures.has(key)) status = replyFailures.get(key);
      else status = pendingReplyJob?.key === key ? "正在翻译回复…" : "等待翻译回复";
    } else if (!readError && reply.generating) {
      status = "Claude 正在回复…";
    } else if (!readError && reply.read_status === "empty") {
      status = reply.read_reason || "当前会话还没有 Claude 回复。";
    }
    if (!readError && reply.preserved === true && reply.read_reason) {
      // The reply is the one verified earlier for this turn; say why it is not growing.
      status = status ? `${reply.read_reason} · ${status}` : reply.read_reason;
    }
    if (!readError && !reply.loading && reply.awaiting_input === true) {
      const waiting = "Claude 正在等待你选择，请到 Ubuntu 查看并操作。";
      status = status ? `${waiting} · ${status}` : waiting;
    }
    ui.replyHeading.textContent = (reply.mode || serverState?.target?.mode) === "Code" ? "Claude Code 回复" : "Claude 回复";
    const replyBody = ui.replyText.parentElement;
    const atEnd = replyBody.scrollHeight - replyBody.scrollTop - replyBody.clientHeight < 40;
    if (ui.replyText.textContent !== content) {
      ui.replyText.textContent = content;
      if (atEnd) replyBody.scrollTop = replyBody.scrollHeight;
    }
    ui.replyEmpty.hidden = Boolean(content);
    ui.replyEmpty.textContent = readError || (reply.loading ? "正在读取当前任务回复…" :
      reply.read_status === "empty" ? reply.read_reason || "当前会话还没有 Claude 回复。" :
      matched ? "当前任务的回复内容会显示在这里。" : "正在确认所选会话的回复…");
    ui.replyText.hidden = !content;
    ui.replyStatus.textContent = status;
    ui.replyStatus.classList.toggle("warning", Boolean(readError) || (!reply.loading && reply.awaiting_input === true));
    ui.replyToggle.setAttribute("aria-pressed", String(replyTranslated));
    ui.replyUpdated.textContent = reply.updated_at ? `更新于 ${formatTime(reply.updated_at, false)}` : "";
    if (reply.source_hash && lastReplyHash && reply.source_hash !== lastReplyHash && activeTab !== "reply") ui.replyNew.hidden = false;
    lastReplyHash = reply.source_hash || lastReplyHash;
  }

  async function ensureReplyTranslation() {
    const reply = currentReply();
    if (serverState?.capabilities?.incremental_reply_translation === true) return ensureIncrementalReply(reply);
    const key = replyKey();
    if (!authenticated || !connected || !serverState?.worker?.online || document.hidden || !replyTranslated || !reply?.text || !key || reply.generating || reply.loading || reply.error ||
        pendingReplyJob || pendingJob || posting || serverState?.worker?.busy ||
        translatedReplies.has(key) || replyFailures.has(key) || requestedReplies.has(key)) return;
    const id = makeId();
    const retry = retryReplyKeys.delete(key);
    const payload = {
      id, action: "translate_reply", profile: selectedProfile, source: "",
      source_hash: reply.source_hash, english: "", auto_enter: false, attachment_ids: [], retry
    };
    requestedReplies.add(key);
    pendingReplyJob = {id, action: "translate_reply", key, profile: selectedProfile, source_hash: reply.source_hash, payload};
    postingIds.add(id);
    saveDraft();
    renderReply();
    try {
      const result = await api("/api/jobs", {method: "POST", body: payload});
      handleJob(normaliseJob(result));
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        handleJob({id, action: "translate_reply", state: "failed", error: error.message});
      } else {
        showNotice(`${error.message} 正在查询本次回复翻译的结果。`, true);
      }
    } finally {
      postingIds.delete(id);
    }
  }

  async function ensureIncrementalReply(reply) {
    const scope = replyStreamScope(reply?.context);
    if (!authenticated || !connected || !serverState?.worker?.online || document.hidden || !replyTranslated || !reply?.text || !scope || reply.loading || reply.error ||
        pendingReplyJob || pendingJob || posting || serverState?.worker?.busy || currentStreamFailure(reply, scope)) return;
    const progress = currentReplyStream(reply, scope);
    const consumed = progress?.translated_source.length || 0;
    const key = streamRequestKey(reply, scope, consumed);
    if (consumed === reply.text.length || requestedReplies.has(key)) return;
    const id = makeId();
    const retry = retryReplyKeys.delete(scope);
    const payload = {id, action: "translate_reply", profile: selectedProfile, source: "", source_hash: reply.source_hash,
      expected_context: reply.context, english: "", auto_enter: false, attachment_ids: [], retry, incremental: true};
    payload.connection_revision = serverState.connection_revision || "";
    requestedReplies.add(key);
    pendingReplyJob = {id, action: "translate_reply", key, stream_scope: scope, profile: selectedProfile,
      source_hash: reply.source_hash, reply_source: reply.text, payload};
    postingIds.add(id);
    saveDraft();
    renderReply();
    try {
      handleJob(normaliseJob(await api("/api/jobs", {method: "POST", body: payload})));
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        handleJob({id, action: "translate_reply", state: "failed", error: error.message});
      } else showNotice(`${error.message} 正在查询本次分段翻译的结果。`, true);
    } finally {
      postingIds.delete(id);
    }
  }

  async function retryOriginalRequest() {
    const pending = missingPending();
    if (!pending || !hasOriginalRequest(pending) || posting) return;
    posting = true;
    postingIds.add(pending.id);
    renderControls();
    try {
      const result = await api("/api/jobs", {method: "POST", body: pending.payload});
      const job = normaliseJob(result);
      handleJob(job);
      if (!terminalStates.has(job.state)) showNotice("已按原编号恢复查询。草稿已保留。");
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        handleJob({id: pending.id, action: pending.action, state: "failed", error: error.message});
      } else {
        showNotice(`${error.message} 本次操作继续保留原编号。`, true);
      }
    } finally {
      posting = false;
      postingIds.delete(pending.id);
      saveDraft();
      renderControls();
    }
  }

  function abandonMissingRequest() {
    const pending = missingPending();
    if (!pending || posting) return;
    missingJobs.delete(pending.id);
    if (pendingJob?.id === pending.id) {
      pendingJob = null;
      ui.jobStatus.hidden = true;
    }
    if (pendingReplyJob?.id === pending.id) {
      if (pendingReplyJob.payload?.incremental && pendingReplyJob.stream_scope) {
        replyStreamFailures.set(pendingReplyJob.stream_scope, {error: "本次分段翻译已结束跟踪，保留已有译文。", source: pendingReplyJob.reply_source || ""});
      } else replyFailures.set(pending.key, "本次回复翻译已结束跟踪，当前显示原文。");
      pendingReplyJob = null;
    }
    saveDraft();
    renderControls();
    renderReply();
    showNotice("本次跟踪已结束，草稿已保留。再次发送前请核对 Ubuntu 的现有内容。");
  }

  function toggleReplyTranslation() {
    replyTranslated = !replyTranslated;
    if (replyTranslated) {
      const key = replyKey();
      replyFailures.delete(key);
      requestedReplies.delete(key);
      if (key) retryReplyKeys.add(key);
      const scope = replyStreamScope();
      if (scope) {
        replyStreamFailures.delete(scope);
        for (const requested of requestedReplies) if (requested.startsWith(scope + "|")) requestedReplies.delete(requested);
        retryReplyKeys.add(scope);
      }
    }
    saveDraft();
    renderReply();
    ensureReplyTranslation();
  }

  function formatSize(bytes) {
    if (!Number.isFinite(bytes)) return "";
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  function renderAttachments() {
    ui.attachments.replaceChildren(...attachmentItems.map(item => {
      const row = document.createElement("li");
      row.className = "attachment-item";
      const name = document.createElement("span");
      name.className = "attachment-name";
      name.textContent = item.name;
      const size = document.createElement("span");
      size.className = "attachment-size";
      size.textContent = formatSize(item.size);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "icon-button";
      remove.setAttribute("aria-label", `移除附件 ${item.name}`);
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
      use.setAttribute("href", "#close-icon");
      icon.append(use);
      remove.append(icon);
      remove.disabled = Boolean(pendingJob || posting);
      remove.addEventListener("click", () => {
        attachmentItems = attachmentItems.filter(attachment => attachment.id !== item.id);
        renderAttachments();
        draftChanged();
      });
      row.append(name, size, remove);
      return row;
    }));
  }

  async function uploadFiles(files) {
    if (!files.length || pendingJob || posting) return;
    if (!connected || !serverState?.worker?.online) {
      showNotice("Windows 桥接服务离线，请连接后再载入附件。", true);
      return;
    }
    if (!supportsAttachments()) {
      showNotice(attachmentReason("Code 会话请在 Ubuntu 内添加附件。"), true);
      return;
    }
    if (!authenticated) return;
    uploadCount += 1;
    renderControls();
    let uploaded = 0;
    try {
      for (const file of files) {
        showNotice(`正在载入 ${file.name}`);
        const body = new FormData();
        body.append("file", file, file.name);
        const result = await api("/api/uploads", {method: "POST", body, timeout: 120000});
        attachmentItems.push({id: result.id, name: result.name, kind: result.kind, size: result.size});
        uploaded += 1;
        renderAttachments();
        draftChanged();
      }
      showNotice(uploaded ? `已载入 ${uploaded} 个附件。` : "");
    } catch (error) {
      showNotice(error.message, true);
    } finally {
      uploadCount -= 1;
      ui.fileInput.value = "";
      renderControls();
    }
  }

  function formatTime(value, includeDate = true) {
    const date = typeof value === "number" ? new Date(value < 1e12 ? value * 1000 : value) : new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    const options = includeDate ? {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false} :
      {hour: "2-digit", minute: "2-digit", hour12: false};
    return new Intl.DateTimeFormat("zh-CN", options).format(date);
  }

  async function loadHistory() {
    if (!authenticated || historyRequest) return historyRequest;
    historyRequest = (async () => {
      try {
        const result = await api("/api/history");
        const jobs = Array.isArray(result.jobs) ? result.jobs.filter(job => job.action !== "translate_reply") : [];
        ui.history.replaceChildren(...jobs.map(job => {
          const item = document.createElement("li");
          item.className = "history-item";
          const button = document.createElement("button");
          button.className = "history-open";
          button.type = "button";
          const meta = document.createElement("span");
          meta.className = "history-meta";
          const time = document.createElement("span");
          time.textContent = formatTime(job.created_at);
          const status = document.createElement("span");
          status.className = job.state;
          status.textContent = stateLabels[job.state] || job.state;
          meta.append(time, status);
          const snippet = document.createElement("span");
          snippet.className = "history-snippet";
          snippet.textContent = job.source || job.english || actionLabels[job.action] || "任务";
          button.append(meta, snippet);
          button.addEventListener("click", () => restoreHistory(job));
          item.append(button);
          return item;
        }));
        ui.historyEmpty.hidden = Boolean(jobs.length);
      } catch (error) {
        if (error.status !== 401) showNotice(error.message, true);
      } finally {
        historyRequest = null;
      }
    })();
    return historyRequest;
  }

  function restoreHistory(job) {
    if (navigationActions.has(job.action)) {
      renderJob(job);
      showNotice(job.action === "match_current" ? "这是匹配当前对话的记录。当前草稿已保留，可再次点击“匹配当前对话”读取 Ubuntu。" :
        "这是会话切换记录。当前草稿已保留，请从项目列表选择要打开的会话。");
      return;
    }
    // The unsent draft stays in the recent list instead of being overwritten.
    parkCurrentDraft();
    draftId = makeId();
    ui.source.value = job.source || "";
    ui.english.value = job.english || (job.action === "translate" ? job.result?.text : "") || "";
    boundSource = ui.english.value ? ui.source.value : null;
    attachmentItems = [];
    draftChanged();
    renderAttachments();
    renderJob(job);
    selectTab("compose");
    if (job.state === "unknown" && deliveryActions.has(job.action)) {
      lastUncertain = {...receiptJobs.get(job.id), id: job.id, action: job.action, revision: draftRevision,
        snapshot: composeSnapshot(), acknowledged: false};
      receiptJobs.set(job.id, lastUncertain);
      saveDraft();
      renderControls();
      showNotice(job.error || "这条记录的结果未确认，请先查看 Ubuntu，避免重复发送。", true);
    } else {
      showNotice(job.attachment_ids?.length ? "已载入记录，附件请重新添加。" : "已载入记录，可继续编辑。");
    }
  }

  function selectTab(tab) {
    activeTab = tab;
    ui.workspace.dataset.activeTab = tab;
    for (const button of document.querySelectorAll("[data-tab]")) button.setAttribute("aria-selected", String(button.dataset.tab === tab));
    if (tab === "reply") ui.replyNew.hidden = true;
    clearReplyAlert();
    if (tab === "history") loadHistory();
  }

  ui.loginForm.addEventListener("submit", login);
  if (ui.mobileMenu && ui.connectionPanel) {
    ui.connectionPanel.classList.add("menu-collapsible");
    ui.mobileMenu.addEventListener("click", toggleMobileMenu);
  }
  ui.updatePage?.addEventListener("click", () => updatePage(true));
  ui.logout.addEventListener("click", logout);
  ui.source.addEventListener("input", () => draftChanged());
  ui.english.addEventListener("input", () => draftChanged(true));
  ui.autoEnter.addEventListener("change", saveDraft);
  ui.draftSelect?.addEventListener("change", () => openDraft(ui.draftSelect.value));
  ui.newDraft?.addEventListener("click", newDraft);
  ui.themeMode?.addEventListener("change", () => {
    const value = String(ui.themeMode.value);
    applyTheme(value.startsWith("pack:") ? {...readTheme(), pack: value.slice(5)}
      : {...readTheme(), pack: "", mode: value === "dark" ? "dark" : "light"}, true);
  });
  const colourChosen = () => applyTheme({...readTheme(), [activePack?.style === "glass" ? "glass" : "accent"]: ui.themeAccent.value}, true);
  ui.themeAccent?.addEventListener("input", colourChosen);
  ui.themeAccent?.addEventListener("change", colourChosen);
  ui.themeReset?.addEventListener("click", () => applyTheme({mode: "light", accent: defaultAccent, pack: "", glass: ""}, true));
  ui.voice?.addEventListener("click", toggleVoice);
  ui.profile.addEventListener("change", () => {
    selectedProfile = ui.profile.value;
    saveDraft();
    renderProfiles();
    renderReply();
    renderControls();
    ensureReplyTranslation();
  });
  ui.translate.addEventListener("click", () => createJob("translate"));
  ui.copyEnglish?.addEventListener("click", copyEnglish);
  ui.send.addEventListener("click", () => createJob("send"));
  ui.translateSend.addEventListener("click", () => createJob("translate_send"));
  ui.newButton.addEventListener("click", () => createJob("new"));
  ui.matchCurrent?.addEventListener("click", () => createJob("match_current"));
  ui.projectsButton?.addEventListener("click", showProjects);
  ui.desktopOpen?.addEventListener("click", () => window.open("/desktop", "_blank", "noopener"));
  ui.windowsDesktop?.addEventListener("click", () => window.open("/desktop?target=windows", "_blank", "noopener"));
  ui.refreshProjects?.addEventListener("click", () => {
    if (!navigationBusy()) loadProjects(true);
  });
  ui.project?.addEventListener("change", chooseProject);
  ui.session?.addEventListener("change", () => {
    chosenSessionId = ui.session.value;
    renderProjectControls();
  });
  ui.enterSession?.addEventListener("click", () => switchProject(chosenProjectId, chosenSessionId));
  ui.replyToggle.addEventListener("click", toggleReplyTranslation);
  ui.replySound?.addEventListener("click", () => {
    replySound = !replySound;
    saveDraft();
    renderControls();
    // Inside this tap the browser lets the page start audio, so later replies can chime.
    if (replySound) playChime();
  });
  ui.retryRequest.addEventListener("click", retryOriginalRequest);
  ui.abandonRequest.addEventListener("click", abandonMissingRequest);
  ui.checkedUbuntu.addEventListener("click", () => {
    if (lastUncertain) {
      lastUncertain.acknowledged = true;
      const receipt = receiptJobs.get(lastUncertain.id);
      if (receipt) receipt.acknowledged = true;
    }
    lastUncertain = [...receiptJobs.values()].reverse().find(item => !item.acknowledged) || null;
    saveDraft();
    renderControls();
    showNotice("已保留当前草稿，可继续编辑。再次发送前请核对 Ubuntu 的现有内容。");
  });
  ui.refresh.addEventListener("click", () => loadState());
  ui.historyRefresh.addEventListener("click", loadHistory);
  ui.attach.addEventListener("click", chooseAttachments);
  ui.fileInput.addEventListener("change", () => uploadFiles(Array.from(ui.fileInput.files)));
  const tabButtons = Array.from(document.querySelectorAll("[data-tab]"));
  for (const button of tabButtons) {
    button.addEventListener("click", () => selectTab(button.dataset.tab));
    button.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const current = tabButtons.indexOf(button);
      const next = event.key === "Home" ? 0 : event.key === "End" ? tabButtons.length - 1 :
        (current + (event.key === "ArrowRight" ? 1 : -1) + tabButtons.length) % tabButtons.length;
      selectTab(tabButtons[next].dataset.tab);
      tabButtons[next].focus();
    });
  }
  for (const editor of [ui.source, ui.english]) {
    editor.addEventListener("dragover", event => {
      if (event.dataTransfer.types.includes("Files")) {
        event.preventDefault();
        editor.classList.add("drag-over");
      }
    });
    editor.addEventListener("dragleave", () => editor.classList.remove("drag-over"));
    editor.addEventListener("drop", event => {
      editor.classList.remove("drag-over");
      if (event.dataTransfer.files.length) {
        event.preventDefault();
        uploadFiles(Array.from(event.dataTransfer.files));
      }
    });
    editor.addEventListener("paste", event => {
      const images = Array.from(event.clipboardData?.items || []).filter(item => item.kind === "file" && item.type.startsWith("image/"));
      if (images.length) {
        event.preventDefault();
        uploadFiles(images.map(item => item.getAsFile()).filter(Boolean));
      }
    });
  }
  document.addEventListener("visibilitychange", async () => {
    clearReplyAlert();
    if (!document.hidden && authenticated) {
      await loadState();
      refreshJobs();
      checkForUpdates();
    }
  });
  document.addEventListener("visibilitychange", () => {
    // A hidden page cannot keep the microphone reliably; finish with what was said.
    if (document.hidden && voiceCapture) stopVoice();
    if (document.hidden) stopProjectPolling();
    else if (authenticated && projectsLoading && ui.projectsPanel && !ui.projectsPanel.hidden) loadProjects();
  });
  window.addEventListener("online", () => {
    if (authenticated) {
      loadState();
      refreshJobs();
    }
  });
  window.addEventListener("pagehide", saveDraft);
  document.addEventListener("keydown", event => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !ui.translateSend.disabled) {
      event.preventDefault();
      createJob("translate_send");
    }
  });

  applyTheme(readTheme());
  readPairingCodeFromUrl();
  restoreDraft();
  renderControls();
  loadState(true);
})();
