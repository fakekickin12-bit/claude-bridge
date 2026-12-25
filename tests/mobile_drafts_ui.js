"use strict";

// Fake browser storage, fake HTTP and a fixed UTC clock. No SSH, translation, or delivery calls.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = path.join(__dirname, "..", "mobile_web");
const script = fs.readFileSync(path.join(web, "app.js"), "utf8");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
const storageKey = "claude-bridge.mobile.v1";
const draftsKey = "claude-bridge.mobile.drafts.v1";
const startClock = Date.UTC(2026, 0, 15, 8, 0, 0);
const hex = number => number.toString(16).padStart(32, "0");

function clone(value) { return JSON.parse(JSON.stringify(value)); }
function response(value, status = 200) { return {ok: status < 400, status, json: async () => clone(value)}; }

class Element {
  constructor(id = "") {
    Object.assign(this, {id, value: "", textContent: "", hidden: false, disabled: false,
      checked: true, dataset: {}, children: [], options: [], files: []});
    this.attributes = new Map();
    this.listeners = new Map();
    this.parentElement = {scrollHeight: 0, scrollTop: 0, clientHeight: 0};
    this.classList = {add() {}, remove() {}, toggle() {}};
  }
  addEventListener(type, callback) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(callback);
  }
  dispatch(type) { for (const callback of this.listeners.get(type) || []) callback({preventDefault() {}}); }
  setAttribute(name, value) { this.attributes.set(name, value); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; this.options = children; }
  querySelectorAll() { return []; }
  focus() {}
}

class DraftService {
  constructor({release = "supported"} = {}) {
    this.clock = startClock;
    this.release = release;
    this.jobs = new Map();
    this.posts = [];
    this.releases = [];
    this.releaseAttempts = 0;
    this.uploads = 0;
    this.keep = new Set();
    this.jobState = "submitted";
  }

  async fetch(url, options) {
    if (url === "/api/state") return response({
      csrf: "synthetic-csrf", profiles: [{id: "synthetic", label: "Synthetic API", kind: "api", model: "synthetic"}],
      default_profile: "synthetic", target: {ready: true, mode: "Chat", context: "a".repeat(64)},
      worker: {online: true, busy: false}, reply: {text: "", generating: false}, active_job: null
    });
    if (url === "/api/history") return response({jobs: []});
    if (url === "/api/uploads") {
      this.uploads += 1;
      return response({id: hex(0xa000 + this.uploads), name: `synthetic-${this.uploads}.txt`, kind: "file", size: 12});
    }
    if (url === "/api/uploads/release") {
      this.releaseAttempts += 1;
      if (this.release === "missing") return response({detail: "Not Found"}, 404);
      const ids = JSON.parse(options.body).ids;
      this.releases.push(ids);
      return response({released: ids.filter(id => !this.keep.has(id)), kept: ids.filter(id => this.keep.has(id))});
    }
    if (url === "/api/jobs") {
      const payload = JSON.parse(options.body);
      this.posts.push(payload);
      this.jobs.set(payload.id, payload);
      return response({id: payload.id, action: payload.action, state: "queued"});
    }
    if (url.startsWith("/api/jobs/")) {
      const payload = this.jobs.get(url.split("/").pop());
      return response({id: payload.id, action: payload.action, source: payload.source, english: payload.english,
        attachment_ids: payload.attachment_ids, state: this.jobState, result: {english: payload.english},
        error: this.jobState === "unknown" ? "Synthetic SSH timeout" : ""});
    }
    throw new Error(`Unexpected fake request ${url}`);
  }
}

