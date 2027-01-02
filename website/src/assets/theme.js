/*
 * AI-Buddy website theme resolution (Task 17.1).
 *
 * Standalone vanilla JavaScript module. It adopts the HyoAI browser settings
 * (lc:skin, theme, lc:locale, lc:motion) and applies the HyoAI
 * attribute/class model on the HTML root element: data-skin, the .dark class,
 * lang and data-motion. HyoAI stays the single source of truth for the
 * settings model; this module never writes to localStorage except through
 * setMode(), which persists only the `theme` key (light/dark/system),
 * never touches
 * lc:config or API keys, never triggers seeding and never writes seed markers
 * (lc:buddy-version, lc:buddy-prompt, lc:buddy-tools, lc:buddy-settings).
 *
 * Placeholders __HYOAI_SKIN_IDS__, __HYOAI_LOCALE_IDS__ and __CONFIG_URL__
 * are injected by website/build.py from the HyoAI sources at build time.
 *
 * Review finding R113 (pre-paint): the synchronous apply() below runs while
 * the script is still parsing in <head>, so stored valid settings are in place
 * before the first paint. The optional config.json fetch is asynchronous and
 * never blocks rendering; it only fills gaps (missing/invalid stored values)
 * and never overwrites a valid stored setting, so returning visitors see no
 * light-to-dark or wrong-skin flash.
 */
