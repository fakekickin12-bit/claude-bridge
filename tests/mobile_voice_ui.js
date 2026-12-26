"use strict";

// Fake microphone, fake Web Audio and fake HTTP. No real audio device, recognizer, SSH or model.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = path.join(__dirname, "..", "mobile_web");
const script = fs.readFileSync(path.join(web, "app.js"), "utf8");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
const storageKey = "claude-bridge.mobile.v1";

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

class VoiceService {
  constructor(capability = true) {
    this.capability = capability;
    this.windowsHost = false;
    this.recordings = [];
    this.jobs = [];
    this.answer = {text: "并运行测试"};
    this.status = 200;
  }

  async fetch(url, options) {
    if (url === "/api/state") {
      const capabilities = {incremental_reply_translation: true};
      if (this.capability !== "absent") capabilities.voice_input = this.capability;
      if (this.windowsHost) capabilities.windows_desktop = true;
      return response({csrf: "synthetic-csrf", profiles: [{id: "synthetic", label: "Synthetic API", kind: "api", model: "synthetic"}],
        default_profile: "synthetic", target: {ready: true, mode: "Chat", context: "a".repeat(64)}, capabilities,
        worker: {online: true, busy: false}, reply: {text: "", generating: false}, active_job: null});
    }
    if (url === "/api/history") return response({jobs: []});
    if (url === "/api/voice") {
      assert.equal(options.method, "POST");
      assert.equal(options.headers.get("Content-Type"), "audio/wav");
      assert.equal(options.headers.get("X-CSRF-Token"), "synthetic-csrf");
      const view = new DataView(await options.body.arrayBuffer());
      const tag = offset => String.fromCharCode(...[0, 1, 2, 3].map(index => view.getUint8(offset + index)));
      assert.deepEqual([tag(0), tag(8), tag(12), tag(36)], ["RIFF", "WAVE", "fmt ", "data"]);
      assert.deepEqual([view.getUint16(20, true), view.getUint16(22, true), view.getUint32(24, true), view.getUint16(34, true)],
        [1, 1, 16000, 16], "PCM, mono, 16 kHz, 16-bit");
      const samples = view.getUint32(40, true) / 2;
      assert.equal(view.byteLength, 44 + samples * 2);
      let peak = 0;
      for (let index = 0; index < samples; index += 1) peak = Math.max(peak, Math.abs(view.getInt16(44 + index * 2, true)));
      this.recordings.push({samples, peak});
      return response(this.status === 200 ? this.answer : {detail: "没有识别到语音内容，请靠近麦克风再试一次。"}, this.status);
    }
    if (url === "/api/jobs") {
      this.jobs.push(JSON.parse(options.body));
      return response({id: this.jobs.at(-1).id, action: this.jobs.at(-1).action, state: "queued"});
    }
    throw new Error(`Unexpected fake request ${url}`);
  }
}

function browser(service, {rate = 16000, microphone = "granted", source = "检查项目"} = {}) {
  const elements = new Map();
  for (const match of html.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    const element = new Element(match[3]);
    element.hidden = /\bhidden\b/.test(match[2]);
    elements.set(element.id, element);
  }
  const storage = new Map([[storageKey, JSON.stringify({source, english: "", revision: 1})]]);
  const intervals = new Map();
  const listeners = new Map();
  const tabs = ["compose", "reply", "history"].map(tab => { const item = new Element(); item.dataset.tab = tab; return item; });
  const audio = {requests: 0, stoppedTracks: 0, closed: 0, processor: null, requestedRate: null, opened: []};
  class FakeAudioContext {
    constructor(options) {
      audio.requestedRate = options?.sampleRate;
      this.sampleRate = rate;   // A browser may ignore the requested rate.
      this.destination = {};
    }
    async resume() {}
    createMediaStreamSource() { return {connect() {}, disconnect() {}}; }
    createScriptProcessor() { audio.processor = {connect() {}, disconnect() {}, onaudioprocess: null}; return audio.processor; }
    close() { audio.closed += 1; }
  }
  const document = {
    hidden: false, getElementById: id => elements.get(id) || null, querySelector: () => new Element(),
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
      open: (...args) => audio.opened.push(args)},
    navigator: microphone === "unsupported" ? {} : {mediaDevices: {async getUserMedia(constraints) {
      audio.requests += 1;
      assert.equal(constraints.audio.channelCount, 1);
      if (microphone === "denied") throw Object.assign(new Error("denied"), {name: "NotAllowedError"});
      return {getTracks: () => [{stop() { audio.stoppedTracks += 1; }}]};
    }}},
    AudioContext: FakeAudioContext,
    fetch: (url, options) => service.fetch(url, options)
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  return {
    elements, audio, storage, draft: () => JSON.parse(storage.get(storageKey)),
    click: id => elements.get(id).dispatch("click"),
    // Speak for a while: a steady tone delivered in Web Audio sized blocks.
    speak(seconds) {
      let remaining = Math.round(seconds * rate);
      let phase = 0;
      while (remaining > 0 && audio.processor?.onaudioprocess) {
        const block = new Float32Array(Math.min(4096, remaining));
        for (let index = 0; index < block.length; index += 1) block[index] = 0.4 * Math.sin(2 * Math.PI * 220 * (phase + index) / rate);
        phase += block.length;
        remaining -= block.length;
        audio.processor.onaudioprocess({inputBuffer: {getChannelData: () => block}});
      }
    },
    hide() {
      document.hidden = true;
      for (const callback of listeners.get("visibilitychange") || []) callback();
    }
  };
}

