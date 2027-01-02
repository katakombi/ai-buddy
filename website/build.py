#!/usr/bin/env python3
"""AI-Buddy website build (Task 17.1 theme bridge, Task 17.2 layout/fonts).

Extracts the HyoAI theme token definitions verbatim into a standalone,
browser-compatible theme.css (no Tailwind runtime, no React), injects the
build-derived skin/locale id lists into the client theme module, copies the
HyoAI typefaces (Inter, Outfit, JetBrains Mono) from the HyoAI static export
into a generated fonts.css with stable local file names (R115) and assembles
the local theme test page.

Font extraction requires the HyoAI static export under frontend/out (built
with `npm run build` in frontend/); a missing or incomplete export aborts the
build with a clear message instead of shipping broken font references.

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
import hashlib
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
    """Token names declared in a block; commented-out declarations do not
    count as definitions (R121)."""
    stripped = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
    return set(re.findall(r"(--[\w-]+)\s*:", stripped))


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


# --- font extraction (Task 17.2, review finding R115) -----------------------
# The @font-face metadata (family, style, weight, unicode-range) lives in the
# compiled HyoAI CSS; the mapping family/weights -> font files is therefore
# derived from those declarations, never from the hashed file names or their
# directory order.

FONT_FAMILIES = ("Inter", "Outfit", "JetBrains Mono")
_FONT_FACE_RE = re.compile(r"@font-face\s*\{([^}]*)\}", re.S)
_FALLBACK_SUFFIX = " Fallback"


def _font_face_decls(block: str) -> dict:
    decls: dict = {}
    for part in block.split(";"):
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        decls[key.strip().lower()] = value.strip()
    return decls


def collect_font_rules(repo_root: Path) -> tuple[list, list]:
    """Return (file_rules, fallback_rules) for the three HyoAI families.

    file_rules are dicts with the parsed declarations plus the resolved
    source file inside the HyoAI export; fallback_rules are the verbatim
    local()-based metric-adjustment blocks (no font file needed).
    """
    chunks_dir = repo_root / "frontend" / "out" / "_next" / "static" / "chunks"
    if not chunks_dir.is_dir():
        raise BuildError(
            "missing HyoAI static export: frontend/out/_next/static/chunks is "
            "absent; font extraction requires a fresh HyoAI build "
            "(npm run build in frontend/)"
        )
    file_rules: list = []
    fallback_rules: list = []
    for chunk in sorted(chunks_dir.glob("*.css")):
        css = chunk.read_text(encoding="utf-8")
        for match in _FONT_FACE_RE.finditer(css):
            block = match.group(1)
            decls = _font_face_decls(block)
            family = decls.get("font-family", "")
            if family in FONT_FAMILIES:
                url_match = re.search(r"url\(([^)]+)\)", decls.get("src", ""))
                if not url_match:
                    raise BuildError(
                        f"{chunk.name}: @font-face for {family!r} has no url() src"
                    )
                source = (chunk.parent / url_match.group(1)).resolve()
                if not source.is_file():
                    raise BuildError(
                        f"font file missing in HyoAI export: {source} "
                        f"(referenced by {chunk.name} for {family!r})"
                    )
                file_rules.append({"decls": decls, "source": source})
            elif family.endswith(_FALLBACK_SUFFIX) and family[: -len(
                    _FALLBACK_SUFFIX)] in FONT_FAMILIES:
                fallback_rules.append(block.strip())
    for family in FONT_FAMILIES:
        if not any(r["decls"].get("font-family") == family for r in file_rules):
            raise BuildError(
                f"font family {family!r} has no @font-face file rule in the "
                "HyoAI export; the export or the font setup changed"
            )
    order = {family: idx for idx, family in enumerate(FONT_FAMILIES)}
    file_rules.sort(key=lambda r: (
        order[r["decls"].get("font-family", "")],
        r["decls"].get("font-style", ""),
        r["decls"].get("font-weight", ""),
        r["decls"].get("unicode-range", ""),
    ))
    fallback_rules.sort()
    return file_rules, fallback_rules


def build_fonts(repo_root: Path, assets_dir: Path) -> tuple[str, dict]:
    """Copy the HyoAI font files and generate fonts.css (deterministic).

    File names are derived from the @font-face metadata (family, style,
    weight, sorted order), not from the hashed export names (R115).
    """
    file_rules, fallback_rules = collect_font_rules(repo_root)
    fonts_dir = assets_dir / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)

    lines = [
        "/*",
        " * AI-Buddy website fonts - generated by website/build.py (Task 17.2).",
        " * Font files are copied from the HyoAI static export; the mapping from",
        " * family/style/weight to local file names is derived from the HyoAI",
        " * @font-face declarations (R115), never from hashed names or order.",
        " * Licenses: see assets/fonts/LICENSE.txt (SIL OFL 1.1).",
        " */",
    ]
    counters: dict = {}
    total_bytes = 0
    for rule in file_rules:
        decls = rule["decls"]
        family = decls["font-family"]
        idx = counters.get(family, 0)
        counters[family] = idx + 1
        slug = family.lower().replace(" ", "-")
        style = decls.get("font-style", "normal")
        weight = re.sub(r"\s+", "-", decls.get("font-weight", "normal"))
        name = f"{slug}-{style}-{weight}-{idx:02d}.woff2"
        shutil.copyfile(rule["source"], fonts_dir / name)
        total_bytes += (fonts_dir / name).stat().st_size
        parts = [f"font-family:{family}"]
        for key in ("font-style", "font-weight", "font-display"):
            if key in decls:
                parts.append(f"{key}:{decls[key]}")
        font_version = _asset_version(fonts_dir / name)
        parts.append(f'src:url(fonts/{name}?v={font_version})format("woff2")')
        if "unicode-range" in decls:
            parts.append(f"unicode-range:{decls['unicode-range']}")
        lines.append("@font-face{" + ";".join(parts) + "}")
    for block in fallback_rules:
        lines.append("@font-face{" + block + "}")

    fonts_css = "\n".join(lines) + "\n"
    license_src = repo_root / "website" / "src" / "assets" / "fonts-LICENSE.txt"
    if not license_src.is_file():
        raise BuildError(f"missing font license source: {license_src}")
    shutil.copyfile(license_src, fonts_dir / "LICENSE.txt")
    return fonts_css, {
        "font_file_count": len(file_rules),
        "font_fallback_count": len(fallback_rules),
        "font_bytes": total_bytes,
    }


# --- AI-Buddy logo (Task 17.2, review finding R118) -------------------------
# The operator-provided SVG geometry is the single source of truth: the build
# extracts the path data verbatim and re-emits it with token-derived fills and
# per-instance unique ids. The symbol is never redesigned.

_LOGO_BUBBLE_A_RE = re.compile(r'<path id="blue" d="([^"]+)"/>')
_LOGO_BUBBLE_B_RE = re.compile(r'<path id="green" d="([^"]+)"/>')
_LOGO_FACE_GROUP_RE = re.compile(r'<g fill="[^"]+" transform="([^"]+)">(.*?)</g>', re.S)
_LOGO_CIRCLE_RE = re.compile(r'<circle cx="([\d.]+)" cy="([\d.]+)" r="([\d.]+)"/>')
_LOGO_SMILE_RE = re.compile(r'<path d="([^"]+)"/>')


def _logo_geometry(repo_root: Path) -> dict:
    source = repo_root / "website" / "src" / "assets" / "aibuddy-icon.svg"
    if not source.is_file():
        raise BuildError(
            f"logo source missing: {source} - the operator-provided AI-Buddy "
            "SVG is required for logo integration (blocker, no substitute logo)"
        )
    svg = source.read_text(encoding="utf-8")
    bubble_a = _LOGO_BUBBLE_A_RE.search(svg)
    bubble_b = _LOGO_BUBBLE_B_RE.search(svg)
    face = _LOGO_FACE_GROUP_RE.search(svg)
    if not (bubble_a and bubble_b and face):
        raise BuildError(
            "logo source structure changed: expected two speech-bubble paths "
            "(id=blue, id=green) and a face group in aibuddy-icon.svg"
        )
    circles = _LOGO_CIRCLE_RE.findall(face.group(2))
    smile = _LOGO_SMILE_RE.search(face.group(2))
    if len(circles) != 2 or not smile:
        raise BuildError(
            "logo source structure changed: expected exactly two eye circles "
            "and one smile path in the face group"
        )
    return {
        "bubble_a": bubble_a.group(1),
        "bubble_b": bubble_b.group(1),
        "transform": face.group(1),
        "circles": circles,
        "smile": smile.group(1),
    }


def logo_svg(instance_id: str, size: str = "md", repo_root: Path | None = None) -> str:
    """Return the inline AI-Buddy logo SVG for one page instance.

    Colors are derived from the active HyoAI design tokens (no separate logo
    palette): large bubble --primary, small bubble a 55% primary tint, the
    intersection a 22% tint, the face --foreground. All internal ids carry the
    instance id so multiple logos on one page cannot collide.
    """
    geo = _logo_geometry(repo_root or REPO_ROOT)
    circles = "".join(
        f'<circle cx="{cx}" cy="{cy}" r="{r}"/>' for cx, cy, r in geo["circles"]
    )
    return (
        f'<svg class="ab-logo ab-logo--{size}" width="256" height="256" '
        'viewBox="0 0 256 256" role="img" aria-label="AI-Buddy" '
        'xmlns="http://www.w3.org/2000/svg">'
        f'<defs>'
        f'<path id="ab-logo-a-{instance_id}" d="{geo["bubble_a"]}"/>'
        f'<path id="ab-logo-b-{instance_id}" d="{geo["bubble_b"]}"/>'
        f'<clipPath id="ab-logo-c-{instance_id}">'
        f'<use href="#ab-logo-a-{instance_id}"/></clipPath>'
        f'</defs>'
        f'<use href="#ab-logo-a-{instance_id}" fill="var(--primary)"/>'
        f'<use href="#ab-logo-b-{instance_id}" fill="var(--primary)" '
        f'style="fill: color-mix(in oklab, var(--primary) 55%, '
        f'var(--background))"/>'
        f'<use href="#ab-logo-b-{instance_id}" fill="var(--primary)" '
        f'clip-path="url(#ab-logo-c-{instance_id})" '
        f'style="fill: color-mix(in oklab, var(--primary) 22%, '
        f'var(--background))"/>'
        f'<g fill="var(--foreground)" transform="{geo["transform"]}">'
        f'{circles}<path d="{geo["smile"]}"/></g></svg>'
    )


# --- Lucide icons (LP-04) ----------------------------------------------------
# Static allowlist of the few Lucide icons the website actually uses.
# Geometry copied from the lucide-react icon modules (ISC License, see
# website/src/assets/icons-license.txt); rendered inline with currentColor
# so the HyoAI theme tokens stay in control. Unknown names are a BuildError.

ICONS = {
    "messages-square": [
        ("path", {"d": "M16 10a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 14.286V4a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"}),
        ("path", {"d": "M20 9a2 2 0 0 1 2 2v10.286a.71.71 0 0 1-1.212.502l-2.202-2.202A2 2 0 0 0 17.172 19H10a2 2 0 0 1-2-2v-1"}),
    ],
    "user-plus": [
        ("path", {"d": "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"}),
        ("circle", {"cx": "9", "cy": "7", "r": "4"}),
        ("line", {"x1": "19", "x2": "19", "y1": "8", "y2": "14"}),
        ("line", {"x1": "22", "x2": "16", "y1": "11", "y2": "11"}),
    ],
    "smartphone": [
        ("rect", {"x": "6", "y": "2", "width": "12", "height": "20", "rx": "2", "ry": "2"}),
        ("path", {"d": "M12 18h.01"}),
    ],
    "shield-check": [
        ("path", {"d": "M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"}),
        ("path", {"d": "m9 12 2 2 4-4"}),
    ],
    "server": [
        ("rect", {"width": "20", "height": "8", "x": "2", "y": "2", "rx": "2", "ry": "2"}),
        ("rect", {"width": "20", "height": "8", "x": "2", "y": "14", "rx": "2", "ry": "2"}),
        ("line", {"x1": "6", "x2": "6.01", "y1": "6", "y2": "6"}),
        ("line", {"x1": "6", "x2": "6.01", "y1": "18", "y2": "18"}),
    ],
    "sun": [
        ("circle", {"cx": "12", "cy": "12", "r": "4"}),
        ("path", {"d": "M12 2v2"}),
        ("path", {"d": "M12 20v2"}),
        ("path", {"d": "m4.93 4.93 1.41 1.41"}),
        ("path", {"d": "m17.66 17.66 1.41 1.41"}),
        ("path", {"d": "M2 12h2"}),
        ("path", {"d": "M20 12h2"}),
        ("path", {"d": "m6.34 17.66-1.41 1.41"}),
        ("path", {"d": "m19.07 4.93-1.41 1.41"}),
    ],
    "moon": [
        ("path", {"d": "M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401"}),
    ],
    "monitor": [
        ("rect", {"width": "20", "height": "14", "x": "2", "y": "3", "rx": "2"}),
        ("line", {"x1": "8", "x2": "16", "y1": "21", "y2": "21"}),
        ("line", {"x1": "12", "x2": "12", "y1": "17", "y2": "21"}),
    ],
    "check": [
        ("path", {"d": "M20 6 9 17l-5-5"}),
    ],
    "languages": [
        ("path", {"d": "m5 8 6 6"}),
        ("path", {"d": "m4 14 6-6 2-3"}),
        ("path", {"d": "M2 5h12"}),
        ("path", {"d": "M7 2h1"}),
        ("path", {"d": "m22 22-5-10-5 10"}),
        ("path", {"d": "M14 18h6"}),
    ],
}


def icon_svg(name: str) -> str:
    """Return an inline Lucide icon (outline, currentColor) by allowlist name."""
    if name not in ICONS:
        raise BuildError(
            f"unknown icon {name!r}: not in the website icon allowlist "
            "(add the Lucide geometry deliberately, do not copy a library)"
        )
    parts = []
    for tag, attrs in ICONS[name]:
        attr_text = " ".join(f'{key}="{value}"' for key, value in attrs.items())
        parts.append(f"<{tag} {attr_text}/>")
    return (
        '<svg class="ab-icon" width="24" height="24" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round" aria-hidden="true">' + "".join(parts) + "</svg>"
    )


# --- minimal demo config (Task 17.2, review finding R120) -------------------
# Only the uiDefaults fields the theme bridge reads are allowlisted; the demo
# config never carries endpoints, keys, MCP settings or application data.

DEMO_UI_DEFAULTS_KEYS = ("skin", "theme", "lang")


def write_demo_config(repo_root: Path, out_dir: Path, skin_ids: list,
                      locale_ids: list) -> dict:
    """Write the minimal allowlisted demo config (R120).

    The local demo only needs the uiDefaults fields the theme bridge reads;
    no API endpoints, keys, MCP settings or other application data are copied.
    A deployment (Task 17.8) uses the existing origin-wide /config.json
    instead, so no second productive config source is created.
    """
    config_src = repo_root / "config" / "config.json"
    if not config_src.is_file():
        raise BuildError(f"missing config source: {config_src}")
    try:
        config = json.loads(config_src.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BuildError(f"{config_src}: invalid JSON: {exc}") from exc
    ui = config.get("uiDefaults")
    if not isinstance(ui, dict):
        ui = {}
    picked = {k: ui[k] for k in DEMO_UI_DEFAULTS_KEYS if k in ui}
    if "skin" in picked and picked["skin"] not in skin_ids:
        raise BuildError(
            f"config uiDefaults.skin {picked['skin']!r} is not a supported "
            "skin id"
        )
    if "theme" in picked and picked["theme"] not in ("light", "dark", "system"):
        raise BuildError(
            f"config uiDefaults.theme {picked['theme']!r} is not light/dark/system"
        )
    if "lang" in picked and picked["lang"] not in locale_ids:
        raise BuildError(
            f"config uiDefaults.lang {picked['lang']!r} is not a supported locale"
        )
    (out_dir / "config.json").write_text(
        json.dumps({"uiDefaults": picked}, indent=2) + "\n", encoding="utf-8"
    )
    return {"demo_config_keys": sorted(picked)}


def copy_i18n(repo_root: Path, assets_dir: Path) -> dict:
    """Copy the de/en/fr catalogs and the i18n module (Task 17.2/17.3)."""
    i18n_src = repo_root / "website" / "src" / "i18n"
    js_src = repo_root / "website" / "src" / "assets" / "i18n.js"
    if not js_src.is_file():
        raise BuildError(f"missing i18n module source: {js_src}")
    catalogs = {}
    for locale in ("de", "en", "fr"):
        path = i18n_src / f"{locale}.json"
        if not path.is_file():
            raise BuildError(f"missing i18n catalog: {path}")
        try:
            catalogs[locale] = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise BuildError(f"{path}: invalid JSON: {exc}") from exc
    if set(catalogs["de"]) != set(catalogs["en"]) or set(catalogs["de"]) != set(catalogs["fr"]):
        missing = sorted(
            (set(catalogs["en"]) | set(catalogs["fr"])) - set(catalogs["de"])
        ) + sorted(
            set(catalogs["de"]) - (set(catalogs["en"]) & set(catalogs["fr"]))
        )
        raise BuildError(f"i18n catalogs have different key sets (missing: {missing})")
    for locale, catalog in catalogs.items():
        for key, value in catalog.items():
            if not isinstance(value, str):
                raise BuildError(
                    f"i18n catalog {locale}.json: key {key!r} is not a string"
                )
    out_i18n = assets_dir / "i18n"
    out_i18n.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(js_src, assets_dir / "i18n.js")
    for locale in ("de", "en", "fr"):
        shutil.copyfile(i18n_src / f"{locale}.json", out_i18n / f"{locale}.json")
    return {"i18n_key_count": len(catalogs["de"])}


def build_favicon(repo_root: Path, assets_dir: Path) -> str:
    """Generate a static favicon.svg from the logo geometry (Task 17.2, R118).

    Colors are taken verbatim from the warm light skin block (the AI-Buddy
    default schema) using native oklch()/color-mix() values, so no color
    conversion library or manual palette is needed.
    """
    warm_path = repo_root / "frontend" / "app" / "appearance" / "warm.css"
    if not warm_path.is_file():
        raise BuildError(f"missing warm skin source: {warm_path}")
    block = _extract_block(
        warm_path.read_text(encoding="utf-8"), 'html[data-skin="warm"]',
        str(warm_path),
    )
    tokens = {}
    for name in ("--primary", "--background", "--foreground"):
        m = re.search(re.escape(name) + r"\s*:\s*([^;]+);", block)
        if not m:
            raise BuildError(
                f"{warm_path}: warm light block does not define {name}; "
                "the favicon colors cannot be derived"
            )
        tokens[name] = m.group(1).strip()
    geo = _logo_geometry(repo_root)
    circles = "".join(
        f'<circle cx="{cx}" cy="{cy}" r="{r}"/>' for cx, cy, r in geo["circles"]
    )
    primary, background, foreground = (
        tokens["--primary"], tokens["--background"], tokens["--foreground"]
    )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">'
        '<defs>'
        f'<path id="ab-fav-a" d="{geo["bubble_a"]}"/>'
        f'<path id="ab-fav-b" d="{geo["bubble_b"]}"/>'
        '<clipPath id="ab-fav-c"><use href="#ab-fav-a"/></clipPath>'
        '</defs>'
        f'<use href="#ab-fav-a" fill="{primary}"/>'
        f'<use href="#ab-fav-b" fill="color-mix(in oklab, {primary} 55%, '
        f'{background})"/>'
        f'<use href="#ab-fav-b" clip-path="url(#ab-fav-c)" '
        f'fill="color-mix(in oklab, {primary} 22%, {background})"/>'
        f'<g fill="{foreground}" transform="{geo["transform"]}">'
        f'{circles}<path d="{geo["smile"]}"/></g></svg>'
    )
    (assets_dir / "favicon.svg").write_text(svg, encoding="utf-8")
    return svg


def _asset_version(path: Path) -> str:
    """Deterministic content version: first 8 hex chars of the SHA-256."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