function browser(service, storage = new Map()) {
  const elements = new Map();
  for (const match of html.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    const element = new Element(match[3]);
    element.hidden = /\bhidden\b/.test(match[2]);
    elements.set(element.id, element);
  }
  const intervals = new Map();
  const tabs = ["compose", "reply", "history"].map(tab => { const item = new Element(); item.dataset.tab = tab; return item; });
  class ClockDate extends Date { static now() { return service.clock; } }
  const document = {
    hidden: false, getElementById: id => elements.get(id) || null, querySelector: () => new Element(),
    querySelectorAll: selector => selector === "[data-tab]" ? tabs : [], addEventListener() {},
    createElement: () => new Element(), createElementNS: () => new Element(), createTextNode: text => text
  };
  const context = {
    console, Headers, FormData, URLSearchParams, AbortController, Intl, Date: ClockDate, crypto: crypto.webcrypto,
    setTimeout, clearTimeout,
    setInterval(callback, milliseconds) { intervals.set(milliseconds, callback); return milliseconds; },
    clearInterval: id => intervals.delete(id), document,
    localStorage: {getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value)},
    window: {location: {hash: "", pathname: "/", search: ""}, history: {replaceState() {}}, addEventListener() {}},
    fetch: (url, options) => service.fetch(url, options)
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  const page = {
    elements, storage,
    current: () => JSON.parse(storage.get(storageKey)),
    saved: () => JSON.parse(storage.get(draftsKey) || '{"drafts":[],"release":[]}'),
    click: id => elements.get(id).dispatch("click"),
    edit(id, value) { elements.get(id).value = value; elements.get(id).dispatch("input"); },
    choose(id) { elements.get("draft-select").value = id; elements.get("draft-select").dispatch("change"); },
    poll: () => intervals.get(1000)?.(),
    async upload(count = 1) {
      const input = elements.get("file-input");
      const before = service.uploads;
      input.files = Array.from({length: count}, (_, index) => new File(["synthetic"], `picked-${index}.txt`));
      input.dispatch("change");
      await settle(() => service.uploads === before + count, "upload requests");
      await settle(() => /已载入/.test(elements.get("notice").textContent), "upload finished");
    },
    // One saved draft per call: type it, then park it with the visible control.
    async park(text) {
      page.edit("source", text);
      service.clock += 60000;
      page.click("new-draft-button");
      await flush();
    }
  };
  return page;
}

async function flush() { await new Promise(resolve => setImmediate(resolve)); }
async function settle(predicate, label) {
  for (let attempt = 0; attempt < 80; attempt += 1) {
    await flush();
    if (predicate()) return;
  }
  throw new Error(`Draft UI did not settle: ${label}`);
}
async function ready(page) {
  await settle(() => page.elements.get("profile-select").value === "synthetic", "initial device state");
}

async function eleventhDraftDropsTheOldestAndItsOnlyCopies() {
  const service = new DraftService();
  const page = browser(service);
  await ready(page);

  // Draft 0 owns one attachment; drafts 0 and 1 share another one.
  await page.upload(2);
  const [own, shared] = page.current().attachments.map(item => item.id);
  await page.park("合成草稿 0");
  await page.upload(1);
  const second = page.current().attachments[0].id;
  // Reuse the shared upload in draft 1 the way a restored draft carries it.
  const state = page.current();
  state.attachments.push({id: shared, name: "synthetic-2.txt", kind: "file", size: 12});
  page.storage.set(storageKey, JSON.stringify({...state, source: "合成草稿 1"}));
  const reloaded = browser(service, page.storage);
  await ready(reloaded);
  assert.deepEqual(reloaded.current().attachments.map(item => item.id), [second, shared]);
  service.clock += 60000;
  reloaded.click("new-draft-button");
  await flush();
  for (let index = 2; index <= 9; index += 1) await reloaded.park(`合成草稿 ${index}`);

  let saved = reloaded.saved();
  assert.equal(saved.drafts.length, 10, "Ten saved drafts fit");
  assert.deepEqual(saved.drafts.map(draft => draft.source), Array.from({length: 10}, (_, index) => `合成草稿 ${9 - index}`));
  assert.equal(service.releases.length, 0, "Nothing is released while every draft is retained");
  assert.match(reloaded.elements.get("draft-select").children[0].textContent, /另有 10 份/);

  // Typing the eleventh draft makes it the newest; the oldest leaves storage.
  reloaded.edit("source", "合成草稿 10");
  await settle(() => service.releases.length === 1, "release of the discarded draft's copy");
  saved = reloaded.saved();
  assert.equal(saved.drafts.length, 9);
  assert(!saved.drafts.some(draft => draft.source === "合成草稿 0"), "The oldest draft is gone");
  assert(!reloaded.storage.get(draftsKey).includes("合成草稿 0") && !reloaded.storage.get(storageKey).includes("合成草稿 0"));
  assert.deepEqual(service.releases[0], [own], "Only the copy used by the discarded draft alone is released");
  assert(saved.drafts.some(draft => draft.attachments.some(item => item.id === shared)), "The shared copy stays with draft 1");
  await settle(() => reloaded.saved().release.length === 0, "release list cleared");

  // Restart: at most ten drafts come back, newest first, and the discarded one does not.
  const restarted = browser(service, reloaded.storage);
  await ready(restarted);
  assert.equal(restarted.elements.get("source").value, "合成草稿 10");
  assert.equal(restarted.saved().drafts.length + 1, 10);
  assert.equal(restarted.elements.get("draft-select").children.length, 10, "Current entry plus nine recoverable drafts");

  // Dropping draft 1 as well releases the copy that it shared with draft 0, and its own.
  restarted.click("new-draft-button");
  await flush();
  restarted.edit("source", "合成草稿 11");
  await settle(() => service.releases.length === 2, "release after the last holder is discarded");
  assert.deepEqual([...service.releases[1]].sort(), [second, shared].sort());
  assert.equal(restarted.saved().drafts.length, 9);
}

