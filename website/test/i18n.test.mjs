/*
 * i18n module tests (Task 17.2, extended for Task 17.3 / R124) for the
 * generated website/dist/website-assets/i18n.js.
 *
 * Node.js built-in test runner and vm module only - no new frameworks and no
 * dependencies. Run:
 *     node --test website/test/i18n.test.mjs
 *
 * Covers: locale application from the theme bridge, complete-catalog
 * validation with fallback to English (R124), html lang synchronization with
 * the actually displayed language, the race guard against late fetch
 * responses, in-memory language preview and the hard rule that nothing is
 * written to storage.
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
    i18nJs = readFileSync(join(workdir, "website-assets", "i18n.js"), "utf8");
    catalogs = {};
    for (const locale of ["de", "en", "fr"]) {
        catalogs[locale] = JSON.parse(
            readFileSync(join(REPO_ROOT, "website", "src", "i18n", `${locale}.json`), "utf8")
        );
    }
});

process.on("exit", () => {
    if (workdir) {
        try { rmSync(workdir, { recursive: true, force: true }); } catch { /* ignore */ }
    }
});

function makeText(key) {
    /* Model real DOM semantics: the data-i18n attribute exists only when the
     * node carries one, so querySelectorAll("[data-i18n]") excludes the other
     * nodes (a placeholder-only node must not leak into requiredKeys). */
    const attrs = {};
    if (key !== null) {
        attrs["data-i18n"] = key;
    }
    return {
        _key: key,
        textContent: "",
        _attrs: attrs,
        getAttribute(name) {
            return name === "data-i18n" ? attrs["data-i18n"] || null : this._attrs[name] || null;
        },
        setAttribute(name, value) { this._attrs[name] = String(value); },
    };
}

function localeFromUrl(url) {
    if (url.endsWith("de.json")) { return "de"; }
    if (url.endsWith("en.json")) { return "en"; }
    if (url.endsWith("fr.json")) { return "fr"; }
    return "de";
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
            title: "shipped title",
            body: {
                getAttribute(name) {
                    return name === "data-page" ? (opts.page || null) : null;
                },
            },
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
                  const locale = localeFromUrl(url);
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
    const input = makeText(null);
    input._attrs["data-i18n-placeholder"] = "demo.input.placeholder";
    const env = makeEnv({ nodes: [node, input], locale: "de" });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.de["demo.title"]);
    assert.equal(input._attrs["placeholder"], catalogs.de["demo.input.placeholder"]);
    assert.equal(env.langHolder["lang"], "de");
    assert.deepEqual(env.writes, []);
});

test("page title follows the applied catalog language", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], locale: "fr", page: "start" });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.fr["demo.title"]);
    assert.equal(env.sandbox.document.title, catalogs.fr["page.start.title"]);
    assert.equal(env.langHolder["lang"], "fr");
});

test("french is fully supported with its own complete catalog", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], locale: "fr" });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.fr["demo.title"]);
    assert.equal(env.langHolder["lang"], "fr");
});

test("missing theme bridge falls back to English", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], theme: null });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en");
});

test("nested theme bridge state shape is read correctly", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({
        nodes: [node],
        theme: {
            state: () => ({
                resolved: { locale: "fr", sources: { locale: "stored" } },
                effective: { locale: "fr" },
                preview: { skin: null, mode: null },
            }),
        },
    });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.fr["demo.title"]);
    assert.equal(env.langHolder["lang"], "fr");
});

test("incomplete requested catalog falls back to a complete language (R124)", async () => {
    const node = makeText("demo.title");
    const partial = { ...catalogs.de };
    delete partial["demo.title"];
    const env = makeEnv({
        nodes: [node],
        locale: "de",
        fetch: (url) => {
            if (url.endsWith("de.json")) {
                return Promise.resolve({ ok: true, json: () => Promise.resolve(partial) });
            }
            const locale = localeFromUrl(url);
            return Promise.resolve({ ok: true, json: () => Promise.resolve(catalogs[locale]) });
        },
    });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en", "html lang matches the shown language");
});

test("if no catalog loads the shipped DOM and its language stay (R124)", async () => {
    const node = makeText("demo.title");
    node.textContent = "gesendeter Text";
    const env = makeEnv({
        nodes: [node],
        locale: "fr",
        fetch: (url) => {
            if (url.endsWith("en.json")) {
                return Promise.resolve({ ok: true, json: () => Promise.reject(new Error("invalid json")) });
            }
            return Promise.resolve({ ok: false, status: 500 });
        },
    });
    env.run();
    await flush();
    assert.equal(node.textContent, "gesendeter Text");
    assert.equal(env.langHolder["lang"], "de", "shipped DOM language is the initial state");
    assert.equal(env.api().state().applied, "de");
});

test("late fetch responses cannot override a newer language choice", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({
        nodes: [node],
        locale: "de",
        fetch: (url) => {
            const locale = localeFromUrl(url);
            const delay = locale === "fr" ? 40 : 0;
            return new Promise((resolve) => setTimeout(() => resolve({
                ok: true,
                json: () => Promise.resolve(catalogs[locale]),
            }), delay));
        },
    });
    env.run();
    await flush();
    assert.equal(node.textContent, catalogs.de["demo.title"]);
    env.api().preview("fr"); /* request 2: the fr response is delayed */
    await new Promise((resolve) => setTimeout(resolve, 5));
    env.api().preview("de"); /* request 3: de is cached and applies at once */
    await flush();
    await new Promise((resolve) => setTimeout(resolve, 80));
    await flush();
    assert.equal(node.textContent, catalogs.de["demo.title"]);
    assert.equal(env.langHolder["lang"], "de");
    assert.equal(env.api().state().applied, "de");
});

test("language preview is in-memory only and resets cleanly", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], locale: "de" });
    env.run();
    await flush();
    env.api().preview("en");
    await flush();
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en");
    assert.equal(env.api().state().preview, "en");
    env.api().resetPreview();
    await flush();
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
    await flush();
    assert.equal(node.textContent, catalogs.en["demo.title"]);
    assert.equal(env.langHolder["lang"], "en");
});

test("i18n never touches localStorage", async () => {
    const node = makeText("demo.title");
    const env = makeEnv({ nodes: [node], locale: "de" });
    env.run();
    await flush();
    env.api().preview("en");
    await flush();
    env.api().resetPreview();
    await flush();
    env.fireThemeChange();
    await flush();
    assert.deepEqual(env.writes, [], "no storage access of any kind");
});