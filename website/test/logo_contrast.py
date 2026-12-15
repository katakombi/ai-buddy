#!/usr/bin/env python3
"""Logo contrast and bubble-distinction check across all 12 theme combinations.

Task 17.2 acceptance: the operator-provided AI-Buddy logo derives its colors
from the active HyoAI tokens, so recognizability must hold for every skin and
both display modes. This script drives headless chromium (existing tooling, no
new test frameworks): each combination renders the logo against the generated
theme.css; the page script reads the computed (resolved rgb) fills, computes
WCAG-style contrast ratios and writes a verdict block that --dump-dom captures.

Checked relations and thresholds:
  face vs intersection      >= 4.5   (task: sufficient face contrast)
  large bubble vs background >= 3.0   (non-text contrast standard)
  small bubble vs background >= 1.5   (bubble silhouette visible)
  large vs small bubble      >= 1.25  (bubbles distinguishable)
  overlap vs small bubble    >= 1.25  (intersection distinguishable)

Run:
    python3 website/test/logo_contrast.py [--dist website/dist]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "website"))
import build  # noqa: E402  (website/build.py, stdlib only)

SKINS = ["flat", "soft", "contrast", "warm", "forest", "dim"]
MODES = ["light", "dark"]

THRESHOLDS = {
    "face_vs_overlap": 4.5,
    "large_vs_background": 3.0,
    "small_vs_background": 1.5,
    "large_vs_small": 1.25,
    "overlap_vs_small": 1.25,
}

PAGE_TEMPLATE = """<!doctype html>
<html data-skin="{skin}"{dark_attr}>
<head>
<meta charset="utf-8">
<link rel="stylesheet" href="file://{theme_css}">
</head>
<body>
{logo}
<div id="bgprobe" style="background:var(--background)"></div>
<pre id="out"></pre>
<script>
(function () {{
    var uses = document.querySelectorAll("svg use[fill]");
    var face = document.querySelector("svg g");
    /* Chromium serializes computed colors in their source color space
     * (oklch/lab), so every color is normalized through the canvas
     * pipeline before the ratios are computed. */
    var canvas = document.createElement("canvas");
    canvas.width = 1;
    canvas.height = 1;
    var ctx = canvas.getContext("2d");
    function parse(color) {{
        ctx.clearRect(0, 0, 1, 1);
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, 1, 1);
        var d = ctx.getImageData(0, 0, 1, 1).data;
        return [d[0], d[1], d[2]];
    }}
    function lum(p) {{
        var f = p.map(function (v) {{
            v /= 255;
            return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
        }});
        return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2];
    }}
    function ratio(a, b) {{
        var l1 = lum(a);
        var l2 = lum(b);
        var hi = Math.max(l1, l2);
        var lo = Math.min(l1, l2);
        return (hi + 0.05) / (lo + 0.05);
    }}
    var large = parse(getComputedStyle(uses[0]).fill);
    var small = parse(getComputedStyle(uses[1]).fill);
    var overlap = parse(getComputedStyle(uses[2]).fill);
    var faceColor = parse(getComputedStyle(face).fill);
    var background = parse(getComputedStyle(document.getElementById("bgprobe")).backgroundColor);
    var result = {{
        face_vs_overlap: ratio(faceColor, overlap),
        large_vs_background: ratio(large, background),
        small_vs_background: ratio(small, background),
        large_vs_small: ratio(large, small),
        overlap_vs_small: ratio(overlap, small)
    }};
    document.getElementById("out").textContent = JSON.stringify(result);
}})();
</script>
</body>
</html>
"""


def _chromium() -> str:
    for candidate in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "chromium"):
        path = shutil.which(candidate) or (candidate if Path(candidate).is_file() else None)
        if path:
            return path
    raise SystemExit("headless chromium not found; logo contrast check unavailable")


def _run_combo(chromium: str, page_path: Path, html: str) -> dict:
    page_path.write_text(html, encoding="utf-8")
    proc = subprocess.run(
        [chromium, "--headless", "--disable-gpu", "--no-sandbox",
         "--virtual-time-budget=2000", "--dump-dom", page_path.as_uri()],
        capture_output=True, text=True, timeout=120,
    )
    match = re.search(r'<pre id="out">(\{.*?\})</pre>', proc.stdout, re.S)
    if not match:
        raise SystemExit(
            f"chromium produced no verdict for the probe page:\n{proc.stdout[:800]}"
        )
    return json.loads(match.group(1))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dist", default=str(REPO_ROOT / "website" / "dist"))
    args = parser.parse_args(argv)

    dist = Path(args.dist)
    theme_css = dist / "website-assets" / "theme.css"
    if not theme_css.is_file():
        raise SystemExit(f"missing {theme_css}; run python3 website/build.py first")
    logo = build.logo_svg("probe", "md", REPO_ROOT)
    chromium = _chromium()

    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        page_path = Path(tmp) / "probe.html"
        for skin in SKINS:
            for mode in MODES:
                html = PAGE_TEMPLATE.format(
                    skin=skin,
                    dark_attr=' class="dark"' if mode == "dark" else "",
                    theme_css=theme_css,
                    logo=logo,
                )
                result = _run_combo(chromium, page_path, html)
                bad = [
                    name for name, minimum in THRESHOLDS.items()
                    if result[name] < minimum
                ]
                status = "ok" if not bad else "FAIL " + ",".join(bad)
                if bad:
                    failures += 1
                print(
                    f"{skin:<9} {mode:<6} "
                    + " ".join(f"{k}={v:.2f}" for k, v in result.items())
                    + f"  -> {status}"
                )
    if failures:
        print(f"logo contrast check FAILED in {failures} combination(s)")
        return 1
    print("logo contrast check ok: all 12 combinations meet the thresholds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())