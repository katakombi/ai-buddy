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
        placeholder: "Placeholder image (stub)"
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
                if (changed && overlay) renderOverlay();
            }).catch(function () { /* English fallback stays */ });
        }
    }

    var overlay = null;
    var currentHref = null;

    function ensureStyle() {
        if (document.getElementById("aib-imgview-style")) return;
        var style = document.createElement("style");
        style.id = "aib-imgview-style";
        style.textContent =
            ".aib-img-overlay{position:fixed;inset:0;z-index:100;display:flex;" +
            "align-items:center;justify-content:center;background:rgba(0,0,0,.65);" +
            "backdrop-filter:blur(2px);}" +
            ".aib-img-box{display:flex;flex-direction:column;gap:8px;max-width:92vw;}" +
            ".aib-img-box img{max-width:92vw;max-height:78vh;border-radius:12px;" +
            "border:1px solid var(--border, #444);object-fit:contain;background:#000;}" +
            ".aib-img-bar{display:flex;gap:8px;justify-content:flex-end;}" +
            ".aib-img-bar a,.aib-img-bar button{font:inherit;font-size:13px;padding:6px 12px;" +
            "border-radius:8px;border:1px solid var(--border, #555);cursor:pointer;" +
            "background:var(--secondary, #333);color:var(--secondary-foreground, #eee);" +
            "text-decoration:none;}" +
            ".aib-img-bar a:hover,.aib-img-bar button:hover{filter:brightness(1.15);}";
        document.head.appendChild(style);
    }

    function renderOverlay() {
        if (!overlay || !currentHref) return;
        overlay.textContent = "";
        var box = document.createElement("div");
        box.className = "aib-img-box";
        var img = document.createElement("img");
        img.src = currentHref;
        img.alt = STRINGS.placeholder;
        var bar = document.createElement("div");
        bar.className = "aib-img-bar";
        var download = document.createElement("a");
        download.href = currentHref + (currentHref.indexOf("?") === -1 ? "?" : "&") +
            "download=1";
        download.download = "";
        download.textContent = STRINGS.download;
        var close = document.createElement("button");
        close.type = "button";
        close.textContent = STRINGS.close;
        close.addEventListener("click", closeLightbox);
        bar.appendChild(download);
        bar.appendChild(close);
        box.appendChild(img);
        box.appendChild(bar);
        overlay.appendChild(box);
        overlay.setAttribute("aria-label", STRINGS.openImage);
    }

    function openLightbox(href) {
        ensureStyle();
        currentHref = href;
        if (!overlay) {
            overlay = document.createElement("div");
            overlay.className = "aib-img-overlay";
            overlay.addEventListener("click", function (event) {
                if (event.target === overlay) closeLightbox();
            });
            document.body.appendChild(overlay);
        }
        renderOverlay();
    }

    function closeLightbox() {
        currentHref = null;
        if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
    }

    document.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && overlay) closeLightbox();
    });

    document.addEventListener("click", function (event) {
        var target = event.target;
        if (!target || typeof target.closest !== "function") return;
        var link = target.closest('a[href*="/img/"]');
        if (!link) return;
        var href = link.getAttribute("href") || "";
        if (href.indexOf("/img/") === -1) return;
        event.preventDefault();
        openLightbox(href);
    }, true);
})();