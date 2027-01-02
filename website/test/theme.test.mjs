/*
 * Theme resolution tests (Task 17.1) for the generated website/dist/assets/theme.js.
 *
 * Uses the Node.js built-in test runner and vm module only - no new test
 * frameworks and no dependencies. Run:
 *     node --test website/test/
 *
 * Covers: valid/missing/invalid browser settings, storage access errors,
 * config fallback and unreachable config, system theme changes, cross-tab
 * synchronization, motion handling, preview overrides and the hard rule that
 * localStorage is written only by setMode() for the `theme` key; only the
 * four HyoAI keys are ever read.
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
let themeJs = null;
let workdir = null;

before(() => {
    workdir = mkdtempSync(join(tmpdir(), "ab-theme-"));
    execFileSync("python3", [join(REPO_ROOT, "website", "build.py"), "--out", workdir], {
        stdio: "pipe",
    });
    themeJs = readFileSync(join(workdir, "website-assets", "theme.js"), "utf8");
});

process.on("exit", () => {
    if (workdir) {
        try { rmSync(workdir, { recursive: true, force: true }); } catch { /* ignore */ }
    }
});

/*
 * Minimal browser mock. `stored` seeds localStorage; `opts.fetch` controls
 * the config request; media queries are scriptable via the returned helpers.
 */
