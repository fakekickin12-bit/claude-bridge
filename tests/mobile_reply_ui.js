"use strict";

// Runs the browser script with an isolated DOM and API. No model or SSH calls.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = path.join(__dirname, "..", "mobile_web");
const appSource = fs.readFileSync(path.join(web, "app.js"), "utf8");
const htmlSource = fs.readFileSync(path.join(web, "index.html"), "utf8");
const storageKey = "claude-bridge.mobile.v1";
const profileId = "OpenAI 赠送额度";
const originalReply = "A synthetic assistant reply.";
const chineseReply = "一条合成的助手回复。";
const sourceHash = crypto.createHash("sha256").update(originalReply).digest("hex");

function copy(value) {
  return JSON.parse(JSON.stringify(value));
}

function response(value, status = 200) {
  return {ok: status >= 200 && status < 300, status, json: async () => copy(value)};
}

class Element {
  constructor(id = "", tagName = "div") {
    this.id = id;
    this.tagName = tagName;
    this.value = "";
    this.textContent = "";
    this.hidden = false;
    this.disabled = false;
    this.checked = true;
    this.dataset = {};
    this.children = [];
    this.options = [];
    this.attributes = new Map();
    this.listeners = new Map();
    this.parentElement = {scrollHeight: 0, scrollTop: 0, clientHeight: 0};
    const classes = new Set();
    this.classList = {
      add: name => classes.add(name),
      remove: name => classes.delete(name),
      contains: name => classes.has(name),
      toggle(name, active) {
        if (active) classes.add(name);
        else classes.delete(name);
      }
    };
  }

  addEventListener(type, listener) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(listener);
  }

  dispatch(type) {
    for (const listener of this.listeners.get(type) || []) listener({preventDefault() {}});
  }

  setAttribute(name, value) {
    this.attributes.set(name, value);
  }

  replaceChildren(...children) {
    this.children = children;
    if (this.id === "profile-select") this.options = children;
  }

  append(...children) {
    this.children.push(...children);
  }

  querySelectorAll() {
    return [];
  }

  focus() {}
}

class MockService {
  constructor(mode = "immediate") {
    this.mode = mode;
    this.jobs = new Map();
    this.cache = new Map();
    this.posts = [];
    this.jobReads = [];
    this.paidCalls = 0;
    this.activeJob = null;
    this.postRelease = null;
    this.profileLabel = "OpenAI-api";
    this.translationRevision = "";
    this.effort = "low";
    this.translationText = chineseReply;
  }

  state() {
    return {
      csrf: "synthetic-csrf", profiles: [{id: profileId, label: this.profileLabel, model: "synthetic-model", kind: "api",
        ...(this.translationRevision ? {translation_revision: this.translationRevision, reasoning_effort: this.effort} : {})}],
      default_profile: profileId,
      target: {ready: true, mode: "Code", title: "Synthetic task", context: "a".repeat(64)},
      reply: {text: originalReply, source_hash: sourceHash, mode: "Code", generating: false, updated_at: 1},
      worker: {online: true, busy: Boolean(this.activeJob)}, active_job: this.activeJob
    };
  }

  complete(payload, revision = this.translationRevision, text = this.translationText) {
    const key = `${payload.profile}|${revision ? `${revision}|` : ""}${payload.source_hash}`;
    const cached = this.cache.has(key);
    if (!cached) this.paidCalls += 1;
    this.cache.set(key, text);
    const job = {
      id: payload.id, action: "translate_reply", profile: payload.profile,
      state: "translated", result: {text, source_hash: payload.source_hash, cached,
        ...(revision ? {translation_revision: revision} : {})}
    };
    this.jobs.set(job.id, job);
    this.activeJob = null;
    return job;
  }