async function flush() { await new Promise(resolve => setImmediate(resolve)); }
async function settle(predicate, label) {
  for (let attempt = 0; attempt < 80; attempt += 1) {
    await flush();
    if (predicate()) return;
  }
  throw new Error(`Voice UI did not settle: ${label}`);
}
async function ready(page) {
  await settle(() => page.elements.get("profile-select").value === "synthetic", "initial device state");
}
const pressed = page => page.elements.get("voice-button").attributes.get("aria-pressed");

async function spokenTextIsAppendedToTheChineseInstruction() {
  const service = new VoiceService();
  const page = browser(service);
  await ready(page);
  const button = page.elements.get("voice-button");
  assert.equal(button.hidden, false);
  assert.equal(button.disabled, false);
  page.click("voice-button");
  await settle(() => pressed(page) === "true", "recording started");
  assert.equal(page.audio.requestedRate, 16000);
  assert.match(page.elements.get("notice").textContent, /正在录音/);
  assert.equal(page.elements.get("new-draft-button").disabled, true, "Drafts are not switched while speaking");
  page.speak(1.5);
  page.click("voice-button");
  await settle(() => service.recordings.length === 1 && pressed(page) === "false" && !button.disabled, "recognition finished");
  assert.equal(service.recordings[0].samples, 24000, "1.5 seconds at 16 kHz");
  assert(service.recordings[0].peak > 12000 && service.recordings[0].peak < 14000, "Level is preserved");
  assert.equal(page.elements.get("source").value, "检查项目并运行测试");
  assert.equal(page.draft().source, "检查项目并运行测试", "The spoken text is saved with the draft");
  assert.match(page.elements.get("draft-state").textContent, /尚未翻译/);
  assert.match(page.elements.get("notice").textContent, /语音文字已加入/);
  assert.equal(page.audio.stoppedTracks, 1);
  assert.equal(page.audio.closed, 1, "The microphone is released");
  assert.equal(service.jobs.length, 0, "Speaking never translates or sends by itself");

  // English words are separated from an English ending.
  service.answer = {text: "again"};
  page.elements.get("source").value = "run tests";
  page.click("voice-button");
  await settle(() => pressed(page) === "true", "second recording");
  page.speak(1);
  page.click("voice-button");
  await settle(() => service.recordings.length === 2 && !button.disabled, "second recognition");
  assert.equal(page.elements.get("source").value, "run tests again");
}

async function otherSampleRatesAreResampledAndLongSpeechStopsItself() {
  const service = new VoiceService();
  const page = browser(service, {rate: 48000});
  await ready(page);
  page.click("voice-button");
  await settle(() => pressed(page) === "true", "recording at 48 kHz");
  page.speak(2);
  page.click("voice-button");
  await settle(() => service.recordings.length === 1, "resampled upload");
  assert.equal(service.recordings[0].samples, 32000, "2 seconds become 32000 samples at 16 kHz");
  assert(service.recordings[0].peak > 12000);

  const long = browser(service, {rate: 16000});
  await ready(long);
  long.click("voice-button");
  await settle(() => pressed(long) === "true", "long recording");
  long.speak(125);
  await settle(() => service.recordings.length === 2, "automatic stop at the limit");
  assert(service.recordings[1].samples <= 16000 * 120, "At most two minutes are sent");
  assert.equal(pressed(long), "false");
}

