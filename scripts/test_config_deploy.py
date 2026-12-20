#!/usr/bin/env python3
"""Tests for scripts/config-deploy.py (tasks 15d.6, 15d.6a and 15f.2).

Covers the deterministic generation, validation, override handling, base
immutability, reproducibility, invalid-input rejection and the deployment
safety gates (no remote write on validation failure, production requires
--yes), plus the task 15d.6a hardening (R86-R90) and the task 15f.2
corrections (R91-R94):

* R86 environment-aware endpoint validation (swapped/misleading hosts,
  shared external endpoints, service endpoints)
* R87 chmod-before-swap guarantee, explicit missing-target handling,
  temp-file cleanup, backup-before-swap ordering
* R88 strict JSON (duplicate keys, NaN/Infinity, non-finite numbers),
  object checks for base/overrides, _remove validation, strict output
* R89 shlex-quoted remote arguments, leading-dash/colon/newline rejection
* R90 stamp-based backup selection (never mtime), unique backup names,
  candidate validation, pre-save of the current config, atomic restore,
  production rollback --yes
* R91 ssh-target and remote-path allowlists, raw (unquoted) scp
  destinations for SFTP-transport compatibility
* R92 chronologically sortable backup stamps (microsecond component),
  historical formats still selectable
* R93 rollback candidates pass the full deploy validation before being
  restored; invalid candidates are skipped
* R94 nested '_remove' rejected at every depth, including inside arrays

The isolated tests run the real remote command builders against a temporary
directory with real bash (and a fake scp that copies files), so actual
failure behaviour of cp/chmod/mv is exercised, not only generated strings.
"""
from __future__ import annotations

import glob
import importlib.util
import json
import os
import shlex
import shutil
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


def _write_temp(text):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                     encoding="utf-8") as tmp:
        tmp.write(text)
        return tmp.name


def _minimal_config(**overrides):
    cfg = {
        "appName": "TestApp",
        "defaultModel": "m1",
        "models": [{"id": "m1", "baseUrl": "/llm", "model": "test-model"}],
    }
    cfg.update(overrides)
    return cfg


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
        self.assertIsNone(cfg.get("mcp"))                 # image generation off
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


    def test_disabled_features_in_effective_configs(self):
        # Image generation and audio attachments stay disabled in both
        # environments; re-enabling requires an explicit base-config change.
        for env in cd.VALID_ENVS:
            cfg = cd.generate(env)
            self.assertIsNone(cfg.get("mcp"))
            self.assertIs(cfg["models"][0]["modalities"]["audio"], False)
            self.assertEqual(cfg["seedVersion"], 4)

    def test_suggestion_groups_per_environment(self):
        staging = cd.generate("staging")
        production = cd.generate("production")
        self.assertEqual(len(staging["suggestions"]["de"]), 2)
        self.assertEqual(len(staging["suggestions"]["en"]), 2)
        self.assertNotIn("Multimedia",
                         [g["label"] for g in staging["suggestions"]["de"]])
        prod_de = production["suggestions"]["de"]
        self.assertEqual([g["label"] for g in prod_de],
                         ["Schreiben", "Multimedia", "Technik"])
        self.assertEqual(prod_de[1]["items"], [])


class DeployTargetsTests(unittest.TestCase):
    """Release 0.1.0-FINAL 3.3: deploy and rollback hit the right environment."""

    def test_production_target_is_diphda_prod_config(self):
        target = cd.TARGETS["production"]
        self.assertEqual(target["ssh"], "kombrink@diphda.uberspace.de")
        self.assertEqual(target["remote_path"],
                         "ai-buddy-prod/hyoai-config.json")

    def test_staging_target_unchanged(self):
        target = cd.TARGETS["staging"]
        self.assertEqual(target["ssh"], "kombrink@diphda.uberspace.de")
        self.assertEqual(target["remote_path"],
                         "ai-buddy-staging/hyoai-config.json")

    def test_deploy_uses_default_production_target(self):
        calls = []

        def fake_remote(ssh_target, command):
            calls.append((ssh_target, command))
            if "EXISTS" in command:
                out = "EXISTS"
            elif "BACKED_UP" in command:
                out = "BACKED_UP"
            elif "SWAPPED" in command:
                out = "SWAPPED"
            else:
                out = ""
            return subprocess.CompletedProcess(args=[], returncode=0,
                                               stdout=out, stderr="")

        with mock.patch.object(cd, "_run_remote", side_effect=fake_remote), \
             mock.patch.object(cd.subprocess, "run",
                               return_value=subprocess.CompletedProcess(
                                   args=[], returncode=0, stdout="",
                                   stderr="")):
            rc = cd.cmd_deploy("production", yes=True, ssh_override=None,
                               path_override=None)
        self.assertEqual(rc, 0)
        self.assertTrue(calls)
        self.assertTrue(all(ssh == "kombrink@diphda.uberspace.de"
                            for ssh, _ in calls))
        self.assertTrue(any("ai-buddy-prod/hyoai-config.json" in c
                            for _, c in calls))
        self.assertFalse(any("ai-buddy-staging/hyoai-config.json" in c
                             for _, c in calls))

    def test_rollback_uses_default_production_target(self):
        calls = []

        def fake_remote(ssh_target, command):
            calls.append((ssh_target, command))
            if "ls -1" in command and ".bak-*" in command:
                out = ("ai-buddy-prod/hyoai-config.json.bak-"
                       "20260101-000000-abcdef\n")
            elif "cat " in command:
                out = json.dumps(_minimal_config())
            elif "echo PRESAVED" in command:
                out = "PRESAVED"
            elif "echo RESTORED" in command:
                out = "RESTORED"
            else:
                out = ""
            return subprocess.CompletedProcess(args=[], returncode=0,
                                               stdout=out, stderr="")

        with mock.patch.object(cd, "_run_remote", side_effect=fake_remote):
            rc = cd.cmd_rollback("production", yes=True, ssh_override=None,
                                 path_override=None)
        self.assertEqual(rc, 0)
        self.assertTrue(all(ssh == "kombrink@diphda.uberspace.de"
                            for ssh, _ in calls))
        self.assertTrue(any("ai-buddy-prod/hyoai-config.json.bak-"
                            "20260101-000000-abcdef" in c
                            for _, c in calls))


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