  async fetch(url, options) {
    if (url === "/api/state") return response(this.state());
    if (url === "/api/history") return response({jobs: []});
    if (url === "/api/jobs" && options.method === "POST") {
      const payload = JSON.parse(options.body);
      assert.equal(payload.action, "translate_reply");
      assert.equal(payload.profile, profileId, "Use profile ID, not its display label");
      assert.equal(payload.source_hash, this.state().reply.source_hash);
      this.posts.push(copy(payload));
      const queued = {id: payload.id, action: payload.action, profile: payload.profile, state: "queued"};
      this.jobs.set(payload.id, queued);
      if (this.mode === "deferred") {
        return new Promise(resolve => {
          this.postRelease = () => {
            this.complete(payload);
            resolve(response(queued));
          };
        });
      }
      if (this.mode === "queued") return response(queued);
      return response(this.complete(payload));
    }
    if (url.startsWith("/api/jobs/")) {
      const id = url.split("/").pop();
      this.jobReads.push(id);
      return this.jobs.has(id) ? response(this.jobs.get(id)) : response({detail: "Missing synthetic job"}, 404);
    }
    throw new Error(`Unexpected synthetic request ${options.method} ${url}`);
  }
}

function browser(service, storage = new Map(), options = {}) {
  const elements = new Map();
  for (const match of htmlSource.matchAll(/\bid="([^"]+)"/g)) elements.set(match[1], new Element(match[1]));
  const tabs = ["compose", "reply", "history"].map(tab => {
    const element = new Element();
    element.dataset.tab = tab;
    return element;
  });
  const intervals = new Map();
  const workspace = new Element();
  const document = {
    hidden: false,
    getElementById(id) {
      assert(elements.has(id), `Missing DOM element ${id}`);
      return elements.get(id);
    },
    querySelector: () => workspace,
    querySelectorAll: selector => selector === "[data-tab]" ? tabs : [],
    addEventListener() {},
    createElement: tagName => new Element("", tagName),
    createElementNS: (_, tagName) => new Element("", tagName),
    createTextNode: value => value
  };
  let intervalId = 0;
  const context = {
    console, Headers, FormData, URLSearchParams, AbortController, Intl, Date,
    crypto: crypto.webcrypto, setTimeout, clearTimeout,
    setInterval(callback, milliseconds) {
      intervals.set(++intervalId, {callback, milliseconds});
      return intervalId;
    },
    clearInterval: id => intervals.delete(id),
    localStorage: {getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value)},
    document, navigator: options.navigator || {},
    window: {location: {hash: "", pathname: "/", search: ""}, history: {replaceState() {}}, addEventListener() {}},
    fetch: (url, options) => service.fetch(url, options)
  };
  vm.createContext(context);
  vm.runInContext(appSource, context, {filename: "mobile_web/app.js"});
  return {
    elements, storage,
    click: id => elements.get(id).dispatch("click"),
    poll(milliseconds) {
      for (const interval of intervals.values()) if (interval.milliseconds === milliseconds) interval.callback();
    },
    draft: () => JSON.parse(storage.get(storageKey) || "{}")
  };
}

async function settle(predicate, label) {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    await new Promise(resolve => setImmediate(resolve));
    if (predicate()) return;
  }
  throw new Error(`UI did not settle: ${label}`);
}

async function slowPostDoesNotStopPolling() {
  const service = new MockService("deferred");
  const page = browser(service);
  await settle(() => page.elements.get("profile-select").value === profileId, "initial state");
  page.click("translate-reply-button");
  await settle(() => Boolean(service.postRelease), "pending POST");
  assert.equal(page.elements.get("reply-status").textContent, "正在翻译回复…");
  page.poll(1000);
  page.poll(1000);
  assert.equal(service.jobReads.length, 0, "Do not query a request while its POST is in flight");
  service.postRelease();
  await settle(() => service.jobs.get(service.posts[0].id)?.state === "translated", "server completion");
  page.poll(1000);
  await settle(() => page.elements.get("reply-text").textContent === chineseReply, "reply poll resumes after POST");
  assert.equal(page.draft().pendingReplyJob, null);
  assert.equal(page.elements.get("reply-status").textContent, "");
  assert.equal(service.paidCalls, 1);
  page.click("translate-reply-button");
  assert.equal(page.elements.get("reply-text").textContent, originalReply);
  page.click("translate-reply-button");
  assert.equal(page.elements.get("reply-text").textContent, chineseReply);
  assert.equal(service.posts.length, 1, "Toggle should reuse the completed result");
  service.profileLabel = "OpenAI-api renamed";
  page.poll(5000);
  await settle(() => page.elements.get("profile-select").options[0].textContent === service.profileLabel, "label refresh");
  assert.equal(page.elements.get("reply-text").textContent, chineseReply);
  assert.equal(service.posts.length, 1, "Changing label must preserve the ID-keyed translation");
}

