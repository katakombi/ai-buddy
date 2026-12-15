/*
 * AI-Buddy website i18n (Task 17.2).
 *
 * Uses the locale resolved by the theme bridge (lc:locale -> uiDefaults.lang
 * -> navigator -> en). Locales without a website catalog fall back to English
 * consistently. The module never writes to storage and never triggers seeds;
 * the language preview override is in-memory only (test page).
 */
(function () {
    "use strict";

    var CATALOG_BASE = "assets/i18n/";
    var CATALOG_LOCALES = ["de", "en"];
    var FALLBACK_LOCALE = "en";
    var catalogs = {};
    var previewLocale = null;
    var appliedLocale = null;

    function resolveLocale() {
        if (previewLocale) {
            return previewLocale;
        }
        var theme = window.__aiBuddyTheme;
        var locale = null;
        if (theme && typeof theme.state === "function") {
            locale = theme.state().locale;
        }
        return locale || FALLBACK_LOCALE;
    }

    function catalogFor(locale) {
        return catalogs[locale] || catalogs[FALLBACK_LOCALE] || null;
    }

    function apply(locale) {
        var catalog = catalogFor(locale);
        if (!catalog) {
            return; /* catalogs unavailable: keep the shipped DOM text */
        }
        var effective = catalogs[locale] ? locale : FALLBACK_LOCALE;
        document.documentElement.lang = effective;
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
        appliedLocale = effective;
    }

    function load() {
        var pending = CATALOG_LOCALES.length;
        CATALOG_LOCALES.forEach(function (locale) {
            fetch(CATALOG_BASE + locale + ".json", { cache: "no-store" })
                .then(function (response) {
                    if (!response.ok) {
                        throw new Error("http " + response.status);
                    }
                    return response.json();
                })
                .then(function (json) {
                    catalogs[locale] = json;
                })
                .catch(function () {
                    /* catalog unreachable: keep the shipped DOM text */
                })
                .then(function () {
                    pending -= 1;
                    if (pending === 0) {
                        apply(resolveLocale());
                    }
                });
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", load);
    } else {
        load();
    }

    /* Re-resolve on theme/locale changes: cross-tab storage sync, the async
     * config fetch and the in-memory preview all surface as this event. */
    document.addEventListener("ab-theme-change", function () {
        apply(resolveLocale());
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
            apply(resolveLocale());
        },
        resetPreview: function () {
            previewLocale = null;
            apply(resolveLocale());
        },
    };
})();