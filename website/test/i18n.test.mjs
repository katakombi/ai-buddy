/*
 * i18n module tests (Task 17.2) for the generated website/dist/assets/i18n.js.
 *
 * Node.js built-in test runner and vm module only - no new frameworks and no
 * dependencies. Run:
 *     node --test website/test/
 *
 * Covers: locale application from the theme bridge, the consistent English
 * fallback for locales without a website catalog, html lang synchronization,
 * in-memory language preview, unreachable catalogs and the hard rule that
 * nothing is written to storage.
 */

import { test, before } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
let i18nJs = null;
let catalogs = null;
let workdir = null;

before(() => {
    workdir = mkdtempSync(join(tmpdir(), "ab-i18n-"));
    execFileSync("python3", [join(REPO_ROOT, "website", "build.py"), "--out", workdir], {
        stdio: "pipe",
    });
    i18nJs = readFileSync(join(workdir, "assets", "i18n.js"), "utf8");
    catalogs = {
        de: JSON.parse(readFileSync(join(REPO_ROOT, "website", "src", "i18n", "de.json"), "utf8")),
        en: JSON.parse(readFileSync(join(REPO_ROOT, "website", "src", "i18n", "en.json"), "utf8")),
    };
});

process.on("exit", () => {
    if (workdir) {
        try { rmSync(workdir, { recursive: true, force: true }); } catch { /* ignore */ }
    }
});

function makeText(key) {
    return {
        _key: key,
        textContent: "",
        _attrs: {},
        getAttribute(name) {
            return name === "data-i18n" ? this._key : this._attrs[name] || null;
        },
        setAttribute(name, value) { this._attrs[name] = String(value); },
    };
}

function makeEnv(opts = {}) {
    const nodes = opts.nodes || [];
    const langHolder = {};
    const docListeners = {};
    const writes = [];
    const localStorageMock = {
        getItem() { writes.push("getItem"); throw new Error("i18n must not touch storage"); },
        setItem() { writes.push("setItem"); throw new Error("i18n must not write"); },
        removeItem() { writes.push("removeItem"); throw new Error("i18n must not write"); },
    };
    const documentElement = {
        setAttribute(name, value) { langHolder[name] = String(value); },
        set lang(value) { langHolder["lang"] = String(value); },
        get lang() { return langHolder["lang"]; },
    };
    const sandbox = {
        console,
        document: {
            documentElement,
            readyState: "complete",
            addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
            querySelectorAll(selector) {
                if (selector === "[data-i18n]") {
                    return nodes.filter((n) => n.getAttribute("data-i18n"));
                }
                if (selector === "[data-i18n-placeholder]") {
                    return nodes.filter((n) => n._attrs["data-i18n-placeholder"]);
                }
                return [];
            },
        },
        fetch: opts.fetch === undefined
            ? (url) => {
                  const locale = url.endsWith("de.json") ? "de" : "en";
                  return Promise.resolve({ ok: true, json: () => Promise.resolve(catalogs[locale]) });
              }
            : opts.fetch,
        addEventListener() {},
        localStorage: localStorageMock,
        __aiBuddyTheme: opts.theme === undefined
            ? { state: () => ({ locale: opts.locale || "de" }) }
            : opts.theme,
    };
    sandbox.window = sandbox;
    vm.createContext(sandbox);
    return {
        sandbox, writes, langHolder,
        run() { vm.runInContext(i18nJs, sandbox); },
        fireThemeChange() {
            (docListeners["ab-theme-change"] || []).forEach((fn) => fn({ type: "ab-theme-change" }));
        },
        api() { return sandbox.__aiBuddyI18n; },
    };
}

function flush() {
    return new Promise((resolve) => setTimeout(resolve, 0));
}

test("resolved locale applies catalog texts and html lang", async () => {
    const node = makeText("demo.title");
    const input = makeText("unused");
    input._attrs["data-i18n-placeholder"] = "demo.input.placeholder";
    const env = makeEnv({ nodes: [node, input], locale: "de" });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.de["demo.title"]);
    assert.equal(input._attrs["placeholder"], catalogs.de["demo.input.placeholder"]);
    assert.equal(env.langHolder["lang"], "de");
    assert.deepEqual(env.writes, []);
});

test("locales without a website catalog fall back to English consistently", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], locale: "fr" });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en", "html lang matches the shown language");
});

test("missing theme bridge falls back to English", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], theme: null });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en");
});

test("unreachable catalogs keep the shipped DOM text", async () => {
    const node = makeText("demo.title");
    node.textContent = "gesendeter Text";
    const env = makeEnv({
        nodes: [node],
        locale: "de",
        fetch: () => Promise.reject(new Error("network down")),
    });
    env.run();
    await flush();
    assert.equal(node.textContent, "gesendeter Text");
    assert.equal(env.langHolder["lang"], undefined);
});

test("language preview is in-memory only and resets cleanly", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], locale: "de" });
    env.run();
    await flush();
    env.api().preview("en");
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en");
    assert.equal(env.api().state().preview, "en");
    env.api().resetPreview();
    assert.equal(node.textContent, catalogs.de["demo.title"]);
    assert.equal(env.langHolder["lang"], "de");
    assert.equal(env.api().state().preview, null);
});

test("theme change events re-apply the resolved locale", async () => {
    const node = makeText("demo.title");
    let locale = "de";
    const env = makeEnv({
        nodes: [node],
        theme: { state: () => ({ locale }) },
    });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.de["demo.title"]);
    locale = "en";
    env.fireThemeChange();
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en");
});

test("i18n never touches localStorage", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], locale: "de" });
    env.run();
    await flush();
    env.api().preview("en");
    env.api().resetPreview();
    env.fireThemeChange();
    assert.deepEqual(env.writes, [], "no storage access of any kind");
});