async function immediateCachedResultRenders() {
  const service = new MockService();
  service.cache.set(`${profileId}|${sourceHash}`, chineseReply);
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => page.elements.get("reply-text").textContent === chineseReply, "immediate cached POST result");
  assert.equal(page.draft().pendingReplyJob, null);
  assert.equal(service.jobReads.length, 0);
  assert.equal(service.paidCalls, 0);
  assert.equal(page.elements.get("translate-reply-button").attributes.get("aria-pressed"), "true");
}

async function reloadResumesExistingJob() {
  const service = new MockService("queued");
  const first = browser(service);
  await settle(() => first.elements.get("profile-select").value === profileId, "reload fixture state");
  first.click("translate-reply-button");
  await settle(() => service.posts.length === 1, "queued reply translation");
  const pendingId = first.draft().pendingReplyJob.id;
  service.complete(service.posts[0]);
  const reloaded = browser(service, first.storage);
  await settle(() => reloaded.elements.get("reply-text").textContent === chineseReply, "restored pending job");
  assert(service.jobReads.includes(pendingId));
  assert.equal(service.posts.length, 1, "Reload must query the saved job ID without posting another task");
  assert.equal(reloaded.draft().pendingReplyJob, null);
  assert.equal(service.paidCalls, 1);

  // Completed results may be fetched again after a full reload; the server cache must be reused.
  service.mode = "immediate";
  const finishedReload = browser(service, first.storage);
  await settle(() => finishedReload.elements.get("reply-text").textContent === chineseReply, "completed reload uses server cache");
  assert.equal(service.paidCalls, 1, "The same profile ID and source hash must reuse the server translation");
  finishedReload.click("translate-reply-button");
  assert.equal(finishedReload.elements.get("reply-text").textContent, originalReply);
}

async function changedEffortInvalidatesSameProfileReplyCache() {
  const service = new MockService();
  service.translationRevision = "1".repeat(64);
  service.translationText = "Low 的译文";
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => page.elements.get("reply-text").textContent === "Low 的译文", "Low translation");
  assert(page.elements.get("profile-model").textContent.includes("推理 Low"));
  service.translationRevision = "2".repeat(64);
  service.effort = "high";
  service.translationText = "High 的译文";
  service.mode = "queued";
  page.poll(5000);
  await settle(() => service.posts.length === 2, "changed effort requests its own reply translation");
  assert(page.elements.get("profile-model").textContent.includes("推理 High"));
  assert.equal(page.elements.get("reply-text").textContent, originalReply, "Do not show the old Low cache as High");
  service.complete(service.posts[1]);
  page.poll(1000);
  await settle(() => page.elements.get("reply-text").textContent === "High 的译文", "High translation");
  assert(service.posts.every(payload => payload.action === "translate_reply"), "A settings change must never resubmit an instruction");
}

async function lateReplyRetainsItsActualSettingsRevision() {
  const service = new MockService("queued");
  const low = "1".repeat(64), high = "2".repeat(64);
  service.translationRevision = low;
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => service.posts.length === 1, "pending Low translation");
  service.translationRevision = high;
  service.effort = "high";
  page.poll(5000);
  await settle(() => page.elements.get("profile-model").textContent.includes("推理 High"), "High settings while Low runs");
  service.complete(service.posts[0], low, "迟到的 Low 译文");
  page.poll(1000);
  await settle(() => service.posts.length === 2, "High waits for old job then translates once");
  assert.equal(page.elements.get("reply-text").textContent, originalReply);
  service.complete(service.posts[1], high, "当前 High 译文");
  page.poll(1000);
  await settle(() => page.elements.get("reply-text").textContent === "当前 High 译文", "Current result displays");
  assert.equal(service.posts.length, 2);
}

