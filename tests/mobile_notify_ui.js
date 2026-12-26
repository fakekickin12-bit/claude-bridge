"use strict";

// Fake Web Audio, fake page title/icon and fake HTTP. No sound device, SSH or model.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = path.join(__dirname, "..", "mobile_web");
const script = fs.readFileSync(path.join(web, "app.js"), "utf8");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
const iconFile = fs.readFileSync(path.join(web, "icon.svg"), "utf8");
const storageKey = "claude-bridge.mobile.v1";
const hash = text => crypto.createHash("sha256").update(text).digest("hex");

function clone(value) { return JSON.parse(JSON.stringify(value)); }
function response(value) { return {ok: true, status: 200, json: async () => clone(value), text: async () => value}; }

class Element {
  constructor(id = "") {
    Object.assign(this, {id, value: "", textContent: "", hidden: false, disabled: false,
      checked: true, dataset: {}, children: [], options: [], files: [], href: "/icon.svg"});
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

function browser({stored = {}, narrow = false} = {}) {
  const elements = new Map();
  for (const match of html.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    const element = new Element(match[3]);
    element.hidden = /\bhidden\b/.test(match[2]);
    elements.set(element.id, element);
  }
  const storage = new Map([[storageKey, JSON.stringify(stored)]]);
  const intervals = new Map();
  const listeners = new Map();
  const tabs = ["compose", "reply", "history"].map(tab => { const item = new Element(); item.dataset.tab = tab; return item; });
  const link = new Element("favicon");
  const sound = {notes: [], contexts: 0};
  // The conversation already holds a reply when the page opens.
  const service = {reply: {text: "Earlier reply.", turn: "b".repeat(64)}, context: "a".repeat(64)};
  class FakeAudioContext {
    constructor() { sound.contexts += 1; this.currentTime = 0; this.destination = {}; }
    resume() {}
    createOscillator() {
      const oscillator = {frequency: {value: 0}, connect() {}, start() { sound.notes.push(oscillator.frequency.value); }, stop() {}};
      return oscillator;
    }
    createGain() { return {gain: {setValueAtTime() {}, exponentialRampToValueAtTime() {}}, connect() {}}; }
  }
  const document = {
    hidden: false, title: "Claude Bridge", getElementById: id => elements.get(id) || null,
    querySelector: selector => selector === 'link[rel="icon"]' ? link : new Element(),
    querySelectorAll: selector => selector === "[data-tab]" ? tabs : [],
    addEventListener(type, callback) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(callback);
    },
    createElement: () => new Element(), createElementNS: () => new Element(), createTextNode: text => text
  };
  const context = {
    console, Headers, FormData, Blob, URLSearchParams, AbortController, Intl, Date, crypto: crypto.webcrypto,
    setTimeout, clearTimeout,
    setInterval(callback, milliseconds) { intervals.set(milliseconds, callback); return milliseconds; },
    clearInterval: id => intervals.delete(id), document,
    localStorage: {getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value)},
    window: {location: {hash: "", pathname: "/", search: ""}, history: {replaceState() {}}, addEventListener() {},
      matchMedia: () => ({matches: narrow})},
    AudioContext: FakeAudioContext,
    fetch: async url => {
      if (url === "/api/state") {
        const text = service.reply.text;
        return response({csrf: "synthetic-csrf", profiles: [{id: "synthetic", label: "Synthetic API", kind: "api", model: "synthetic"}],
          default_profile: "synthetic", target: {ready: true, mode: "Code", context: service.context},
          capabilities: {incremental_reply_translation: true}, worker: {online: true, busy: false}, active_job: null,
          reply: {text, source_hash: text ? hash(text) : "", mode: "Code", context: service.context, loading: false,
            generating: service.reply.generating === true, awaiting_input: service.reply.awaiting === true,
            turn_id: service.reply.turn || "", updated_at: 1768464000, read_status: text ? "ready" : "empty"}});
      }
      if (url === "/api/history") return response({jobs: []});
      if (url === "/icon.svg") return response(iconFile);
      throw new Error(`Unexpected fake request ${url}`);
    }
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  const page = {
    elements, sound, link, document, storage, stored: () => JSON.parse(storage.get(storageKey)),
    click: id => elements.get(id).dispatch("click"),
    tab(name) { tabs.find(item => item.dataset.tab === name).dispatch("click"); },
    // The backend reports this reply on the page's next five-second state read.
    async read(reply, contextId) {
      service.reply = reply;
      if (contextId) service.context = contextId;
      await intervals.get(5000)?.();
      await flush(); await flush();
    },
    async visible(shown) {
      document.hidden = !shown;
      for (const callback of listeners.get("visibilitychange") || []) callback();
      await flush(); await flush();
    }
  };
  return page;
}

async function flush() { await new Promise(resolve => setImmediate(resolve)); }
async function ready(page) {
  for (let attempt = 0; attempt < 80 && page.elements.get("profile-select").value !== "synthetic"; attempt += 1) await flush();
  assert.equal(page.elements.get("profile-select").value, "synthetic");
}

async function finishedRepliesChimeOnceAndMarkAHiddenPage() {
  const page = browser();
  await ready(page);
  assert.equal(page.elements.get("reply-sound-button").attributes.get("aria-pressed"), "true");

  // What was already there on the first read is not news; a growing reply stays quiet.
  await page.read({text: "Earlier reply.", turn: "b".repeat(64)});
  await page.read({text: "Earlier reply.", turn: "b".repeat(64)});
  await page.read({text: "Working", turn: "c".repeat(64), generating: true});
  await page.read({text: "Working on it", turn: "c".repeat(64), generating: true});
  assert.deepEqual(page.sound.notes, []);
  assert.equal(page.document.title, "Claude Bridge");

  // Finished while the page is open on a wide screen: a chime, nothing to mark.
  await page.read({text: "Done. All checks pass.", turn: "c".repeat(64)});
  assert.deepEqual(page.sound.notes, [659.25, 987.77]);
  assert.equal(page.document.title, "Claude Bridge");
  assert.equal(page.link.href, "/icon.svg");
  await page.read({text: "Done. All checks pass.", turn: "c".repeat(64)});
  assert.equal(page.sound.notes.length, 2, "The same reply is not announced again");

  // A hidden page stays quiet by design: it does not read Ubuntu, so nothing is announced
  // until the user returns, when the page reads at once and chimes for what arrived meanwhile.
  await page.visible(false);
  await page.read({text: "A later reply.", turn: "d".repeat(64)});
  assert.equal(page.sound.notes.length, 2);
  assert.equal(page.document.title, "Claude Bridge");
  await page.visible(true);
  assert.equal(page.sound.notes.length, 4);
  assert.equal(page.document.title, "Claude Bridge");
  assert.equal(page.link.href, "/icon.svg");

  // A waiting question counts as news; another conversation's existing reply does not.
  await page.read({text: "Choose an option.", turn: "e".repeat(64), awaiting: true});
  assert.equal(page.sound.notes.length, 6);
  await page.read({text: "Reply of another conversation.", turn: "f".repeat(64)}, "9".repeat(64));
  assert.equal(page.sound.notes.length, 6);
  assert.equal(page.sound.contexts, 1, "One audio context is reused");
}

async function phoneTabsAndTheSoundSwitch() {
  const page = browser({narrow: true});
  await ready(page);
  await page.read({text: "Earlier reply.", turn: "b".repeat(64)});
  // On a phone the reply sits behind its tab: mark it until that tab is opened.
  await page.read({text: "New reply.", turn: "c".repeat(64)});
  assert.equal(page.document.title, "● 新回复 · Claude Bridge");
  assert.match(page.link.href, /^data:image\/svg\+xml,/);
  const drawing = decodeURIComponent(page.link.href.split(",")[1]);
  assert(drawing.includes("#f0a012") && drawing.includes("#17355a") && !drawing.includes("#1a4c88"), "Same mark, amber tile");
  page.tab("reply");
  await flush();
  assert.equal(page.document.title, "Claude Bridge");
  assert.equal(page.link.href, "/icon.svg");
  await page.read({text: "Seen at once.", turn: "d".repeat(64)});
  assert.equal(page.document.title, "Claude Bridge", "Nothing to mark while the reply tab is open");
  assert.equal(page.sound.notes.length, 4);

  // Sound off: silent, the mark still appears. Turning it on plays a sample inside the tap.
  page.click("reply-sound-button");
  assert.equal(page.stored().replySound, false);
  assert.equal(page.elements.get("reply-sound-button").attributes.get("aria-pressed"), "false");
  page.tab("compose");
  await page.read({text: "Quiet news.", turn: "e".repeat(64)});
  assert.equal(page.sound.notes.length, 4);
  assert.equal(page.document.title, "● 新回复 · Claude Bridge");
  page.click("reply-sound-button");
  assert.equal(page.sound.notes.length, 6);
  assert.equal(page.stored().replySound, true);

  const quiet = browser({stored: {replySound: false}});
  await ready(quiet);
  assert.equal(quiet.elements.get("reply-sound-button").attributes.get("aria-pressed"), "false", "The choice survives a reload");
}

(async () => {
  await finishedRepliesChimeOnceAndMarkAHiddenPage();
  await phoneTabsAndTheSoundSwitch();
  console.log("Mobile notify UI passed: quiet baseline and streaming, one chime per finished reply or question, amber title and icon while the reply tab is closed, quiet hidden pages, saved sound switch");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
