/* AIBuddy voice input: injects a mic button into the chat composer.
 *
 * Served by hyoai-serve.py (--mic) and referenced from an injected script tag:
 *   <script src="/mic/mic.js" defer
 *           data-asr="/asr/v1/audio/transcriptions" data-max-seconds="60">
 * The HyoAI source and build are never modified; everything here is added at
 * runtime from the proxy. The transcript lands in the composer textarea
 * (React-safe via the native value setter + input event) and is NOT sent
 * automatically.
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
        start: "Start voice recording",
        stop: "stop recording and transcribe",
        recording: "recording — click to stop, Esc cancels",
        transcribing: "transcribing …",
        seconds: "s",
        noSpeech: "no speech recognized",
        micDenied: "microphone access denied",
        micMissing: "no microphone found",
        noKey: "enter the API key under Settings first",
        asrUnreachable: "transcription service unreachable",
        failed: "transcription failed",
        insecure: "microphone needs https or localhost",
        unsupported: "this browser cannot record audio"
    };

    function loadLocale() {
        var script = document.currentScript;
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
            // Refresh whatever is already on screen with the new language.
            if (state === "idle") {
                setState("idle");
            } else if (state === "recording") {
                setState("recording");
            } else if (state === "transcribing") {
                setState("transcribing");
            }
        }).catch(function () { /* keep the English fallbacks */ });
    }

    var script = document.currentScript;
    var asrUrl = (script && script.getAttribute("data-asr")) ||
        "/asr/v1/audio/transcriptions";
    var maxSeconds = parseInt((script && script.getAttribute("data-max-seconds")) || "60", 10);
    if (!(maxSeconds > 0)) maxSeconds = 60;

    var ICON_MIC = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" ' +
        'fill="currentColor"><path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 ' +
        '0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 ' +
        '11h-2z"/></svg>';
    var ICON_STOP = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" ' +
        'fill="currentColor"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>';

    /* ------------------------------------------------------------------ *
     * State
     * ------------------------------------------------------------------ */
    var state = "idle"; // idle | recording | transcribing
    var stream = null;
    var recorder = null;
    var chunks = [];
    var cancelled = false;
    var timerId = 0;
    var startedAt = 0;
    var button = null;
    var timerBadge = null;
    var textarea = null;
    var errorTimeout = 0;
    var observer = null;
    var repositionScheduled = false;

    /* ------------------------------------------------------------------ *
     * Styles (injected once; keeps the button self-contained)
     * ------------------------------------------------------------------ */
    function ensureStyles() {
        if (document.getElementById("aib-mic-style")) return;
        var css = [
            ".aib-mic-btn{position:fixed;z-index:9999;display:flex;align-items:center;",
            "gap:6px;height:42px;min-width:42px;padding:0 10px;border-radius:21px;border:",
            "1px solid rgba(127,127,127,.45);background:rgba(127,127,127,.16);color:inherit;",
            "cursor:pointer;font:inherit;line-height:1;transition:background .15s,border-color .15s;",
            "-webkit-tap-highlight-color:transparent}",
            ".aib-mic-btn:hover{background:rgba(127,127,127,.28)}",
            ".aib-mic-btn:focus-visible{outline:2px solid currentColor;outline-offset:2px}",
            ".aib-mic-btn[data-state=recording]{background:#c62828;border-color:#c62828;",
            "color:#fff;animation:aib-mic-pulse 1.2s ease-in-out infinite}",
            ".aib-mic-btn[data-state=transcribing]{background:rgba(127,127,127,.3);cursor:wait}",
            ".aib-mic-badge{font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}",
            ".aib-mic-spinner{width:18px;height:18px;border-radius:50%;border:2px solid",
            "rgba(127,127,127,.35);border-top-color:currentColor;animation:aib-mic-spin .8s linear infinite}",
            "@keyframes aib-mic-pulse{0%,100%{box-shadow:0 0 0 0 rgba(198,40,40,.45)}",
            "50%{box-shadow:0 0 0 7px rgba(198,40,40,0)}}",
            "@keyframes aib-mic-spin{to{transform:rotate(360deg)}}"
        ].join("");
        var style = document.createElement("style");
        style.id = "aib-mic-style";
        style.textContent = css;
        document.head.appendChild(style);
    }

    /* ------------------------------------------------------------------ *
     * API key discovery: HyoAI stores the key the owner typed under
     * Settings -> Models as a differential config override in lc:config.
     * ------------------------------------------------------------------ */
    function findApiKey() {
        try {
            var raw = localStorage.getItem("lc:config");
            if (!raw) return null;
            var cfg = JSON.parse(raw);
            var models = (cfg && Array.isArray(cfg.models)) ? cfg.models : [];
            var def = cfg && cfg.defaultModel;
            var i;
            for (i = 0; i < models.length; i++) {
                if (models[i] && def && models[i].id === def && models[i].apiKey) {
                    return models[i].apiKey;
                }
            }
            for (i = 0; i < models.length; i++) {
                if (models[i] && models[i].apiKey) return models[i].apiKey;
            }
        } catch (err) { /* unreadable storage: fall through to no key */ }
        return null;
    }

    /* ------------------------------------------------------------------ *
     * Button lifecycle
     * ------------------------------------------------------------------ */
    function ensureButton() {
        if (button && button.isConnected) return;
        ensureStyles();
        button = document.createElement("button");
        button.type = "button";
        button.className = "aib-mic-btn";
        button.setAttribute("data-state", "idle");
        button.setAttribute("aria-label", STRINGS.start);
        button.setAttribute("aria-pressed", "false");
        button.title = STRINGS.start;
        button.innerHTML = ICON_MIC + '<span class="aib-mic-badge" hidden></span>';
        timerBadge = button.querySelector(".aib-mic-badge");
        button.addEventListener("click", onClick);
        document.body.appendChild(button);
        reposition();
    }

    function removeButton() {
        if (button) {
            if (state !== "idle") stopEverything();
            button.remove();
            button = null;
            timerBadge = null;
        }
    }

    function reposition() {
        if (!button || !textarea || !textarea.isConnected) return;
        var rect = textarea.getBoundingClientRect();
        // Sit inside the composer's bottom-right corner, clear of the send row.
        var top = rect.bottom - 48;
        var left = rect.right - 54;
        if (top < 8) top = 8;
        if (left < 8) left = 8;
        button.style.top = top + "px";
        button.style.left = left + "px";
    }

    function scheduleReposition() {
        if (repositionScheduled) return;
        repositionScheduled = true;
        requestAnimationFrame(function () {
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
        var icon = button.firstChild;
        var label, title;
        if (next === "recording") {
            icon.outerHTML = ICON_STOP;
            label = STRINGS.recording;
            title = STRINGS.stop;
        } else if (next === "transcribing") {
            icon.outerHTML = '<span class="aib-mic-spinner"></span>';
            label = STRINGS.transcribing;
            title = STRINGS.transcribing;
        } else {
            icon.outerHTML = ICON_MIC;
            label = STRINGS.start;
            title = STRINGS.start;
        }
        button.setAttribute("aria-label", label);
        button.title = title;
        if (timerBadge) timerBadge.hidden = next !== "recording";
    }

    function showError(message) {
        if (!button) return;
        if (errorTimeout) clearTimeout(errorTimeout);
        button.title = message;
        button.setAttribute("aria-label", message);
        if (timerBadge) {
            timerBadge.hidden = false;
            timerBadge.textContent = message;
        }
        errorTimeout = setTimeout(function () {
            errorTimeout = 0;
            setState(state === "recording" ? "recording" : "idle");
            if (timerBadge && state !== "recording") timerBadge.hidden = true;
        }, 4000);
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
        navigator.mediaDevices.getUserMedia({ audio: true }).then(function (media) {
            stream = media;
            cancelled = false;
            chunks = [];
            var mimeType = pickMimeType();
            recorder = mimeType ? new MediaRecorder(media, { mimeType: mimeType })
                                : new MediaRecorder(media);
            recorder.ondataavailable = function (event) {
                if (event.data && event.data.size) chunks.push(event.data);
            };
            recorder.onstop = function () {
                releaseStream();
                if (cancelled) {
                    cancelled = false;
                    setState("idle");
                    return;
                }
                upload();
            };
            recorder.start(250);
            startedAt = Date.now();
            setState("recording");
            timerId = setInterval(tick, 1000);
            document.addEventListener("keydown", onEsc, true);
        }).catch(function (err) {
            releaseStream();
            var name = err && err.name;
            showError(name === "NotFoundError" ? STRINGS.micMissing : STRINGS.micDenied);
        });
    }

    function tick() {
        var elapsed = Math.floor((Date.now() - startedAt) / 1000);
        if (timerBadge) timerBadge.textContent = elapsed + STRINGS.seconds;
        if (elapsed >= maxSeconds) stopRecording();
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
    }

    /* ------------------------------------------------------------------ *
     * Upload and insertion
     * ------------------------------------------------------------------ */
    function upload() {
        setState("transcribing");
        var blob;
        try {
            blob = new Blob(chunks, { type: (recorder && recorder.mimeType) || "audio/webm" });
        } catch (err) {
            showError(STRINGS.failed);
            setState("idle");
            return;
        }
        chunks = [];
        recorder = null;
        if (!blob.size) {
            showError(STRINGS.noSpeech);
            setState("idle");
            return;
        }
        var mime = blob.type || "";
        var ext = mime.indexOf("webm") !== -1 ? "webm"
                : mime.indexOf("mp4") !== -1 ? "mp4"
                : mime.indexOf("ogg") !== -1 ? "ogg" : "wav";
        var form = new FormData();
        form.append("file", blob, "mic." + ext);
        form.append("response_format", "json");
        var headers = {};
        var key = findApiKey();
        if (key) headers["Authorization"] = "Bearer " + key;
        fetch(asrUrl, { method: "POST", body: form, headers: headers })
            .then(function (resp) {
                if (resp.status === 401) throw { hint: STRINGS.noKey };
                if (!resp.ok) throw { hint: STRINGS.failed + " (" + resp.status + ")" };
                return resp.json();
            })
            .then(function (data) {
                var text = ((data && data.text) || "").trim();
                if (!text) {
                    showError(STRINGS.noSpeech);
                    setState("idle");
                    return;
                }
                insertText(text);
                setState("idle");
            })
            .catch(function (err) {
                showError((err && err.hint) || STRINGS.asrUnreachable);
                setState("idle");
            });
    }

    /* Insert through React's controlled textarea: set the value with the
     * native setter, then fire a bubbling input event so the framework sees
     * the change. The caret lands after the inserted text; nothing is sent. */
    function insertText(text) {
        if (!textarea || !textarea.isConnected) textarea = findTextarea();
        if (!textarea) return;
        var setter = Object.getOwnPropertyDescriptor(
            window.HTMLTextAreaElement.prototype, "value").set;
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
    }

    /* ------------------------------------------------------------------ *
     * Wiring
     * ------------------------------------------------------------------ */
    function onClick() {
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
        loadLocale();
        attachLoop();
        ensureObserver();
        setInterval(attachLoop, 2000); // safety net against missed mutations
    }

    boot();
})();