async function executionTimeRevisionCanSatisfyTheNewSettings() {
  const service = new MockService("queued");
  service.translationRevision = "1".repeat(64);
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => service.posts.length === 1, "queued before configuration save");
  service.translationRevision = "2".repeat(64);
  service.effort = "high";
  page.poll(5000);
  await settle(() => page.elements.get("profile-model").textContent.includes("推理 High"), "New execution-time settings");
  service.complete(service.posts[0], service.translationRevision, "实际使用 High 的译文");
  page.poll(1000);
  await settle(() => page.elements.get("reply-text").textContent === "实际使用 High 的译文", "Use server-reported actual revision");
  assert.equal(service.posts.length, 1, "Do not repeat a translation that already used the current settings");
}

async function latestReadStatesAreExplicitWithoutPaidCalls() {
  class ReadService extends MockService {
    constructor(reply) { super(); this.readReply = reply; }
    state() { return {...super.state(), reply: this.readReply}; }
  }
  const context = "a".repeat(64);
  const empty = new ReadService({text: "", source_hash: "", mode: "Code", context, generating: false,
    updated_at: 1, loading: false, read_status: "empty", read_reason: "当前会话尚无 Claude 回复。"});
  const page = browser(empty, new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]));
  await settle(() => page.elements.get("reply-status").textContent === "当前会话尚无 Claude 回复。", "Explicit empty latest reply");
  assert.equal(page.elements.get("reply-empty").textContent, "当前会话尚无 Claude 回复。");
  assert.equal(empty.posts.length, 0);

  // A reply kept from an earlier read of the same turn stays visible and says why it is not growing.
  const keptReason = "本轮有一条消息的归属尚未确认，已保留此前确认的本轮回复；确认后会继续补齐。";
  const kept = new ReadService({text: "Verified so far", source_hash: "1".repeat(64), mode: "Code", context, generating: true,
    updated_at: 2, loading: false, read_status: "ready", read_reason: keptReason, preserved: true, turn_id: "d".repeat(64)});
  const keptPage = browser(kept, new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: false})]]));
  await settle(() => keptPage.elements.get("reply-status").textContent.includes(keptReason), "Kept reply status");
  assert.equal(keptPage.elements.get("reply-text").textContent, "Verified so far");
  const plain = new ReadService({text: "Verified so far", source_hash: "1".repeat(64), mode: "Code", context, generating: false,
    updated_at: 2, loading: false, read_status: "ready", read_reason: keptReason, preserved: "yes", turn_id: "d".repeat(64)});
  const plainPage = browser(plain, new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: false})]]));
  await settle(() => plainPage.elements.get("reply-text").textContent === "Verified so far", "Ordinary reply");
  assert.ok(!plainPage.elements.get("reply-status").textContent.includes(keptReason), "Only a real flag shows the kept status");

  const failure = new ReadService({text: "", source_hash: "", mode: "Code", context, generating: false,
    updated_at: 0, loading: false, read_status: "error", error: "最新回复读取超时，请刷新重试。"});
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true,
    replyNavigation: {id: "f".repeat(32), context, action: "match_current", show_reply: true, requires_fresh: true}})]]);
  const failed = browser(failure, storage);
  const failureNotice = "最新回复读取超时，请刷新重试。 请到 Ubuntu 查看当前任务。";
  await settle(() => failed.elements.get("reply-status").textContent === failureNotice, "Matched task read failure is not endless loading");
  assert.equal(failed.elements.get("reply-empty").textContent, failureNotice);
  assert(failed.elements.get("reply-status").classList.contains("warning"));
  assert.equal(failure.posts.length, 0);
}