function makeEnv(opts = {}) {
    const stored = { ...(opts.stored || {}) };
    const writes = [];
    const reads = [];
    const winListeners = {};
    const docListeners = {};
    const mqListeners = [];
    const attrs = {};
    const classes = new Set();
    const mediaState = {
        dark: opts.prefersDark === true,
        reduced: opts.reducedMotion === true,
    };

    const documentElement = {
        setAttribute(name, value) { attrs[name] = String(value); },
        removeAttribute(name) { delete attrs[name]; },
        classList: {
            add(name) { classes.add(name); },
            remove(name) { classes.delete(name); },
            contains(name) { return classes.has(name); },
        },
    };

    const localStorageMock = {
        getItem(key) {
            reads.push(key);
            if (opts.storageThrows) { throw new Error("storage disabled"); }
            return Object.prototype.hasOwnProperty.call(stored, key) ? stored[key] : null;
        },
        setItem(key, value) {
            writes.push(["setItem", key, value]);
            if (key !== "theme" && key !== "lc:locale") {
                throw new Error("theme.js must never write other keys to localStorage");
            }
            if (opts.storageThrows) { throw new Error("storage disabled"); }
            stored[key] = value;
        },
        removeItem(key) {
            writes.push(["removeItem", key]);
            throw new Error("theme.js must never write to localStorage");
        },
        clear() {
            writes.push(["clear"]);
            throw new Error("theme.js must never write to localStorage");
        },
    };

    const matchMedia = (query) => ({
        get matches() {
            if (query.includes("color-scheme: dark")) { return mediaState.dark; }
            if (query.includes("reduced-motion")) { return mediaState.reduced; }
            return false;
        },
        addEventListener(type, fn) { mqListeners.push(fn); },
        removeEventListener() { /* not needed */ },
    });

    const sandbox = {
        console,
        document: {
            documentElement,
            dispatchEvent(event) {
                (docListeners[event.type] || []).forEach((fn) => fn(event));
                return true;
            },
            addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
        },
        CustomEvent: class CustomEvent {
            constructor(type, init) { this.type = type; Object.assign(this, init || {}); }
        },
        navigator: { language: opts.language || "en-US" },
        fetch: opts.fetch || (() => Promise.reject(new Error("network down"))),
        matchMedia,
        addEventListener(type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
        localStorage: localStorageMock,
    };
    sandbox.window = sandbox;
    vm.createContext(sandbox);

    return {
        sandbox, writes, reads, attrs, classes, docListeners,
        run() { vm.runInContext(themeJs, sandbox); },
        api() { return sandbox.__aiBuddyTheme; },
        fireStorage(key, newValue) {
            if (newValue === null) { delete stored[key]; } else { stored[key] = newValue; }
            (winListeners.storage || []).forEach((fn) => fn({ key, newValue }));
        },
        fireRawStorage(event) {
            if (event.key === null) {
                Object.keys(stored).forEach((key) => { delete stored[key]; });
            } else {
                stored[event.key] = event.newValue;
            }
            (winListeners.storage || []).forEach((fn) => fn(event));
        },
        fireMqChange() { mqListeners.slice().forEach((fn) => fn({})); },
        setPrefersDark(value) { mediaState.dark = value; },
        setReduced(value) { mediaState.reduced = value; },
    };
}

function configFetch(uiDefaults) {
    return () => Promise.resolve({
        ok: true,
        json: () => Promise.resolve({ uiDefaults }),
    });
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

const ALLOWED_READS = new Set(["lc:skin", "theme", "lc:locale", "lc:motion"]);

function assertNoWriteAndNoForeignReads(env) {
    for (const write of env.writes) {
        assert.equal(write[0], "setItem", "only setItem of the theme key is allowed");
        assert.ok(["theme", "lc:locale"].includes(write[1]),
            "theme.js must only ever write the theme or lc:locale keys");
    }
    for (const key of env.reads) {
        assert.ok(ALLOWED_READS.has(key), `unexpected storage read: ${key}`);
    }
}

/* --- R113: synchronous pre-paint apply ------------------------------------ */

test("stored valid settings apply synchronously before the config fetch resolves", () => {
    const env = makeEnv({
        stored: { "lc:skin": "forest", theme: "dark", "lc:locale": "de", "lc:motion": "off" },
        fetch: () => new Promise(() => {}), /* never resolves */
    });
    env.run();
    assert.equal(env.attrs["data-skin"], "forest");
    assert.ok(env.classes.has("dark"));
    assert.equal(env.attrs["lang"], "de");
    assert.equal(env.attrs["data-motion"], "off");
    assert.equal(env.api().state().resolved.sources.skin, "stored");
    assertNoWriteAndNoForeignReads(env);
});

test("returning visitor sees no light-to-dark flash: dark stored, system default ignored", async () => {
    const env = makeEnv({
        stored: { theme: "dark" },
        prefersDark: false, /* system says light; stored dark must win immediately */
        fetch: configFetch({ theme: "light" }),
    });
    env.run();
    assert.ok(env.classes.has("dark"), "stored dark must apply before any async step");
    await tick();
    assert.ok(env.classes.has("dark"), "config must not overwrite a valid stored mode");
    assertNoWriteAndNoForeignReads(env);
});

/* --- validation and fallbacks --------------------------------------------- */

test("invalid stored skin falls back to warm, then config uiDefaults fills the gap", async () => {
    const env = makeEnv({
        stored: { "lc:skin": "neon" },
        fetch: configFetch({ skin: "soft", theme: "system", lang: "de" }),
    });
    env.run();
    assert.equal(env.attrs["data-skin"], "warm", "pre-paint fallback is warm (R113 mandate)");
    await tick();
    assert.equal(env.attrs["data-skin"], "soft", "config uiDefaults.skin fills the gap");
    assert.equal(env.api().state().resolved.sources.skin, "config");
    assertNoWriteAndNoForeignReads(env);
});

test("missing everything with unreachable config keeps local fallbacks", async () => {
    const env = makeEnv({
        stored: {},
        fetch: () => Promise.reject(new Error("404")),
        language: "fr-CH",
    });
    env.run();
    await tick();
    assert.equal(env.attrs["data-skin"], "warm");
    assert.equal(env.attrs["lang"], "fr", "navigator.language prefix is used");
    assert.ok(!env.classes.has("dark"), "system mode with light system preference");
    assert.equal(env.api().state().resolved.sources.locale, "navigator");
    assertNoWriteAndNoForeignReads(env);
});

test("unsupported browser language falls back to en", async () => {
    const env = makeEnv({ stored: {}, fetch: () => Promise.reject(new Error("down")), language: "xx-YY" });
    env.run();
    await tick();
    assert.equal(env.attrs["lang"], "en");
    assert.equal(env.api().state().resolved.sources.locale, "fallback");
    assertNoWriteAndNoForeignReads(env);
});

test("stored locale wins over config and navigator", async () => {
    const env = makeEnv({
        stored: { "lc:locale": "fr" },
        fetch: configFetch({ lang: "de" }),
        language: "en-US",
    });
    env.run();
    await tick();
    assert.equal(env.attrs["lang"], "fr");
    assertNoWriteAndNoForeignReads(env);
});

test("invalid stored mode falls back to system, config theme fills the gap", async () => {
    const env = makeEnv({
        stored: { theme: "neon" },
        prefersDark: true,
        fetch: configFetch({ theme: "light" }),
    });
    env.run();
    assert.ok(env.classes.has("dark"), "system + dark system preference => dark pre-paint");
    await tick();
    assert.ok(!env.classes.has("dark"), "config light mode applies after fetch");
    assertNoWriteAndNoForeignReads(env);
});

test("invalid config values are ignored", async () => {
    const env = makeEnv({
        stored: {},
        fetch: configFetch({ skin: "neon", theme: "purple", lang: "xx" }),
        language: "de-DE",
    });
    env.run();
    await tick();
    assert.equal(env.attrs["data-skin"], "warm");
    assert.equal(env.attrs["lang"], "de");
    assertNoWriteAndNoForeignReads(env);
});

/* --- storage errors -------------------------------------------------------- */

test("storage access errors degrade gracefully", () => {
    const env = makeEnv({ storageThrows: true, stored: {} });
    env.run();
    assert.equal(env.attrs["data-skin"], "warm");
    assert.equal(env.attrs["lang"], "en");
    assertNoWriteAndNoForeignReads(env);
});

/* --- system theme and motion ------------------------------------------------ */

test("system theme follows prefers-color-scheme and updates immediately", () => {
    const env = makeEnv({ stored: { theme: "system" }, prefersDark: false });
    env.run();
    assert.ok(!env.classes.has("dark"));
    env.setPrefersDark(true);
    env.fireMqChange();
    assert.ok(env.classes.has("dark"), "system change must apply without reload");
    env.setPrefersDark(false);
    env.fireMqChange();
    assert.ok(!env.classes.has("dark"));
    assertNoWriteAndNoForeignReads(env);
});

test("explicit light mode ignores the system preference", () => {
    const env = makeEnv({ stored: { theme: "light" }, prefersDark: true });
    env.run();
    assert.ok(!env.classes.has("dark"));
    env.setPrefersDark(false);
    env.fireMqChange();
    assert.ok(!env.classes.has("dark"));
    assertNoWriteAndNoForeignReads(env);
});

test("lc:motion off and prefers-reduced-motion both set data-motion", () => {
    const env = makeEnv({ stored: { "lc:motion": "off" } });
    env.run();
    assert.equal(env.attrs["data-motion"], "off");
    assertNoWriteAndNoForeignReads(env);

    const env2 = makeEnv({ stored: {}, reducedMotion: true });
    env2.run();
    assert.equal(env2.attrs["data-motion"], "off");
    assertNoWriteAndNoForeignReads(env2);

    const env3 = makeEnv({ stored: { "lc:motion": "on" } });
    env3.run();
    assert.equal(env3.attrs["data-motion"], undefined);
    assertNoWriteAndNoForeignReads(env3);
});

/* --- cross-tab synchronization ---------------------------------------------- */

test("storage events from other tabs re-apply the theme", () => {
    const env = makeEnv({ stored: { "lc:skin": "warm", theme: "light" } });
    env.run();
    assert.equal(env.attrs["data-skin"], "warm");
    env.fireStorage("lc:skin", "dim");
    assert.equal(env.attrs["data-skin"], "dim");
    env.fireStorage("theme", "dark");
    assert.ok(env.classes.has("dark"));
    env.fireStorage("lc:skin", null); /* cleared in another tab */
    assert.equal(env.attrs["data-skin"], "warm", "cleared value falls back");
    assertNoWriteAndNoForeignReads(env);
});

/* --- R122: storage events restricted to relevant keys ----------------------- */

test("storage events for irrelevant keys are ignored (R122)", () => {
    const env = makeEnv({ stored: { "lc:skin": "warm", theme: "light" } });
    env.run();
    assert.equal(env.attrs["data-skin"], "warm");
    env.fireRawStorage({ key: "lc:convs", newValue: "[1,2]" });
    env.fireRawStorage({ key: "lc:buddy-settings", newValue: "{}" });
    assert.equal(env.attrs["data-skin"], "warm", "irrelevant key must not re-apply");
    env.fireRawStorage({ key: "lc:skin", newValue: "dim" });
    assert.equal(env.attrs["data-skin"], "dim", "relevant key re-applies");
    assertNoWriteAndNoForeignReads(env);
});

test("storage clear (key null) re-applies the theme (R122)", () => {
    const env = makeEnv({ stored: { "lc:skin": "dim", theme: "dark" } });
    env.run();
    assert.equal(env.attrs["data-skin"], "dim");
    /* simulate localStorage.clear() in another tab */
    env.fireRawStorage({ key: null, newValue: null, storageArea: env.sandbox.localStorage });
    assert.equal(env.attrs["data-skin"], "warm", "cleared storage falls back to default");
    assert.ok(!env.classes.has("dark"), "cleared dark class falls back");
    assertNoWriteAndNoForeignReads(env);
});

test("sessionStorage-only changes are ignored (R122)", () => {
    const env = makeEnv({ stored: { "lc:skin": "warm", theme: "light" } });
    env.run();
    const foreignArea = { getItem: () => null };
    env.fireRawStorage({ key: "lc:skin", newValue: "dim", storageArea: foreignArea });
    assert.equal(env.attrs["data-skin"], "warm", "sessionStorage change must not re-apply");
    assertNoWriteAndNoForeignReads(env);
});

/* --- preview (test page only) ------------------------------------------------ */

test("preview overrides apply in memory and reset cleanly", () => {
    const env = makeEnv({ stored: { "lc:skin": "warm", theme: "light" } });
    env.run();
    const api = env.api();
    api.preview({ skin: "contrast", mode: "dark" });
    assert.equal(env.attrs["data-skin"], "contrast");
    assert.ok(env.classes.has("dark"));
    api.preview({ skin: null }); /* clear skin axis only */
    assert.equal(env.attrs["data-skin"], "warm");
    assert.ok(env.classes.has("dark"), "mode axis stays overridden");
    api.resetPreview();
    assert.equal(env.attrs["data-skin"], "warm");
    assert.ok(!env.classes.has("dark"));
    assert.equal(env.writes.length, 0, "preview must never persist");
    assertNoWriteAndNoForeignReads(env);
});

/* --- hygiene ------------------------------------------------------------------ */

test("module exposes the derived id lists and never touches seed keys", () => {
    const env = makeEnv({ stored: {} });
    env.run();
    const api = env.api();
    /* Array.from: the vm arrays come from a different realm (prototype check). */
    assert.deepEqual(Array.from(api.SKIN_IDS), ["flat", "soft", "contrast", "warm", "forest", "dim"]);
    assert.deepEqual(Array.from(api.LOCALE_IDS), ["fr", "en", "de"]);
    assert.deepEqual(Array.from(api.MODES), ["system", "light", "dark"]);
    assertNoWriteAndNoForeignReads(env);
});
/* --- LP-04b: setMode persists only the theme key --------------------------- */

test("setMode persists a valid mode and applies it immediately", () => {
    const env = makeEnv({ fetch: () => new Promise(() => {}) });
    env.run();
    const state = env.api().setMode("dark");
    assert.equal(state.effective.mode, "dark");
    assert.ok(env.classes.has("dark"));
    assert.deepEqual(env.writes, [["setItem", "theme", "dark"]]);
});

test("setMode rejects invalid values without writing", () => {
    const env = makeEnv({ fetch: () => new Promise(() => {}) });
    env.run();
    const before = env.api().state();
    const state = env.api().setMode("blue");
    assert.equal(state, before);
    assert.equal(env.writes.length, 0);
});

test("setMode tolerates storage errors and still applies", () => {
    const env = makeEnv({ storageThrows: true, fetch: () => new Promise(() => {}) });
    env.run();
    const state = env.api().setMode("light");
    assert.equal(state.effective.mode, "light");
    assert.equal(env.attrs["data-skin"], "warm");
});

/* --- LP-04e: setLocale persists only the lc:locale key ---------------------- */

test("setLocale persists a valid locale and applies it immediately", () => {
    const env = makeEnv({ fetch: () => new Promise(() => {}) });
    env.run();
    const state = env.api().setLocale("fr");
    assert.equal(state.resolved.locale, "fr");
    assert.equal(env.attrs.lang, "fr");
    assert.deepEqual(env.writes, [["setItem", "lc:locale", "fr"]]);
});

test("setLocale rejects invalid values without writing", () => {
    const env = makeEnv({ fetch: () => new Promise(() => {}) });
    env.run();
    const before = env.api().state();
    assert.equal(env.api().setLocale("es"), before);
    assert.equal(env.writes.length, 0);
});

test("setLocale tolerates storage errors and still applies", () => {
    const env = makeEnv({ storageThrows: true, fetch: () => new Promise(() => {}) });
    env.run();
    const state = env.api().setLocale("en");
    assert.equal(state.resolved.locale, "en");
    assert.equal(env.attrs.lang, "en");
});