class EndpointValidationTests(unittest.TestCase):
    """R86: effective config validated against the selected environment."""

    def _cfg_with_base_url(self, url):
        cfg = cd.generate("production")
        cfg["models"][0]["baseUrl"] = url
        return cfg

    def test_relative_endpoints_valid_in_both_envs(self):
        # the real configs use relative /llm and /mcp: same origin, both envs
        self.assertEqual(cd.validate(cd.generate("staging"), env="staging"), [])
        self.assertEqual(cd.validate(cd.generate("production"), env="production"), [])

    def test_same_env_host_accepted(self):
        cfg = self._cfg_with_base_url("https://ai-dev.kombrink.page/llm")
        self.assertEqual(cd.validate(cfg, env="staging"), [])
        cfg2 = self._cfg_with_base_url("https://ai.kombrink.page/llm")
        self.assertEqual(cd.validate(cfg2, env="production"), [])

    def test_swapped_endpoint_rejected(self):
        cfg = self._cfg_with_base_url("https://ai.kombrink.page/llm")
        self.assertTrue(any("baseUrl" in e for e in cd.validate(cfg, env="staging")))
        cfg2 = self._cfg_with_base_url("https://ai-dev.kombrink.page/llm")
        self.assertTrue(any("baseUrl" in e for e in cd.validate(cfg2, env="production")))

    def test_misleading_hostname_rejected(self):
        # substring checks would accept both; exact comparison must not
        cfg = self._cfg_with_base_url("https://ai.kombrink.page.evil.example/llm")
        self.assertTrue(cd.validate(cfg, env="production"))
        cfg2 = self._cfg_with_base_url("https://notai.kombrink.page/llm")
        self.assertTrue(cd.validate(cfg2, env="production"))

    def test_mcp_service_endpoint_checked(self):
        cfg = cd.generate("production")
        cfg["mcp"] = {"servers": [{"url": "https://ai-dev.kombrink.page/mcp"}]}
        errors = cd.validate(cfg, env="production")
        self.assertTrue(any("mcp.servers[0].url" in e for e in errors))

    def test_shared_external_endpoint_allowed_in_both(self):
        cfg = self._cfg_with_base_url("https://shared.example.org/llm")
        shared = {"shared.example.org"}
        self.assertEqual(cd.validate(cfg, env="staging", shared_hosts=shared), [])
        self.assertEqual(cd.validate(cfg, env="production", shared_hosts=shared), [])

    def test_absolute_url_structure_rejected(self):
        cfg = self._cfg_with_base_url("ftp://ai.kombrink.page/llm")
        self.assertTrue(any("scheme" in e for e in cd.validate(cfg, env="production")))
        cfg2 = self._cfg_with_base_url("https://user:pass@ai.kombrink.page/llm")
        self.assertTrue(any("credentials" in e for e in cd.validate(cfg2, env="production")))

    def test_swapped_endpoint_blocks_remote_write(self):
        # deploy-level proof: a production-pinned endpoint in the staging
        # deploy must abort before any remote call
        pinned = self._cfg_with_base_url("https://ai.kombrink.page/llm")
        with mock.patch.object(cd, "generate", return_value=pinned), \
             mock.patch.object(cd, "_run_remote") as remote, \
             mock.patch.object(cd.subprocess, "run") as scp:
            rc = cd.cmd_deploy("staging", yes=False, ssh_override=None,
                               path_override=None)
        self.assertEqual(rc, 1)
        remote.assert_not_called()
        scp.assert_not_called()


class LoadJsonTests(unittest.TestCase):
    def test_invalid_json_rejected(self):
        path = _write_temp("{ this is not valid json")
        try:
            with self.assertRaises(cd.ConfigError):
                cd.load_json(path)
        finally:
            os.unlink(path)

    def test_missing_file_rejected(self):
        with self.assertRaises(cd.ConfigError):
            cd.load_json(os.path.join(REPO_ROOT, "config", "no-such-file.json"))