async function olderStorageIsTrimmedAtStartup() {
  const service = new DraftService();
  const drafts = Array.from({length: 14}, (_, index) => ({
    id: hex(0x100 + index), order: index + 1, savedAt: startClock - (14 - index) * 60000,
    source: `旧版草稿 ${index}`, english: `Legacy draft ${index}`, boundSource: `旧版草稿 ${index}`,
    attachments: [{id: hex(0xb00 + index), name: `legacy-${index}.txt`, kind: "file", size: 5}]
  }));
  const storage = new Map([
    // The single-draft record written by older pages has no draft id.
    [storageKey, JSON.stringify({source: "旧版当前草稿", english: "", revision: 4})],
    [draftsKey, JSON.stringify({drafts, release: []})]
  ]);
  const page = browser(service, storage);
  assert.equal(page.saved().drafts.length, 9, "The limit is enforced before the first request");
  assert.deepEqual(page.saved().drafts.map(draft => draft.order), [14, 13, 12, 11, 10, 9, 8, 7, 6]);
  assert.match(page.current().draftId, /^[a-f0-9]{32}$/);
  assert.equal(page.elements.get("source").value, "旧版当前草稿");
  await ready(page);
  await settle(() => service.releases.length === 1, "release copies of trimmed drafts");
  assert.deepEqual([...service.releases[0]].sort(), [0, 1, 2, 3, 4].map(index => hex(0xb00 + index)).sort());
  for (let index = 0; index < 5; index += 1) assert(!storage.get(draftsKey).includes(`旧版草稿 ${index}"`));
}

async function switchingKeepsEveryDraftAndAttachmentOrder() {
  const service = new DraftService();
  const page = browser(service);
  await ready(page);
  await page.upload(3);
  const order = page.current().attachments.map(item => item.id);
  page.edit("source", "带附件的草稿");
  page.edit("english", "Draft with attachments.");
  service.clock += 60000;
  page.click("new-draft-button");
  await flush();
  assert.equal(page.elements.get("source").value, "");
  assert.deepEqual(page.current().attachments, []);
  page.edit("source", "第二份草稿");
  const first = page.saved().drafts[0];
  page.choose(first.id);
  await flush();
  assert.equal(page.elements.get("source").value, "带附件的草稿");
  assert.equal(page.elements.get("english").value, "Draft with attachments.");
  assert.equal(page.current().boundSource, "带附件的草稿", "The translation stays bound to its Chinese text");
  assert.deepEqual(page.current().attachments.map(item => item.id), order, "Attachment order is preserved");
  assert.deepEqual(page.saved().drafts.map(draft => draft.source), ["第二份草稿"]);
  assert.equal(service.releases.length, 0);
  assert.equal(service.posts.length, 0, "Switching drafts never submits anything");
}

async function submittedDraftReleasesItsCopiesAndPendingRequestKeepsThem() {
  const service = new DraftService();
  const page = browser(service);
  await ready(page);
  await page.upload(1);
  const upload = page.current().attachments[0].id;
  page.edit("source", "提交这份草稿");
  page.edit("english", "Submit this draft.");
  page.click("send-button");
  await settle(() => service.posts.length === 1, "queued send");
  assert.deepEqual(service.posts[0].attachment_ids, [upload]);
  assert.equal(service.releases.length, 0, "A pending request keeps its attachment copies");
  assert.equal(page.elements.get("draft-select").disabled, true);
  assert.equal(page.elements.get("new-draft-button").disabled, true);
  const draftId = page.current().draftId;
  page.poll();
  await settle(() => service.releases.length === 1, "release after confirmed submission");
  assert.deepEqual(service.releases[0], [upload]);
  assert.equal(page.elements.get("source").value, "");
  assert.notEqual(page.current().draftId, draftId, "The next text is a new draft");
  assert.equal(page.saved().drafts.length, 0, "A submitted message is not kept as a draft");
}