(function () {
    "use strict";

    var SKIN_IDS = __HYOAI_SKIN_IDS__;
    var LOCALE_IDS = __HYOAI_LOCALE_IDS__;
    var CONFIG_URL = "__CONFIG_URL__";
    var MODES = ["system", "light", "dark"];

    /* AI-Buddy default schema per the Task 17.1 mandate. HyoAI's own
     * DEFAULT_SETTINGS.skin is "soft"; the website deliberately falls back to
     * "warm" when nothing else is known (documented in docs/design/website.md). */
    var FALLBACK_SKIN = "warm";
    var FALLBACK_MODE = "system";
    /* HyoAI's UNSUPPORTED_BROWSER_LOCALE (frontend/lib/stores/locale.ts). */
    var FALLBACK_LOCALE = "en";

    var previewSkin = null; /* test-page-only, in memory, never persisted */
    var previewMode = null;
    var volatileMode = null; /* setMode() fallback when storage is blocked */
    var volatileLocale = null; /* setLocale() fallback when storage is blocked */
    var configDefaults = null;
    var lastState = null;

    function storageGet(key) {
        try {
            return window.localStorage.getItem(key);
        } catch (err) {
            /* storage disabled or blocked: treat as missing */
            return null;
        }
    }

    function storageSet(key, value) {
        try {
            window.localStorage.setItem(key, value);
            return true;
        } catch (err) {
            /* storage disabled or blocked: apply in memory only */
            return false;
        }
    }

    function validSkin(value) {
        return typeof value === "string" && SKIN_IDS.indexOf(value) !== -1 ? value : null;
    }

    function validMode(value) {
        return value === "light" || value === "dark" || value === "system" ? value : null;
    }

    function validLocale(value) {
        return typeof value === "string" && LOCALE_IDS.indexOf(value) !== -1 ? value : null;
    }

    function prefersDark() {
        try {
            return window.matchMedia("(prefers-color-scheme: dark)").matches;
        } catch (err) {
            return false;
        }
    }

    function prefersReducedMotion() {
        try {
            return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        } catch (err) {
            return false;
        }
    }

    /*
     * Priority per dimension (mirrors the effective HyoAI order; see
     * docs/design/website.md section 3.5): stored value, then uiDefaults from
     * config.json, then a local fallback.
     */
    function resolve() {
        var rawSkin = storageGet("lc:skin");
        var rawMode = storageGet("theme");
        var rawLocale = storageGet("lc:locale");
        var rawMotion = storageGet("lc:motion");

        var sources = { skin: null, mode: null, locale: null, motion: null };

        var skin = validSkin(rawSkin);
        if (skin) {
            sources.skin = "stored";
        } else if (configDefaults) {
            skin = validSkin(configDefaults.skin);
            if (skin) { sources.skin = "config"; }
        }
        if (!skin) {
            skin = FALLBACK_SKIN;
            sources.skin = "fallback";
        }

        var mode = validMode(volatileMode) || validMode(rawMode);
        if (validMode(volatileMode)) {
            sources.mode = "volatile";
        } else if (mode) {
            sources.mode = "stored";
        } else if (configDefaults) {
            mode = validMode(configDefaults.theme);
            if (mode) { sources.mode = "config"; }
        }
        if (!mode) {
            mode = FALLBACK_MODE;
            sources.mode = "fallback";
        }

        var locale = validLocale(volatileLocale) || validLocale(rawLocale);
        if (validLocale(volatileLocale)) {
            sources.locale = "volatile";
        } else if (locale) {
            sources.locale = "stored";
        } else if (configDefaults) {
            locale = validLocale(configDefaults.lang);
            if (locale) { sources.locale = "config"; }
        }
        if (!locale) {
            var browserPrefix = "";
            try {
                browserPrefix = (window.navigator.language || "").slice(0, 2).toLowerCase();
            } catch (err) {
                browserPrefix = "";
            }
            locale = validLocale(browserPrefix);
            if (locale) {
                sources.locale = "navigator";
            } else {
                locale = FALLBACK_LOCALE;
                sources.locale = "fallback";
            }
        }

        var motionOff = rawMotion === "off" || prefersReducedMotion();
        if (rawMotion === "off") {
            sources.motion = "stored";
        } else if (motionOff) {
            sources.motion = "system";
        } else if (rawMotion === "on") {
            sources.motion = "stored";
        } else {
            sources.motion = "default";
        }

        return {
            skin: skin,
            mode: mode,
            locale: locale,
            motionOff: motionOff,
            sources: sources,
            stored: { skin: rawSkin, mode: rawMode, locale: rawLocale, motion: rawMotion }
        };
    }

    function apply() {
        var state = resolve();
        var effectiveSkin = previewSkin || state.skin;
        var effectiveMode = previewMode || state.mode;
        var dark = effectiveMode === "dark" || (effectiveMode === "system" && prefersDark());

        var root = document.documentElement;
        root.setAttribute("data-skin", effectiveSkin);
        if (dark) {
            root.classList.add("dark");
        } else {
            root.classList.remove("dark");
        }
        root.setAttribute("lang", state.locale);
        if (state.motionOff) {
            root.setAttribute("data-motion", "off");
        } else {
            root.removeAttribute("data-motion");
        }

        lastState = {
            resolved: state,
            effective: {
                skin: effectiveSkin,
                mode: effectiveMode,
                dark: dark,
                locale: state.locale,
                motionOff: state.motionOff
            },
            preview: { skin: previewSkin, mode: previewMode }
        };
        try {
            document.dispatchEvent(new CustomEvent("ab-theme-change", { detail: lastState }));
        } catch (err) {
            /* CustomEvent unavailable: the state API still works */
        }
        return lastState;
    }

    /*
     * Optional config.json fetch (R113): asynchronous, non-blocking, gap-filling
     * only. A valid stored setting is never overwritten, so the synchronous
     * pre-paint apply() above stays authoritative for returning visitors.
     */
    function loadConfigDefaults() {
        if (typeof window.fetch !== "function") {
            return;
        }
        window.fetch(CONFIG_URL, { cache: "no-store" }).then(function (response) {
            if (!response || !response.ok) {
                return null;
            }
            return response.json();
        }).then(function (config) {
            var ui = config && config.uiDefaults;
            if (ui && typeof ui === "object") {
                configDefaults = { skin: ui.skin, theme: ui.theme, lang: ui.lang };
            }
            apply();
        }).catch(function () {
            /* config unreachable: keep the local fallbacks already applied */
        });
    }

    /* Cross-tab synchronization (R122): re-resolve only when a relevant
     * HyoAI setting changed, or when the whole storage was cleared
     * (event.key === null). Changes in sessionStorage or irrelevant
     * localStorage keys are ignored. */
    var RELEVANT_STORAGE_KEYS = ["lc:skin", "theme", "lc:locale", "lc:motion"];
    try {
        window.addEventListener("storage", function (event) {
            if (event && event.key !== null) {
                if (RELEVANT_STORAGE_KEYS.indexOf(event.key) === -1) {
                    return;
                }
            }
            if (event && event.storageArea &&
                    event.storageArea !== window.localStorage) {
                return;
            }
            apply();
        });
    } catch (err) { /* ignore */ }

    /* System theme and reduced-motion changes apply immediately. */
    try {
        var onMediaChange = function () { apply(); };
        var queries = ["(prefers-color-scheme: dark)", "(prefers-reduced-motion: reduce)"];
        for (var i = 0; i < queries.length; i++) {
            var mql = window.matchMedia(queries[i]);
            if (mql.addEventListener) {
                mql.addEventListener("change", onMediaChange);
            } else if (mql.addListener) {
                mql.addListener(onMediaChange);
            }
        }
    } catch (err) { /* ignore */ }

    /* Synchronous pre-paint apply (R113), then the non-blocking config pass. */
    apply();
    loadConfigDefaults();

    window.__aiBuddyTheme = {
        SKIN_IDS: SKIN_IDS,
        LOCALE_IDS: LOCALE_IDS,
        MODES: MODES,
        FALLBACK_SKIN: FALLBACK_SKIN,
        FALLBACK_MODE: FALLBACK_MODE,
        FALLBACK_LOCALE: FALLBACK_LOCALE,
        state: function () { return lastState; },
        apply: function () { return apply(); },
        /*
         * LP-04b theme switcher: persist only a valid mode in the `theme`
         * key and apply it immediately. Invalid values are ignored; storage
         * errors fall back to an in-memory apply.
         */
        setMode: function (mode) {
            if (!validMode(mode)) {
                return lastState;
            }
            if (!storageSet("theme", mode)) {
                volatileMode = mode; /* keep the choice in memory */
            }
            return apply();
        },
        /*
         * LP-04e language switcher: persist only a valid locale in the
         * `lc:locale` key and apply it immediately (fires ab-theme-change,
         * which the i18n module turns into an immediate re-render).
         * Invalid values are ignored; storage errors fall back to an
         * in-memory apply.
         */
        setLocale: function (locale) {
            if (!validLocale(locale)) {
                return lastState;
            }
            if (!storageSet("lc:locale", locale)) {
                volatileLocale = locale; /* keep the choice in memory */
            }
            return apply();
        },
        /*
         * Test-page-only preview override. In memory, never persisted; passing
         * null for a dimension clears that axis of the override.
         */
        preview: function (patch) {
            patch = patch || {};
            if ("skin" in patch) { previewSkin = validSkin(patch.skin); }
            if ("mode" in patch) { previewMode = validMode(patch.mode); }
            return apply();
        },
        resetPreview: function () {
            previewSkin = null;
            previewMode = null;
            return apply();
        }
    };
})();