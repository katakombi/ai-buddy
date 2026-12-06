/*
 * AIBuddy image viewer (proxy-injected, no hyoai changes).
 *
 * hyoai renders tool-result markdown as untrusted text, so generated images
 * appear as links. This script upgrades those links: clicking a link to an
 * /img/... path opens a lightbox with the image and a download button. The
 * script owns its own DOM only and never touches the React tree.
 *
 * Locale: German strings come from strings.de.json next to this script;
 * English strings below are the fallback.
 */
(function () {
    "use strict";

    var STRINGS = {
        close: "Close",
        download: "Download",
        openImage: "Open generated image",
        placeholder: "Placeholder image (stub)",
        inlineImage: "Generated image",
        generating: "Generating image: ",
        pending: "Generating...",
        failed: "Generation failed",
        timeout: "Timed out waiting for the image",
        phase_idle_wait: "Waiting for the LLM model to become free...",
        phase_shrink: "Freeing video memory...",
        phase_start: "Starting the image studio...",
        phase_generate: "Generating image...",
        phase_copy: "Saving the image...",
        phase_restore: "Restoring video memory..."
    };

    var script = document.currentScript ||
        document.querySelector('script[src*="imgview.js"]');
    if (script) {
        var catalogUrl = null;
        try {
            catalogUrl = new URL("strings.de.json", script.src);
        } catch (err) {
            catalogUrl = null;
        }
        if (catalogUrl) {
            fetch(catalogUrl.href, {cache: "no-store"}).then(function (resp) {
                if (!resp.ok) return null;
                return resp.json();
            }).then(function (catalog) {
                if (!catalog || typeof catalog !== "object") return;
                var changed = false;
                Object.keys(STRINGS).forEach(function (key) {
                    if (typeof catalog[key] === "string") {
                        STRINGS[key] = catalog[key];
                        changed = true;
                    }
                });
                if (changed) {
                    if (overlay) renderOverlay();
                    refreshPending();
                }
            }).catch(function () { /* English fallback stays */ });
        }
    }

    var overlay = null;
    var currentHref = null;
    var pollTimer = null;
    var pollingId = null;

    function ensureStyle() {
        if (document.getElementById("aib-imgview-style")) return;
        var style = document.createElement("style");
        style.id = "aib-imgview-style";
        style.textContent =
            ".aib-img-overlay{position:fixed;inset:0;z-index:100;display:flex;" +
            "align-items:center;justify-content:center;background:rgba(0,0,0,.85);" +
            "backdrop-filter:blur(2px);}" +
            "body.aib-img-open img.aib-img-inline{visibility:hidden;}" +
            ".aib-img-box{display:flex;flex-direction:column;gap:8px;max-width:92vw;}" +
            ".aib-img-box img{max-width:92vw;max-height:78vh;border-radius:12px;" +
            "border:1px solid var(--border, #444);object-fit:contain;background:#000;}" +
            ".aib-img-bar{display:flex;gap:8px;justify-content:flex-end;}" +
            ".aib-img-bar a,.aib-img-bar button{font:inherit;font-size:13px;padding:6px 12px;" +
            "border-radius:8px;border:1px solid var(--border, #555);cursor:pointer;" +
            "background:var(--secondary, #333);color:var(--secondary-foreground, #eee);" +
            "text-decoration:none;}" +
            ".aib-img-bar a:hover,.aib-img-bar button:hover{filter:brightness(1.15);}" +
            ".aib-img-status{color:#eee;font-size:14px;padding:16px 20px;text-align:" +
            "center;min-width:240px;max-width:70vw;}" +
            "img.aib-img-inline{display:block;max-width:100%;margin:4px 0;" +
            "border-radius:12px;border:1px solid var(--border, #444);cursor:pointer;}" +
            "a.aib-img-pending{position:relative;display:inline-flex;align-items:center;" +
            "gap:6px;overflow:hidden;border-radius:8px;padding:4px 8px;cursor:pointer;" +
            "background:var(--secondary, #ececec);color:var(--secondary-foreground, #333);}" +
            "a.aib-img-pending .aib-shimmer-url{overflow:hidden;text-overflow:ellipsis;" +
            "white-space:nowrap;max-width:40ch;}" +
            "a.aib-img-pending::after{content:'';position:absolute;inset:0;" +
            "background:linear-gradient(90deg,transparent,rgba(255,255,255,.6),transparent);" +
            "transform:translateX(-100%);animation:aib-shimmer 1.6s linear infinite;}" +
            "@keyframes aib-shimmer{100%{transform:translateX(100%);}}";
        document.head.appendChild(style);
    }

    function phaseText(job) {
        var key = "phase_" + (job && job.phase ? job.phase : "");
        if (STRINGS[key]) return STRINGS[key];
        return STRINGS.pending;
    }

    function renderOverlay(job) {
        if (!overlay || !currentHref) return;
        overlay.textContent = "";
        var box = document.createElement("div");
        box.className = "aib-img-box";
        var ready = !job || job.status === "done";
        if (ready) {
            var img = document.createElement("img");
            img.src = (job && job.url) || currentHref;
            img.alt = STRINGS.placeholder;
            box.appendChild(img);
        } else {
            var status = document.createElement("div");
            status.className = "aib-img-status";
            status.textContent = job.status === "failed"
                ? STRINGS.failed + (job.error ? ": " + job.error : "")
                : phaseText(job);
            box.appendChild(status);
        }
        var bar = document.createElement("div");
        bar.className = "aib-img-bar";
        if (ready) {
            var download = document.createElement("a");
            download.href = currentHref + (currentHref.indexOf("?") === -1 ? "?" : "&") +
                "download=1";
            download.download = "";
            download.textContent = STRINGS.download;
            bar.appendChild(download);
        }
        var close = document.createElement("button");
        close.type = "button";
        close.textContent = STRINGS.close;
        close.addEventListener("click", closeLightbox);
        bar.appendChild(close);
        box.appendChild(bar);
        overlay.appendChild(box);
        overlay.setAttribute("aria-label", STRINGS.openImage);
    }

    function stopPolling() {
        if (pollTimer) {
            clearTimeout(pollTimer);
            pollTimer = null;
        }
        pollingId = null;
    }

    function startPolling(jobId) {
        stopPolling();
        pollingId = jobId;
        var polls = 0;
        var tick = function () {
            pollTimer = null;
            fetch("/img/" + jobId + ".json", {cache: "no-store"}).then(function (resp) {
                if (!resp.ok) return null;
                return resp.json();
            }).then(function (job) {
                if (pollingId !== jobId || !overlay) return;
                if (!job) {
                    renderOverlay(null);
                    return;
                }
                renderOverlay(job);
                if (job.status === "done" || job.status === "failed") {
                    stopPolling();
                    return;
                }
                polls += 1;
                if (polls > 240) {
                    job.status = "failed";
                    job.error = STRINGS.timeout;
                    renderOverlay(job);
                    stopPolling();
                    return;
                }
                pollTimer = setTimeout(tick, 3000);
            }).catch(function () {
                if (pollingId !== jobId || !overlay) return;
                polls += 1;
                if (polls <= 240) pollTimer = setTimeout(tick, 3000);
            });
        };
        pollTimer = setTimeout(tick, 3000);
    }

    function openLightbox(href) {
        ensureStyle();
        // Hide the inline copy while the lightbox is open: two visible copies
        // of the same image (one offset behind the backdrop) read as a bug.
        document.body.classList.add("aib-img-open");
        stopPolling();
        currentHref = href;
        if (!overlay) {
            overlay = document.createElement("div");
            overlay.className = "aib-img-overlay";
            overlay.addEventListener("click", function (event) {
                if (event.target === overlay) closeLightbox();
            });
            document.body.appendChild(overlay);
        }
        var match = href.match(/\/img\/([A-Za-z0-9._-]+?)\.png/);
        var jobId = match ? match[1] : null;
        if (!jobId) {
            renderOverlay(null);
            return;
        }
        renderOverlay({status: "pending", phase: "queued"});
        fetch("/img/" + jobId + ".json", {cache: "no-store"}).then(function (resp) {
            if (!resp.ok) return null;
            return resp.json();
        }).then(function (job) {
            if (!overlay || !currentHref) return;
            if (!job) {
                renderOverlay(null);
                return;
            }
            renderOverlay(job);
            if (job.status !== "done" && job.status !== "failed") {
                startPolling(jobId);
            }
        }).catch(function () {
            if (overlay && currentHref) renderOverlay(null);
        });
    }

    function closeLightbox() {
        stopPolling();
        document.body.classList.remove("aib-img-open");
        currentHref = null;
        if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
        // The variable must die with the element, otherwise the next open
        // would render into the detached div and show nothing.
        overlay = null;
    }

    document.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && overlay) closeLightbox();
    });

    // --------------------------------------------------------------- inline swap
    // Watch the chat for links to /img/*.png, poll the job status and replace
    // the link with a real <img> once the generation is done. React may
    // recreate the link later (conversation switch); the observer re-swaps.
    var jobs = {};

    function jobIdFromHref(href) {
        var match = href.match(/\/img\/([A-Za-z0-9._-]+?)\.png/);
        return match ? match[1] : null;
    }

    function renderPending(anchor) {
        if (anchor.getAttribute("data-aib-shimmer")) return;
        ensureStyle();
        anchor.setAttribute("data-aib-shimmer", "1");
        anchor.setAttribute("data-aib-orig", anchor.innerHTML);
        anchor.setAttribute("data-aib-origclass", anchor.className || "");
        anchor.className = "aib-img-pending";
        var label = document.createElement("span");
        label.textContent = STRINGS.generating;
        var url = document.createElement("span");
        url.className = "aib-shimmer-url";
        url.textContent = anchor.getAttribute("href") || "";
        anchor.textContent = "";
        anchor.appendChild(label);
        anchor.appendChild(url);
    }

    function refreshPending() {
        // Re-render pending anchors after the locale catalog arrived so the
        // shimmer label switches from the English fallback to the catalog.
        var anchors = document.querySelectorAll('a[data-aib-shimmer]');
        Array.prototype.forEach.call(anchors, function (anchor) {
            anchor.innerHTML = anchor.getAttribute("data-aib-orig") || "";
            anchor.className = anchor.getAttribute("data-aib-origclass") || "";
            anchor.removeAttribute("data-aib-shimmer");
        });
        scanAnchors();
    }

    function restorePending(jobId) {
        var anchors = document.querySelectorAll('a[data-aib-shimmer]');
        Array.prototype.forEach.call(anchors, function (anchor) {
            if (jobIdFromHref(anchor.getAttribute("href") || "") !== jobId) return;
            anchor.innerHTML = anchor.getAttribute("data-aib-orig") || "";
            anchor.className = anchor.getAttribute("data-aib-origclass") || "";
            anchor.removeAttribute("data-aib-shimmer");
            anchor.removeAttribute("data-aib-orig");
            anchor.removeAttribute("data-aib-origclass");
        });
    }

    function swapToImage(jobId, url) {
        var anchors = document.querySelectorAll('a[href*="/img/"]');
        Array.prototype.forEach.call(anchors, function (anchor) {
            // Never touch the lightbox's own download link or anything inside
            // the overlay: only message links get swapped.
            if (anchor.closest(".aib-img-overlay")) return;
            var href = anchor.getAttribute("href") || "";
            if (href.indexOf("download=1") !== -1) return;
            if (jobIdFromHref(href) !== jobId) return;
            var img = document.createElement("img");
            img.src = url;
            img.alt = STRINGS.inlineImage;
            img.className = "aib-img-inline";
            img.setAttribute("data-aib-img", jobId);
            if (anchor.parentNode) anchor.parentNode.replaceChild(img, anchor);
        });
    }

    function watchJob(jobId, anchor) {
        var entry = jobs[jobId];
        if (!entry) entry = jobs[jobId] = {polls: 0, timer: null, status: "pending"};
        if (entry.status === "done") {
            swapToImage(jobId, entry.url);
            return;
        }
        if (entry.status === "failed") {
            if (anchor) restorePending(jobId);
            return;
        }
        if (anchor) renderPending(anchor);
        if (entry.timer) return;
        var schedule = function () {
            entry.polls += 1;
            if (entry.polls > 240) {
                entry.status = "failed";
                restorePending(jobId);
                return;
            }
            entry.timer = setTimeout(tick, 3000);
        };
        var tick = function () {
            entry.timer = null;
            fetch("/img/" + jobId + ".json", {cache: "no-store"}).then(function (resp) {
                if (!resp.ok) return null;
                return resp.json();
            }).then(function (job) {
                if (!job) {
                    schedule();
                    return;
                }
                entry.status = job.status;
                if (job.status === "done") {
                    entry.url = job.url || ("/img/" + jobId + ".png");
                    swapToImage(jobId, entry.url);
                    return;
                }
                if (job.status === "failed") return;
                schedule();
            }).catch(function () {
                schedule();
            });
        };
        tick();
    }

    function scanAnchors() {
        var anchors = document.querySelectorAll('a[href*="/img/"]');
        Array.prototype.forEach.call(anchors, function (anchor) {
            if (anchor.closest(".aib-img-overlay")) return;
            var jobId = jobIdFromHref(anchor.getAttribute("href") || "");
            if (jobId) watchJob(jobId, anchor);
        });
    }

    var observer = new MutationObserver(scanAnchors);
    function startObserver() {
        observer.observe(document.body, {childList: true, subtree: true});
        scanAnchors();
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", startObserver);
    } else {
        startObserver();
    }

    document.addEventListener("click", function (event) {
        var target = event.target;
        if (!target || typeof target.closest !== "function") return;
        var link = target.closest('a[href*="/img/"], img[data-aib-img]');
        if (!link) return;
        // The download link inside the lightbox must run its browser default;
        // preventDefault here would cancel the download entirely.
        if (link.closest(".aib-img-overlay")) return;
        var href;
        if (link.tagName === "IMG") {
            href = "/img/" + link.getAttribute("data-aib-img") + ".png";
        } else {
            href = link.getAttribute("href") || "";
        }
        if (href.indexOf("/img/") === -1) return;
        event.preventDefault();
        openLightbox(href);
    }, true);
})();