async function confirmedReceiptRemovesTheSetAsideCopy() {
  const service = new DraftService();
  service.jobState = "unknown";
  const page = browser(service);
  await ready(page);
  page.edit("source", "结果未确认的指令");
  page.edit("english", "Instruction with an uncertain result.");
  page.click("send-button");
  await settle(() => service.posts.length === 1, "queued send");
  page.poll();
  await settle(() => Boolean(page.current().lastUncertain), "unknown result");
  assert.equal(page.elements.get("send-button").disabled, true);

  // The user sets the draft aside and starts another one while the receipt is open.
  service.clock += 60000;
  page.click("new-draft-button");
  await flush();
  assert.deepEqual(page.saved().drafts.map(draft => draft.source), ["结果未确认的指令"]);
  page.choose(page.saved().drafts[0].id);
  await flush();
  assert.equal(page.elements.get("send-button").disabled, true, "A reopened draft stays guarded");
  assert.match(page.elements.get("draft-state").textContent, /发送结果未确认/);
  page.click("new-draft-button");
  await flush();
  page.edit("source", "新的想法");

  service.jobState = "submitted";
  service.clock += 6000;
  page.poll();
  await settle(() => page.current().receiptJobs.length === 0, "receipt confirmed by its original number");
  assert.deepEqual(page.saved().drafts, [], "The submitted message is no longer offered as a draft");
  assert.equal(page.elements.get("source").value, "新的想法", "The draft being edited is untouched");
  assert.equal(service.posts.length, 1, "Confirmation never posts again");
}

async function uncertainReceiptSurvivesAsRequestNumberOnly() {
  const service = new DraftService();
  const uncertain = {id: hex(0xdead), action: "send", revision: 2, acknowledged: true,
    snapshot: {source: "结果未确认的草稿", english: "Uncertain draft.", attachment_ids: []},
    payload: {id: hex(0xdead), action: "send", source: "结果未确认的草稿", english: "Uncertain draft."}};
  const drafts = Array.from({length: 10}, (_, index) => ({id: hex(0x200 + index), order: index + 1, savedAt: startClock,
    source: index === 0 ? "结果未确认的草稿" : `保留草稿 ${index}`, english: index === 0 ? "Uncertain draft." : "",
    boundSource: null, attachments: []}));
  const storage = new Map([
    [storageKey, JSON.stringify({source: "正在编辑", english: "", revision: 3, draftId: hex(0x999), receiptJobs: [uncertain]})],
    [draftsKey, JSON.stringify({drafts, release: []})]
  ]);
  const page = browser(service, storage);
  assert.equal(page.saved().drafts.length, 9);
  const receipts = page.current().receiptJobs;
  assert.equal(receipts.length, 1);
  assert.equal(receipts[0].id, uncertain.id, "The original request number is still tracked for its receipt");
  assert.equal(receipts[0].snapshot, undefined);
  assert.equal(receipts[0].payload, undefined);
  assert(!storage.get(storageKey).includes("结果未确认的草稿") && !storage.get(draftsKey).includes("结果未确认的草稿"));
}

async function oldBackendKeepsReleaseRequestsWithoutRetryStorm() {
  const service = new DraftService({release: "missing"});
  const page = browser(service);
  await ready(page);
  await page.upload(1);
  const upload = page.current().attachments[0].id;
  page.edit("source", "稍后移除附件");
  // The attachment row is [name, size, remove button]; remove it from its only draft.
  page.elements.get("attachment-list").children[0].children[2].dispatch("click");
  await settle(() => service.releaseAttempts === 1, "first release attempt");
  for (let index = 0; index < 5; index += 1) {
    page.edit("source", `继续编辑 ${index}`);
    await flush();
  }
  assert.equal(service.releaseAttempts, 1, "A backend without the route is not asked again on every save");
  assert.deepEqual(page.saved().release, [upload], "The request waits for an updated backend");
  assert.deepEqual(page.current().attachments, []);
  assert.doesNotMatch(page.elements.get("notice").textContent, /请求未完成|Not Found/, "Cleanup never interrupts editing");

  // After the backend is updated, the next page load completes the cleanup.
  service.release = "supported";
  const reloaded = browser(service, page.storage);
  await ready(reloaded);
  await settle(() => service.releases.length === 1, "release after backend update");
  assert.deepEqual(service.releases[0], [upload]);
  await settle(() => reloaded.saved().release.length === 0, "release list cleared");
}

(async () => {
  await eleventhDraftDropsTheOldestAndItsOnlyCopies();
  await olderStorageIsTrimmedAtStartup();
  await switchingKeepsEveryDraftAndAttachmentOrder();
  await submittedDraftReleasesItsCopiesAndPendingRequestKeepsThem();
  await confirmedReceiptRemovesTheSetAsideCopy();
  await uncertainReceiptSurvivesAsRequestNumberOnly();
  await oldBackendKeepsReleaseRequestsWithoutRetryStorm();
  console.log("Mobile drafts UI passed: ten-draft limit on save and at startup, older-storage trim, shared and unshared attachment copies, order-preserving restore, submitted-draft release, set-aside copies removed on confirmation, receipt by original number, and quiet cleanup with an older backend");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
