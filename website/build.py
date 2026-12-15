#!/usr/bin/env python3
"""AI-Buddy website build (Task 17.1: theme bridge).

Extracts the HyoAI theme token definitions verbatim into a standalone,
browser-compatible theme.css (no Tailwind runtime, no React), injects the
build-derived skin/locale id lists into the client theme module and assembles
the local theme test page.

HyoAI stays the single source of truth for colors: token blocks are copied
byte-for-byte from frontend/app/globals.css and frontend/app/appearance/*.css,
supported skin ids are derived from frontend/types/settings.ts, and the derived
radius/shadow tokens (review finding R114) are taken from the HyoAI
`@theme inline` block. The build is deterministic: the same sources always
produce byte-identical output (no timestamps, stable ordering).

Python standard library only; no new dependencies. Generated files land in
website/dist/ and are gitignored.

Usage:
    python3 website/build.py [--out DIR]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class BuildError(Exception):
    """Raised when the HyoAI sources are missing or structurally changed."""


# --- required token sets (validation expectations, no color values) ---------
# Names only. If upstream removes or renames one of these, the build aborts
# with a clear message instead of emitting an incomplete theme.css. Additions
# pass through (the verbatim block copy keeps them).

ROOT_REQUIRED = [
    "--background", "--foreground", "--card", "--card-foreground",
    "--popover", "--popover-foreground", "--primary", "--primary-foreground",
    "--secondary", "--secondary-foreground", "--muted", "--muted-foreground",
    "--accent", "--accent-foreground", "--destructive", "--success",
    "--border", "--input", "--ring",
    "--chart-1", "--chart-2", "--chart-3", "--chart-4", "--chart-5",
    "--radius", "--bubble-radius", "--panel-radius",
    "--elevation-surface", "--elevation-raised", "--elevation-overlay",
]

DARK_REQUIRED = [
    "--background", "--foreground", "--card", "--card-foreground",
    "--popover", "--popover-foreground", "--primary", "--primary-foreground",
    "--secondary", "--secondary-foreground", "--muted", "--muted-foreground",
    "--accent", "--accent-foreground", "--destructive", "--success",
    "--border", "--input", "--ring",
    "--chart-1", "--chart-2", "--chart-3", "--chart-4", "--chart-5",
    "--elevation-surface", "--elevation-raised", "--elevation-overlay",
]

# Skin blocks override only their deltas: --destructive, --success and the
# chart colors stay at the flat :root values. The verified uniform skin token
# sets (31 light / 28 dark per skin) are the validation expectations.
SKIN_LIGHT_REQUIRED = [
    "--accent", "--accent-foreground", "--background", "--border",
    "--bubble-radius", "--card", "--card-foreground",
    "--elevation-overlay", "--elevation-raised", "--elevation-surface",
    "--foreground", "--input", "--muted", "--muted-foreground",
    "--panel-radius", "--popover", "--popover-foreground", "--primary",
    "--primary-foreground", "--radius", "--ring", "--secondary",
    "--secondary-foreground", "--sidebar", "--sidebar-accent",
    "--sidebar-accent-foreground", "--sidebar-border", "--sidebar-foreground",
    "--sidebar-primary", "--sidebar-primary-foreground", "--sidebar-ring",
]

SKIN_DARK_REQUIRED = [
    n for n in SKIN_LIGHT_REQUIRED
    if n not in ("--radius", "--bubble-radius", "--panel-radius")
]

DERIVED_REQUIRED = [
    "--radius-sm", "--radius-md", "--radius-lg", "--radius-xl",
    "--radius-2xl", "--radius-3xl", "--radius-4xl",
    "--radius-bubble", "--radius-panel",
    "--shadow-surface", "--shadow-raised", "--shadow-overlay",
    "--shadow-2xs", "--shadow-xs", "--shadow-sm", "--shadow-md",
    "--shadow-lg", "--shadow-xl", "--shadow-2xl",
]


def _block_names(block: str) -> set[str]:
    return set(re.findall(r"(--[\w-]+)\s*:", block))


def _require(names: set[str], required: list[str], what: str) -> None:
    missing = [n for n in required if n not in names]
    if missing:
        raise BuildError(
            f"{what} does not define required token(s): {', '.join(missing)}. "
            "The HyoAI theme structure changed; update website/build.py or the "
            "extraction accordingly."
        )


def _extract_block(css: str, selector: str, source: str) -> str:
    """Return the verbatim top-level `selector { ... }` block.

    Targeted extraction, not a general CSS parser: the selector must appear at
    the start of a line, the block must be flat (no nested braces, no
    at-rules) and must occur exactly once.
    """
    pattern = re.compile(r"^" + re.escape(selector) + r"\s*\{", re.M)
    matches = list(pattern.finditer(css))
    if not matches:
        raise BuildError(f"{source}: no block for selector {selector!r}")
    if len(matches) > 1:
        raise BuildError(
            f"{source}: selector {selector!r} occurs {len(matches)} times; "
            "expected exactly one (upstream structure changed?)"
        )
    start = matches[0].start()
    brace = css.index("{", start)
    depth = 0
    i = brace
    while i < len(css):
        ch = css[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    if depth != 0:
        raise BuildError(f"{source}: unterminated block for selector {selector!r}")
    end = i + 1
    inner = css[brace + 1:i]
    if "{" in inner:
        raise BuildError(
            f"{source}: block {selector!r} contains nested braces; the flat "
            "token-block structure changed"
        )
    stripped = re.sub(r"/\*.*?\*/", "", inner, flags=re.S)
    if "@" in stripped:
        raise BuildError(
            f"{source}: block {selector!r} contains an at-rule; the flat "
            "token-block structure changed"
        )
    return css[start:end]


def _parse_settings_ids(settings_ts: str) -> tuple[list[str], list[str]]:
    m = re.search(r"SKIN_IDS\s*=\s*\[([^\]]*)\]", settings_ts)
    if not m:
        raise BuildError("frontend/types/settings.ts: SKIN_IDS not found")
    skin_ids = re.findall(r'"([^"]+)"', m.group(1))
    if not skin_ids:
        raise BuildError("frontend/types/settings.ts: SKIN_IDS is empty")
    m = re.search(r"LOCALES\s*=\s*\[(.*?)\]\s*as const", settings_ts, re.S)
    if not m:
        raise BuildError("frontend/types/settings.ts: LOCALES not found")
    locale_ids = re.findall(r'id:\s*"([^"]+)"', m.group(1))
    if not locale_ids:
        raise BuildError("frontend/types/settings.ts: LOCALES is empty")
    return skin_ids, locale_ids


def _skin_import_order(globals_css: str) -> list[str]:
    order = re.findall(r'@import\s+"\./appearance/([\w-]+)\.css"\s*;', globals_css)
    if not order:
        raise BuildError(
            "frontend/app/globals.css: no ./appearance/*.css imports found; the "
            "skin loading structure changed"
        )
    if len(order) != len(set(order)):
        raise BuildError("frontend/app/globals.css: duplicate skin imports")
    return order


def _extract_derived_tokens(globals_css: str) -> str:
    """Extract the derived radius/shadow token lines from `@theme inline`.

    These are the indirectly referenced tokens of review finding R114:
    --radius-sm..4xl derive from --radius (which skins override),
    --shadow-* map onto --elevation-* (which skins and dark mode override).
    The contiguous source range is copied verbatim, comments included.
    """
    block = _extract_block(globals_css, "@theme inline", "frontend/app/globals.css")
    lines = block.splitlines()
    first = last = None
    for idx, line in enumerate(lines):
        if re.match(r"\s*--radius-sm\s*:", line):
            first = idx
        if re.match(r"\s*--shadow-2xl\s*:", line):
            last = idx
    if first is None or last is None or last < first:
        raise BuildError(
            "frontend/app/globals.css: derived radius/shadow tokens not found "
            "in the @theme inline block (upstream structure changed?)"
        )
    return "\n".join(lines[first:last + 1])


def build_theme_css(repo_root: Path) -> str:
    globals_path = repo_root / "frontend" / "app" / "globals.css"
    settings_path = repo_root / "frontend" / "types" / "settings.ts"
    appearance_dir = repo_root / "frontend" / "app" / "appearance"
    if not globals_path.is_file():
        raise BuildError(f"missing source file: {globals_path}")
    if not settings_path.is_file():
        raise BuildError(f"missing source file: {settings_path}")
    if not appearance_dir.is_dir():
        raise BuildError(f"missing source directory: {appearance_dir}")

    globals_css = globals_path.read_text(encoding="utf-8")
    settings_ts = settings_path.read_text(encoding="utf-8")
    skin_ids, _locale_ids = _parse_settings_ids(settings_ts)
    import_order = _skin_import_order(globals_css)

    # Derive the supported skins and cross-check all three sources.
    file_stems = sorted(p.stem for p in appearance_dir.glob("*.css"))
    expected = [s for s in skin_ids if s != "flat"]
    if "flat" not in skin_ids:
        raise BuildError("frontend/types/settings.ts: SKIN_IDS must contain 'flat'")
    if sorted(import_order) != file_stems:
        raise BuildError(
            "skin mismatch: globals.css imports "
            f"{sorted(import_order)} but appearance/ holds {file_stems}"
        )
    if sorted(expected) != file_stems:
        raise BuildError(
            "skin mismatch: SKIN_IDS (minus flat) lists "
            f"{sorted(expected)} but appearance/ holds {file_stems}"
        )

    parts: list[str] = [
        """/*
 * AI-Buddy website theme bridge - generated by website/build.py (Task 17.1).
 * Do not edit; regenerate with: python3 website/build.py
 *
 * HyoAI is the single source of truth: token blocks below are copied verbatim
 * from frontend/app/globals.css and frontend/app/appearance/*.css, so the
 * original oklch definitions, selectors, cascade order and specificity are
 * preserved. Order matches the HyoAI cascade: skin blocks (in globals.css
 * import order), then the flat :root base, then the flat .dark base, then the
 * derived radius/shadow tokens (R114) re-emitted under :root as the plain-CSS
 * equivalent of the HyoAI `@theme inline` block.
 *
 * Supported skin ids are derived from frontend/types/settings.ts at build time.
 */""",
        "/* ===== skin token blocks (verbatim, HyoAI import order) ===== */",
    ]

    for stem in import_order:
        skin_path = appearance_dir / f"{stem}.css"
        skin_css = skin_path.read_text(encoding="utf-8")
        light = _extract_block(skin_css, f'html[data-skin="{stem}"]', str(skin_path))
        _require(_block_names(light), SKIN_LIGHT_REQUIRED, f"skin {stem} (light)")
        dark = _extract_block(skin_css, f'html[data-skin="{stem}"].dark', str(skin_path))
        _require(_block_names(dark), SKIN_DARK_REQUIRED, f"skin {stem} (dark)")
        parts.append(f"/* --- skin: {stem} (light) --- */\n{light}")
        parts.append(f"/* --- skin: {stem} (dark) --- */\n{dark}")

    parts.append("/* ===== flat base skin (verbatim :root) ===== */")
    root_block = _extract_block(globals_css, ":root", str(globals_path))
    _require(_block_names(root_block), ROOT_REQUIRED, "the flat :root base")
    parts.append(root_block)

    parts.append("/* ===== flat dark base (verbatim .dark) ===== */")
    dark_block = _extract_block(globals_css, ".dark", str(globals_path))
    _require(_block_names(dark_block), DARK_REQUIRED, "the flat .dark base")
    parts.append(dark_block)

    derived = _extract_derived_tokens(globals_css)
    _require(set(re.findall(r"(--[\w-]+)\s*:", derived)), DERIVED_REQUIRED,
             "the derived token set (R114)")
    parts.append(
        "/* ===== derived radius/shadow tokens (R114, verbatim from "
        "@theme inline, re-emitted under :root) ===== */\n:root {\n"
        + derived + "\n}"
    )

    return "\n\n".join(parts) + "\n"


def build_theme_js(repo_root: Path, skin_ids: list[str], locale_ids: list[str]) -> str:
    template_path = repo_root / "website" / "src" / "assets" / "theme.js"
    if not template_path.is_file():
        raise BuildError(f"missing template file: {template_path}")
    template = template_path.read_text(encoding="utf-8")
    for placeholder in ("__HYOAI_SKIN_IDS__", "__HYOAI_LOCALE_IDS__", "__CONFIG_URL__"):
        if placeholder not in template:
            raise BuildError(
                f"website/src/assets/theme.js: placeholder {placeholder} missing"
            )
    js = template.replace("__HYOAI_SKIN_IDS__", json.dumps(skin_ids))
    js = js.replace("__HYOAI_LOCALE_IDS__", json.dumps(locale_ids))
    # The local test page sits next to the copied config.json; a deployment
    # (Task 17.8) can point this at the served origin root instead.
    js = js.replace("__CONFIG_URL__", "config.json")
    return js


def assemble(out_dir: Path, repo_root: Path) -> dict:
    globals_css = (repo_root / "frontend" / "app" / "globals.css").read_text(encoding="utf-8")
    settings_ts = (repo_root / "frontend" / "types" / "settings.ts").read_text(encoding="utf-8")
    skin_ids, locale_ids = _parse_settings_ids(settings_ts)
    _skin_import_order(globals_css)  # validate import structure even if unused

    theme_css = build_theme_css(repo_root)
    theme_js = build_theme_js(repo_root, skin_ids, locale_ids)

    assets = out_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "theme.css").write_text(theme_css, encoding="utf-8")
    (assets / "theme.js").write_text(theme_js, encoding="utf-8")

    page_src = repo_root / "website" / "src" / "pages" / "theme-test.html"
    if not page_src.is_file():
        raise BuildError(f"missing test page source: {page_src}")
    shutil.copyfile(page_src, out_dir / "theme-test.html")

    config_src = repo_root / "config" / "config.json"
    if not config_src.is_file():
        raise BuildError(f"missing config source: {config_src}")
    shutil.copyfile(config_src, out_dir / "config.json")

    return {
        "skin_ids": skin_ids,
        "locale_ids": locale_ids,
        "theme_css_bytes": len(theme_css.encode("utf-8")),
        "theme_js_bytes": len(theme_js.encode("utf-8")),
        "out_dir": str(out_dir),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out",
        default=str(REPO_ROOT / "website" / "dist"),
        help="output directory (default: website/dist)",
    )
    args = parser.parse_args(argv)
    try:
        info = assemble(Path(args.out), REPO_ROOT)
    except BuildError as exc:
        print(f"theme build failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"theme build ok: {info['theme_css_bytes']} bytes theme.css, "
        f"{info['theme_js_bytes']} bytes theme.js, "
        f"skins={','.join(info['skin_ids'])}, locales={','.join(info['locale_ids'])}, "
        f"out={info['out_dir']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())