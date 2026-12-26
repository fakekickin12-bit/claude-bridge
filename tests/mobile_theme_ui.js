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
  append() {}
  replaceChildren(...children) { this.children = children; }
  querySelectorAll() { return []; }
}

function browser(storage = new Map()) {
  const elements = new Map();
  for (const match of html.matchAll(/<([a-z][a-z0-9-]*)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) elements.set(match[3], new Element(match[3]));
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
    fetch: async () => { throw new Error("offline"); }
  };
  vm.createContext(context);
  vm.runInContext(script, context);
  return {elements, root, properties, bar, storage, saved: () => JSON.parse(storage.get(themeKey)),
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
assert.deepEqual(page.saved(), {mode: "dark", accent: "#286db7"});

// A custom theme colour: a light one gets dark button text, a dark one white.
page.set("theme-accent", "#ffd24a", "input");
assert.equal(page.properties.get("--blue"), "#ffd24a");
assert.equal(page.properties.get("--on-accent"), "#10202f");
assert.equal(page.root.dataset.accent, "custom");
page.set("theme-accent", "#6a4fc4");
assert.equal(page.properties.get("--on-accent"), "#ffffff");
assert.deepEqual(page.saved(), {mode: "dark", accent: "#6a4fc4"});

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
assert.deepEqual(reloaded.saved(), {mode: "light", accent: "#286db7"});

// Damaged or unsafe stored values fall back to the default instead of reaching the page style.
for (const stored of ["not json", JSON.stringify({mode: "neon", accent: "red; background:url(x)"}), JSON.stringify([1, 2])]) {
  const safe = browser(new Map([[themeKey, stored]]));
  assert.equal(safe.root.dataset.theme, undefined);
  assert.equal(safe.properties.size, 0);
}

// The style sheet keeps white as the default surface and defines the dark theme and readable button text.
assert.match(css, /--white: #fff;/);
assert.match(css, /:root\[data-theme="dark"\] \{[^}]*--white: #18222f;/);
assert.match(css, /button\.primary \{ color: var\(--on-accent\);/);
assert.ok(html.includes('id="theme-mode"') && html.includes('id="theme-accent"') && html.includes('id="theme-reset"'));
console.log("Mobile theme UI passed: white default, dark mode, custom theme colour with readable button text, remembered per browser, reset, and safe handling of damaged settings");
