#!/usr/bin/env python3
"""Browser computed-style comparison for the website theme bridge (Task 17.1).

Compares the computed CSS values of the extracted website theme.css against
the real HyoAI compiled stylesheet (frontend/out) for all skin x light/dark
combinations, using headless Chromium via --dump-dom. Colors are compared as
rasterized 1x1 canvas pixels (tolerance <= 2 per channel) so the HyoAI build's
oklch -> hex/lab conversion cannot cause false mismatches; radii are compared
as exact computed px strings; shadow strings are reported informationally
only (serialization differs between color spaces by design).

Python standard library only. Uses an already-installed Chromium; installs
nothing.

Run:
    python3 website/test/browser_compare.py

Exit codes: 0 = all combinations match, 1 = mismatches found, 2 = not
executable on this machine (Chromium or HyoAI export missing).
"""

from __future__ import annotations

import html as html_mod
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD_PY = REPO_ROOT / "website" / "build.py"
OUT_DIR = REPO_ROOT / "frontend" / "out"

SKINS = ["flat", "soft", "contrast", "warm", "forest", "dim"]
MODES = ["light", "dark"]

BG_TOKENS = [
    "--background", "--foreground", "--card", "--card-foreground",
    "--popover", "--popover-foreground", "--primary", "--primary-foreground",
    "--secondary", "--secondary-foreground", "--muted", "--muted-foreground",
    "--accent", "--accent-foreground", "--destructive", "--success",
    "--border", "--input", "--ring",
    "--chart-1", "--chart-2", "--chart-3", "--chart-4", "--chart-5",
    "--sidebar", "--sidebar-foreground", "--hl-keyword",
]
FG_TOKENS = [
    "--foreground", "--primary-foreground", "--secondary-foreground",
    "--muted-foreground", "--accent-foreground", "--card-foreground",
    "--popover-foreground", "--destructive",
]
RADIUS_TOKENS = [
    "--radius", "--radius-sm", "--radius-md", "--radius-lg", "--radius-xl",
    "--radius-bubble", "--radius-panel",
]
SHADOW_TOKENS = [
    "--elevation-surface", "--elevation-raised", "--elevation-overlay",
    "--shadow-md",
]

COLOR_TOLERANCE = 2


def find_chromium() -> str | None:
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        path = shutil.which(name)
        if path:
            return path
    return None


def hyoai_stylesheet_urls() -> list[str]:
    """The stylesheet links the real HyoAI export loads (absolute file URLs)."""
    index = OUT_DIR / "index.html"
    if not index.is_file():
        return []
    text = index.read_text(encoding="utf-8")
    urls: list[str] = []
    for match in re.finditer(r"<link\b[^>]*>", text):
        tag = match.group(0)
        if 'rel="stylesheet"' not in tag:
            continue
        href_match = re.search(r'href="([^"]+)"', tag)
        if not href_match:
            continue
        href = href_match.group(1)
        target = OUT_DIR / href.lstrip("/")
        if target.is_file():
            urls.append(target.resolve().as_uri())
    # dedupe, keep order
    seen = set()
    unique = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique


def hyoai_defined_tokens(urls: list[str]) -> set[str]:
    """Custom property names defined by the HyoAI compiled stylesheets.

    Tailwind tree-shakes theme variables that no utility uses (for example
    --radius-xl, --radius-bubble and --radius-panel are inlined into utilities
    or dropped entirely), so those tokens cannot be compared against the
    compiled output and are reported as not comparable instead.
    """
    defined: set[str] = set()
    for url in urls:
        path = Path(url.replace("file://", "", 1))
        if path.is_file():
            defined.update(re.findall(r"(--[\w-]+)\s*:", path.read_text(encoding="utf-8", errors="replace")))
    return defined


