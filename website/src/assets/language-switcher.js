/*
 * AI-Buddy language switcher (LP-04e). Vanilla JavaScript, no dependencies.
 *
 * Mirrors theme-switcher.js: reads the current locale from the theme
 * bridge (window.__aiBuddyTheme) and persists changes exclusively through
 * its setLocale(), which writes only the `lc:locale` key (de/en/fr) and
 * fires ab-theme-change, so the i18n module re-renders immediately.
 * The control stays hidden until this script initializes it, and the menu
 * starts closed. All other localStorage keys stay read-only.
 */
(function () {
    "use strict";

    var LOCALES = ["de", "en", "fr"];

    function themeApi() {
        return window.__aiBuddyTheme || null;
    }

    function currentLocale() {
        var api = themeApi();
        var state = api && api.state && api.state();
        var locale = state && state.resolved && state.resolved.locale;
        return LOCALES.indexOf(locale) !== -1 ? locale : "de";
    }

    function sync(root, locale) {
        root.querySelectorAll(".ab-lang__item").forEach(function (item) {
            var selected = item.getAttribute("data-lang") === locale;
            item.setAttribute("aria-checked", selected ? "true" : "false");
            var check = item.querySelector(".ab-lang__check");
            if (check) {
                check.hidden = !selected;
            }
        });
    }

    function close(root, focusButton) {
        var menu = root.querySelector(".ab-lang__menu");
        var button = root.querySelector(".ab-lang__button");
        if (menu) {
            menu.hidden = true;
        }
        if (button) {
            button.setAttribute("aria-expanded", "false");
            if (focusButton) {
                button.focus();
            }
        }
    }

    function open(root) {
        var menu = root.querySelector(".ab-lang__menu");
        var button = root.querySelector(".ab-lang__button");
        if (menu) {
            menu.hidden = false;
        }
        if (button) {
            button.setAttribute("aria-expanded", "true");
        }
        var selected = root.querySelector('.ab-lang__item[aria-checked="true"]');
        if (selected) {
            selected.focus();
        }
    }

    function select(root, locale) {
        var api = themeApi();
        if (api && typeof api.setLocale === "function") {
            api.setLocale(locale);
        } else {
            try {
                window.localStorage.setItem("lc:locale", locale);
            } catch (err) {
                /* storage blocked: the bridge still applies in memory */
            }
            if (api && typeof api.apply === "function") {
                api.apply();
            }
        }
        sync(root, locale);
    }

    document.querySelectorAll(".ab-lang").forEach(function (root) {
        var button = root.querySelector(".ab-lang__button");
        var menu = root.querySelector(".ab-lang__menu");
        if (!button || !menu) {
            return;
        }
        root.classList.add("ab-lang--ready");
        sync(root, currentLocale());

        button.addEventListener("click", function () {
            if (menu.hidden) {
                open(root);
            } else {
                close(root, false);
            }
        });

        menu.querySelectorAll(".ab-lang__item").forEach(function (item) {
            item.addEventListener("click", function () {
                select(root, item.getAttribute("data-lang"));
                close(root, true);
            });
        });

        menu.addEventListener("keydown", function (event) {
            var items = Array.prototype.slice.call(
                menu.querySelectorAll(".ab-lang__item")
            );
            var index = items.indexOf(document.activeElement);
            if (event.key === "Escape") {
                event.preventDefault();
                close(root, true);
            } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                event.preventDefault();
                var next = event.key === "ArrowDown"
                    ? (index + 1) % items.length
                    : (index - 1 + items.length) % items.length;
                items[next].focus();
            } else if (event.key === "Home") {
                event.preventDefault();
                items[0].focus();
            } else if (event.key === "End") {
                event.preventDefault();
                items[items.length - 1].focus();
            }
        });

        document.addEventListener("click", function (event) {
            if (!menu.hidden && !root.contains(event.target)) {
                close(root, false);
            }
        });
        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && !menu.hidden) {
                close(root, true);
            }
        });
    });

    /* Keep the menu in step when the locale changes elsewhere (other tabs,
     * config defaults). */
    try {
        document.addEventListener("ab-theme-change", function (event) {
            var locale = event && event.detail && event.detail.resolved &&
                event.detail.resolved.locale;
            if (LOCALES.indexOf(locale) === -1) {
                return;
            }
            document.querySelectorAll(".ab-lang").forEach(function (root) {
                sync(root, locale);
            });
        });
    } catch (err) { /* event API unavailable: initial sync still applies */ }
})();
