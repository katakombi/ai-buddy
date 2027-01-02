#!/usr/bin/env python3
"""Build tests for the website theme bridge (Task 17.1).

Covers completeness (all skins, light and dark), cascade order, verbatim
oklch preservation, derived tokens (R114), determinism, error handling for
missing or structurally changed sources, skin-id derivation and token
resolvability for the test page. Python standard library only.

Run:
    python3 -m unittest discover -s website/test -v
"""

import importlib.util
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD_PY = REPO_ROOT / "website" / "build.py"

_spec = importlib.util.spec_from_file_location("website_build", BUILD_PY)
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)

SKINS = ["soft", "contrast", "warm", "forest", "dim"]  # globals.css import order


def _fresh_out(tmp: Path) -> Path:
    out = tmp / "dist"
    out.mkdir(parents=True, exist_ok=True)
    return out


class BuildBasicsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _build(self, out=None):
        return build.assemble(out or _fresh_out(self.tmp), REPO_ROOT)

    def test_build_succeeds_and_writes_all_artifacts(self):
        out = _fresh_out(self.tmp)
        info = self._build(out)
        self.assertTrue((out / "website-assets" / "theme.css").is_file())
        self.assertTrue((out / "website-assets" / "theme.js").is_file())
        self.assertTrue((out / "theme-test.html").is_file())
        self.assertTrue((out / "config.json").is_file())
        self.assertEqual(info["skin_ids"], ["flat", "soft", "contrast", "warm", "forest", "dim"])
        self.assertEqual(info["locale_ids"], ["fr", "en", "de"])

    def test_all_skins_present_light_and_dark(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        css = (out / "website-assets" / "theme.css").read_text(encoding="utf-8")
        # flat base via :root/.dark, every skin via its two selectors
        self.assertIn(":root {", css)
        self.assertIn(".dark {", css)
        for skin in SKINS:
            self.assertRegex(css, re.compile(r'^html\[data-skin="%s"\] \{' % skin, re.M))
            self.assertRegex(css, re.compile(r'^html\[data-skin="%s"\]\.dark \{' % skin, re.M))

    def test_cascade_order_matches_hyoai(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        css = (out / "website-assets" / "theme.css").read_text(encoding="utf-8")
        positions = {
            "skin_soft": css.index('html[data-skin="soft"] {'),
            "skin_dim_dark": css.index('html[data-skin="dim"].dark {'),
            "root": css.index("\n:root {"),
            "dark": css.index("\n.dark {"),
            "derived": css.index("===== derived radius/shadow tokens"),
        }
        # skins first (import order), then :root, then .dark, then derived
        self.assertLess(positions["skin_soft"], positions["skin_dim_dark"])
        self.assertLess(positions["skin_dim_dark"], positions["root"])
        self.assertLess(positions["root"], positions["dark"])
        self.assertLess(positions["dark"], positions["derived"])
        # import order inside the skin section
        for a, b in zip(SKINS, SKINS[1:]):
            self.assertLess(css.index(f'html[data-skin="{a}"] {{'),
                            css.index(f'html[data-skin="{b}"] {{'))

    def test_oklch_values_verbatim(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        css = (out / "website-assets" / "theme.css").read_text(encoding="utf-8")
        source = (REPO_ROOT / "frontend" / "app" / "globals.css").read_text(encoding="utf-8")
        for skin in SKINS:
            source += (REPO_ROOT / "frontend" / "app" / "appearance" / f"{skin}.css").read_text(encoding="utf-8")
        source_oklch = re.findall(r"oklch\([^)]*\)", source)
        css_oklch = re.findall(r"oklch\([^)]*\)", css)
        # every source oklch value must appear in the output (verbatim copy)
        from collections import Counter
        missing = Counter(source_oklch) - Counter(css_oklch)
        self.assertEqual(list(missing.elements())[:5], [],
                         msg="oklch values lost during extraction")

    def test_derived_tokens_present_r114(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        css = (out / "website-assets" / "theme.css").read_text(encoding="utf-8")
        for token in build.DERIVED_REQUIRED:
            self.assertRegex(css, re.compile(r"^\s*" + re.escape(token) + r"\s*:", re.M),
                             msg=f"derived token {token} missing")
        # derived values must reference the base tokens (indirect resolution)
        self.assertIn("--radius-sm: calc(var(--radius) * 0.6);", css)
        self.assertIn("--radius-lg: var(--radius);", css)
        self.assertIn("--shadow-md: var(--elevation-raised);", css)

    def test_no_tailwind_runtime_or_react(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        css = (out / "website-assets" / "theme.css").read_text(encoding="utf-8")
        # comments may mention @theme inline as the extraction source; the
        # check targets actual Tailwind at-rules and runtime references
        css_no_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        for pattern in ("@theme", "@apply", "@import", "tailwindcss", "react", "@layer", "@utility"):
            self.assertNotIn(pattern, css_no_comments)

    def test_deterministic_output(self):
        out_a = self.tmp / "a"
        out_b = self.tmp / "b"
        out_a.mkdir()
        out_b.mkdir()
        self._build(out_a)
        self._build(out_b)
        for name in ("website-assets/theme.css", "website-assets/theme.js",
                     "theme-test.html", "config.json"):
            self.assertEqual((out_a / name).read_bytes(), (out_b / name).read_bytes(),
                             msg=f"{name} is not deterministic")

    def test_skin_ids_derived_from_hyoai(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        js = (out / "website-assets" / "theme.js").read_text(encoding="utf-8")
        self.assertNotIn("__HYOAI_SKIN_IDS__", js)
        self.assertNotIn("__HYOAI_LOCALE_IDS__", js)
        self.assertNotIn("__CONFIG_URL__", js)
        self.assertIn('var SKIN_IDS = ["flat", "soft", "contrast", "warm", "forest", "dim"];', js)
        self.assertIn('var LOCALE_IDS = ["fr", "en", "de"];', js)


class ErrorHandlingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        # a minimal but complete fake repo tree for tampering tests
        self.repo = self.tmp / "repo"
        shutil.copytree(REPO_ROOT / "frontend" / "app", self.repo / "frontend" / "app")
        shutil.copytree(REPO_ROOT / "frontend" / "types", self.repo / "frontend" / "types")
        (self.repo / "website" / "src" / "assets").mkdir(parents=True)
        shutil.copyfile(REPO_ROOT / "website" / "src" / "assets" / "theme.js",
                        self.repo / "website" / "src" / "assets" / "theme.js")
        (self.repo / "website" / "src" / "pages").mkdir(parents=True)
        shutil.copyfile(REPO_ROOT / "website" / "src" / "pages" / "theme-test.html",
                        self.repo / "website" / "src" / "pages" / "theme-test.html")
        (self.repo / "config").mkdir(parents=True)
        shutil.copyfile(REPO_ROOT / "config" / "config.json", self.repo / "config" / "config.json")

    def _globals(self):
        return self.repo / "frontend" / "app" / "globals.css"

    def test_missing_globals_css_aborts(self):
        self._globals().unlink()
        with self.assertRaises(build.BuildError) as ctx:
            build.build_theme_css(self.repo)
        self.assertIn("globals.css", str(ctx.exception))

    def test_missing_skin_file_aborts(self):
        (self.repo / "frontend" / "app" / "appearance" / "warm.css").unlink()
        with self.assertRaises(build.BuildError) as ctx:
            build.build_theme_css(self.repo)
        self.assertIn("skin mismatch", str(ctx.exception))

    def test_skin_id_mismatch_aborts(self):
        settings = self.repo / "frontend" / "types" / "settings.ts"
        text = settings.read_text(encoding="utf-8")
        settings.write_text(text.replace('"warm", ', ""), encoding="utf-8")
        with self.assertRaises(build.BuildError) as ctx:
            build.build_theme_css(self.repo)
        self.assertIn("skin mismatch", str(ctx.exception))

    def test_nested_braces_in_root_block_abort(self):
        text = self._globals().read_text(encoding="utf-8")
        text = text.replace(":root {\n    --background:", ":root {\n    --nested { color: red; }\n    --background:", 1)
        self._globals().write_text(text, encoding="utf-8")
        with self.assertRaises(build.BuildError) as ctx:
            build.build_theme_css(self.repo)
        self.assertIn("nested braces", str(ctx.exception))

    def test_removed_derived_token_aborts(self):
        text = self._globals().read_text(encoding="utf-8")
        text = text.replace("    --radius-sm: calc(var(--radius) * 0.6);\n", "", 1)
        self._globals().write_text(text, encoding="utf-8")
        with self.assertRaises(build.BuildError) as ctx:
            build.build_theme_css(self.repo)
        self.assertIn("derived", str(ctx.exception).lower())

    def test_removed_core_token_aborts(self):
        text = self._globals().read_text(encoding="utf-8")
        # remove --success from the :root block only (first occurrence)
        idx = text.index(":root {")
        head, tail = text[:idx], text[idx:]
        tail = tail.replace("    --success: oklch(0.55 0.13 45);\n", "", 1) if \
            "    --success: oklch(0.55 0.13 45);\n" in tail else \
            re.sub(r"^\s*--success:[^\n]*\n", "", tail, count=1, flags=re.M)
        self._globals().write_text(head + tail, encoding="utf-8")
        with self.assertRaises(build.BuildError) as ctx:
            build.build_theme_css(self.repo)
        self.assertIn("--success", str(ctx.exception))

    def test_missing_settings_ts_aborts(self):
        (self.repo / "frontend" / "types" / "settings.ts").unlink()
        with self.assertRaises(build.BuildError):
            build.build_theme_css(self.repo)


class TokenResolvabilityTests(unittest.TestCase):
    """Every var(--x) used by the test page or theme.css must be defined."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.out = _fresh_out(self.tmp)
        build.assemble(self.out, REPO_ROOT)
        self.css = (self.out / "website-assets" / "theme.css").read_text(encoding="utf-8")
        self.page = (self.out / "theme-test.html").read_text(encoding="utf-8")

    def test_theme_css_selfcontained(self):
        defined = set(re.findall(r"(--[\w-]+)\s*:", self.css))
        used = set(re.findall(r"var\(\s*(--[\w-]+)\s*[,)]", self.css))
        self.assertEqual(used - defined, set(), msg="theme.css references undefined tokens")

    def test_test_page_tokens_resolve(self):
        defined = set(re.findall(r"(--[\w-]+)\s*:", self.css))
        used = set(re.findall(r"var\(\s*(--[\w-]+)\s*[,)]", self.page))
        self.assertEqual(used - defined, set(),
                         msg="test page references tokens missing from theme.css")

    def test_test_page_covers_required_demo_areas(self):
        # the mandate's demo list must be present on the page
        for token in ("--background", "--foreground", "--card", "--primary",
                      "--secondary", "--input", "--border", "--accent",
                      "--success", "--destructive", "--chart-1",
                      "--radius-sm", "--radius-lg", "--elevation-surface",
                      "--elevation-raised", "--elevation-overlay"):
            self.assertIn(f"var({token})", self.page, msg=f"{token} not demonstrated")


class Task172Tests(unittest.TestCase):
    """Task 17.2: fonts, layout assets, logo, i18n and review fixes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.out = _fresh_out(self.tmp)
        self.info = build.assemble(self.out, REPO_ROOT)

    def test_font_files_copied_with_stable_names(self):
        fonts_dir = self.out / "website-assets" / "fonts"
        woff2 = sorted(p.name for p in fonts_dir.glob("*.woff2"))
        self.assertEqual(len(woff2), 15)
        pattern = re.compile(r"^(inter|outfit|jetbrains-mono)-[a-z]+-[\d-]+-\d{2}\.woff2$")
        for name in woff2:
            self.assertRegex(name, pattern)
        self.assertTrue((fonts_dir / "LICENSE.txt").is_file())
        # stable names must not reuse the hashed export file names (R115)
        export_names = {p.name for p in (REPO_ROOT / "frontend" / "out" /
                                          "_next" / "static" / "media").glob("*.woff2")}
        self.assertFalse(set(woff2) & export_names)

    def test_fonts_css_references_only_existing_local_files(self):
        css = (self.out / "website-assets" / "fonts.css").read_text(encoding="utf-8")
        urls = re.findall(r"url\((fonts/[^)]+)\)", css)
        self.assertEqual(len(urls), 15)
        for url in urls:
            self.assertTrue((self.out / "website-assets" / url.split("?")[0]).is_file(), url)
        self.assertEqual(css.count("Fallback"), 3)
        self.assertNotIn("http", css)

    def test_no_external_resources_in_artifacts(self):
        artifacts = [
            self.out / "website-assets" / name
            for name in ("theme.css", "fonts.css", "site.css", "components.css",
                         "theme.js", "i18n.js")
        ] + [self.out / "theme-test.html", self.out / "layout-test.html",
             self.out / "website-assets" / "favicon.svg"]
        for path in artifacts:
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"https?://[^\s\"')]+", text):
                self.assertEqual(
                    match.group(0), "http://www.w3.org/2000/svg",
                    f"external resource in {path.name}: {match.group(0)}",
                )

    def test_demo_config_is_minimal_allowlisted(self):
        config = json.loads((self.out / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(set(config), {"uiDefaults"})
        ui = config["uiDefaults"]
        self.assertTrue(set(ui) <= {"skin", "theme", "lang"})
        self.assertIn(ui["skin"], self.info["skin_ids"])
        self.assertIn(ui["theme"], ("light", "dark", "system"))
        self.assertIn(ui["lang"], self.info["locale_ids"])

    def test_no_secrets_in_generated_artifacts(self):
        patterns = (r"abk_", r"sha256", r"apiKey", r"Bearer\s+[A-Za-z0-9]",
                    r'"keys"', r"x-api-key")
        for path in sorted(self.out.rglob("*")):
            if not path.is_file() or path.suffix == ".woff2":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pattern in patterns:
                self.assertNotRegex(text, pattern, f"secret-like content in {path.name}")

    def test_logo_instances_have_unique_ids_and_verbatim_geometry(self):
        html = (self.out / "layout-test.html").read_text(encoding="utf-8")
        ids = re.findall(r'id="(ab-logo-[^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 5 * 3)  # header + 4 demo (footer has no logo, LP-04b), 3 ids each
        self.assertEqual(html.count("<svg"), 5)  # header + 4 demo (footer has no logo)
        self.assertIn("M126 15 C64 8 15 48 15 108", html)  # original geometry
        self.assertIn("rotate(-10 132 140)", html)

    def test_logo_use_references_resolve_within_each_svg(self):
        # Regression: an unsubstituted placeholder (missing f-prefix) left a
        # literal "{instance_id}" in the use hrefs, so the second bubble and
        # the blend layer rendered nothing.
        html = (self.out / "layout-test.html").read_text(encoding="utf-8")
        self.assertNotIn("{instance_id}", html)
        for svg in re.findall(r"<svg\b.*?</svg>", html, re.S):
            ids = set(re.findall(r'id="([^"]+)"', svg))
            refs = re.findall(r'href="#([^"]+)"', svg)
            refs += re.findall(r"url\(#([^)]+)\)", svg)
            self.assertTrue(refs)
            for ref in refs:
                self.assertIn(ref, ids)

    def test_favicon_uses_native_oklch_and_color_mix(self):
        svg = (self.out / "website-assets" / "favicon.svg").read_text(encoding="utf-8")
        self.assertIn("color-mix(in oklab", svg)
        # warm light primary verbatim from the HyoAI appearance source
        warm = (REPO_ROOT / "frontend" / "app" / "appearance" / "warm.css").read_text(
            encoding="utf-8")
        primary = re.search(r"--primary:\s*([^;]+);", warm).group(1).strip()
        self.assertIn(primary, svg)

    def test_commented_out_tokens_do_not_count_as_definitions(self):
        # R121: commented declarations must not satisfy the token validation
        names = build._block_names(
            "/* --secondary: oklch(0 0 0); */\n--primary: oklch(0 0 0);"
        )
        self.assertEqual(names, {"--primary"})
        with self.assertRaises(build.BuildError):
            build._require(
                build._block_names("/* --primary: oklch(0 0 0); */"),
                build.ROOT_REQUIRED, "commented block",
            )

    def test_i18n_catalogs_and_page_keys_match(self):
        de = json.loads((REPO_ROOT / "website" / "src" / "i18n" / "de.json")
                        .read_text(encoding="utf-8"))
        en = json.loads((REPO_ROOT / "website" / "src" / "i18n" / "en.json")
                        .read_text(encoding="utf-8"))
        self.assertEqual(set(de), set(en))
        html = (self.out / "layout-test.html").read_text(encoding="utf-8")
        keys = set(re.findall(r"data-i18n(?:-placeholder)?=\"([^\"]+)\"", html))
        self.assertTrue(keys)
        self.assertTrue(keys <= set(de), f"missing keys: {sorted(keys - set(de))}")

    def test_layout_test_page_covers_components(self):
        html = (self.out / "layout-test.html").read_text(encoding="utf-8")
        for token in ("ab-btn--primary", "ab-btn--secondary", "ab-link",
                      "ab-input", "ab-card", "ab-msg--success", "ab-msg--error",
                      "ab-tabs", "ab-table", "ab-metric", "ab-container--wide",
                      "assets/i18n.js", "assets/favicon.svg"):
            self.assertIn(token, html, msg=f"{token} not present")


class Task173Tests(unittest.TestCase):
    """Task 17.3: nested pages, /website-assets/ prefix (R123), catalogs, nav."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.out = _fresh_out(self.tmp)
        self.info = build.assemble(self.out, REPO_ROOT)

    def _page(self, slug):
        if slug == "landing":
            path = self.out / "index.html"
        elif slug == "hub":
            path = self.out / "dev" / "index.html"
        else:
            path = self.out / slug / "index.html"
        return path.read_text(encoding="utf-8")

    def test_nested_pages_exist_with_nav_and_current_marker(self):
        for slug in ("about", "contacts"):
            html = self._page(slug)
            self.assertIn(f'data-page="{slug}"', html)
            self.assertIn(f'data-nav="{slug}" aria-current="page"', html)
            self.assertIn('href="/"', html)  # navigation on every page
            self.assertIn("/website-assets/theme.js", html)
            self.assertIn("/website-assets/i18n.js", html)
        landing = self._page("landing")
        self.assertIn('<a class="ab-nav__brand" href="/" aria-current="page"', landing)
        self.assertNotIn('data-nav="start"', landing)
        self.assertRegex(landing, r'href="/website-assets/landing\.css\?v=[0-9a-f]{8}"')
        self.assertIn("land.hero.title", landing)
        self.assertIn('href="https://ai.kombrink.page/"', landing)

    def test_pages_use_origin_absolute_asset_prefix_only(self):
        pages = [
            self.out / "index.html", self.out / "dev" / "index.html",
            self.out / "layout-test.html", self.out / "theme-test.html",
            self.out / "about" / "index.html", self.out / "contacts" / "index.html",
        ]
        for path in pages:
            html = path.read_text(encoding="utf-8")
            self.assertNotRegex(
                html, r"(?:src|href)=\"assets/", f"relative asset reference in {path.name}"
            )

    def test_three_catalogs_with_identical_complete_key_sets(self):
        key_sets = {}
        for locale in ("de", "en", "fr"):
            catalog = json.loads(
                (self.out / "website-assets" / "i18n" / f"{locale}.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertTrue(
                all(isinstance(value, str) and value for value in catalog.values()),
                f"non-string or empty value in {locale} catalog",
            )
            key_sets[locale] = set(catalog)
        self.assertEqual(key_sets["de"], key_sets["en"])
        self.assertEqual(key_sets["de"], key_sets["fr"])
        for slug in ("about", "contacts"):
            self.assertIn(f"page.{slug}.title", key_sets["de"])
        self.assertIn("land.hero.title", key_sets["de"])
        self.assertIn("footer.imprint", key_sets["de"])
        self.assertIn("page.privacy.title", key_sets["de"])
        self.assertIn("page.licenses.title", key_sets["de"])
        for legacy in ("land.features.h", "land.how.h", "land.cta.h",
                       "footer.copy", "footer.theme", "footer.contacts"):
            self.assertNotIn(legacy, key_sets["de"])

    def test_hub_links_to_new_pages_and_demos(self):
        html = self._page("hub")
        for href in ("/", "/about/", "/contacts/", "/layout-test.html",
                     "/theme-test.html"):
            self.assertIn(f'href="{href}"', html)

    def test_landing_css_is_copied_from_source(self):
        built = (self.out / "website-assets" / "landing.css").read_bytes()
        source = (REPO_ROOT / "website" / "src" / "assets" / "landing.css").read_bytes()
        self.assertEqual(built, source)

    def test_icon_svg_allowlist_and_unknown_name(self):
        for name in ("messages-square", "user-plus", "smartphone",
                     "shield-check", "server", "sun", "moon", "monitor",
                     "check", "languages"):
            svg = build.icon_svg(name)
            self.assertIn('class="ab-icon"', svg)
            self.assertIn('stroke="currentColor"', svg)
            self.assertIn('aria-hidden="true"', svg)
            self.assertIn('width="24" height="24"', svg)
        with self.assertRaises(build.BuildError):
            build.icon_svg("not-a-real-icon")

    def test_landing_entry_experience(self):
        html = self._page("landing")
        self.assertNotIn("ab-logo--hero", html)  # no central hero logo
        self.assertNotIn("land.hero.eyebrow", html)
        self.assertIn('data-i18n="land.use.h"', html)
        self.assertIn('data-i18n="land.register.h"', html)
        self.assertIn('aria-disabled="true"', html)
        self.assertIn('href="mailto:langley@mailbox.org"', html)
        self.assertNotIn('href="mailto: ', html)
        self.assertIn('data-i18n="land.register.unavailable"', html)
        for name in ("smartphone", "shield-check", "server"):
            self.assertIn('class="ab-icon"', html)
        self.assertIn('data-i18n="land.info.1.h"', html)
        self.assertIn('data-i18n="land.info.3.p"', html)
        self.assertIn('class="ab-skip-link"', html)
        self.assertIn('id="main-content"', html)
        self.assertTrue((self.out / "website-assets" / "icons" / "LICENSE.txt").is_file())
        self.assertTrue((self.out / "website-assets" / "theme-switcher.js").is_file())
        for legacy in ("land.features.h", "land.how.h", "land.cta.h",
                       "land.privacy.h", "land.open.h"):
            self.assertNotIn(legacy, html)
        self.assertIn('class="ab-theme__button"', html)
        self.assertIn('class="ab-lang__button"', html)
        self.assertIn('data-lang="fr"', html)
        self.assertIn('data-i18n="lang.toggle"', html)
        self.assertTrue((self.out / "website-assets" / "language-switcher.js").is_file())
        self.assertIn('data-theme-mode="system"', html)
        self.assertIn("ab-theme__item", html)

    def test_asset_urls_carry_deterministic_content_versions(self):
        html = self._page("landing")
        for asset in ("theme.css", "site.css", "components.css", "landing.css",
                      "theme.js", "i18n.js", "theme-switcher.js", "favicon.svg"):
            self.assertRegex(html, rf'/website-assets/{re.escape(asset)}\?v=[0-9a-f]{{8}}')
        fonts_css = (self.out / "website-assets" / "fonts.css").read_text(encoding="utf-8")
        self.assertRegex(fonts_css, r'fonts/[\w-]+\.woff2\?v=[0-9a-f]{8}')

    def test_lp04c_defensive_rendering(self):
        site_css = (self.out / "website-assets" / "site.css").read_text(encoding="utf-8")
        self.assertIn("svg.ab-icon", site_css)
        self.assertIn(".ab-theme--ready", site_css)
        switcher = (self.out / "website-assets" / "theme-switcher.js").read_text(encoding="utf-8")
        self.assertIn('ab-theme--ready', switcher)
        self.assertIn('hidden', (self.out / "index.html").read_text(encoding="utf-8"))

    def test_privacy_and_licenses_pages_and_impressum_anchor(self):
        privacy = (self.out / "privacy" / "index.html").read_text(encoding="utf-8")
        licenses = (self.out / "licenses" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-i18n="page.privacy.title"', privacy)
        self.assertIn('data-i18n="privacy.placeholder"', privacy)
        self.assertIn('data-i18n="page.licenses.title"', licenses)
        self.assertIn('data-i18n="licenses.placeholder"', licenses)
        contacts = (self.out / "contacts" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="impressum"', contacts)
        self.assertIn("setMode", (self.out / "website-assets" / "theme.js").read_text(encoding="utf-8"))

    def test_start_redirects_to_root(self):
        html = (self.out / "start" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta http-equiv="refresh" content="0; url=/">', html)
        self.assertIn('<link rel="canonical" href="/">', html)

    def test_contacts_marks_missing_operator_data_explicitly(self):
        html = self._page("contacts")
        de_catalog = json.loads(
            (REPO_ROOT / "website" / "src" / "i18n" / "de.json").read_text(encoding="utf-8")
        )
        self.assertIn("contacts.operator.value", html)
        self.assertIn(de_catalog["contacts.operator.value"], html)
        self.assertIn("contacts.imprint.h", html)

    def test_footer_three_links_on_every_page(self):
        for slug in ("hub", "landing", "about", "contacts", "privacy",
                     "licenses"):
            html = self._page(slug)
            self.assertIn('data-i18n="footer.imprint"', html)
            self.assertIn('href="/contacts/#impressum"', html)
            self.assertIn('data-i18n="footer.privacy"', html)
            self.assertIn('href="/privacy/"', html)
            self.assertIn('data-i18n="footer.licenses"', html)
            self.assertIn('href="/licenses/"', html)
            footer = html[html.index("<footer"):]
            self.assertNotIn("ab-logo", footer)

    def test_public_pages_carry_no_internal_infrastructure_details(self):
        lowered = ""
        for slug in ("landing", "about", "contacts"):
            lowered += self._page(slug).lower()
        for pattern in ("192.168.", "10.77.", "uberspace", "diphda", "gpu25",
                        "ai-buddy-staging", "keys.json"):
            self.assertNotIn(pattern, lowered)


if __name__ == "__main__":
    unittest.main()