async function waitingChoiceStaysVisibleDuringTranslationAndClears() {
  class QuestionService extends MockService {
    constructor() { super("queued"); this.waiting = true; this.readError = ""; }
    state() {
      const state = super.state();
      const text = this.waiting ? "Which narrator voice should be used?\n\n1. Man, 45-55\nWarm storyteller.\n\n2. Woman, 40-55" : originalReply;
      return {...state, target: {...state.target, ready: !this.waiting, busy: false, awaiting_input: this.waiting},
        reply: {...state.reply, text, source_hash: crypto.createHash("sha256").update(text).digest("hex"),
          awaiting_input: this.waiting, question: this.waiting ? {prompt: "Which narrator?", page: 1, total_pages: 3} : null,
          error: this.readError}};
    }
  }
  const service = new QuestionService();
  const page = browser(service);
  await settle(() => page.elements.get("reply-status").textContent.includes("请到 Ubuntu"), "Choice card waiting banner");
  assert.equal(page.elements.get("target-state").textContent, "等待你选择");
  assert(page.elements.get("reply-status").classList.contains("warning"));
  assert(page.elements.get("reply-text").textContent.includes("Warm storyteller."));
  assert(!page.elements.get("reply-text").classList.contains("warning"), "Only the status is yellow");
  assert.equal(service.posts.length, 0);
  page.click("translate-reply-button");
  await settle(() => service.posts.length === 1, "Choice card uses existing reply translation");
  assert(page.elements.get("reply-status").textContent.includes("请到 Ubuntu"));
  assert(page.elements.get("reply-status").textContent.includes("翻译"));
  service.complete(service.posts[0]); page.poll(1000);
  await settle(() => page.elements.get("reply-text").textContent === chineseReply, "Translated choice body");
  assert(page.elements.get("reply-status").textContent.includes("请到 Ubuntu"), "Translation cannot erase the waiting banner");
  page.click("translate-reply-button");
  service.waiting = false; page.poll(5000);
  await settle(() => page.elements.get("reply-text").textContent === originalReply, "Choice disappears on fresh capture");
  assert(!page.elements.get("reply-status").textContent.includes("请到 Ubuntu"));
  assert(!page.elements.get("reply-status").classList.contains("warning"));
  service.readError = "本轮消息起点未载入，请到 Ubuntu 查看当前对话。"; page.poll(5000);
  await settle(() => page.elements.get("reply-status").textContent === service.readError, "Native inspection warning");
  assert(page.elements.get("reply-status").classList.contains("warning"));
  service.readError = ""; page.poll(5000);
  await settle(() => page.elements.get("reply-status").textContent === "", "Warning resets on recovered capture");
  assert(!page.elements.get("reply-status").classList.contains("warning"));
  assert(service.posts.every(post => post.action === "translate_reply"));
  const css = fs.readFileSync(path.join(web, "app.css"), "utf8");
  assert.match(css, /\.reply-status\.warning\s*\{[^}]*color:\s*#805600/i);
}

async function englishCopyUsesWholeEditedDraftWithoutAnyJob() {
  const writes = [];
  const service = new MockService();
  const page = browser(service, new Map(), {navigator: {clipboard: {writeText: async text => writes.push(text)}}});
  await settle(() => page.elements.get("profile-select").value === profileId, "Copy initial state");
  const text = "  Manually edited full draft.\nSecond line.  ";
  const english = page.elements.get("english");
  english.value = text; english.selectionStart = 2; english.selectionEnd = 10; english.dispatch("input");
  assert.equal(page.elements.get("english-copy-button").disabled, false);
  page.click("english-copy-button");
  await settle(() => page.elements.get("notice").textContent === "已复制英文稿。", "Copy success");
  assert.deepEqual(writes, [text]);
  assert.equal(english.value, text);
  assert.equal(service.posts.length, 0);
  english.value = " \n "; english.dispatch("input");
  assert.equal(page.elements.get("english-copy-button").disabled, true);
  page.click("english-copy-button");
  assert.equal(writes.length, 1, "Empty drafts never replace the clipboard");
  for (const navigator of [{}, {clipboard: {writeText: async () => { throw new Error("Permission denied"); }}}]) {
    const failed = browser(new MockService(), new Map(), {navigator});
    await settle(() => failed.elements.get("profile-select").value === profileId, "Copy failure initial state");
    failed.elements.get("english").value = text; failed.elements.get("english").dispatch("input");
    failed.click("english-copy-button");
    await settle(() => failed.elements.get("notice").textContent.includes("手动全选后复制"), "Copy failure advice");
    assert(!failed.elements.get("notice").textContent.includes("已复制"));
    assert.equal(failed.elements.get("english").value, text);
  }
}

class StreamService extends MockService {
  constructor(mode = "immediate") {
    super(mode);
    this.nativeText = "First completed live sentence for translation.\n\nUnfinished tail";
    this.nativeGenerating = true;
    this.nativeContext = "a".repeat(64);
    this.translationRevision = "1".repeat(64);
    this.connectionRevision = "2".repeat(64);
    this.consumeAll = false;
    this.translatedPrefix = "";
    this.translatedText = "";
    this.fail = false;
  }
  state() {
    const state = super.state();
    return {...state, connection_revision: this.connectionRevision,
      capabilities: {incremental_reply_translation: true}, target: {...state.target, context: this.nativeContext},
      reply: {text: this.nativeText, source_hash: crypto.createHash("sha256").update(this.nativeText).digest("hex"),
        context: this.nativeContext, mode: "Code", generating: this.nativeGenerating, updated_at: Date.now()}};
  }
  complete(payload, override = null) {
    let result;
    if (override) result = override;
    else {
      const split = this.nativeText.indexOf("\n\n") + 2;
      if (this.consumeAll || !this.nativeGenerating || this.translatedPrefix) {
        this.translatedPrefix = this.nativeText;
        this.translatedText = "第一段的实时译文。\n\n新追加内容的译文。";
      } else if (split > 1) {
        this.translatedPrefix = this.nativeText.slice(0, split);
        this.translatedText = "第一段的实时译文。\n\n";
      }
      result = {incremental: true, context: this.nativeContext, translation_revision: this.translationRevision,
        connection_revision: this.connectionRevision, source: this.nativeText,
        source_hash: crypto.createHash("sha256").update(this.nativeText).digest("hex"),
        translated_source: this.translatedPrefix, translated_text: this.translatedText,
        text: this.translatedText + this.nativeText.slice(this.translatedPrefix.length),
        complete: this.translatedPrefix.length === this.nativeText.length,
        next_ready: false, generating: this.nativeGenerating};
    }
    const job = {id: payload.id, action: "translate_reply", profile: payload.profile,
      state: this.fail ? "failed" : "translated", result: this.fail ? null : result,
      error: this.fail ? "Synthetic streaming outage" : ""};
    this.jobs.set(job.id, job);
    this.activeJob = null;
    return job;
  }
  async fetch(url, options) {
    if (url === "/api/jobs" && options.method === "POST") {
      const payload = JSON.parse(options.body);
      assert.equal(payload.action, "translate_reply");
      assert.equal(payload.incremental, true);
      assert.equal(payload.connection_revision, this.connectionRevision);
      assert.equal(payload.expected_context, this.nativeContext);
      this.posts.push(copy(payload));
      const job = {id: payload.id, action: payload.action, profile: payload.profile, state: "queued"};
      this.jobs.set(payload.id, job);
      if (this.mode === "queued") return response(job);
      return response(this.complete(payload));
    }
    return super.fetch(url, options);
  }
}

async function liveReplyTranslatesWhileGeneratingAndKeepsChinesePrefix() {
  const service = new StreamService();
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => page.elements.get("reply-text").textContent.startsWith("第一段的实时译文。"), "Live first paragraph");
  assert.equal(page.elements.get("reply-text").textContent, "第一段的实时译文。\n\nUnfinished tail");
  assert.equal(service.posts.length, 1);
  page.poll(5000);
  page.poll(5000);
  await settle(() => page.elements.get("reply-status").textContent.includes("完整语句"), "Wait for another complete sentence");
  assert.equal(service.posts.length, 1, "Do not translate an unchanged partial snapshot repeatedly");
  service.nativeText += " has become a complete new sentence.";
  page.poll(5000);
  await settle(() => page.elements.get("reply-text").textContent.includes("新追加内容的译文。"), "Translate growing suffix");
  assert.equal(service.posts.length, 2);
  page.click("translate-reply-button");
  assert.equal(page.elements.get("reply-text").textContent, service.nativeText);
  page.click("translate-reply-button");
  assert.equal(page.elements.get("reply-text").textContent, service.translatedText);
  assert.equal(service.posts.length, 2, "Toggling reuses the accepted Chinese prefix");
}