class StrictJsonTests(unittest.TestCase):
    """R88: strict JSON parsing, object checks and _remove validation."""

    def test_duplicate_keys_nested_rejected(self):
        path = _write_temp('{"a": {"x": 1, "x": 2}}')
        try:
            with self.assertRaises(cd.ConfigError):
                cd.load_json(path)
        finally:
            os.unlink(path)

    def test_duplicate_keys_top_level_rejected(self):
        path = _write_temp('{"appName": "A", "appName": "B"}')
        try:
            with self.assertRaises(cd.ConfigError):
                cd.load_json(path)
        finally:
            os.unlink(path)

    def test_nan_infinity_rejected(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            path = _write_temp('{"x": ' + literal + '}')
            try:
                with self.assertRaises(cd.ConfigError):
                    cd.load_json(path)
            finally:
                os.unlink(path)

    def test_huge_exponent_non_finite_rejected(self):
        # 1e400 is valid JSON text but parses to infinity in Python
        path = _write_temp('{"x": 1e400}')
        try:
            with self.assertRaises(cd.ConfigError):
                cd.load_json(path)
        finally:
            os.unlink(path)

    def test_base_must_be_object(self):
        path = _write_temp("[1, 2]")
        with mock.patch.object(cd, "BASE_PATH", path):
            with self.assertRaises(cd.ConfigError):
                cd.generate("production")

    def test_overrides_must_be_object(self):
        base = _write_temp(json.dumps(_minimal_config()))
        ov = _write_temp("[1]")
        try:
            with mock.patch.object(cd, "BASE_PATH", base), \
                 mock.patch.object(cd, "OVERRIDES_TEMPLATE", ov):
                with self.assertRaises(cd.ConfigError):
                    cd.generate("staging")
        finally:
            os.unlink(base)
            os.unlink(ov)

    def test_remove_must_be_list_of_paths(self):
        base = _write_temp(json.dumps(_minimal_config()))
        ov = _write_temp(json.dumps({"_remove": "models"}))   # bare string
        try:
            with mock.patch.object(cd, "BASE_PATH", base), \
                 mock.patch.object(cd, "OVERRIDES_TEMPLATE", ov):
                with self.assertRaises(cd.ConfigError):
                    cd.generate("staging")
        finally:
            os.unlink(base)
            os.unlink(ov)

    def test_remove_entries_validated(self):
        base = _write_temp(json.dumps(_minimal_config()))
        for bad in ([""], ["a..b"], [".a"], ["a."], [123], [None]):
            ov = _write_temp(json.dumps({"_remove": bad}))
            try:
                with mock.patch.object(cd, "BASE_PATH", base), \
                     mock.patch.object(cd, "OVERRIDES_TEMPLATE", ov):
                    with self.assertRaises(cd.ConfigError):
                        cd.generate("staging")
            finally:
                os.unlink(ov)
        os.unlink(base)

    def test_remove_top_level_only(self):
        base = _write_temp(json.dumps(_minimal_config()))
        ov = _write_temp(json.dumps({"uiDefaults": {"_remove": ["x"]}}))
        try:
            with mock.patch.object(cd, "BASE_PATH", base), \
                 mock.patch.object(cd, "OVERRIDES_TEMPLATE", ov):
                with self.assertRaises(cd.ConfigError):
                    cd.generate("staging")
        finally:
            os.unlink(base)
            os.unlink(ov)

    def test_remove_metadata_absent_from_effective(self):
        cfg = cd.generate("staging")
        self.assertNotIn("_remove", cfg)
        self.assertIsNone(cfg.get("mcp"))

    def test_missing_remove_path_still_noop(self):
        base = _write_temp(json.dumps({"appName": "A", "keep": 1}))
        ov = _write_temp(json.dumps({"_remove": ["no.such.path"]}))
        try:
            with mock.patch.object(cd, "BASE_PATH", base), \
                 mock.patch.object(cd, "OVERRIDES_TEMPLATE", ov):
                cfg = cd.generate("staging")
            self.assertEqual(cfg, {"appName": "A", "keep": 1})
        finally:
            os.unlink(base)
            os.unlink(ov)

    def test_effective_config_revalidated_after_merge(self):
        # a valid minimal base passes the post-merge validation ...
        base = _write_temp(json.dumps(_minimal_config()))
        with mock.patch.object(cd, "BASE_PATH", base):
            cfg = cd.generate("production")
            self.assertEqual(cd.validate(cfg, env="production"), [])
            # ... and a broken post-merge result is caught
            cfg["appName"] = ""
            self.assertTrue(any("appName" in e for e in cd.validate(cfg, env="production")))
        os.unlink(base)

    def test_dumps_rejects_nan(self):
        with self.assertRaises(ValueError):
            cd._dumps({"x": float("nan")})

    def test_dumps_output_strictly_parseable(self):
        text = cd._dumps(cd.generate("staging"))
        self.assertEqual(cd.parse_strict_json(text, "dump"), cd.generate("staging"))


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


class RemotePathSafetyTests(unittest.TestCase):
    """R89: quoted remote arguments, explicit rejection of dangerous paths."""

    def test_default_targets_unchanged(self):
        self.assertEqual(cd.TARGETS["staging"]["remote_path"],
                         "ai-buddy-staging/hyoai-config.json")
        self.assertEqual(cd.TARGETS["production"]["remote_path"],
                         "ai-buddy-prod/hyoai-config.json")

    def test_command_builders_quote_paths(self):
        path = "my dir/cfg.json"
        cmd = cd._remote_swap_cmd(path, "my dir/cfg.json.new-x")
        self.assertIn(cd.shquote(path), cmd)
        self.assertIn(cd.shquote("my dir/cfg.json.new-x"), cmd)

    def test_injection_payload_neutralized(self):
        # the ';' payload must stay inside one quoted argument
        cmd = cd._remote_backup_cmd("a;touch PWNED/cfg.json", "bak")
        with tempfile.TemporaryDirectory() as workdir:
            subprocess.run(["bash", "-c", cmd], cwd=workdir,
                           capture_output=True, text=True)
            self.assertFalse(os.path.exists(os.path.join(workdir, "PWNED")))

    def test_leading_dash_rejected(self):
        with mock.patch.object(cd, "_run_remote") as remote:
            rc = cd.cmd_deploy("staging", yes=False, ssh_override="local",
                               path_override="--yes.json")
        self.assertEqual(rc, 1)
        remote.assert_not_called()

    def test_colon_rejected(self):
        with mock.patch.object(cd, "_run_remote") as remote:
            rc = cd.cmd_rollback("staging", yes=False, ssh_override="local",
                                 path_override="a:b.json")
        self.assertEqual(rc, 1)
        remote.assert_not_called()

    def test_newline_rejected(self):
        with mock.patch.object(cd, "_run_remote") as remote:
            rc = cd.cmd_deploy("staging", yes=False, ssh_override="local",
                               path_override="a\nb.json")
        self.assertEqual(rc, 1)
        remote.assert_not_called()


class BackupNamingTests(unittest.TestCase):
    """R90: unique stamp-based backup names and candidate filtering."""

    def test_stamp_unique_within_same_second(self):
        stamps = {cd._backup_stamp() for _ in range(50)}
        self.assertEqual(len(stamps), 50)

    def test_stamp_format(self):
        # R92: the stamp carries a microsecond component so that backups
        # created within the same second sort chronologically.
        self.assertRegex(cd._backup_stamp(),
                         r"^\d{8}-\d{6}-\d{6}-[0-9a-f]{6}$")

    def test_candidates_filter_and_sort(self):
        names = [
            "cfg.json.bak-20260101-000000",           # historical format
            "cfg.json.bak-20260102-000000-abcdef",    # new format
            "cfg.json.bak-20260102-000000-AABCDE",    # uppercase suffix -> out
            "other.json.bak-20991231-235959-abcdef",  # foreign target
            "cfg.json.new-20260103-000000-abcdef",    # upload temp
            "cfg.json.tmp-20260103-000000-abcdef",    # rollback temp
            "cfg.json.rollback",                      # legacy temp name
        ]
        cands = cd.backup_candidates(names, "cfg.json")
        self.assertEqual([name for _stamp, _micro, name in cands],
                         ["cfg.json.bak-20260102-000000-abcdef",
                          "cfg.json.bak-20260101-000000"])

    def test_backup_rejection(self):
        # R93: a candidate passes only with the FULL deploy validation.
        valid = {"appName": "x", "defaultModel": "m1",
                 "models": [{"id": "m1", "baseUrl": "/llm", "model": "m"}]}
        self.assertIsNone(cd._backup_rejection(json.dumps(valid), "staging"))
        self.assertIsNotNone(cd._backup_rejection("{truncated", "staging"))
        self.assertIsNotNone(cd._backup_rejection("[1, 2]", "staging"))
        self.assertIsNotNone(cd._backup_rejection('{"appName": "x"}',
                                                  "staging"))
        self.assertIsNotNone(cd._backup_rejection('{"x": 1e400}', "staging"))
        # structurally incomplete configs that the old plausibility check
        # accepted are now rejected (this is the point of R93)
        self.assertIsNotNone(cd._backup_rejection(
            json.dumps({"appName": "x", "models": [{"id": "m"}]}), "staging"))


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
            if "ls -1" in command and ".bak-*" in command:
                out = "ai-buddy-staging/hyoai-config.json.bak-20260101-000000-abcdef\n"
            elif "cat " in command:
                out = json.dumps(_minimal_config())
            elif "echo PRESAVED" in command:
                out = "PRESAVED"
            elif "echo RESTORED" in command:
                out = "RESTORED"
            else:
                out = ""
            return subprocess.CompletedProcess(args=[], returncode=0,
                                               stdout=out, stderr="")

        with mock.patch.object(cd, "_run_remote", side_effect=fake_remote):
            rc = cd.cmd_rollback("staging", yes=False, ssh_override=None,
                                 path_override=None)
        self.assertEqual(rc, 0)
        # the newest backup is selected and restored via an atomic rename
        self.assertTrue(any("bak-20260101-000000-abcdef" in c for c in calls))
        self.assertTrue(any("mv -f" in c and "hyoai-config.json" in c for c in calls))

    def test_rollback_without_backup_fails(self):
        with mock.patch.object(cd, "_run_remote",
                               return_value=subprocess.CompletedProcess(
                                   args=[], returncode=0, stdout="", stderr="")):
            rc = cd.cmd_rollback("staging", yes=False, ssh_override=None,
                                 path_override=None)
        self.assertEqual(rc, 1)


# ---------------------------------------------------------------------------
# Isolated sandbox: real bash for the remote command builders, fake scp
# ---------------------------------------------------------------------------

class _Sandbox:
    """Local directory standing in for the remote host.

    ``remote`` executes the command builders with real bash (so the actual
    cp/chmod/mv failure behaviour is exercised); listing commands are emulated
    with an mtime-sorted directory listing so both the historical ``ls -t``
    selection and the new stamp-based selection see the same raw input.
    ``fake_scp`` copies the uploaded file to its destination.
    """

    def __init__(self):
        self.workdir = tempfile.mkdtemp(prefix="cfgdeploy-sandbox-")
        self._real_run = subprocess.run

    def remote(self, ssh_target, command):
        if "ls" in command and ".bak-*" in command:
            pattern = os.path.join(self.workdir, "**", "*.bak-*")
            names = sorted(glob.glob(pattern, recursive=True),
                           key=os.path.getmtime, reverse=True)
            rel = [os.path.relpath(name, self.workdir) for name in names]
            return subprocess.CompletedProcess(args=[], returncode=0,
                                               stdout="\n".join(rel) + "\n",
                                               stderr="")
        return self._real_run(["bash", "-c", command], cwd=self.workdir,
                              capture_output=True, text=True)

    def fake_scp(self, args, **kwargs):
        local_tmp = args[-2]
        remote_spec = args[-1]
        remote_part = remote_spec.split(":", 1)[1]
        parts = shlex.split(remote_part)
        target = parts[0] if parts else remote_part
        dest = os.path.join(self.workdir, target)
        parent = os.path.dirname(dest)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.copyfile(local_tmp, dest)
        return subprocess.CompletedProcess(args=args, returncode=0,
                                           stdout="", stderr="")

    def deploy(self, env, remote_path, yes=False):
        with mock.patch.object(cd, "_run_remote", side_effect=self.remote), \
             mock.patch.object(cd.subprocess, "run", side_effect=self.fake_scp):
            return cd.cmd_deploy(env, yes, ssh_override="local",
                                 path_override=remote_path)

    def rollback(self, env, remote_path, yes=False):
        with mock.patch.object(cd, "_run_remote", side_effect=self.remote), \
             mock.patch.object(cd.subprocess, "run", side_effect=self.fake_scp):
            return cd.cmd_rollback(env, yes, ssh_override="local",
                                   path_override=remote_path)

    def write_target(self, remote_path, text, mode=0o644):
        dest = os.path.join(self.workdir, remote_path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(dest, mode)
        return dest

    def read(self, remote_path):
        with open(os.path.join(self.workdir, remote_path), encoding="utf-8") as h:
            return h.read()

    def backups(self, remote_path):
        return sorted(glob.glob(os.path.join(self.workdir, remote_path + ".bak-*")))

    def cleanup(self):
        cfg_dir = os.path.join(self.workdir, "cfg")
        if os.path.isdir(cfg_dir):
            os.chmod(cfg_dir, 0o755)
        shutil.rmtree(self.workdir, ignore_errors=True)


class IsolatedDeployTests(unittest.TestCase):
    """R87/R89 exercised end-to-end against real bash in a temp directory."""

    REL = "cfg/config.json"

    def setUp(self):
        self.box = _Sandbox()

    def tearDown(self):
        self.box.cleanup()

    def test_deploy_success_preserves_permissions_and_backs_up(self):
        target = self.box.write_target(self.REL, "OLD CONTENT", mode=0o600)
        rc = self.box.deploy("staging", self.REL)
        self.assertEqual(rc, 0)
        # the target now carries the generated staging config
        self.assertEqual(json.loads(self.box.read(self.REL)), cd.generate("staging"))
        # permissions were taken over from the previous file
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
        # owner and group unchanged (same remote user throughout)
        st = os.stat(target)
        self.assertEqual(st.st_uid, os.getuid())
        self.assertEqual(st.st_gid, os.getgid())
        # the backup holds the pre-deploy content and exists before the swap
        backups = self.box.backups(self.REL)
        self.assertEqual(len(backups), 1)
        with open(backups[0], encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "OLD CONTENT")
        # no temporary upload file left behind
        self.assertEqual(self.box.backups(self.REL) +
                         glob.glob(os.path.join(self.box.workdir, self.REL + ".new-*")),
                         backups)

    def test_deploy_missing_target_aborts(self):
        rc = self.box.deploy("staging", self.REL)
        self.assertEqual(rc, 1)
        # never created blindly
        self.assertFalse(os.path.exists(os.path.join(self.box.workdir, self.REL)))

    def test_deploy_backup_failure_leaves_target_unchanged(self):
        target = self.box.write_target(self.REL, "OLD CONTENT", mode=0o000)
        rc = self.box.deploy("staging", self.REL)
        self.assertEqual(rc, 1)
        os.chmod(target, 0o644)
        self.assertEqual(self.box.read(self.REL), "OLD CONTENT")
        self.assertEqual(self.box.backups(self.REL), [])

    def test_deploy_swap_failure_keeps_target(self):
        # the fake scp flips the config directory read-only after the upload,
        # so the atomic rename (mv) fails while chmod succeeds
        target = self.box.write_target(self.REL, "OLD CONTENT")
        cfg_dir = os.path.join(self.box.workdir, "cfg")

        def flip_after_copy(args, **kwargs):
            rc = self.box.fake_scp(args, **kwargs)
            os.chmod(cfg_dir, 0o555)
            return rc

        with mock.patch.object(cd, "_run_remote", side_effect=self.box.remote), \
             mock.patch.object(cd.subprocess, "run", side_effect=flip_after_copy):
            rc = cd.cmd_deploy("staging", yes=False, ssh_override="local",
                               path_override=self.REL)
        os.chmod(cfg_dir, 0o755)
        self.assertEqual(rc, 1)
        self.assertEqual(self.box.read(self.REL), "OLD CONTENT")

    def test_swap_command_chmod_failure_blocks_swap(self):
        # builder-level proof: chmod against a missing reference must block
        # the swap, report the error and remove the temporary file
        with tempfile.TemporaryDirectory() as workdir:
            tmp_name = "upload.tmp"
            with open(os.path.join(workdir, tmp_name), "w") as handle:
                handle.write("{}")
            proc = subprocess.run(["bash", "-c",
                                   cd._remote_swap_cmd("missing.json", tmp_name)],
                                  cwd=workdir, capture_output=True, text=True)
            self.assertNotIn("SWAPPED", proc.stdout)
            self.assertIn("DEPLOY_SWAP_FAILED", proc.stderr)
            self.assertIn("chmod", proc.stderr)          # error not suppressed
            self.assertFalse(os.path.exists(os.path.join(workdir, tmp_name)))

    def test_deploy_path_with_space_rejected(self):
        # R91: paths outside the documented allowlist are rejected before
        # any remote call.  (Under the modern SFTP transport the old
        # shell-quoted scp destination would have created a file whose name
        # literally contained the quotes instead of the intended target.)
        rel = "dir with space/config.json"
        self.box.write_target(rel, "OLD CONTENT")
        rc = self.box.deploy("staging", rel)
        self.assertEqual(rc, 1)
        self.assertEqual(self.box.read(rel), "OLD CONTENT")

    def test_deploy_path_with_apostrophe_rejected(self):
        rel = "d'irt/config.json"
        self.box.write_target(rel, "OLD CONTENT")
        rc = self.box.deploy("staging", rel)
        self.assertEqual(rc, 1)
        self.assertEqual(self.box.read(rel), "OLD CONTENT")

    def test_deploy_path_with_glob_metachar_rejected(self):
        rel = "wild*card/config.json"
        self.box.write_target(rel, "OLD CONTENT")
        rc = self.box.deploy("staging", rel)
        self.assertEqual(rc, 1)
        self.assertEqual(self.box.read(rel), "OLD CONTENT")


class IsolatedRollbackTests(unittest.TestCase):
    """R90 exercised end-to-end against real bash in a temp directory."""

    REL = "cfg/config.json"
    # R93: rollback candidates now pass the full deploy validation, so the
    # fixture must be a genuinely valid config (defaultModel included).
    VALID = json.dumps({"appName": "AIBuddy", "defaultModel": "m1",
                        "models": [{"id": "m1", "baseUrl": "/llm", "model": "m"}]})

    def setUp(self):
        self.box = _Sandbox()

    def tearDown(self):
        self.box.cleanup()

    def _make_backup(self, remote_path, stamp, text, mtime):
        name = os.path.join(self.box.workdir, remote_path + ".bak-" + stamp)
        os.makedirs(os.path.dirname(name), exist_ok=True)
        with open(name, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.utime(name, (mtime, mtime))
        return name

    def test_rollback_cycle_isolated(self):
        original = json.dumps(dict(json.loads(self.VALID), marker="ORIGINAL"))
        self.box.write_target(self.REL, original)
        rc = self.box.deploy("staging", self.REL)
        self.assertEqual(rc, 0)
        deployed = self.box.read(self.REL)
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        # the target is back to the original content
        self.assertEqual(self.box.read(self.REL), original)
        # the rolled-back state was pre-saved and is recoverable
        backups = self.box.backups(self.REL)
        contents = []
        for name in backups:
            with open(name, encoding="utf-8") as handle:
                contents.append(handle.read())
        self.assertIn(original, contents)      # the pre-deploy backup
        self.assertIn(deployed, contents)      # the pre-save of the deploy

    def test_rollback_selects_by_stamp_not_mtime(self):
        self.box.write_target(self.REL, "CURRENT")
        # older stamp but NEWER mtime would win under ls -t
        self._make_backup(self.REL, "20260101-000000-aaaaaa",
                          json.dumps(dict(json.loads(self.VALID), marker="OLD")),
                          mtime=__import__("time").time())
        self._make_backup(self.REL, "20260202-000000-bbbbbb",
                          json.dumps(dict(json.loads(self.VALID), marker="NEW")),
                          mtime=0)
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.box.read(self.REL))["marker"], "NEW")

    def test_rollback_skips_invalid_backup(self):
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup(self.REL, "20260101-000000-aaaaaa", "{corrupt",
                          mtime=0)
        self._make_backup(self.REL, "20260202-000000-bbbbbb", self.VALID,
                          mtime=__import__("time").time())
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.box.read(self.REL)), json.loads(self.VALID))

    def test_rollback_all_invalid_aborts(self):
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup(self.REL, "20260101-000000-aaaaaa", "{corrupt",
                          mtime=__import__("time").time())
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 1)
        self.assertEqual(self.box.read(self.REL), "CURRENT")

    def test_rollback_no_backup_aborts(self):
        self.box.write_target(self.REL, "CURRENT")
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 1)
        self.assertEqual(self.box.read(self.REL), "CURRENT")

    def test_rollback_current_preserved(self):
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup(self.REL, "20260101-000000-aaaaaa", self.VALID,
                          mtime=0)
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        # the pre-rollback state was saved as a backup, never lost
        found = False
        for name in self.box.backups(self.REL):
            with open(name, encoding="utf-8") as handle:
                if handle.read() == "CURRENT":
                    found = True
        self.assertTrue(found)

    def test_rollback_missing_current_allowed(self):
        # no current config: the backup is restored fresh (documented)
        self._make_backup(self.REL, "20260101-000000-aaaaaa", self.VALID,
                          mtime=0)
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.box.read(self.REL)), json.loads(self.VALID))

    def test_rollback_preserves_permissions(self):
        original = json.dumps(dict(json.loads(self.VALID), marker="PERMS"))
        self.box.write_target(self.REL, original, mode=0o640)
        rc = self.box.deploy("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(os.stat(os.path.join(self.box.workdir, self.REL)).st_mode & 0o777, 0o640)
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(os.stat(os.path.join(self.box.workdir, self.REL)).st_mode & 0o777, 0o640)

    def test_production_rollback_requires_yes(self):
        with mock.patch.object(cd, "_run_remote") as remote:
            rc = cd.cmd_rollback("production", yes=False, ssh_override="local",
                                 path_override=self.REL)
        self.assertEqual(rc, 1)
        remote.assert_not_called()
        # with --yes the isolated flow proceeds
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup(self.REL, "20260101-000000-aaaaaa", self.VALID,
                          mtime=0)
        rc = self.box.rollback("production", self.REL, yes=True)
        self.assertEqual(rc, 0)


class SshTargetValidationTests(unittest.TestCase):
    """R91: ssh destinations validated against a narrow allowlist."""

    def test_plain_targets_accepted(self):
        cd._check_ssh_target("kombrink@diphda.uberspace.de")
        cd._check_ssh_target("holu@192.168.0.37")
        cd._check_ssh_target("localhost")
        cd._check_ssh_target("deploy-user_1@build-02.internal")

    def test_leading_dash_rejected(self):
        for bad in ["-oProxyCommand=touch PWNED", "--help", "-", "-x"]:
            with self.assertRaises(cd.ConfigError):
                cd._check_ssh_target(bad)

    def test_whitespace_and_metacharacters_rejected(self):
        for bad in ["user@host extra", "user@host;rm -rf /",
                    "user@host|cmd", "user@host\n", "us er@host",
                    "user@host/path", "user@host`id`", "user@host$(id)"]:
            with self.assertRaises(cd.ConfigError):
                cd._check_ssh_target(bad)

    def test_colon_rejected(self):
        # a colon would break the scp "host:path" destination parsing
        with self.assertRaises(cd.ConfigError):
            cd._check_ssh_target("user@host:22")

    def test_empty_and_non_string_rejected(self):
        for bad in ["", "   ", None, 42]:
            with self.assertRaises(cd.ConfigError):
                cd._check_ssh_target(bad)

    def test_option_injection_via_deploy_cli_rejected(self):
        # the --ssh override must never reach ssh as an option
        with mock.patch.object(cd, "_run_remote") as remote:
            rc = cd.cmd_deploy("staging", yes=False,
                               ssh_override="-oProxyCommand=touch PWNED",
                               path_override=None)
        self.assertEqual(rc, 1)
        remote.assert_not_called()


class RemotePathAllowlistTests(unittest.TestCase):
    """R91: remote paths restricted to a documented, quote-free set."""

    def test_allowed_paths(self):
        for path in ["ai-buddy-staging/hyoai-config.json",
                     "hyoai/public/config.json",
                     "/home/holu/hyoai/public/config.json",
                     "a.b_c-d/e.json"]:
            cd._check_remote_path(path)

    def test_disallowed_paths(self):
        for path in ["dir with space/cfg.json", "d'irt/cfg.json",
                     'wild*card/cfg.json', 'quote"cfg.json', "a:b.json",
                     "--yes.json", "a\nb.json", "~/cfg.json",
                     "cfg$(id).json", "cfg;rm/cfg.json"]:
            with self.assertRaises(cd.ConfigError):
                cd._check_remote_path(path)

    def test_scp_dest_is_raw_unquoted_path(self):
        # R91: no shell quoting in the scp destination — validated paths
        # need none, and quoting would become literal under SFTP transport.
        self.assertEqual(cd._scp_dest("user@host", "dir/cfg.json"),
                         "user@host:dir/cfg.json")

    def test_default_targets_pass_new_validation(self):
        for env in cd.VALID_ENVS:
            cd._check_ssh_target(cd.TARGETS[env]["ssh"])
            cd._check_remote_path(cd.TARGETS[env]["remote_path"])


class BackupChronologyTests(unittest.TestCase):
    """R92: same-second backups sort chronologically by microsecond."""

    def test_stamp_has_microsecond_component(self):
        self.assertRegex(cd._backup_stamp(),
                         r"^\d{8}-\d{6}-\d{6}-[0-9a-f]{6}$")

    def test_same_second_stamps_sort_chronologically(self):
        # Twenty stamps in a tight loop; however many seconds they span,
        # the candidate order must equal the reverse creation order.
        stamps = [cd._backup_stamp() for _ in range(20)]
        names = ["cfg.json.bak-" + s for s in stamps]
        cands = cd.backup_candidates(names, "cfg.json")
        ordered = [name for _stamp, _micro, name in cands]
        self.assertEqual(ordered, sorted(names, reverse=True))

    def test_historical_formats_still_selectable(self):
        names = [
            "cfg.json.bak-20260101-000000",               # plain historical
            "cfg.json.bak-20260101-000000-abcdef",       # historical + hex
            "cfg.json.bak-20260102-000000-123456",       # all-digit -> micro
            "cfg.json.bak-20260102-000000-123456-ab12cd",  # new format
        ]
        cands = cd.backup_candidates(names, "cfg.json")
        self.assertEqual(len(cands), 4)

    def test_microsecond_outranks_historical_within_second(self):
        names = [
            "cfg.json.bak-20260101-000000-abcdef",        # historical
            "cfg.json.bak-20260101-000000-000001-ab12cd",  # micro=000001
        ]
        cands = cd.backup_candidates(names, "cfg.json")
        # the historical backup sorts as micro "000000" and is therefore
        # considered older within the same second
        self.assertEqual(cands[0][2],
                         "cfg.json.bak-20260101-000000-000001-ab12cd")
        self.assertEqual(cands[1][2],
                         "cfg.json.bak-20260101-000000-abcdef")


class RollbackValidationTests(unittest.TestCase):
    """R93: rollback candidates pass the full deploy validation."""

    REL = "cfg/config.json"

    def setUp(self):
        self.box = _Sandbox()

    def tearDown(self):
        self.box.cleanup()

    def _make_backup(self, stamp, text):
        name = os.path.join(self.box.workdir, self.REL + ".bak-" + stamp)
        os.makedirs(os.path.dirname(name), exist_ok=True)
        with open(name, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.utime(name, (0, 0))
        return name

    def _valid(self, **extra):
        cfg = {"appName": "AIBuddy", "defaultModel": "m1",
               "models": [{"id": "m1", "baseUrl": "/llm", "model": "m"}]}
        cfg.update(extra)
        return json.dumps(cfg)

    def test_structurally_invalid_backup_skipped(self):
        # a model without baseUrl fails the deploy validation
        broken = json.dumps({"appName": "A", "defaultModel": "m1",
                             "models": [{"id": "m1"}]})
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup("20260202-000000-bbbbbb", broken)   # newest
        self._make_backup("20260101-000000-aaaaaa", self._valid())  # older
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.box.read(self.REL)),
                         json.loads(self._valid()))

    def test_wrong_environment_endpoint_backup_skipped(self):
        # a production-pinned endpoint in a staging rollback is rejected
        foreign = json.dumps({"appName": "A", "defaultModel": "m1",
                              "models": [{"id": "m1",
                                          "baseUrl": "https://ai.kombrink.page/llm",
                                          "model": "m"}]})
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup("20260202-000000-bbbbbb", foreign)  # newest
        self._make_backup("20260101-000000-aaaaaa", self._valid())
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.box.read(self.REL)),
                         json.loads(self._valid()))

    def test_secret_valued_backup_skipped(self):
        secret = self._valid(apiKey="sk-live-not-a-real-key")
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup("20260202-000000-bbbbbb", secret)   # newest
        self._make_backup("20260101-000000-aaaaaa", self._valid())
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.box.read(self.REL)),
                         json.loads(self._valid()))

    def test_remove_metadata_backup_skipped(self):
        with_remove = self._valid(_remove=["models"])
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup("20260202-000000-bbbbbb", with_remove)
        self._make_backup("20260101-000000-aaaaaa", self._valid())
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.box.read(self.REL)),
                         json.loads(self._valid()))

    def test_all_invalid_aborts_current_unchanged(self):
        self.box.write_target(self.REL, "CURRENT")
        self._make_backup("20260202-000000-bbbbbb", "{corrupt")
        self._make_backup("20260101-000000-aaaaaa",
                          self._valid(apiKey="sk-live-not-a-real-key"))
        rc = self.box.rollback("staging", self.REL)
        self.assertEqual(rc, 1)
        self.assertEqual(self.box.read(self.REL), "CURRENT")
        # no pre-save backup was created (nothing was restored)
        self.assertEqual(len(self.box.backups(self.REL)), 2)


