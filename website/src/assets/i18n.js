/*
 * AI-Buddy website i18n (Task 17.2, hardened in Task 17.3 / R124).
 *
 * Uses the locale resolved by the theme bridge (lc:locale -> uiDefaults.lang
 * -> navigator -> en). Before any catalog is applied it is validated against
 * every key the current DOM needs; a locale with a missing or incomplete
 * catalog falls back to English, and if no catalog can be applied the last
 * fully displayed language (including html lang) is kept — on the initial
 * load the shipped DOM (German) is the starting state. A request sequence
 * counter prevents late fetch responses from overriding a newer language
 * choice. The module never writes to storage and never triggers seeds; the
 * language preview override is in-memory only (test page).
 */
(function () {
    "use strict";

    var ASSET_BASE = "/website-assets/";
    var CATALOG_LOCALES = ["de", "en", "fr"];
    var FALLBACK_LOCALE = "en";
    var SHIPPED_LOCALE = "de"; /* language of the shipped DOM text */
    var catalogs = {};
    var previewLocale = null;
    var appliedLocale = SHIPPED_LOCALE;
    var requestSeq = 0;

    function resolveLocale() {
        if (previewLocale) {
            return previewLocale;
        }
        var theme = window.__aiBuddyTheme;
        var locale = null;
        if (theme && typeof theme.state === "function") {
            /* the theme bridge state nests the resolved values under
             * "resolved"; plain shapes (test mocks) stay compatible */
            var state = theme.state() || {};
            var resolved = state.resolved || state;
            locale = resolved.locale;
        }
        return locale || FALLBACK_LOCALE;
    }

    function requiredKeys() {
        var keys = [];
        var nodes = document.querySelectorAll("[data-i18n]");
        var i;
        for (i = 0; i < nodes.length; i++) {
            keys.push(nodes[i].getAttribute("data-i18n"));
        }
        var attrNodes = document.querySelectorAll("[data-i18n-placeholder]");
        for (i = 0; i < attrNodes.length; i++) {
            keys.push(attrNodes[i].getAttribute("data-i18n-placeholder"));
        }
        var page = document.body.getAttribute("data-page");
        if (page) {
            keys.push("page." + page + ".title");
        }
        return keys;
    }

    function isCompleteCatalog(catalog, keys) {
        if (!catalog || typeof catalog !== "object") {
            return false;
        }
        for (var i = 0; i < keys.length; i++) {
            var value = catalog[keys[i]];
            if (typeof value !== "string" || value.length === 0) {
                return false;
            }
        }
        return true;
    }

    function fallbackChain(locale) {
        var chain = [locale];
        if (locale !== FALLBACK_LOCALE) {
            chain.push(FALLBACK_LOCALE);
        }
        return chain;
    }

    function applyTexts(locale) {
        var catalog = catalogs[locale];
        document.documentElement.lang = locale;
        var nodes = document.querySelectorAll("[data-i18n]");
        var i;
        for (i = 0; i < nodes.length; i++) {
            var value = catalog[nodes[i].getAttribute("data-i18n")];
            if (typeof value === "string") {
                nodes[i].textContent = value;
            }
        }
        var attrNodes = document.querySelectorAll("[data-i18n-placeholder]");
        for (i = 0; i < attrNodes.length; i++) {
            var attrValue = catalog[attrNodes[i].getAttribute("data-i18n-placeholder")];
            if (typeof attrValue === "string") {
                attrNodes[i].setAttribute("placeholder", attrValue);
            }
        }
        var page = document.body.getAttribute("data-page");
        if (page) {
            var title = catalog["page." + page + ".title"];
            if (typeof title === "string") {
                document.title = title;
            }
        }
        appliedLocale = locale;
    }

    /* Apply the first fully available language of the chain; when none is
     * available the shipped DOM and the last applied language stay as they
     * are (R124). Returns the locale actually displayed or null. */
    function applyResolved() {
        var chain = fallbackChain(resolveLocale());
        var keys = requiredKeys();
        for (var i = 0; i < chain.length; i++) {
            if (isCompleteCatalog(catalogs[chain[i]], keys)) {
                applyTexts(chain[i]);
                return chain[i];
            }
        }
        document.documentElement.lang = appliedLocale;
        return null;
    }

    function loadCatalogs(locales, seq) {
        var jobs = locales.map(function (locale) {
            if (isCompleteCatalog(catalogs[locale], requiredKeys())) {
                return Promise.resolve();
            }
            return fetch(ASSET_BASE + "i18n/" + locale + ".json", { cache: "no-store" })
                .then(function (response) {
                    if (!response.ok) {
                        throw new Error("http " + response.status);
                    }
                    return response.json();
                })
                .then(function (json) {
                    /* a stale response must not poison the catalog cache */
                    if (seq === requestSeq) {
                        catalogs[locale] = json;
                    }
                })
                .catch(function () {
                    /* catalog unreachable: the fallback chain decides */
                });
        });
        return Promise.all(jobs);
    }

    function refresh() {
        var seq = ++requestSeq;
        var chain = fallbackChain(resolveLocale());
        loadCatalogs(chain, seq).then(function () {
            /* a newer language choice has taken over: drop this response */
            if (seq !== requestSeq) {
                return;
            }
            applyResolved();
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", refresh);
    } else {
        refresh();
    }

    /* Re-resolve on theme/locale changes: cross-tab storage sync, the async
     * config fetch and the in-memory preview all surface as this event. */
    document.addEventListener("ab-theme-change", function () {
        refresh();
    });

    window.__aiBuddyI18n = {
        state: function () {
            return {
                locale: resolveLocale(),
                applied: appliedLocale,
                preview: previewLocale,
            };
        },
        preview: function (locale) {
            previewLocale = locale;
            refresh();
        },
        resetPreview: function () {
            previewLocale = null;
            refresh();
        },
    };
})();