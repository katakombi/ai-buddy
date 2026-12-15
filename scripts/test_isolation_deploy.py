#!/usr/bin/env python3
"""Isolated tests for the task 15f.1 deployment artifacts.

Covers the versioned gpu25 isolation artifacts (adapter/deploy/isolation/),
the adapter start gate (adapter/deploy/ai-buddy-adapter.service, R85) and the
staging gateway config example (gateway/deploy/staging/gateway-config.example.json,
R96). All tests run locally without root and without touching the live
ruleset: the apply script is exercised through a fake nft shim in a temp
directory, the gate through a fake ip command. Destructive firewall scenarios
are only simulated here, never against the live table.

Run with: python3 scripts/test_isolation_deploy.py
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ISOLATION_DIR = os.path.join(REPO_ROOT, "adapter", "deploy", "isolation")
NFT_FILE = os.path.join(ISOLATION_DIR, "aibuddy-isolation.nft")
APPLY_SCRIPT = os.path.join(ISOLATION_DIR, "aibuddy-isolation-apply")
ISOLATION_UNIT = os.path.join(ISOLATION_DIR, "aibuddy-isolation.service")
ADAPTER_UNIT = os.path.join(REPO_ROOT, "adapter", "deploy", "ai-buddy-adapter.service")
GATEWAY_EXAMPLE = os.path.join(REPO_ROOT, "gateway", "deploy", "staging", "gateway-config.example.json")

EXPECTED_RULES = [
    'meta iifname "lo" accept',
    'tcp dport 8886 meta iifname != "aibuddy-backend" drop',
    'tcp dport 8886 ip saddr != 10.78.0.1 drop',
    'tcp dport 5092 meta iifname != "aibuddy-backend" drop',
    'tcp dport 5092 ip saddr != 10.78.0.1 drop',
]

# Fake nft shim: simulates list table / -f / list chain. Behaviour is driven
# by the SHIM_STATE environment variable (fresh|table-exists|install-fail|
# verify-incomplete) and the transaction file is dumped to $TX_DUMP.
NFT_SHIM = r"""#!/bin/sh
set -eu
STATE="${SHIM_STATE:-fresh}"
case "$1" in
    list)
        if [ "$2" = "table" ]; then
            if [ "$STATE" = "fresh" ]; then
                exit 1
            fi
            exit 0
        fi
        # list chain inet aibuddy_isolation input
        if [ "$STATE" = "verify-incomplete" ]; then
            printf 'table inet aibuddy_isolation {\n\tchain input {\n\t\ttype filter hook input priority filter - 10; policy accept;\n\t\tiifname "lo" accept\n\t}\n}\n'
            exit 0
        fi
        printf 'table inet aibuddy_isolation {\n\tchain input {\n\t\ttype filter hook input priority filter - 10; policy accept;\n\t\tiifname "lo" accept\n\t\ttcp dport 8886 iifname != "aibuddy-backend" drop\n\t\ttcp dport 8886 ip saddr != 10.78.0.1 drop\n\t\ttcp dport 5092 iifname != "aibuddy-backend" drop\n\t\ttcp dport 5092 ip saddr != 10.78.0.1 drop\n\t}\n}\n'
        ;;
    -f)
        # "$2" is the transaction file
        if [ -n "${TX_DUMP:-}" ]; then
            cat "$2" > "$TX_DUMP"
        fi
        if [ "$STATE" = "install-fail" ]; then
            exit 1
        fi
        ;;
    *)
        exit 2
        ;;