# Filled by assemble() once the assets are written; render_page() appends
# ?v=<hash> to the versioned asset URLs so a changed asset never collides
# with a heuristically cached copy of the previous deployment (the server
# sets no Cache-Control, only Last-Modified/ETag). Content-based, therefore
# two builds of the same sources stay byte-identical.
ASSET_VERSIONS: dict[str, str] = {}


def render_page(repo_root: Path, page_src: Path, out_path: Path, title: str,
                current: str | None = None, extra_head: str = "",
                extra_css: str = "") -> None:
    """Assemble one page from a source template with simple placeholders.

    Placeholders: {{HEAD}}, {{NAV}}, {{FOOTER}}, {{LOGO:instance[:size]}}
    and {{ICON:name}}.
    No template engine, no complex syntax (Task 17.2 section 2). `current`
    marks the navigation entry of the rendered page with aria-current.
    `extra_head` / `extra_css` fill the landing-only head placeholders.
    A title already starting with "AI-Buddy" is used verbatim.
    """
    head_partial = repo_root / "website" / "src" / "partials" / "head.html"
    footer_partial = repo_root / "website" / "src" / "partials" / "footer.html"
    nav_partial = repo_root / "website" / "src" / "partials" / "nav.html"
    if not head_partial.is_file() or not footer_partial.is_file():
        raise BuildError(
            f"missing partial(s): {head_partial} and/or {footer_partial}"
        )
    if not nav_partial.is_file():
        raise BuildError(f"missing nav partial: {nav_partial}")
    html = page_src.read_text(encoding="utf-8")
    head = head_partial.read_text(encoding="utf-8")
    head = re.sub(r"    \{\{EXTRA_HEAD\}\}\n",
                  (extra_head + "\n") if extra_head else "", head)
    head = re.sub(r"    \{\{EXTRA_CSS\}\}\n",
                  (extra_css + "\n") if extra_css else "", head)
    if " — " in title:
        head = head.replace("{{PAGE_TITLE}} — AI-Buddy", title)
    else:
        head = head.replace("{{PAGE_TITLE}}", title)
    for asset_name, version in ASSET_VERSIONS.items():
        head = head.replace(f'/website-assets/{asset_name}"',
                            f'/website-assets/{asset_name}?v={version}"')
    nav = nav_partial.read_text(encoding="utf-8")
    if current == "start":
        # LP-04f: the brand link is the home entry; mark it current.
        brand = '<a class="ab-nav__brand" href="/"'
        if brand not in nav:
            raise BuildError("nav partial has no brand entry for the start page")
        nav = nav.replace(brand, brand + ' aria-current="page"', 1)
    elif current:
        marker = f'data-nav="{current}"'
        if marker not in nav:
            raise BuildError(f"nav partial has no entry for page {current!r}")
        nav = nav.replace(marker, f'{marker} aria-current="page"')
    footer = footer_partial.read_text(encoding="utf-8")
    html = (
        html.replace("{{HEAD}}", head)
        .replace("{{NAV}}", nav)
        .replace("{{FOOTER}}", footer)
    )
    # Logo placeholders are resolved after the partials, because the footer
    # partial embeds its own logo instance.
    html = re.sub(
        r"\{\{LOGO:([\w-]+)(?::(\w+))?\}\}",
        lambda m: logo_svg(m.group(1), m.group(2) or "md", repo_root),
        html,
    )
    html = re.sub(
        r"\{\{ICON:([\w-]+)\}\}",
        lambda m: icon_svg(m.group(1)),
        html,
    )
    html = re.sub(
        r"<body([^>]*)>",
        r'<body\1>\n    <a class="ab-skip-link" href="#main-content" '
        r'data-i18n="a11y.skip">Skip to content</a>',
        html, count=1,
    )
    html = re.sub(r"<main(?=[\s>])", '<main id="main-content"', html, count=1)
    if "{{" in html:
        raise BuildError(
            f"unresolved placeholder in {page_src.name}; the template "
            "structure changed"
        )
    out_path.write_text(html, encoding="utf-8")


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
    _require(_block_names(derived), DERIVED_REQUIRED,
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
    # Origin-wide config URL (R120): the local demo serves a minimal
    # allowlisted copy at the dist root; a deployment (Task 17.8) uses the
    # existing origin-wide /config.json, so no second productive config source
    # is ever created.
    js = js.replace("__CONFIG_URL__", "/config.json")
    return js


def assemble(out_dir: Path, repo_root: Path) -> dict:
    globals_css = (repo_root / "frontend" / "app" / "globals.css").read_text(encoding="utf-8")
    settings_ts = (repo_root / "frontend" / "types" / "settings.ts").read_text(encoding="utf-8")
    skin_ids, locale_ids = _parse_settings_ids(settings_ts)
    _skin_import_order(globals_css)  # validate import structure even if unused

    theme_css = build_theme_css(repo_root)
    theme_js = build_theme_js(repo_root, skin_ids, locale_ids)

    assets = out_dir / "website-assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "theme.css").write_text(theme_css, encoding="utf-8")
    (assets / "theme.js").write_text(theme_js, encoding="utf-8")

    fonts_css, font_info = build_fonts(repo_root, assets)
    (assets / "fonts.css").write_text(fonts_css, encoding="utf-8")

    site_css_src = repo_root / "website" / "src" / "assets" / "site.css"
    if not site_css_src.is_file():
        raise BuildError(f"missing layout source: {site_css_src}")
    shutil.copyfile(site_css_src, assets / "site.css")

    components_css_src = repo_root / "website" / "src" / "assets" / "components.css"
    if not components_css_src.is_file():
        raise BuildError(f"missing components source: {components_css_src}")
    shutil.copyfile(components_css_src, assets / "components.css")

    landing_css_src = repo_root / "website" / "src" / "assets" / "landing.css"
    if not landing_css_src.is_file():
        raise BuildError(f"missing landing source: {landing_css_src}")
    shutil.copyfile(landing_css_src, assets / "landing.css")

    switcher_src = repo_root / "website" / "src" / "assets" / "theme-switcher.js"
    if not switcher_src.is_file():
        raise BuildError(f"missing theme switcher source: {switcher_src}")
    shutil.copyfile(switcher_src, assets / "theme-switcher.js")

    lang_switcher_src = repo_root / "website" / "src" / "assets" / "language-switcher.js"
    if not lang_switcher_src.is_file():
        raise BuildError(f"missing language switcher source: {lang_switcher_src}")
    shutil.copyfile(lang_switcher_src, assets / "language-switcher.js")

    license_src = repo_root / "website" / "src" / "assets" / "icons-license.txt"
    if license_src.is_file():
        icons_dir = assets / "icons"
        icons_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(license_src, icons_dir / "LICENSE.txt")

    build_favicon(repo_root, assets)
    i18n_info = copy_i18n(repo_root, assets)

    ASSET_VERSIONS.clear()
    for asset_name in ("theme.css", "theme.js", "fonts.css", "site.css",
                       "components.css", "landing.css", "i18n.js",
                       "theme-switcher.js", "language-switcher.js",
                       "favicon.svg"):
        asset_path = assets / asset_name
        if asset_path.is_file():
            ASSET_VERSIONS[asset_name] = _asset_version(asset_path)

    page_src = repo_root / "website" / "src" / "pages" / "theme-test.html"
    if not page_src.is_file():
        raise BuildError(f"missing test page source: {page_src}")
    shutil.copyfile(page_src, out_dir / "theme-test.html")

    layout_src = repo_root / "website" / "src" / "pages" / "layout-test.html"
    if not layout_src.is_file():
        raise BuildError(f"missing layout test page source: {layout_src}")
    render_page(repo_root, layout_src, out_dir / "layout-test.html", "Layout-Demo")

    landing_src = repo_root / "website" / "src" / "pages" / "landing.html"
    if not landing_src.is_file():
        raise BuildError(f"missing landing page source: {landing_src}")
    render_page(
        repo_root, landing_src, out_dir / "index.html",
        "AI-Buddy — Persönlicher KI-Assistent", current="start",
        extra_head='    <meta name="description" content="AI-Buddy — '
                   'persönlicher KI-Assistent, selbst gehostet, dezentral '
                   'und datenschutzfreundlich.">',
        extra_css='    <link rel="stylesheet" href="/website-assets/landing.css">',
    )

    dev_hub_src = repo_root / "website" / "src" / "pages" / "dev-hub.html"
    if not dev_hub_src.is_file():
        raise BuildError(f"missing development hub source: {dev_hub_src}")
    dev_dir = out_dir / "dev"
    dev_dir.mkdir(parents=True, exist_ok=True)
    render_page(repo_root, dev_hub_src, dev_dir / "index.html", "Testseiten")

    # Page titles come from the German catalog (single source of truth); the
    # i18n module swaps the document title per locale at runtime.
    de_catalog_path = repo_root / "website" / "src" / "i18n" / "de.json"
    de_catalog = json.loads(de_catalog_path.read_text(encoding="utf-8"))
    for slug in ("about", "contacts", "privacy", "licenses"):
        page_src = repo_root / "website" / "src" / "pages" / f"{slug}.html"
        if not page_src.is_file():
            raise BuildError(f"missing page source: {page_src}")
        page_title = de_catalog.get(f"page.{slug}.title")
        if not isinstance(page_title, str) or not page_title:
            raise BuildError(f"de catalog misses page title for {slug!r}")
        page_dir = out_dir / slug
        page_dir.mkdir(parents=True, exist_ok=True)
        render_page(
            repo_root, page_src, page_dir / "index.html", page_title,
            current=slug if slug in ("about", "contacts") else None,
        )

    start_dir = out_dir / "start"
    start_dir.mkdir(parents=True, exist_ok=True)
    (start_dir / "index.html").write_text(
        "<!doctype html>\n<html lang=\"de\">\n<head>\n"
        '    <meta charset="utf-8">\n'
        '    <meta http-equiv="refresh" content="0; url=/">\n'
        '    <link rel="canonical" href="/">\n'
        "    <title>AI-Buddy</title>\n</head>\n<body>\n"
        '    <p><a href="/">AI-Buddy</a></p>\n</body>\n</html>\n',
        encoding="utf-8",
    )

    config_src = repo_root / "config" / "config.json"
    if not config_src.is_file():
        raise BuildError(f"missing config source: {config_src}")
    demo_info = write_demo_config(repo_root, out_dir, skin_ids, locale_ids)

    return {
        "skin_ids": skin_ids,
        "locale_ids": locale_ids,
        "theme_css_bytes": len(theme_css.encode("utf-8")),
        "theme_js_bytes": len(theme_js.encode("utf-8")),
        "fonts_css_bytes": len(fonts_css.encode("utf-8")),
        **font_info,
        **i18n_info,
        **demo_info,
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
        f"{info['font_file_count']} font files ({info['font_bytes']} bytes), "
        f"skins={','.join(info['skin_ids'])}, locales={','.join(info['locale_ids'])}, "
        f"out={info['out_dir']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())