async function liveReplyNoReadyWaitsUntilNativeGenerationFinishes() {
  const service = new StreamService();
  service.nativeText = "An unfinished fragment";
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => service.posts.length === 1 && page.draft().pendingReplyJob === null, "Incomplete fragment checked");
  page.poll(5000);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(service.posts.length, 1);
  assert.equal(page.elements.get("reply-text").textContent, service.nativeText);
  service.nativeGenerating = false;
  page.poll(5000);
  await settle(() => page.elements.get("reply-text").textContent === service.translatedText, "Flush finished fragment");
  assert.equal(service.posts.length, 2, "Final generation state flushes even when source hash did not change");
}

async function liveReplyProcessesMoreThanOneChunkForTheSameNativeSnapshot() {
  class MultiChunkService extends StreamService {
    complete(payload) {
      const job = super.complete(payload);
      if (this.posts.length === 1) job.result.next_ready = true;
      return job;
    }
  }
  const service = new MultiChunkService();
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => service.posts.length === 2 && page.elements.get("reply-text").textContent.includes("新追加内容的译文。"), "Second stable chunk for same source hash");
  assert.equal(service.posts[0].source_hash, service.posts[1].source_hash);
  page.poll(5000);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(service.posts.length, 2, "Completed cursor is not reposted");
}

