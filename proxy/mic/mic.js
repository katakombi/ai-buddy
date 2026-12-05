/* AIBuddy voice input: injects a mic button into the chat composer.
 *
 * Served by hyoai-serve.py (--mic) and referenced from an injected script tag:
 *   <script src="/mic/mic.js" defer
 *           data-asr="/asr/v1/audio/transcriptions" data-max-seconds="60">
 * The HyoAI source and build are never modified; everything here is added at
 * runtime from the proxy. Two input modes share the button:
 * - Click (press and release quickly): toggle recording. The transcript
 *   lands in the composer textarea (React-safe via the native value setter
 *   + input event) and is NOT sent automatically.
 * - Hold (press and keep for at least PTT_HOLD_MS): push-to-talk. The pill
 *   hints "release to send"; releasing transcribes the clip and clicks the
 *   composer's send button right away (waiting briefly if the model is busy).
 *
 * Design notes:
 * - The button mirrors the HyoAI icon-button geometry: 32x32 (size-8),
 *   16x16 glyph (size-4), 8px corner radius, secondary colors from the
 *   theme's CSS variables. It is anchored to the LEFT of the composer's
 *   right controls group (the send button and its siblings) and vertically
 *   centered on the send button, so it sits flush with the native row.
 * - Microphone permission is requested at page load (warm-up) so the browser
 *   prompt never interrupts a recording. Firefox can defer or suppress the
 *   prompt until the page has user activation or focus, so the warm-up
 *   retries on pointer/key events, window focus and visibility changes.
 *   A denied permission puts the button into a blocked state with a hint.
 * - The button hides itself while a modal dialog is open (Radix portals in
 *   at z-50; the button runs at z-40 and additionally checks for open
 *   dialogs) so it never floats on top of the settings or any other dialog.
 * - Diagnostics: every step logs to the console under the "[aib-mic]"
 *   prefix when debug mode is on (URL contains ?micdebug or
 *   localStorage "aib:micdebug" is "1"); failures always warn and are shown
 *   in a status pill next to the button, including HTTP status and a body
 *   snippet so remote debugging does not need devtools.
 *
 * No dependencies, no build step. Plain ES5-compatible DOM code.
 * User-facing strings live in the locale catalog strings.de.json next to this
 * file (German is the product UI language); the literals below are English
 * fallbacks used until the catalog loads or if it is missing.
 */