esac
exit 0
"""


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def unquote_exec_value(value):
    """Simulate systemd quote removal for an ExecStart value.

    Returns the single argument passed to /bin/sh -c (the outer quoted
    string), using shell-style adjacent-segment concatenation.
    """
    out = []
    in_single = in_double = False
    i = 0
    while i < len(value):
        char = value[i]
        if in_single:
            if char == "'":
                in_single = False
            else:
                out.append(char)
        elif in_double:
            if char == '"':
                in_double = False
            else:
                out.append(char)
        else:
            if char == "'":
                in_single = True
            elif char == '"':
                in_double = True
            elif char == "\\":
                i += 1
                out.append(value[i])
            else:
                out.append(char)
        i += 1
    return "".join(out)


class NftArtifactTests(unittest.TestCase):
    """Structural validity of the versioned rules file (no root needed)."""

    def setUp(self):
        self.text = read(NFT_FILE)

    def test_table_and_chain_definition(self):
        self.assertIn("table inet aibuddy_isolation {", self.text)
        self.assertIn("chain input {", self.text)
        self.assertIn("type filter hook input priority filter - 10;", self.text)

    def test_chain_policy_is_accept_not_default_deny(self):
        # The chain must not introduce a default deny: policy accept keeps
        # all other ports and services untouched.
        self.assertNotIn("policy drop", self.text)

    def test_all_expected_rules_present_in_order(self):
        rule_lines = [line.strip() for line in self.text.splitlines()
                      if line.strip() and not line.strip().startswith("#")
                      and not line.strip().startswith("table")
                      and not line.strip().startswith("chain")
                      and not line.strip().startswith("type")
                      and line.strip() != "}"]
        # loopback accept must be the FIRST rule (durable invariant)
        self.assertEqual(rule_lines[0], 'meta iifname "lo" accept')
        for expected in EXPECTED_RULES[1:]:
            self.assertIn(expected, rule_lines)

    def test_only_protected_ports_filtered(self):
        ports = set(re.findall(r"tcp dport (\d+)", self.text))
        self.assertEqual(ports, {"8886", "5092"})

    def test_no_foreign_table_or_global_rules(self):
        self.assertNotIn("flush ruleset", self.text)
        tables = re.findall(r"^table (\S+) (\S+) \{", self.text, re.MULTILINE)
        self.assertEqual(tables, [("inet", "aibuddy_isolation")])


class ApplyScriptTests(unittest.TestCase):
    """Idempotency, atomicity and failure behaviour via a fake nft shim."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="isolation-test-")
        self.rules_file = os.path.join(self.tmp, "rules.nft")
        shutil.copy(NFT_FILE, self.rules_file)
        self.marker = os.path.join(self.tmp, "marker")
        self.tx_dump = os.path.join(self.tmp, "tx-dump")
        shim_dir = os.path.join(self.tmp, "bin")
        os.makedirs(shim_dir)
        shim_path = os.path.join(shim_dir, "nft")
        with open(shim_path, "w", encoding="utf-8") as handle:
            handle.write(NFT_SHIM)
        os.chmod(shim_path, stat.S_IRWXU)
        # Build a test copy of the apply script with parameterized paths.
        script = read(APPLY_SCRIPT)
        script = script.replace("RULES_FILE=/etc/aibuddy-isolation.nft",
                                "RULES_FILE=%s" % self.rules_file)
        script = script.replace("MARKER=/run/aibuddy-isolation.active",
                                "MARKER=%s" % self.marker)
        script = script.replace("NFT=/usr/sbin/nft",
                                "NFT=%s" % shim_path)
        self.script = os.path.join(self.tmp, "apply")
        with open(self.script, "w", encoding="utf-8") as handle:
            handle.write(script)
        os.chmod(self.script, stat.S_IRWXU)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_apply(self, state):
        env = dict(os.environ, SHIM_STATE=state, TX_DUMP=self.tx_dump, PATH=self.tmp + "/bin:" + os.environ["PATH"])
        return subprocess.run(["/bin/sh", self.script], env=env,
                              capture_output=True, text=True)

    def test_fresh_install_sets_marker(self):
        result = self.run_apply("fresh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(self.marker))

    def test_reinstall_transaction_is_atomic_delete_plus_create(self):
        self.run_apply("table-exists")
        self.assertEqual(result_ok(self.run_apply("table-exists")), 0)
        tx = read(self.tx_dump)
        # One transaction file must contain the delete AND the table
        # definition, so a single "nft -f" call applies both atomically.
        self.assertIn("delete table inet aibuddy_isolation;", tx)
        self.assertIn("table inet aibuddy_isolation {", tx)
        self.assertLess(tx.index("delete table"), tx.index("table inet aibuddy_isolation {"))

    def test_first_install_transaction_has_no_delete(self):
        self.run_apply("fresh")
        tx = read(self.tx_dump)
        self.assertNotIn("delete table", tx)
        self.assertIn("table inet aibuddy_isolation {", tx)

    def test_failed_install_leaves_no_marker(self):
        # A stale marker must not survive a failed installation.
        with open(self.marker, "w") as handle:
            handle.write("")
        result = self.run_apply("install-fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))

    def test_verification_failure_leaves_no_marker(self):
        with open(self.marker, "w") as handle:
            handle.write("")
        result = self.run_apply("verify-incomplete")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("verification failed", result.stderr)

    def test_idempotent_double_install(self):
        first = self.run_apply("fresh")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_apply("table-exists")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(os.path.exists(self.marker))

    def test_temp_transaction_file_cleaned_up(self):
        pattern = re.compile(r"^aibuddy-isolation\.[A-Za-z0-9]{6}$")
        before = {name for name in os.listdir("/tmp") if pattern.match(name)}
        self.run_apply("fresh")
        after = {name for name in os.listdir("/tmp") if pattern.match(name)}
        self.assertEqual(after - before, set())


def result_ok(result):
    return result.returncode


class AdapterGateTests(unittest.TestCase):
    """R85: exact IP comparison in the adapter start gate."""

    def setUp(self):
        unit = read(ADAPTER_UNIT)
        line = [l for l in unit.splitlines() if l.startswith("ExecStartPre=")][0]
        value = line[len("ExecStartPre="):]
        # The value is "/bin/sh -c '<script>'"; extract the script argument.
        prefix, _, rest = value.partition("/bin/sh -c ")
        script = unquote_exec_value(rest)
        # Keep the real gate logic but make it fast and sandboxed.
        script = script.replace("seq 1 30", "seq 1 2")
        script = script.replace("sleep 1", "true")
        tmp = self.tmp_dir()
        self.marker_path = os.path.join(tmp, "marker")
        script = script.replace("/run/aibuddy-isolation.active", self.marker_path)
        self.script = script

    def tmp_dir(self):
        if not hasattr(self, "_tmp"):
            self._tmp = tempfile.mkdtemp(prefix="gate-test-")
        return self._tmp

    def tearDown(self):
        shutil.rmtree(getattr(self, "_tmp", ""), ignore_errors=True)

    def run_gate(self, ip_output, marker=True):
        script = self.script
        if marker:
            open(self.marker_path, "w").close()
        else:
            if os.path.exists(self.marker_path):
                os.remove(self.marker_path)
        bin_dir = os.path.join(self.tmp_dir(), "bin")
        os.makedirs(bin_dir, exist_ok=True)
        ip_path = os.path.join(bin_dir, "ip")
        with open(ip_path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nprintf '%s\\n' \"$FAKE_IP_OUTPUT\"\n")
        os.chmod(ip_path, stat.S_IRWXU)
        script_path = os.path.join(self.tmp_dir(), "gate.sh")
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write(script)
        env = dict(os.environ, FAKE_IP_OUTPUT=ip_output,
                   PATH=bin_dir + ":" + os.environ["PATH"])
        return subprocess.run(["/bin/sh", script_path], env=env,
                              capture_output=True, text=True)

    def test_exact_address_passes(self):
        result = self.run_gate(
            "3: aibuddy-backend    inet 10.78.0.10/24 scope global aibuddy-backend\\       valid_lft forever preferred_lft forever")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wrong_prefix_length_rejected(self):
        result = self.run_gate(
            "3: aibuddy-backend    inet 10.78.0.10/16 scope global aibuddy-backend")
        self.assertEqual(result.returncode, 1)

    def test_similar_address_rejected(self):
        result = self.run_gate(
            "3: aibuddy-backend    inet 10.78.0.100/24 scope global aibuddy-backend")
        self.assertEqual(result.returncode, 1)

    def test_missing_interface_rejected(self):
        self.assertEqual(self.run_gate("").returncode, 1)

    def test_missing_marker_rejected(self):
        result = self.run_gate(
            "3: aibuddy-backend    inet 10.78.0.10/24 scope global aibuddy-backend",
            marker=False)
        self.assertEqual(result.returncode, 1)

    def test_unit_has_no_substring_grep(self):
        unit = read(ADAPTER_UNIT)
        self.assertNotIn('grep -q "10.78.0.10/24"', unit)
        self.assertIn('awk ', unit)
        self.assertIn('$4 == "10.78.0.10/24"', unit)


class IsolationUnitTests(unittest.TestCase):
    """Lifecycle semantics of the hardened isolation unit."""

    def setUp(self):
        self.text = read(ISOLATION_UNIT)

    def test_oneshot_remainafterexit(self):
        self.assertIn("Type=oneshot", self.text)
        self.assertIn("RemainAfterExit=yes", self.text)

    def test_execstart_is_apply_script(self):
        self.assertIn("ExecStart=/usr/local/sbin/aibuddy-isolation-apply", self.text)

    def test_execstartpost_verifies_marker_not_blind_touch(self):
        self.assertNotIn("ExecStartPost=/bin/touch", self.text)
        self.assertIn("test -e /run/aibuddy-isolation.active", self.text)

    def test_execstop_removes_table_and_marker(self):
        self.assertIn("delete table inet aibuddy_isolation", self.text)
        self.assertIn("rm -f /run/aibuddy-isolation.active", self.text)

    def test_wanted_by_multi_user(self):
        self.assertIn("WantedBy=multi-user.target", self.text)


class GatewayExampleTests(unittest.TestCase):
    """R96: the staging gateway example matches the live STT configuration."""

    def setUp(self):
        with open(GATEWAY_EXAMPLE, encoding="utf-8") as handle:
            self.cfg = json.load(handle)
        self.routes = {r["prefix"]: r for r in self.cfg["routes"]}
        self.pools = self.cfg["resource_pools"]

    def test_no_duplicate_keys(self):
        def reject(pairs):
            keys = [k for k, _ in pairs]
            self.assertEqual(len(keys), len(set(keys)), "duplicate JSON keys")
            return dict(pairs)
        with open(GATEWAY_EXAMPLE, encoding="utf-8") as handle:
            json.load(handle, object_pairs_hook=reject)

    def test_asr_route_matches_task_reference(self):
        self.assertEqual(self.routes["/asr"], {
            "prefix": "/asr",
            "upstream": "http://10.78.0.10:5092",
            "strip_prefix": True,
            "required_privilege": "service.asr",
            "resource_pool": "stt-staging",
            "max_body_bytes": 16777216,
            "upload_timeout_seconds": 30,
            "response_header_timeout_seconds": 120,
        })

    def test_stt_pool_matches_task_reference(self):
        self.assertEqual(self.pools["stt-staging"], {
            "requests_per_minute": 30,
            "burst": 2,
            "max_concurrent": 1,
            "max_queue_size": 2,
            "max_wait_seconds": 30,
        })

    def test_llm_route_and_pool_unchanged(self):
        self.assertEqual(self.routes["/llm"]["upstream"], "http://192.168.0.37:8886")
        self.assertEqual(self.routes["/llm"]["required_privilege"], "service.llm")
        self.assertEqual(self.pools["llm-staging"], {
            "requests_per_minute": 60,
            "burst": 4,
            "max_concurrent": 2,
            "max_queue_size": 4,
            "max_wait_seconds": 10,
        })

    def test_field_names_exist_in_gateway_schema(self):
        schema = read(os.path.join(REPO_ROOT, "gateway", "config.go"))
        tags = set(re.findall(r'json:"([a-z_]+)"', schema))
        allowed_route = {"prefix", "upstream", "strip_prefix", "required_privilege",
                         "resource_pool", "max_body_bytes", "upload_timeout_seconds",
                         "response_header_timeout_seconds", "upstream_secret_file"}
        allowed_pool = {"requests_per_minute", "burst", "max_concurrent",
                        "max_queue_size", "max_wait_seconds"}
        for route in self.cfg["routes"]:
            for key in route:
                self.assertIn(key, allowed_route | {"listen", "keys_file", "http", "logging", "trusted_proxies", "resource_pools", "routes"})
                self.assertIn(key, tags, "route field %s not in gateway schema" % key)
        for pool in self.pools.values():
            for key in pool:
                self.assertIn(key, allowed_pool)
                self.assertIn(key, tags, "pool field %s not in gateway schema" % key)

    def test_no_secrets_in_example(self):
        text = read(GATEWAY_EXAMPLE)
        self.assertNotIn("sha256", text)
        self.assertNotIn("apiKey", text)
        # upstream_secret_file must be a file name, not a secret value
        route = self.routes["/llm"]
        self.assertEqual(route.get("upstream_secret_file"), "gateway-auth.txt")


if __name__ == "__main__":
    unittest.main(verbosity=2)