async function liveReplyFailureKeepsPaidRetryExplicitAcrossGrowth() {
  const service = new StreamService();
  service.fail = true;
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => page.elements.get("reply-status").textContent === "Synthetic streaming outage", "Live failure");
  service.fail = false;
  service.nativeText += " More output arrives.";
  page.poll(5000);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(service.posts.length, 1, "New output must not automatically retry a failed paid call");
  page.click("translate-reply-button");
  assert.equal(page.elements.get("reply-text").textContent, service.nativeText);
  page.click("translate-reply-button");
  await settle(() => service.posts.length === 2 && page.draft().pendingReplyJob === null, "Explicit live retry");
  assert.equal(service.posts[1].retry, true);
}

async function liveReplyLateResultCannotReplaceAnotherContextAndReloadUsesOriginalId() {
  const service = new StreamService("queued");
  const storage = new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]);
  const page = browser(service, storage);
  await settle(() => service.posts.length === 1, "Pending live translation");
  const originalId = service.posts[0].id;
  const oldResult = {incremental: true, context: service.nativeContext, translation_revision: service.translationRevision,
    connection_revision: service.connectionRevision, source: service.nativeText, source_hash: service.posts[0].source_hash,
    translated_source: service.nativeText, translated_text: "旧会话的译文。", text: "旧会话的译文。",
    complete: true, next_ready: false, generating: true};
  service.nativeContext = "b".repeat(64);
  service.nativeText = "A different current native conversation reply.";
  service.complete(service.posts[0], oldResult);
  const reloaded = browser(service, page.storage);
  await settle(() => service.jobReads.includes(originalId) && service.posts.length === 2, "Original live job recovered, then current context queued");
  assert.equal(reloaded.elements.get("reply-text").textContent, service.nativeText);
  assert(!reloaded.elements.get("reply-text").textContent.includes("旧会话"));
  assert.equal(service.posts.filter(payload => payload.expected_context === "a".repeat(64)).length, 1,
    "Reload only queries the old request ID; it never resubmits it");
}