(function () {
    "use strict";

    /* ------------------------------------------------------------------ *
     * Fallback strings (English; the German catalog overrides these)
     * ------------------------------------------------------------------ */
    var STRINGS = {
        start: "Start voice recording (hold for push-to-talk)",
        stop: "Stop recording and transcribe",
        recording: "Recording — click to stop, Esc cancels",
        transcribing: "Transcribing …",
        seconds: "s",
        noSpeech: "No speech recognized",
        micDenied: "Microphone access denied",
        micMissing: "No microphone found",
        noKey: "Enter the API key under Settings → Models first",
        asrUnreachable: "Transcription service unreachable",
        failed: "Transcription failed",
        insecure: "The microphone needs https or localhost",
        unsupported: "This browser cannot record audio",
        blocked: "Microphone is blocked — allow it in the browser site settings",
        recordFailed: "Recording could not be started",
        badResponse: "Transcription service returned an unreadable reply",
        insertFailed: "Transcript could not be placed into the input field",
        emptyChunks: "Recorder delivered no audio data",
        pttHint: "Release to send",
        sendBlocked: "Not sent automatically — the transcript is in the input field"
    };

    var script = document.currentScript;
    var asrUrl = (script && script.getAttribute("data-asr")) ||
        "/asr/v1/audio/transcriptions";
    var maxSeconds = parseInt((script && script.getAttribute("data-max-seconds")) || "60", 10);
    if (!(maxSeconds > 0)) maxSeconds = 60;

    // How long the button must be held before push-to-talk engages.
    var PTT_HOLD_MS = 400;

    var DEBUG = false;
    try {
        DEBUG = /[?&]micdebug\b/.test(window.location.search) ||
            window.localStorage.getItem("aib:micdebug") === "1";
    } catch (err) { /* private mode: keep debug off */ }

    function log() {
        if (!DEBUG) return;
        var args = ["[aib-mic]"].concat(Array.prototype.slice.call(arguments));
        console.log.apply(console, args);
    }

    function warn() {
        var args = ["[aib-mic]"].concat(Array.prototype.slice.call(arguments));
        console.warn.apply(console, args);
    }

    function loadLocale() {
        if (!script || !script.src) return;
        var url;
        try {
            url = new URL("strings.de.json", script.src).href;
        } catch (err) {
            return;
        }
        fetch(url).then(function (resp) {
            if (!resp.ok) return null;
            return resp.json();
        }).then(function (catalog) {
            if (!catalog) return;
            for (var key in catalog) {
                if (Object.prototype.hasOwnProperty.call(STRINGS, key) &&
                        typeof catalog[key] === "string") {
                    STRINGS[key] = catalog[key];
                }
            }
            log("locale catalog loaded");
            // Refresh whatever is already on screen with the new language.
            if (state === "idle") setState("idle");
            else if (state === "recording") setState("recording");
            else if (state === "transcribing") setState("transcribing");
        }).catch(function () { /* keep the English fallbacks */ });
    }

    /* ------------------------------------------------------------------ *
     * Icons (16x16 glyphs inside a 32x32 button, matching size-8/size-4)
     * ------------------------------------------------------------------ */
    var ICON_MIC = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" ' +
        'fill="currentColor"><path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 ' +
        '0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 ' +
        '11h-2z"/></svg>';
    var ICON_STOP = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" ' +
        'fill="currentColor"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>';
    var ICON_BLOCKED = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" ' +
        'fill="currentColor"><rect x="9" y="3" width="6" height="11" rx="3"/>' +
        '<path d="M5 11a7 7 0 0 0 14 0" fill="none" stroke="currentColor" ' +
        'stroke-width="2"/><line x1="4.2" y1="20.5" x2="20.5" y2="4" stroke="currentColor" ' +
        'stroke-width="2"/></svg>';

    /* ------------------------------------------------------------------ *
     * State
     * ------------------------------------------------------------------ */
    var state = "idle"; // idle | recording | transcribing
    var permState = "unknown"; // unknown | granted | prompt | denied
    var warmupInProgress = false;
    var warmupAttempts = 0;
    var retryAttached = false;
    var stream = null;
    var recorder = null;
    var chunks = [];
    var cancelled = false;
    var holdActive = false;      // pointer is down on the button, PTT undecided
    var holdTimer = 0;           // fires armPtt PTT_HOLD_MS after pointerdown
    var holdStartedAt = 0;       // when the current press began
    var pttActive = false;       // hold passed the threshold: release will send
    var autoSend = false;        // transcribe, then click the composer's send button
    var lastPointerActionAt = 0; // clicks right after pointer work are ignored
    var timerId = 0;
    var startedAt = 0;
    var button = null;
    var pill = null;
    var textarea = null;
    var pillTimeout = 0;
    var observer = null;
    var repositionScheduled = false;

    /* ------------------------------------------------------------------ *
     * Styles (injected once; keeps the button self-contained)
     * ------------------------------------------------------------------ */
    function ensureStyles() {
        if (document.getElementById("aib-mic-style")) return;
        var css = [
            ".aib-mic-btn{position:fixed;z-index:40;display:flex;align-items:center;",
            "justify-content:center;width:32px;height:32px;padding:0;border-radius:8px;",
            "border:1px solid var(--border,rgba(127,127,127,.4));background:var(--secondary,",
            "rgba(127,127,127,.14));color:var(--secondary-foreground,inherit);cursor:pointer;",
            "line-height:1;transition:background .15s,border-color .15s,opacity .15s;",
            "-webkit-tap-highlight-color:transparent;touch-action:none;",
            "user-select:none;-webkit-user-select:none;-webkit-touch-callout:none}",
            ".aib-mic-btn:active{transform:scale(.92)}",
            ".aib-mic-btn:hover{background:var(--secondary-hover,rgba(127,127,127,.26))}",
            ".aib-mic-btn:focus-visible{outline:2px solid currentColor;outline-offset:2px}",
            ".aib-mic-btn[data-state=recording]{background:#c62828;border-color:#c62828;",
            "color:#fff;animation:aib-mic-pulse 1.2s ease-in-out infinite}",
            ".aib-mic-btn[data-state=recording]::after{content:\"\";position:absolute;",
            "inset:-7px;border-radius:14px;border:2px solid rgba(198,40,40,.6);",
            "animation:aib-mic-halo 1.2s ease-out infinite;pointer-events:none}",
            ".aib-mic-btn[data-state=recording][data-ptt=yes]::after{border-color:rgba(198,40,40,.9)}",
            ".aib-mic-btn[data-state=transcribing]{cursor:wait;opacity:.75}",
            ".aib-mic-btn[data-ptt=yes]{outline:3px solid rgba(198,40,40,.45);outline-offset:2px}",
            ".aib-mic-btn[data-blocked=yes]{opacity:.5}",
            ".aib-mic-pill{position:fixed;z-index:40;display:none;align-items:center;",
            "gap:6px;max-width:340px;padding:5px 9px;border-radius:8px;font-size:12px;",
            "line-height:1.3;background:rgba(20,20,20,.88);color:#fff;",
            "box-shadow:0 2px 10px rgba(0,0,0,.25);pointer-events:none}",
            ".aib-mic-pill[data-show=yes]{display:flex}",
            ".aib-mic-pill[data-tone=error]{background:#b3261e}",
            ".aib-mic-pill[data-tone=info]{background:rgba(20,20,20,.88)}",
            ".aib-mic-spinner{width:14px;height:14px;border-radius:50%;border:2px solid",
            "rgba(255,255,255,.35);border-top-color:#fff;animation:aib-mic-spin .8s linear infinite}",
            ".aib-mic-btn[data-state=transcribing] .aib-mic-glyph{display:none}",
            ".aib-mic-btn .aib-mic-spinring{display:none;width:14px;height:14px;border-radius:50%;",
            "border:2px solid rgba(127,127,127,.35);border-top-color:currentColor;",
            "animation:aib-mic-spin .8s linear infinite}",
            ".aib-mic-btn[data-state=transcribing] .aib-mic-spinring{display:block}",
            "@keyframes aib-mic-pulse{0%,100%{box-shadow:0 0 0 0 rgba(198,40,40,.45)}",
            "50%{box-shadow:0 0 0 7px rgba(198,40,40,0)}}",
            "@keyframes aib-mic-halo{0%{transform:scale(.92);opacity:.85}",
            "100%{transform:scale(1.28);opacity:0}}",
            "@keyframes aib-mic-spin{to{transform:rotate(360deg)}}"
        ].join("");
        var style = document.createElement("style");
        style.id = "aib-mic-style";
        style.textContent = css;
        document.head.appendChild(style);
    }

    /* ------------------------------------------------------------------ *
     * API key discovery, in order of trust:
     * 1. lc:config — the differential config override that stores the key
     *    typed under Settings -> Models (plain JSON, models[] entries with
     *    an apiKey field; prefer the default model's entry).
     * 2. Any other lc:* value containing a buddy key (abk_ prefix) — covers
     *    drafts and alternative editors without knowing their schema.
     * ------------------------------------------------------------------ */
    function maskKey(key) {
        if (!key) return "none";
        return key.slice(0, 8) + "…" + key.slice(-4);
    }

    function findApiKey() {
        try {
            var raw = window.localStorage.getItem("lc:config");
            if (raw) {
                var cfg = JSON.parse(raw);
                var models = (cfg && Array.isArray(cfg.models)) ? cfg.models : [];
                var def = cfg && cfg.defaultModel;
                var i;
                for (i = 0; i < models.length; i++) {
                    if (models[i] && def && models[i].id === def && models[i].apiKey) {
                        log("key source: lc:config default model", maskKey(models[i].apiKey));
                        return models[i].apiKey;
                    }
                }
                for (i = 0; i < models.length; i++) {
                    if (models[i] && models[i].apiKey) {
                        log("key source: lc:config first entry", maskKey(models[i].apiKey));
                        return models[i].apiKey;
                    }
                }
            }
        } catch (err) {
            warn("lc:config unreadable:", err && err.message);
        }
        try {
            var re = /abk_[A-Za-z0-9_\-]{8,}/;
            for (var i = 0; i < window.localStorage.length; i++) {
                var name = window.localStorage.key(i);
                if (!name || name.indexOf("lc:") !== 0) continue;
                var value = window.localStorage.getItem(name) || "";
                var found = value.match(re);
                if (found) {
                    log("key source: scan hit in", name, maskKey(found[0]));
                    return found[0];
                }
            }
        } catch (err2) { /* storage unreadable: no key */ }
        warn("no API key found in localStorage (lc:config and abk_ scan)");
        return null;
    }

    /* ------------------------------------------------------------------ *
     * Microphone permission warm-up (page load, before any recording)
     * ------------------------------------------------------------------ */
    function applyPermState(next) {
        permState = next;
        log("permission state:", next);
        if (!button) return;
        var blocked = next === "denied";
        button.setAttribute("data-blocked", blocked ? "yes" : "no");
        if (blocked && state === "idle") {
            var glyph = button.querySelector(".aib-mic-glyph");
            if (glyph) glyph.outerHTML = ICON_BLOCKED;
            button.title = STRINGS.blocked;
            button.setAttribute("aria-label", STRINGS.blocked);
        }
    }

    function onUserInteraction() {
        // Firefox can defer or suppress the microphone prompt until the page
        // has user activation or focus; retry the warm-up in that case.
        if (permState === "granted" || permState === "denied") {
            detachWarmupRetry();
            return;
        }
        if (warmupAttempts >= 5 || warmupInProgress) return;
        warmupAttempts++;
        log("warm-up retry", warmupAttempts, "after user interaction");
        warmupRecording();
    }

    function onVisibilityChange() {
        if (document.visibilityState === "visible") onUserInteraction();
    }

    function attachWarmupRetry() {
        if (retryAttached) return;
        retryAttached = true;
        window.addEventListener("pointerdown", onUserInteraction, true);
        window.addEventListener("keydown", onUserInteraction, true);
        window.addEventListener("focus", onUserInteraction);
        document.addEventListener("visibilitychange", onVisibilityChange);
    }

    function detachWarmupRetry() {
        if (!retryAttached) return;
        retryAttached = false;
        window.removeEventListener("pointerdown", onUserInteraction, true);
        window.removeEventListener("keydown", onUserInteraction, true);
        window.removeEventListener("focus", onUserInteraction);
        document.removeEventListener("visibilitychange", onVisibilityChange);
    }

    /* A gating rejection (missing user activation, unfocused tab) keeps the
     * permission at 'prompt'; only re-querying tells a real denial apart. */
    function confirmPermissionAfterFailure() {
        if (navigator.permissions && navigator.permissions.query) {
            navigator.permissions.query({ name: "microphone" }).then(function (status) {
                applyPermState(status.state);
                if (status.state === "denied") detachWarmupRetry();
                else attachWarmupRetry();
            }).catch(function () {
                applyPermState("denied");
                detachWarmupRetry();
            });
        } else {
            applyPermState("denied");
            detachWarmupRetry();
        }
    }

    function warmupRecording() {
        if (warmupInProgress) return;
        warmupInProgress = true;
        navigator.mediaDevices.getUserMedia({ audio: true }).then(function (media) {
            warmupInProgress = false;
            media.getTracks().forEach(function (track) { track.stop(); });
            applyPermState("granted");
            detachWarmupRetry();
        }).catch(function (err) {
            warmupInProgress = false;
            var name = err && err.name;
            warn("warm-up getUserMedia failed:", name);
            if (name === "NotAllowedError" || name === "SecurityError") {
                confirmPermissionAfterFailure();
            } else {
                applyPermState("unknown");
                attachWarmupRetry();
            }
        });
    }

    function warmupPermission() {
        if (!window.isSecureContext) {
            log("insecure context: skipping permission warm-up");
            return;
        }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            warn("getUserMedia unavailable in this browser");
            return;
        }
        if (navigator.permissions && navigator.permissions.query) {
            navigator.permissions.query({ name: "microphone" }).then(function (status) {
                applyPermState(status.state);
                status.onchange = function () {
                    applyPermState(status.state);
                    if (status.state === "granted" || status.state === "denied") {
                        detachWarmupRetry();
                    } else {
                        attachWarmupRetry();
                    }
                };
                if (status.state === "prompt") {
                    attachWarmupRetry();
                    warmupRecording();
                }
            }).catch(function () {
                // Safari has no microphone permission query: warm up directly.
                attachWarmupRetry();
                warmupRecording();
            });
        } else {
            attachWarmupRetry();
            warmupRecording();
        }
    }

    /* ------------------------------------------------------------------ *
     * Button lifecycle and placement
     * ------------------------------------------------------------------ */
    function ensureButton() {
        if (button && button.isConnected) return;
        ensureStyles();
        button = document.createElement("button");
        button.type = "button";
        button.className = "aib-mic-btn";
        button.setAttribute("data-state", "idle");
        button.setAttribute("data-blocked", "no");
        button.setAttribute("aria-pressed", "false");
        button.innerHTML = '<span class="aib-mic-glyph">' + ICON_MIC + '</span>' +
            '<span class="aib-mic-spinring"></span>';
        button.addEventListener("click", onClick);
        button.addEventListener("pointerdown", onPointerDown);
        button.addEventListener("pointerup", onPointerUp);
        button.addEventListener("pointercancel", onPointerCancel);
        // Long-press on touch screens would open the context menu instead.
        button.addEventListener("contextmenu", function (event) { event.preventDefault(); });
        if (!("PointerEvent" in window)) {
            // Touch-only browsers: same flow through touch events.
            button.addEventListener("touchstart", onTouchStart, { passive: false });
            button.addEventListener("touchend", onPointerUp);
            button.addEventListener("touchcancel", onPointerCancel);
        }
        // Safety net: a release anywhere ends the hold, because pointer
        // capture can fail on some mobile browsers.
        window.addEventListener("pointerup", onPointerUp, true);
        window.addEventListener("pointercancel", onPointerCancel, true);
        document.body.appendChild(button);

        pill = document.createElement("div");
        pill.className = "aib-mic-pill";
        pill.setAttribute("data-show", "no");
        pill.setAttribute("data-tone", "info");
        pill.setAttribute("role", "status");
        document.body.appendChild(pill);
        log("button attached");
        reposition();
    }

    function removeButton() {
        if (button) {
            if (state !== "idle") stopEverything();
            button.remove();
            button = null;
        }
        if (pill) {
            pill.remove();
            pill = null;
        }
    }

    /* Find the send button: the right-most small button sharing the
     * textarea's row band. Returns null when nothing plausible exists. */
    function findSendButton(taRect) {
        var buttons = document.querySelectorAll("button");
        var best = null;
        var bestRight = -1;
        var taCenterY = taRect.top + taRect.height / 2;
        for (var i = 0; i < buttons.length; i++) {
            var b = buttons[i];
            if (button && (b === button || button.contains(b) || b.contains(button))) continue;
            var r = b.getBoundingClientRect();
            if (!r.width || !r.height) continue;
            if (r.width > 64 || r.height > 64) continue; // icon-scale controls only
            var centerY = r.top + r.height / 2;
            if (Math.abs(centerY - taCenterY) > taRect.height / 2 + 56) continue;
            if (r.left < taRect.left - 8) continue; // right of the textarea only
            if (r.right > bestRight) {
                bestRight = r.right;
                best = b;
            }
        }
        return best;
    }

    /* Radix dialogs (settings, alerts, sheets) portal into the body with
     * role="dialog"; while one is open the mic button stays out of the way. */
    function isModalOpen() {
        if (document.querySelector("dialog[open]")) return true;
        var nodes = document.querySelectorAll('[role="dialog"], [role="alertdialog"]');
        for (var i = 0; i < nodes.length; i++) {
            var rect = nodes[i].getBoundingClientRect();
            if (rect.width > 0 && rect.height > 0) return true;
        }
        return false;
    }

    function reposition() {
        if (!button || !button.isConnected) return;
        if (isModalOpen() && state === "idle") {
            button.style.visibility = "hidden";
            if (pill) pill.setAttribute("data-show", "no");
            return;
        }
        if (!textarea || !textarea.isConnected) textarea = findTextarea();
        if (!textarea) {
            button.style.visibility = "hidden";
            if (pill) pill.setAttribute("data-show", "no");
            return;
        }
        button.style.visibility = "";
        var taRect = textarea.getBoundingClientRect();
        var send = findSendButton(taRect);
        var left, top;
        if (send) {
            var sendRect = send.getBoundingClientRect();
            // Anchor group: the send button's controls container, so the mic
            // sits left of the whole group instead of covering it.
            var group = (send.parentElement && send.parentElement.tagName === "DIV")
                ? send.parentElement : send;
            var groupRect = group.getBoundingClientRect();
            left = groupRect.left - 32 - 6;
            top = sendRect.top + (sendRect.height - 32) / 2;
        } else {
            // Fallback: bottom-right inside the composer row (the visible
            // card extends ~8px below the textarea because of its padding).
            var row = textarea.parentElement && textarea.parentElement.parentElement;
            var rowRect = row ? row.getBoundingClientRect() : taRect;
            left = rowRect.right - 32 - 10;
            top = rowRect.bottom - 32 - 4;
        }
        if (left < 8) left = 8;
        if (top < 8) top = 8;
        button.style.left = left + "px";
        button.style.top = top + "px";
        positionPill(left, top);
    }

    function positionPill(left, top) {
        if (!pill) return;
        if (pill.getAttribute("data-show") !== "yes") return;
        var pillTop = top + (32 - pill.offsetHeight) / 2;
        var pillLeft = left - pill.offsetWidth - 8;
        if (pillLeft < 8) pillLeft = left + 32 + 8; // flip to the right side
        pill.style.top = Math.max(8, pillTop) + "px";
        pill.style.left = Math.max(8, pillLeft) + "px";
    }

    function scheduleReposition() {
        if (repositionScheduled) return;
        repositionScheduled = true;
        window.requestAnimationFrame(function () {
            repositionScheduled = false;
            reposition();
        });
    }

    /* ------------------------------------------------------------------ *
     * Composer textarea discovery: the largest visible textarea on the page.
     * ------------------------------------------------------------------ */
    function findTextarea() {
        var nodes = document.querySelectorAll("textarea");
        var best = null;
        var bestArea = 0;
        for (var i = 0; i < nodes.length; i++) {
            var node = nodes[i];
            if (!node.offsetParent && node.style.position !== "fixed") continue;
            var rect = node.getBoundingClientRect();
            if (rect.width < 100 || rect.height < 20) continue;
            var area = rect.width * rect.height;
            if (area > bestArea) {
                bestArea = area;
                best = node;
            }
        }
        return best;
    }

    function attachLoop() {
        var found = findTextarea();
        if (found === textarea && button && button.isConnected) {
            scheduleReposition();
            return;
        }
        if (textarea && textarea !== found) removeButton();
        textarea = found;
        if (textarea) {
            ensureButton();
            scheduleReposition();
        }
    }

    function ensureObserver() {
        if (observer) return;
        var pending = false;
        observer = new MutationObserver(function () {
            if (pending) return;
            pending = true;
            setTimeout(function () {
                pending = false;
                attachLoop();
            }, 250);
        });
        observer.observe(document.body, { childList: true, subtree: true });
        window.addEventListener("scroll", scheduleReposition, true);
        window.addEventListener("resize", scheduleReposition);
    }

    /* ------------------------------------------------------------------ *
     * Status rendering
     * ------------------------------------------------------------------ */
    function setState(next) {
        state = next;
        if (!button) return;
        button.setAttribute("data-state", next);
        button.setAttribute("aria-pressed", next === "recording" ? "true" : "false");
        var glyph = button.querySelector(".aib-mic-glyph");
        if (glyph) {
            if (next === "recording") glyph.outerHTML = '<span class="aib-mic-glyph">' + ICON_STOP + "</span>";
            else if (next === "transcribing") glyph.outerHTML = '<span class="aib-mic-glyph">' + ICON_MIC + "</span>";
            else if (permState === "denied") glyph.outerHTML = '<span class="aib-mic-glyph">' + ICON_BLOCKED + "</span>";
            else glyph.outerHTML = '<span class="aib-mic-glyph">' + ICON_MIC + "</span>";
        }
        var label, title;
        if (next === "recording") {
            label = STRINGS.recording;
            title = STRINGS.stop;
        } else if (next === "transcribing") {
            label = STRINGS.transcribing;
            title = STRINGS.transcribing;
        } else {
            label = STRINGS.start;
            title = STRINGS.start;
        }
        button.setAttribute("aria-label", label);
        button.title = title;
        if (next === "recording") {
            showPill("0" + STRINGS.seconds, "info", 0); // replaced by the tick
        } else if (next === "transcribing") {
            showPill(STRINGS.transcribing, "info", 0);
        } else if (!pillTimeout || pill.getAttribute("data-tone") !== "error") {
            hidePill();
        }
    }

    function showPill(message, tone, autoHideMs) {
        if (!pill) return;
        if (pillTimeout) {
            clearTimeout(pillTimeout);
            pillTimeout = 0;
        }
        pill.textContent = message;
        pill.setAttribute("data-tone", tone || "info");
        pill.setAttribute("data-show", "yes");
        repositionPillOnly();
        if (autoHideMs > 0) {
            pillTimeout = setTimeout(function () {
                pillTimeout = 0;
                hidePill();
            }, autoHideMs);
        }
    }

    function repositionPillOnly() {
        if (!button || !pill) return;
        var left = parseFloat(button.style.left) || 8;
        var top = parseFloat(button.style.top) || 8;
        positionPill(left, top);
    }

    function hidePill() {
        if (!pill) return;
        pill.setAttribute("data-show", "no");
    }

    function showError(message) {
        warn(message);
        showPill(message, "error", 8000);
        if (button) {
            button.title = message;
            button.setAttribute("aria-label", message);
        }
    }

    /* ------------------------------------------------------------------ *
     * Recording
     * ------------------------------------------------------------------ */
    function pickMimeType() {
        if (typeof MediaRecorder === "undefined" || !MediaRecorder.isTypeSupported) return "";
        var candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
        for (var i = 0; i < candidates.length; i++) {
            if (MediaRecorder.isTypeSupported(candidates[i])) return candidates[i];
        }
        return "";
    }

    function startRecording() {
        if (!window.isSecureContext) {
            showError(STRINGS.insecure);
            return;
        }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia ||
                typeof MediaRecorder === "undefined") {
            showError(STRINGS.unsupported);
            return;
        }
        if (permState === "denied") {
            showError(STRINGS.blocked);
            return;
        }
        log("requesting getUserMedia for recording");
        navigator.mediaDevices.getUserMedia({ audio: true }).then(function (media) {
            if (cancelled) {
                // Cancelled while the permission prompt was still open.
                releaseStream();
                setState("idle");
                hidePill();
                return;
            }
            stream = media;
            applyPermState("granted");
            cancelled = false;
            autoSend = false;
            chunks = [];
            var mimeType = pickMimeType();
            log("recorder mime type:", mimeType || "(browser default)");
            try {
                recorder = mimeType ? new MediaRecorder(media, { mimeType: mimeType })
                                    : new MediaRecorder(media);
            } catch (err) {
                releaseStream();
                showError(STRINGS.recordFailed + " (" + (err && err.name) + ")");
                return;
            }
            recorder.ondataavailable = function (event) {
                if (event.data && event.data.size) {
                    chunks.push(event.data);
                    log("chunk", event.data.size, "bytes");
                }
            };
            recorder.onerror = function (event) {
                var name = (event && event.error && event.error.name) || "unknown";
                releaseStream();
                showError(STRINGS.recordFailed + " (recorder: " + name + ")");
                setState("idle");
            };
            recorder.onstop = function () {
                releaseStream();
                if (cancelled) {
                    cancelled = false;
                    setState("idle");
                    hidePill();
                    return;
                }
                upload();
            };
            recorder.start(250);
            startedAt = Date.now();
            setState("recording");
            timerId = setInterval(tick, 1000);
            document.addEventListener("keydown", onEsc, true);
            log("recording started");
        }).catch(function (err) {
            releaseStream();
            var name = err && err.name;
            warn("getUserMedia failed:", name, err && err.message);
            if (name === "NotFoundError") showError(STRINGS.micMissing);
            else if (name === "NotAllowedError" || name === "SecurityError") {
                applyPermState("denied");
                showError(STRINGS.micDenied);
            } else showError(STRINGS.recordFailed + " (" + name + ")");
        });
    }

    function tick() {
        var elapsed = Math.floor((Date.now() - startedAt) / 1000);
        if (!pttActive && pill && pill.getAttribute("data-show") === "yes" &&
                pill.getAttribute("data-tone") === "info" && !pillTimeout) {
            pill.textContent = elapsed + STRINGS.seconds;
        }
        if (elapsed >= maxSeconds) {
            log("max seconds reached, stopping");
            holdActive = false;
            if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
            if (pttActive) {
                // A held clip that hits the cap is sent like a PTT release.
                pttActive = false;
                autoSend = true;
                log("push-to-talk cap reached — send");
            }
            if (button) button.setAttribute("data-ptt", "no");
            stopRecording();
        }
    }

    function stopRecording() {
        if (timerId) {
            clearInterval(timerId);
            timerId = 0;
        }
        document.removeEventListener("keydown", onEsc, true);
        if (recorder && recorder.state !== "inactive") {
            recorder.stop();
        } else {
            releaseStream();
            setState("idle");
        }
    }

    function onEsc(event) {
        if (event.key === "Escape") {
            event.preventDefault();
            log("cancelled via Esc");
            holdActive = false;
            if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
            pttActive = false;
            autoSend = false;
            if (button) button.setAttribute("data-ptt", "no");
            cancelled = true;
            stopRecording();
        }
    }

    function releaseStream() {
        if (stream) {
            stream.getTracks().forEach(function (track) { track.stop(); });
            stream = null;
        }
    }

    function stopEverything() {
        cancelled = true;
        holdActive = false;
        if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
        pttActive = false;
        autoSend = false;
        if (button) button.setAttribute("data-ptt", "no");
        if (timerId) {
            clearInterval(timerId);
            timerId = 0;
        }
        document.removeEventListener("keydown", onEsc, true);
        releaseStream();
        if (recorder && recorder.state !== "inactive") {
            try { recorder.stop(); } catch (err) { /* ignore */ }
        }
        recorder = null;
        setState("idle");
        hidePill();
    }

    /* ------------------------------------------------------------------ *
     * Upload and insertion
     * ------------------------------------------------------------------ */
    function upload() {
        var shouldSend = autoSend;
        autoSend = false;
        setState("transcribing");
        var mimeType = (recorder && recorder.mimeType) || "audio/webm";
        var blob;
        try {
            blob = new Blob(chunks, { type: mimeType });
        } catch (err) {
            showError(STRINGS.failed);
            setState("idle");
            return;
        }
        chunks = [];
        recorder = null;
        log("recording finished:", blob.size, "bytes", mimeType);
        if (!blob.size) {
            showError(STRINGS.emptyChunks);
            setState("idle");
            return;
        }
        var ext = mimeType.indexOf("webm") !== -1 ? "webm"
                : mimeType.indexOf("mp4") !== -1 ? "mp4"
                : mimeType.indexOf("ogg") !== -1 ? "ogg" : "wav";
        var form = new FormData();
        form.append("file", blob, "mic." + ext);
        form.append("response_format", "json");
        var headers = {};
        var key = findApiKey();
        if (key) headers["Authorization"] = "Bearer " + key;
        else warn("uploading without an API key — the proxy will answer 401");
        log("POST", asrUrl);
        fetch(asrUrl, { method: "POST", body: form, headers: headers })
            .then(function (resp) {
                log("asr response:", resp.status, resp.statusText);
                if (resp.status === 401) {
                    throw { hint: STRINGS.noKey };
                }
                return resp.text().then(function (body) {
                    if (!resp.ok) {
                        warn("asr error body:", body.slice(0, 200));
                        throw { hint: STRINGS.failed + " (" + resp.status + "): " + body.slice(0, 120) };
                    }
                    try {
                        return JSON.parse(body);
                    } catch (err) {
                        warn("asr body not JSON:", body.slice(0, 200));
                        throw { hint: STRINGS.badResponse };
                    }
                });
            })
            .then(function (data) {
                var text = ((data && data.text) || "").trim();
                log("transcript length:", text.length);
                if (!text) {
                    showError(STRINGS.noSpeech);
                    setState("idle");
                    return;
                }
                var placed = insertText(text);
                if (!placed) showError(STRINGS.insertFailed);
                setState("idle");
                hidePill();
                if (placed && shouldSend) sendFromComposer();
            })
            .catch(function (err) {
                showError((err && err.hint) || (STRINGS.asrUnreachable + ": " + (err && err.message)));
                setState("idle");
            });
    }

    /* Insert through React's controlled textarea: set the value with the
     * native setter, then fire a bubbling input event so the framework sees
     * the change. The caret lands after the inserted text; nothing is sent. */
    function insertText(text) {
        if (!textarea || !textarea.isConnected) textarea = findTextarea();
        if (!textarea) {
            warn("insert failed: no composer textarea found");
            return false;
        }
        var setter = Object.getOwnPropertyDescriptor(
            window.HTMLTextAreaElement.prototype, "value").set;
        if (!setter) {
            warn("insert failed: native value setter unavailable");
            return false;
        }
        var value = textarea.value;
        var start = typeof textarea.selectionStart === "number" ? textarea.selectionStart : value.length;
        var end = typeof textarea.selectionEnd === "number" ? textarea.selectionEnd : value.length;
        var before = value.slice(0, start);
        var after = value.slice(end);
        var sepBefore = before && !/\s$/.test(before) ? " " : "";
        var sepAfter = after && !/^\s/.test(after) ? " " : "";
        var next = before + sepBefore + text + sepAfter + after;
        setter.call(textarea, next);
        textarea.dispatchEvent(new Event("input", { bubbles: true }));
        var caret = (before + sepBefore + text).length;
        try {
            textarea.setSelectionRange(caret, caret);
            textarea.focus({ preventScroll: true });
        } catch (err) { /* selection is best effort */ }
        log("transcript inserted into the composer");
        return true;
    }

    /* ------------------------------------------------------------------ *
     * Wiring
     * ------------------------------------------------------------------ */
    /* Push-to-talk: the hold passed PTT_HOLD_MS. Recording is already running
     * (it starts on pointerdown); the pill hints that release will send.
     * While a permission prompt keeps the recorder from starting, re-check
     * briefly instead of dropping the hold. */
    function armPtt() {
        holdTimer = 0;
        if (!holdActive) return;
        if (state === "recording") {
            pttActive = true;
            if (button) button.setAttribute("data-ptt", "yes");
            log("push-to-talk armed");
            showPill(STRINGS.pttHint, "info", 0);
            return;
        }
        if (!cancelled && Date.now() - holdStartedAt < 10000) {
            holdTimer = window.setTimeout(armPtt, 100);
            return;
        }
        holdActive = false; // recording failed or was cancelled: no push-to-talk
    }

    /* Pointer flow: a press starts recording immediately; holding past
     * PTT_HOLD_MS engages push-to-talk (release transcribes and sends); a
     * quick press-and-release keeps the toggle recording running. The click
     * listener stays for keyboard activation and ignores pointer-driven
     * clicks so nothing toggles twice. */
    /* Shared press core for pointer and touch input. */
    function beginHold(pointerId) {
        holdActive = true;
        pttActive = false;
        autoSend = false;
        cancelled = false;
        holdStartedAt = Date.now();
        try { button.setPointerCapture(pointerId); } catch (err) { /* best effort */ }
        startRecording();
        holdTimer = window.setTimeout(armPtt, PTT_HOLD_MS);
    }

    function onPointerDown(event) {
        lastPointerActionAt = Date.now();
        if (event.isPrimary === false) return;
        if (event.pointerType === "mouse" && event.button !== 0) return;
        if (state === "transcribing") return;
        if (state === "recording") {
            // Pressing again while toggle recording runs stops it, like the click.
            stopRecording();
            return;
        }
        beginHold(event.pointerId);
    }

    /* Touch-only fallback for browsers without PointerEvent: same flow,
     * with the browser gesture interpretation cancelled explicitly. */
    function onTouchStart(event) {
        lastPointerActionAt = Date.now();
        if (event.touches && event.touches.length > 1) return;
        event.preventDefault();
        if (state === "transcribing") return;
        if (state === "recording") {
            stopRecording();
            return;
        }
        beginHold(undefined);
    }

    function onPointerUp() {
        if (!holdActive) return;
        lastPointerActionAt = Date.now();
        holdActive = false;
        if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
        if (!pttActive) return; // quick press: the toggle recording keeps running
        pttActive = false;
        autoSend = true;
        if (button) button.setAttribute("data-ptt", "no");
        log("push-to-talk released — transcribe and send");
        if (state === "recording") stopRecording();
        else cancelled = true; // getUserMedia still pending: discard once it resolves
    }

    function onPointerCancel() {
        if (!holdActive) return;
        holdActive = false;
        if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
        if (!pttActive) return;
        pttActive = false;
        autoSend = false;
        if (button) button.setAttribute("data-ptt", "no");
        log("push-to-talk cancelled (pointer cancel)");
        cancelled = true;
        if (state === "recording") stopRecording();
        hidePill();
    }

    // The composer's stop control while the model is busy (de + en labels).
    var STOP_LABELS = ["generierung stoppen", "stop generation", "stopp", "stop"];

    /* Auto-send after a push-to-talk release: click the composer's send
     * button once it is the active control. While the model is busy the same
     * button is the stop control (its aria-label flips), so wait briefly for
     * it to come back; if it never does, the transcript stays in the
     * composer. An unrecognized aria-label (other locale) is trusted as the
     * send control when it is enabled. */
    function sendFromComposer() {
        if (!textarea || !textarea.isConnected) textarea = findTextarea();
        if (!textarea) {
            warn("auto-send: no composer textarea found");
            showPill(STRINGS.sendBlocked, "info", 5000);
            return;
        }
        var deadline = Date.now() + 2500;
        var poll = function () {
            var send = findSendButton(textarea.getBoundingClientRect());
            if (send && !send.disabled) {
                var label = (send.getAttribute("aria-label") || "").toLowerCase().trim();
                var i;
                for (i = 0; i < STOP_LABELS.length; i++) {
                    if (label === STOP_LABELS[i]) {
                        if (Date.now() < deadline) { window.requestAnimationFrame(poll); return; }
                        warn("auto-send: model still busy; transcript stays in the composer");
                        showPill(STRINGS.sendBlocked, "info", 5000);
                        return;
                    }
                }
                log("auto-send: clicking send (aria-label:", label || "(none)", ")");
                send.click();
                return;
            }
            if (Date.now() < deadline) { window.requestAnimationFrame(poll); return; }
            warn("auto-send: send button never became clickable");
            showPill(STRINGS.sendBlocked, "info", 5000);
        };
        window.requestAnimationFrame(poll);
    }

    function onClick() {
        // Pointer events already handled presses; a click only acts for keyboard.
        if (Date.now() - lastPointerActionAt < 700) return;
        if (state === "transcribing") return;
        if (state === "recording") {
            stopRecording();
            return;
        }
        startRecording();
    }

    function boot() {
        if (document.readyState === "loading") {
            document.addEventListener("DOMContentLoaded", boot, { once: true });
            return;
        }
        if (!document.body) return;
        if (DEBUG) log("debug mode on — console logs are active");
        loadLocale();
        warmupPermission();
        attachLoop();
        ensureObserver();
        setInterval(attachLoop, 2000); // safety net against missed mutations
    }

    boot();
})();