class NestedRemoveTests(unittest.TestCase):
    """R94: '_remove' rejected reliably at every depth, including arrays."""

    def _generate_with(self, overrides):
        base = _write_temp(json.dumps(_minimal_config()))
        ov = _write_temp(json.dumps(overrides))
        try:
            with mock.patch.object(cd, "BASE_PATH", base), \
                 mock.patch.object(cd, "OVERRIDES_TEMPLATE", ov):
                return cd.generate("staging")
        finally:
            os.unlink(base)
            os.unlink(ov)

    def test_remove_in_nested_object_rejected(self):
        with self.assertRaises(cd.ConfigError):
            self._generate_with({"uiDefaults": {"_remove": ["x"]}})

    def test_remove_in_array_rejected(self):
        with self.assertRaises(cd.ConfigError):
            self._generate_with({"models": [{"_remove": ["x"]}]})

    def test_remove_in_object_inside_array_rejected(self):
        with self.assertRaises(cd.ConfigError):
            self._generate_with(
                {"uiDefaults": {"sampling": [{"_remove": ["x"]}]}})

    def test_deeply_nested_combination_rejected(self):
        with self.assertRaises(cd.ConfigError):
            self._generate_with({"a": {"b": [{"c": {"_remove": ["x"]}}]}})

    def test_top_level_remove_still_works(self):
        cfg = self._generate_with({"_remove": ["no.such.path"],
                                   "appName": "Renamed"})
        self.assertEqual(cfg["appName"], "Renamed")
        self.assertNotIn("_remove", cfg)

    def test_merge_semantics_unchanged(self):
        # dicts merge recursively, lists replace wholesale
        cfg = self._generate_with({
            "uiDefaults": {"sampling": {"maxTokens": -1}},
            "models": [{"id": "only", "baseUrl": "/llm", "model": "m"}],
        })
        self.assertEqual(cfg["uiDefaults"]["sampling"], {"maxTokens": -1})
        self.assertEqual(cfg["models"],
                         [{"id": "only", "baseUrl": "/llm", "model": "m"}])