async function cumulativeCurrentTaskMessagesStayVisibleTogether() {
  const messages = ["The first current task progress message remains visible.",
    "The second current task progress message is appended.", "The third final result completes this task."];
  class TaskService extends StreamService {
    state() {
      const state = super.state();
      return {...state, reply: {...state.reply, scope: "current_turn", message_count: this.nativeText.split("\n\n").length}};
    }
    complete(payload) {
      const result = {incremental: true, context: this.nativeContext, translation_revision: this.translationRevision,
        connection_revision: this.connectionRevision, source: this.nativeText,
        source_hash: crypto.createHash("sha256").update(this.nativeText).digest("hex"),
        translated_source: this.nativeText, translated_text: this.nativeText.split("\n\n").map((_, index) => `当前任务第${index + 1}段译文。`).join("\n\n"),
        complete: true, next_ready: false, generating: this.nativeGenerating};
      return super.complete(payload, result);
    }
  }
  const service = new TaskService();
  service.nativeText = messages[0];
  const page = browser(service, new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]));
  await settle(() => page.elements.get("reply-text").textContent === "当前任务第1段译文。", "First current task message translated");
  for (let count = 2; count <= 3; count += 1) {
    service.mode = "queued";
    service.nativeText = messages.slice(0, count).join("\n\n");
    service.nativeGenerating = count < 3;
    page.poll(5000);
    await settle(() => service.posts.length === count, "Next cumulative current task snapshot");
    const existing = page.elements.get("reply-text").textContent;
    for (let index = 1; index < count; index += 1) assert(existing.includes(`当前任务第${index}段译文。`));
    assert(existing.includes(messages[count - 1]), "New progress appears beside all accepted earlier translations");
    service.complete(service.posts[count - 1]);
    page.poll(1000);
    const translated = messages.slice(0, count).map((_, index) => `当前任务第${index + 1}段译文。`).join("\n\n");
    await settle(() => page.elements.get("reply-text").textContent === translated, "Cumulative progress translated without dropping earlier messages");
  }
  assert(service.posts.every(payload => payload.action === "translate_reply"));
}

async function latePreviousUserTurnCannotCarryOverWithinTheSameContext() {
  class TurnService extends StreamService {
    constructor() { super("queued"); this.nativeTurn = "1".repeat(64); }
    state() {
      const state = super.state();
      return {...state, reply: {...state.reply, scope: "current_turn", turn_id: this.nativeTurn}};
    }
  }
  const service = new TurnService();
  const page = browser(service, new Map([[storageKey, JSON.stringify({profile: profileId, replyTranslated: true})]]));
  await settle(() => service.posts.length === 1, "Previous user turn translation queued");
  const previous = {incremental: true, context: service.nativeContext, turn_id: service.nativeTurn,
    translation_revision: service.translationRevision, connection_revision: service.connectionRevision,
    source: service.nativeText, source_hash: service.posts[0].source_hash, translated_source: service.nativeText,
    translated_text: "上一个用户任务的译文。", complete: true, next_ready: false, generating: true};
  service.nativeTurn = "2".repeat(64);
  service.nativeText += "\n\nNew user task progress is now current.";
  page.poll(5000);
  await settle(() => page.elements.get("reply-text").textContent === service.nativeText, "New user turn state");
  service.complete(service.posts[0], previous);
  page.poll(1000);
  await settle(() => service.posts.length === 2, "New user turn queues its own reply translation");
  assert.equal(page.elements.get("reply-text").textContent, service.nativeText);
  assert(!page.elements.get("reply-text").textContent.includes("上一个用户任务"));
}

(async () => {
  await slowPostDoesNotStopPolling();
  await immediateCachedResultRenders();
  await reloadResumesExistingJob();
  await changedEffortInvalidatesSameProfileReplyCache();
  await lateReplyRetainsItsActualSettingsRevision();
  await executionTimeRevisionCanSatisfyTheNewSettings();
  await latestReadStatesAreExplicitWithoutPaidCalls();
  await waitingChoiceStaysVisibleDuringTranslationAndClears();
  await englishCopyUsesWholeEditedDraftWithoutAnyJob();
  await liveReplyTranslatesWhileGeneratingAndKeepsChinesePrefix();
  await liveReplyNoReadyWaitsUntilNativeGenerationFinishes();
  await liveReplyProcessesMoreThanOneChunkForTheSameNativeSnapshot();
  await liveReplyFailureKeepsPaidRetryExplicitAcrossGrowth();
  await liveReplyLateResultCannotReplaceAnotherContextAndReloadUsesOriginalId();
  await cumulativeCurrentTaskMessagesStayVisibleTogether();
  await latePreviousUserTurnCannotCarryOverWithinTheSameContext();
  console.log("Mobile reply UI passed: latest empty/error states, delayed polling, cached/reloaded results, stable profile ID, effort revisions, late-result correlation, no instruction resubmission");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