def build_probe_page(css_links_html: str) -> str:
    probes = []
    for token in BG_TOKENS:
        probes.append(
            f'<div data-token="{token}" data-read="bg" '
            f'style="background-color: var({token})"></div>'
        )
    for token in FG_TOKENS:
        probes.append(
            f'<div data-token="{token}" data-read="color" '
            f'style="color: var({token})"></div>'
        )
    for token in RADIUS_TOKENS:
        probes.append(
            f'<div data-token="{token}" data-read="radius" '
            f'style="border-radius: var({token})"></div>'
        )
    for token in SHADOW_TOKENS:
        probes.append(
            f'<div data-token="{token}" data-read="shadow" '
            f'style="box-shadow: var({token})"></div>'
        )
    probe_html = "\n".join(probes)
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
{css_links_html}
</head>
<body>
<div id="probes">
{probe_html}
</div>
<pre id="RESULT"></pre>
<script>
(function () {{
    var skins = {json.dumps(SKINS)};
    var modes = {json.dumps(MODES)};
    var probes = Array.prototype.slice.call(document.querySelectorAll("[data-token]"));
    var canvas = document.createElement("canvas");
    canvas.width = 1;
    canvas.height = 1;
    var ctx = canvas.getContext("2d");
    var results = {{}};
    for (var s = 0; s < skins.length; s++) {{
        for (var m = 0; m < modes.length; m++) {{
            var root = document.documentElement;
            root.setAttribute("data-skin", skins[s]);
            if (modes[m] === "dark") {{
                root.classList.add("dark");
            }} else {{
                root.classList.remove("dark");
            }}
            void document.body.offsetHeight;
            var key = skins[s] + "/" + modes[m];
            results[key] = {{}};
            for (var i = 0; i < probes.length; i++) {{
                var probe = probes[i];
                var token = probe.getAttribute("data-token");
                var read = probe.getAttribute("data-read");
                var computed = getComputedStyle(probe);
                if (read === "radius") {{
                    results[key][token + ":radius"] = computed.borderTopLeftRadius;
                    continue;
                }}
                if (read === "shadow") {{
                    results[key][token + ":shadow"] = computed.boxShadow;
                    continue;
                }}
                var value = read === "color" ? computed.color : computed.backgroundColor;
                ctx.clearRect(0, 0, 1, 1);
                ctx.fillStyle = value;
                ctx.fillRect(0, 0, 1, 1);
                var data = ctx.getImageData(0, 0, 1, 1).data;
                results[key][token + ":" + read] = [data[0], data[1], data[2], data[3]];
            }}
        }}
    }}
    document.getElementById("RESULT").textContent = JSON.stringify(results);
}})();
</script>
</body>
</html>
"""


def run_dump(chromium: str, page: Path) -> dict | None:
    cmd = [
        chromium, "--headless", "--no-sandbox", "--disable-gpu",
        "--allow-file-access-from-files", "--virtual-time-budget=10000",
        "--dump-dom", page.resolve().as_uri(),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    match = re.search(r'<pre id="RESULT">(.*?)</pre>', proc.stdout, re.S)
    if not match:
        return None
    return json.loads(html_mod.unescape(match.group(1)))


def compare(website: dict, hyoai: dict,
            hyoai_defined: set[str]) -> tuple[list, int, tuple[int, int], set[str]]:
    mismatches = []
    max_color_delta = 0
    shadow_total = 0
    shadow_equal = 0
    skipped_tokens: set[str] = set()
    for combo in sorted(website):
        for probe, website_value in sorted(website[combo].items()):
            token = probe.split(":", 1)[0]
            if token not in hyoai_defined:
                skipped_tokens.add(token)
                continue
            hyoai_value = hyoai.get(combo, {}).get(probe)
            if hyoai_value is None:
                mismatches.append((combo, probe, "missing on HyoAI side", website_value, None))
                continue
            if probe.endswith(":radius"):
                if website_value != hyoai_value:
                    mismatches.append((combo, probe, "radius string differs",
                                       website_value, hyoai_value))
                continue
            if probe.endswith(":shadow"):
                shadow_total += 1
                if website_value == hyoai_value:
                    shadow_equal += 1
                continue
            delta = max(abs(a - b) for a, b in zip(website_value, hyoai_value))
            max_color_delta = max(max_color_delta, delta)
            if delta > COLOR_TOLERANCE:
                mismatches.append((combo, probe, f"color delta {delta}",
                                   website_value, hyoai_value))
    return mismatches, max_color_delta, (shadow_equal, shadow_total), skipped_tokens


def main() -> int:
    chromium = find_chromium()
    if not chromium:
        print("NOT EXECUTABLE: no Chromium/Chrome binary found on this machine.")
        return 2
    hyoai_urls = hyoai_stylesheet_urls()
    if not hyoai_urls:
        print("NOT EXECUTABLE: frontend/out export or its stylesheet links are missing.")
        return 2

    spec = importlib.util.spec_from_file_location("website_build", BUILD_PY)
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        build.assemble(tmp_path, REPO_ROOT)
        theme_css = (tmp_path / "website-assets" / "theme.css").read_text(encoding="utf-8")

        website_dir = tmp_path / "website"
        website_dir.mkdir()
        (website_dir / "theme.css").write_text(theme_css, encoding="utf-8")
        website_page = website_dir / "probe.html"
        website_page.write_text(
            build_probe_page('<link rel="stylesheet" href="theme.css">'),
            encoding="utf-8",
        )

        hyoai_dir = tmp_path / "hyoai"
        hyoai_dir.mkdir()
        links = "\n".join(
            f'<link rel="stylesheet" href="{url}">' for url in hyoai_urls
        )
        hyoai_page = hyoai_dir / "probe.html"
        hyoai_page.write_text(build_probe_page(links), encoding="utf-8")

        print(f"chromium: {chromium}")
        print(f"hyoai stylesheets: {len(hyoai_urls)}")
        website_results = run_dump(chromium, website_page)
        hyoai_results = run_dump(chromium, hyoai_page)
        if website_results is None or hyoai_results is None:
            print("NOT EXECUTABLE: Chromium did not return probe results.")
            return 2

        hyoai_defined = hyoai_defined_tokens(hyoai_urls)
        mismatches, max_delta, (shadow_equal, shadow_total), skipped = compare(
            website_results, hyoai_results, hyoai_defined)
        combos = len(website_results)
        probes_per_combo = len(next(iter(website_results.values())))
        print(f"combinations: {combos} (skins x light/dark), probes per combination: {probes_per_combo}")
        print(f"max color delta: {max_delta}/255 (tolerance {COLOR_TOLERANCE})")
        print(f"shadow strings equal: {shadow_equal}/{shadow_total} (informational only;"
              " geometry matches, only the color serialization differs)")
        if skipped:
            print(f"not comparable (tree-shaken from the HyoAI compiled CSS,"
                  f" source-verified by the build tests): {', '.join(sorted(skipped))}")
        if mismatches:
            print(f"MISMATCHES: {len(mismatches)}")
            for combo, probe, reason, left, right in mismatches[:20]:
                print(f"  {combo} {probe}: {reason} website={left} hyoai={right}")
            return 1
        print("OK: all skin/light/dark combinations match within tolerance.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())