class ModalityBooleanTests(unittest.TestCase):
    """R95: modalities.image/audio must be booleans.

    The HyoAI schema (frontend/lib/config/config.ts) declares both fields
    as z.boolean(); a capability string such as "off" fails the whole
    normalization, empties the model list and renders misleading
    "model no longer in configuration" messages.  The validator therefore
    rejects non-boolean values before any remote write, and the generated
    configs are checked to carry boolean values only.
    """

    def test_effective_configs_carry_boolean_modalities(self):
        for env in cd.VALID_ENVS:
            cfg = cd.generate(env)
            self.assertEqual(cd.validate(cfg, env=env), [])
            for model in cfg["models"]:
                modalities = model.get("modalities") or {}
                for field in ("image", "audio"):
                    if field in modalities:
                        self.assertIsInstance(modalities[field], bool)

    def test_string_audio_modality_rejected_by_validation(self):
        cfg = _minimal_config()
        cfg["models"][0]["modalities"] = {"audio": "off"}
        errors = cd.validate(cfg)
        self.assertTrue(any("modalities.audio" in e for e in errors), errors)

    def test_string_image_modality_rejected_by_validation(self):
        cfg = _minimal_config()
        cfg["models"][0]["modalities"] = {"image": "on"}
        errors = cd.validate(cfg)
        self.assertTrue(any("modalities.image" in e for e in errors), errors)

    def test_non_object_modalities_rejected_by_validation(self):
        cfg = _minimal_config()
        cfg["models"][0]["modalities"] = "off"
        errors = cd.validate(cfg)
        self.assertTrue(any("modalities is not an object" in e
                            for e in errors), errors)

    def test_deploy_refuses_string_modality_before_remote_write(self):
        bad = _minimal_config()
        bad["models"][0]["modalities"] = {"audio": "off"}
        with mock.patch.object(cd, "generate", return_value=bad), \
             mock.patch.object(cd, "_run_remote") as remote, \
             mock.patch.object(cd.subprocess, "run") as scp:
            rc = cd.cmd_deploy("staging", yes=True, ssh_override=None,
                               path_override=None)
        self.assertEqual(rc, 1)
        remote.assert_not_called()
        scp.assert_not_called()


if __name__ == "__main__":
    unittest.main()