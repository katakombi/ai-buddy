#!/usr/bin/env python3
"""Tests for scripts/config-deploy.py (task 15d.6).

Covers the deterministic generation, validation, override handling, base
immutability, reproducibility, invalid-input rejection and the deployment
safety gates (no remote write on validation failure, production requires
--yes) plus rollback behaviour.  Remote calls are mocked; the real staging
deployment is exercised separately in the staging acceptance step.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
TOOL_PATH = os.path.join(HERE, "config-deploy.py")
BASE_PATH = os.path.join(REPO_ROOT, "config", "config.json")
FIXTURE_STAGING = os.path.join(HERE, "test_fixtures", "staging-effective-expected.json")

_spec = importlib.util.spec_from_file_location("config_deploy", TOOL_PATH)
cd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cd)


def _load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


class GenerationTests(unittest.TestCase):
    def test_staging_matches_deployed_fixture(self):
        """The generated staging config is semantically identical to the
        configuration currently deployed on diphda (semantic preservation)."""
        expected = _load(FIXTURE_STAGING)
        self.assertEqual(cd.generate("staging"), expected)

    def test_production_equals_base(self):
        """Production has no overrides, so it is exactly the base config."""
        self.assertEqual(cd.generate("production"), _load(BASE_PATH))

    def test_reproducible(self):
        self.assertEqual(cd.generate("staging"), cd.generate("staging"))
        self.assertEqual(cd.generate("production"), cd.generate("production"))

    def test_base_file_untouched_by_generation(self):
        def read_base():
            with open(BASE_PATH, encoding="utf-8") as handle:
                return handle.read()
        before = read_base()
        cd.generate("staging")
        cd.generate("production")
        after = read_base()
        self.assertEqual(before, after)

    def test_staging_override_effects(self):
        cfg = cd.generate("staging")
        base = _load(BASE_PATH)
        self.assertNotIn("mcp", cfg)                      # removed via _remove
        self.assertEqual(cfg["systemPrompt"], base["systemPrompt"])
        self.assertEqual(cfg["seedVersion"], base["seedVersion"])
        self.assertFalse(cfg["uiDefaults"]["enforce"])
        self.assertEqual(cfg["uiDefaults"]["sampling"]["maxTokens"], -1)
        # base sampling values survive the deep merge
        self.assertEqual(cfg["uiDefaults"]["sampling"]["temperature"],
                         base["uiDefaults"]["sampling"]["temperature"])
        self.assertEqual([c["label"] for c in cfg["suggestions"]["de"]],
                         ["Schreiben", "Technik"])

    def test_unknown_environment_rejected(self):
        with self.assertRaises(cd.ConfigError):
            cd.generate("bogus")


class ValidateTests(unittest.TestCase):
    def test_valid_configs(self):
        self.assertEqual(cd.validate(cd.generate("staging")), [])
        self.assertEqual(cd.validate(cd.generate("production")), [])

    def test_missing_app_name(self):
        cfg = cd.generate("production")
        cfg["appName"] = ""
        self.assertTrue(any("appName" in e for e in cd.validate(cfg)))

    def test_empty_models(self):
        cfg = cd.generate("production")
        cfg["models"] = []
        self.assertTrue(any("models" in e for e in cd.validate(cfg)))

    def test_bad_default_model(self):
        cfg = cd.generate("production")
        cfg["defaultModel"] = "does-not-exist"
        self.assertTrue(any("defaultModel" in e for e in cd.validate(cfg)))

    def test_secret_field_with_value_rejected(self):
        cfg = cd.generate("production")
        cfg["apiKey"] = "sk-real-secret-value"
        errors = cd.validate(cfg)
        self.assertTrue(any("secret-like field" in e for e in errors))

    def test_non_object_rejected(self):
        self.assertTrue(cd.validate(["not", "an", "object"]))


class LoadJsonTests(unittest.TestCase):
    def test_invalid_json_rejected(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as tmp:
            tmp.write("{ this is not valid json")
            path = tmp.name
        try:
            with self.assertRaises(cd.ConfigError):
                cd.load_json(path)
        finally:
            os.unlink(path)

    def test_missing_file_rejected(self):
        with self.assertRaises(cd.ConfigError):
            cd.load_json(os.path.join(REPO_ROOT, "config", "no-such-file.json"))


class MergeTests(unittest.TestCase):
    def test_deep_merge_nested(self):
        base = {"a": {"x": 1, "y": 2}, "b": 3}
        over = {"a": {"y": 20, "z": 30}}
        self.assertEqual(cd.deep_merge(base, over),
                         {"a": {"x": 1, "y": 20, "z": 30}, "b": 3})

    def test_list_replaced_wholesale(self):
        base = {"items": [1, 2, 3]}
        over = {"items": [9]}
        self.assertEqual(cd.deep_merge(base, over), {"items": [9]})

    def test_remove_nested_path(self):
        cfg = {"a": {"b": {"c": 1}}, "d": 2}
        cd.remove_paths(cfg, ["a.b.c", "d"])
        self.assertEqual(cfg, {"a": {"b": {}}})

    def test_remove_missing_path_is_noop(self):
        cfg = {"a": 1}
        cd.remove_paths(cfg, ["x.y.z"])
        self.assertEqual(cfg, {"a": 1})


class DeploySafetyTests(unittest.TestCase):
    def test_validation_failure_blocks_remote_write(self):
        with mock.patch.object(cd, "generate", return_value={"appName": ""}), \
             mock.patch.object(cd, "_run_remote") as remote, \
             mock.patch.object(cd.subprocess, "run") as scp:
            rc = cd.cmd_deploy("staging", yes=False, ssh_override=None,
                               path_override=None)
        self.assertEqual(rc, 1)
        remote.assert_not_called()
        scp.assert_not_called()

    def test_production_requires_yes(self):
        with mock.patch.object(cd, "_run_remote") as remote, \
             mock.patch.object(cd.subprocess, "run") as scp:
            rc = cd.cmd_deploy("production", yes=False, ssh_override=None,
                               path_override=None)
        self.assertEqual(rc, 1)
        remote.assert_not_called()
        scp.assert_not_called()

    def test_rollback_restores_newest_backup(self):
        calls = []

        def fake_remote(ssh_target, command):
            calls.append(command)
            if command.startswith("ls -t"):
                out = "ai-buddy-staging/hyoai-config.json.bak-20260101-000000\n"
            else:
                out = "RESTORED\n"
            return subprocess.CompletedProcess(args=[], returncode=0,
                                               stdout=out, stderr="")

        with mock.patch.object(cd, "_run_remote", side_effect=fake_remote):
            rc = cd.cmd_rollback("staging", ssh_override=None,
                                 path_override=None)
        self.assertEqual(rc, 0)
        # the newest backup is selected and restored via an atomic rename
        self.assertTrue(any("bak-20260101-000000" in c for c in calls))
        self.assertTrue(any("mv -f" in c and "hyoai-config.json" in c for c in calls))

    def test_rollback_without_backup_fails(self):
        with mock.patch.object(cd, "_run_remote",
                               return_value=subprocess.CompletedProcess(
                                   args=[], returncode=0, stdout="", stderr="")):
            rc = cd.cmd_rollback("staging", ssh_override=None,
                                 path_override=None)
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()