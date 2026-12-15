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
        self.assertTrue((out / "assets" / "theme.css").is_file())
        self.assertTrue((out / "assets" / "theme.js").is_file())
        self.assertTrue((out / "theme-test.html").is_file())
        self.assertTrue((out / "config.json").is_file())
        self.assertEqual(info["skin_ids"], ["flat", "soft", "contrast", "warm", "forest", "dim"])
        self.assertEqual(info["locale_ids"], ["fr", "en", "de"])

    def test_all_skins_present_light_and_dark(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        css = (out / "assets" / "theme.css").read_text(encoding="utf-8")
        # flat base via :root/.dark, every skin via its two selectors
        self.assertIn(":root {", css)
        self.assertIn(".dark {", css)
        for skin in SKINS:
            self.assertRegex(css, re.compile(r'^html\[data-skin="%s"\] \{' % skin, re.M))
            self.assertRegex(css, re.compile(r'^html\[data-skin="%s"\]\.dark \{' % skin, re.M))

    def test_cascade_order_matches_hyoai(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        css = (out / "assets" / "theme.css").read_text(encoding="utf-8")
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
        css = (out / "assets" / "theme.css").read_text(encoding="utf-8")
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
        css = (out / "assets" / "theme.css").read_text(encoding="utf-8")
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
        css = (out / "assets" / "theme.css").read_text(encoding="utf-8")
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
        for name in ("assets/theme.css", "assets/theme.js", "theme-test.html", "config.json"):
            self.assertEqual((out_a / name).read_bytes(), (out_b / name).read_bytes(),
                             msg=f"{name} is not deterministic")

    def test_skin_ids_derived_from_hyoai(self):
        out = _fresh_out(self.tmp)
        self._build(out)
        js = (out / "assets" / "theme.js").read_text(encoding="utf-8")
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
        self.css = (self.out / "assets" / "theme.css").read_text(encoding="utf-8")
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


if __name__ == "__main__":
    unittest.main()