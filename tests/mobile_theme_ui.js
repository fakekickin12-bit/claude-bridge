"use strict";

// Fake page and storage only: the phone page's light, dark and custom theme switch.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = path.join(__dirname, "..", "mobile_web");
const script = fs.readFileSync(path.join(web, "app.js"), "utf8");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
const css = fs.readFileSync(path.join(web, "app.css"), "utf8");
const themeKey = "claude-bridge.theme.v1";

class Element {
  constructor(id = "") {
    Object.assign(this, {id, value: "", textContent: "", hidden: false, disabled: false, checked: true, dataset: {}, children: [], options: [], files: []});
    this.attributes = new Map();
    this.listeners = new Map();
    this.parentElement = {scrollHeight: 0, scrollTop: 0, clientHeight: 0};
    this.classList = {add() {}, remove() {}, toggle() {}};
  }
  addEventListener(type, callback) { (this.listeners.get(type) || this.listeners.set(type, []).get(type)).push(callback); }
  dispatch(type) { for (const callback of this.listeners.get(type) || []) callback({preventDefault() {}}); }
  setAttribute(name, value) { this.attributes.set(name, value); }
  getAttribute(name) { return this.attributes.get(name); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  querySelector() { return this.path || null; }
  querySelectorAll() { return []; }
}

const synthetic = {id: "ocean", name: "海洋", mode: "dark", background: true, revision: "abc123",
  variables: {"--canvas": "#0A1117", "--blue": "#2299CC", "--white": "#111B22", "--evil": "#000000", "--ink": "url(x)"},
  icons: {send: "M2 2h20v20H2Z", mic: "M1 1h22", bell: "<script>"}, chime: [[440, 0.1], [660, 0.2], [9, 9]]};

function browser(storage = new Map(), themes = null) {
  const elements = new Map();
  for (const match of html.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) elements.set(match[3], new Element(match[3]));
  for (const match of html.matchAll(/<symbol id="([^"]+)"[^>]*><path d="([^"]+)"/g)) {
    const path = new Element();
    path.setAttribute("d", match[2]);
    elements.get(match[1]).path = path;
  }
  const requests = [];
  const properties = new Map();
  const root = {dataset: {}, style: {setProperty: (name, value) => properties.set(name, value), removeProperty: name => properties.delete(name)}};
  const bar = new Element("theme-color");
  const document = {
    hidden: false, title: "Claude Bridge", documentElement: root, getElementById: id => elements.get(id) || null,
    querySelector: selector => selector === 'meta[name="theme-color"]' ? bar : new Element(),
    querySelectorAll: () => [], addEventListener() {},
    createElement: () => new Element(), createElementNS: () => new Element(), createTextNode: text => text
  };
  const context = {
    console, Headers, FormData, Blob, URLSearchParams, AbortController, Intl, Date, crypto: crypto.webcrypto, setTimeout, clearTimeout,
    setInterval: () => 0, clearInterval() {}, document,
    localStorage: {getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value)},
    window: {location: {hash: "", pathname: "/", search: ""}, history: {replaceState() {}}, addEventListener() {}},
    fetch: async url => {
      requests.push(String(url));
      if (themes === null) throw new Error("offline");
      const body = String(url).startsWith("/api/themes") ? {themes}
        : {csrf: "synthetic", profiles: [], capabilities: {theme_packs: true}, worker: {online: true, busy: false}, target: {}, reply: {}};
      return {ok: true, status: 200, headers: new Headers({"content-type": "application/json"}), json: async () => body, text: async () => JSON.stringify(body)};
    }
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  const icon = id => elements.get(id).path.getAttribute("d");
  return {elements, root, properties, bar, storage, requests, icon, saved: () => JSON.parse(storage.get(themeKey)),
    set(id, value, type = "change") { elements.get(id).value = value; elements.get(id).dispatch(type); },
    click: id => elements.get(id).dispatch("click")};
}

// Default: the white light theme, nothing overridden and nothing stored.
let page = browser();
assert.equal(page.root.dataset.theme, undefined);
assert.equal(page.properties.size, 0);
assert.equal(page.elements.get("theme-mode").value, "light");
assert.equal(page.elements.get("theme-accent").value, "#286db7");
assert.equal(page.storage.has(themeKey), false);

// Dark mode is one choice, applied at once and remembered by this browser.
page.set("theme-mode", "dark");
assert.equal(page.root.dataset.theme, "dark");
assert.equal(page.bar.attributes.get("content"), "#0f1722");
assert.deepEqual(page.saved(), {mode: "dark", accent: "#286db7", pack: "", glass: ""});

// A custom theme colour: a light one gets dark button text, a dark one white.
page.set("theme-accent", "#ffd24a", "input");
assert.equal(page.properties.get("--blue"), "#ffd24a");
assert.equal(page.properties.get("--on-accent"), "#10202f");
assert.equal(page.root.dataset.accent, "custom");
page.set("theme-accent", "#6a4fc4");
assert.equal(page.properties.get("--on-accent"), "#ffffff");
assert.deepEqual(page.saved(), {mode: "dark", accent: "#6a4fc4", pack: "", glass: ""});

// The choice comes back after a reload.
const reloaded = browser(page.storage);
assert.equal(reloaded.root.dataset.theme, "dark");
assert.equal(reloaded.properties.get("--blue"), "#6a4fc4");
assert.equal(reloaded.elements.get("theme-mode").value, "dark");
assert.equal(reloaded.elements.get("theme-accent").value, "#6a4fc4");

// Reset returns to the white default.
reloaded.click("theme-reset");
assert.equal(reloaded.root.dataset.theme, undefined);
assert.equal(reloaded.root.dataset.accent, undefined);
assert.equal(reloaded.properties.size, 0);
assert.equal(reloaded.bar.attributes.get("content"), "#edf3f8");
assert.deepEqual(reloaded.saved(), {mode: "light", accent: "#286db7", pack: "", glass: ""});

// Damaged or unsafe stored values fall back to the default instead of reaching the page style.
for (const stored of ["not json", JSON.stringify({mode: "neon", accent: "red; background:url(x)"}), JSON.stringify([1, 2])]) {
  const safe = browser(new Map([[themeKey, stored]]));
  assert.equal(safe.root.dataset.theme, undefined);
  assert.equal(safe.properties.size, 0);
}

// Theme packs come from the PC as content: listed after sign-in, applied as colours, redrawn icons and a background.
(async () => {
  const settle = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(resolve => setTimeout(resolve, 0)); };
  const packed = browser(new Map(), [synthetic, {id: "../bad", name: "x"}, "nonsense"]);
  await settle();
  assert.ok(packed.requests.includes("/api/themes"), "Asked once the PC said it has theme packs");
  const offered = packed.elements.get("theme-mode").children.map(option => [option.value, option.textContent]);
  assert.deepEqual(offered, [["pack:ocean", "主题：海洋"]], "Only well-formed packs are offered");
  const plainSend = packed.icon("i-send"), plainMic = packed.icon("mic-icon"), plainBell = packed.icon("i-bell");
  packed.set("theme-mode", "pack:ocean");
  assert.equal(packed.root.dataset.theme, "dark");
  assert.equal(packed.properties.get("--canvas"), "#0A1117");
  assert.equal(packed.properties.get("--blue"), "#2299CC");
  assert.equal(packed.properties.has("--evil"), false, "Unknown variables never reach the page style");
  assert.equal(packed.properties.has("--ink"), false, "Only plain colours are accepted");
  assert.equal(packed.root.dataset.backdrop, "1");
  assert.equal(packed.properties.get("--backdrop"), 'url("/api/themes/ocean/background?v=abc123")');
  assert.equal(packed.icon("i-send"), "M2 2h20v20H2Z");
  assert.equal(packed.icon("mic-icon"), "M1 1h22");
  assert.equal(packed.icon("i-bell"), plainBell, "Unsafe icon data is ignored");
  assert.equal(packed.elements.get("theme-accent").disabled, true, "The pack decides the colour");
  assert.equal(packed.bar.attributes.get("content"), "#0A1117");
  assert.equal(packed.saved().pack, "ocean");

  // The pack is remembered and applied at once on the next visit, before the PC answers.
  const again = browser(packed.storage);
  assert.equal(again.root.dataset.theme, "dark");
  assert.equal(again.properties.get("--blue"), "#2299CC");
  assert.equal(again.icon("i-send"), "M2 2h20v20H2Z");

  const remembered = new Map(packed.storage);

  // Back to a basic look: everything the pack changed is undone.
  packed.set("theme-mode", "light");
  assert.equal(packed.root.dataset.theme, undefined);
  assert.equal(packed.root.dataset.backdrop, undefined);
  assert.equal(packed.properties.size, 0);
  assert.equal(packed.icon("i-send"), plainSend);
  assert.equal(packed.icon("mic-icon"), plainMic);
  assert.equal(packed.elements.get("theme-accent").disabled, false);
  assert.equal(packed.saved().pack, "");

  // A glass-style pack: frosted panels, and the colour box chooses the colour inside the glass.
  const glassPack = {id: "liquid-glass", name: "液态玻璃", mode: "light", background: true, revision: "1", style: "glass",
    glass: {tint: "#FFFFFF", second: "#22A391", opacity: 22, glow: ["#F7B9CC", "#B7A6F6", "#8FE1D8"]}, variables: {"--canvas": "#EFE9F3", "--blue": "#6C5CE7", "--ink": "#231F3A", "--white": "#F8F5FA"}};
  const glassy = browser(new Map(), [glassPack]);
  await settle();
  glassy.set("theme-mode", "pack:liquid-glass");
  const box = glassy.elements.get("theme-accent");
  assert.equal(glassy.root.dataset.style, "glass");
  assert.equal(glassy.properties.get("--glass"), "#ffffff");
  assert.equal(glassy.properties.get("--glass-strength"), "22%");
  assert.equal(glassy.properties.get("--second"), "#22a391");
  assert.equal(glassy.properties.get("--on-second"), "#ffffff");
  assert.deepEqual(["--glow-1", "--glow-2", "--glow-3"].map(name => glassy.properties.get(name)), ["#f7b9cc", "#b7a6f6", "#8fe1d8"]);
  assert.equal(glassy.properties.get("--ink"), "#231F3A");
  assert.equal(box.disabled, false, "The colour box stays usable for the glass colour");
  assert.equal(box.value, "#ffffff");
  assert.equal(box.attributes.get("aria-label"), "玻璃颜色");
  glassy.set("theme-accent", "#ff9ec4", "input");
  assert.equal(glassy.properties.get("--glass"), "#ff9ec4");
  assert.equal(glassy.root.dataset.theme, undefined, "A light glass colour keeps the light theme");
  assert.equal(glassy.properties.get("--ink"), "#231F3A");
  assert.deepEqual(glassy.saved(), {mode: "light", accent: "#286db7", pack: "liquid-glass", glass: "#ff9ec4"});
  // A dark colour in the glass switches text and controls to the dark side instead of leaving dark text on dark glass.
  glassy.set("theme-accent", "#14224a");
  assert.equal(glassy.properties.get("--glass"), "#14224a");
  assert.equal(glassy.root.dataset.theme, "dark");
  assert.equal(glassy.properties.has("--ink"), false, "The light theme's text colour is not forced onto dark glass");
  assert.equal(glassy.properties.get("--blue"), "#6C5CE7");
  assert.ok(glassy.properties.get("--glass-back").includes("var(--canvas)"));
  const glassAgain = browser(glassy.storage);
  assert.equal(glassAgain.properties.get("--glass"), "#14224a", "The glass colour is remembered");
  glassy.click("theme-reset");
  assert.equal(glassy.root.dataset.style, undefined);
  assert.equal(glassy.properties.size, 0);
  assert.equal(box.attributes.get("aria-label"), "主题色");
  assert.match(css, /:root\[data-style="glass"\] \.connection-strip[^{]*\{[^}]*backdrop-filter: blur/);
  assert.match(css, /:root\[data-style="glass"\] button\.primary, :root\[data-style="glass"\] \.toggle-button\[aria-pressed="true"\] \{[^}]*color-mix\(in srgb, var\(--blue\) 46%, transparent\)/);
  assert.match(css, /:root\[data-style="glass"\] button\.primary::before[^{]*\{[^}]*linear-gradient/);
  assert.match(css, /:root\[data-style="glass"\] #send-button \{[^}]*var\(--second\)/);
  assert.match(css, /:root\[data-style="glass"\] \.reply-body \{[^}]*var\(--glow-1\)/);

  // A pack that was removed on the PC falls back to the basic look.
  const removed = browser(remembered, []);
  assert.equal(removed.root.dataset.theme, "dark", "Shown from the remembered copy first");
  await settle();
  assert.equal(removed.root.dataset.backdrop, undefined);
  assert.equal(removed.properties.size, 0);
  assert.equal(removed.saved().pack, "");
  console.log("Mobile theme packs passed: listed from the PC, colours, icons and background applied and undone, remembered, removed packs dropped, unsafe values ignored, glass style with its own glass colour");
})().catch(error => { console.error(error); process.exit(1); });

// The style sheet keeps white as the default surface and defines the dark theme and readable button text.
assert.match(css, /--white: #fff;/);
assert.match(css, /:root\[data-theme="dark"\] \{[^}]*--white: #18222f;/);
assert.match(css, /button\.primary \{ color: var\(--on-accent\);/);
assert.ok(html.includes('id="theme-mode"') && html.includes('id="theme-accent"') && html.includes('id="theme-reset"'));
console.log("Mobile theme UI passed: white default, dark mode, custom theme colour with readable button text, remembered per browser, reset, and safe handling of damaged settings");
