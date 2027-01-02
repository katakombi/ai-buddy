/*
 * AI-Buddy theme switcher (LP-04b). Vanilla JavaScript, no dependencies.
 *
 * Reads the current mode from the theme bridge (window.__aiBuddyTheme) and
 * persists changes exclusively through its setMode(), which writes only the
 * `theme` localStorage key (light/dark/system). The menu is a native
 * <button>-based popup: Escape closes and refocuses the trigger, arrow keys
 * move between options, and outside clicks close the menu. All other
 * localStorage keys stay read-only for the website.
 */
(function () {
    "use strict";

    var MODES = ["light", "dark", "system"];

    function themeApi() {
        return window.__aiBuddyTheme || null;
    }

    function currentMode() {
        var api = themeApi();
        var state = api && api.state && api.state();
        var mode = state && state.resolved && state.resolved.mode;
        return MODES.indexOf(mode) !== -1 ? mode : "system";
    }

    function sync(root, mode) {
        var button = root.querySelector(".ab-theme__button");
        if (button) {
            button.setAttribute("data-theme-mode", mode);
        }
        root.querySelectorAll(".ab-theme__item").forEach(function (item) {
            var selected = item.getAttribute("data-theme-mode") === mode;
            item.setAttribute("aria-checked", selected ? "true" : "false");
            var check = item.querySelector(".ab-theme__check");
            if (check) {
                check.hidden = !selected;
            }
        });
    }

    function close(root, focusButton) {
        var menu = root.querySelector(".ab-theme__menu");
        var button = root.querySelector(".ab-theme__button");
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
        var menu = root.querySelector(".ab-theme__menu");
        var button = root.querySelector(".ab-theme__button");
        if (menu) {
            menu.hidden = false;
        }
        if (button) {
            button.setAttribute("aria-expanded", "true");
        }
        var selected = root.querySelector('.ab-theme__item[aria-checked="true"]');
        if (selected) {
            selected.focus();
        }
    }

    function select(root, mode) {
        var api = themeApi();
        if (api && typeof api.setMode === "function") {
            api.setMode(mode);
        } else {
            try {
                window.localStorage.setItem("theme", mode);
            } catch (err) {
                /* storage blocked: the bridge still applies in memory */
            }
            if (api && typeof api.apply === "function") {
                api.apply();
            }
        }
        sync(root, mode);
    }

    document.querySelectorAll(".ab-theme").forEach(function (root) {
        var button = root.querySelector(".ab-theme__button");
        var menu = root.querySelector(".ab-theme__menu");
        if (!button || !menu) {
            return;
        }
        root.classList.add("ab-theme--ready");
        sync(root, currentMode());

        button.addEventListener("click", function () {
            if (menu.hidden) {
                open(root);
            } else {
                close(root, false);
            }
        });

        menu.querySelectorAll(".ab-theme__item").forEach(function (item) {
            item.addEventListener("click", function () {
                select(root, item.getAttribute("data-theme-mode"));
                close(root, true);
            });
        });

        menu.addEventListener("keydown", function (event) {
            var items = Array.prototype.slice.call(
                menu.querySelectorAll(".ab-theme__item")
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

    /* Keep the menu in step when the mode changes elsewhere (other tabs,
     * system preference re-resolution, config defaults). */
    try {
        document.addEventListener("ab-theme-change", function (event) {
            var mode = event && event.detail && event.detail.resolved &&
                event.detail.resolved.mode;
            if (MODES.indexOf(mode) === -1) {
                return;
            }
            document.querySelectorAll(".ab-theme").forEach(function (root) {
                sync(root, mode);
            });
        });
    } catch (err) { /* event API unavailable: initial sync still applies */ }
})();