async function unavailableStatesExplainThemselvesWithoutRecording() {
  // A backend that predates the feature: no button at all.
  const old = browser(new VoiceService("absent"));
  await ready(old);
  assert.equal(old.elements.get("voice-button").hidden, true);

  // Recognizer not set up on Windows: the tap explains where to configure it.
  const unconfigured = new VoiceService(false);
  const page = browser(unconfigured);
  await ready(page);
  assert.equal(page.elements.get("voice-button").hidden, false);
  page.click("voice-button");
  await flush();
  assert.match(page.elements.get("notice").textContent, /设置 → 语音输入/);
  assert.equal(page.audio.requests, 0);

  const denied = browser(new VoiceService(), {microphone: "denied"});
  await ready(denied);
  denied.click("voice-button");
  await settle(() => /未允许使用麦克风/.test(denied.elements.get("notice").textContent), "permission message");
  assert.equal(pressed(denied), "false");
  assert.equal(denied.elements.get("voice-button").disabled, false);

  const unsupported = browser(new VoiceService(), {microphone: "unsupported"});
  await ready(unsupported);
  unsupported.click("voice-button");
  await flush();
  assert.match(unsupported.elements.get("notice").textContent, /不支持网页录音/);
}

async function failuresKeepTheDraftUntouched() {
  const service = new VoiceService();
  const page = browser(service);
  await ready(page);
  // Too short: nothing is uploaded.
  page.click("voice-button");
  await settle(() => pressed(page) === "true", "short recording");
  page.speak(0.1);
  page.click("voice-button");
  await settle(() => /录音太短/.test(page.elements.get("notice").textContent), "short notice");
  assert.equal(service.recordings.length, 0);
  assert.equal(page.audio.stoppedTracks, 1);

  // The recognizer heard nothing: the message is shown and the text stays as it was.
  service.status = 400;
  page.click("voice-button");
  await settle(() => pressed(page) === "true", "silent recording");
  page.speak(1);
  page.click("voice-button");
  await settle(() => /没有识别到语音内容/.test(page.elements.get("notice").textContent), "recognizer message");
  assert.equal(page.elements.get("source").value, "检查项目");
  assert.equal(page.draft().source, "检查项目");
  assert.equal(page.elements.get("voice-button").disabled, false);

  // Leaving the page finishes the recording instead of holding the microphone.
  service.status = 200;
  page.click("voice-button");
  await settle(() => pressed(page) === "true", "recording before hiding");
  page.speak(1);
  page.hide();
  await settle(() => service.recordings.length === 2, "recording finished when hidden");
  assert.equal(page.audio.stoppedTracks, 3);
}

async function windowsCockpitIsOfferedOnlyWhenAHostIsConfigured() {
  const plain = browser(new VoiceService());
  await ready(plain);
  assert.equal(plain.elements.get("windows-desktop-button").hidden, true, "No Windows host, no button");
  const service = new VoiceService();
  service.windowsHost = true;
  const page = browser(service);
  await ready(page);
  assert.equal(page.elements.get("windows-desktop-button").hidden, false);
  page.click("windows-desktop-button");
  page.click("desktop-open-button");
  assert.deepEqual(page.audio.opened.map(args => args[0]), ["/desktop?target=windows", "/desktop"]);
}

(async () => {
  await windowsCockpitIsOfferedOnlyWhenAHostIsConfigured();
  await spokenTextIsAppendedToTheChineseInstruction();
  await otherSampleRatesAreResampledAndLongSpeechStopsItself();
  await unavailableStatesExplainThemselvesWithoutRecording();
  await failuresKeepTheDraftUntouched();
  console.log("Mobile voice UI passed: 16 kHz mono WAV upload, resampling, two-minute stop, appended text saved with the draft, microphone release, clear unavailable states, untouched draft on failure, and no automatic translation or delivery");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
