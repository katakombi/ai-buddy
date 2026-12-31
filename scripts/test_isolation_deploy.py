#!/usr/bin/env python3
"""Isolated tests for the task 15f.1/15f.1a deployment artifacts.

Covers the versioned gpu25 isolation artifacts (adapter/deploy/isolation/),
the adapter start gate (adapter/deploy/ai-buddy-adapter.service, R85) and the
staging gateway config example (gateway/deploy/staging/gateway-config.example.json,
R96/R103). All tests run locally without root and without touching the live
ruleset: the apply script is exercised through a stateful fake nft shim in a
temp directory that models transactional all-or-nothing semantics, the unit
lifecycle (ExecStop/ExecReload) through the real scripts extracted from the
unit file, and the gate through a fake ip command. Destructive firewall
scenarios are only simulated here, never against the live table.

Run with: python3 scripts/test_isolation_deploy.py
"""

import json
import os
import re
import shutil
import stat
import subprocess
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
    'tcp dport 8886 meta iifname != "aibuddy_backend" counter drop',
    'tcp dport 8886 ip saddr != 10.78.0.1 counter drop',
    'tcp dport 8887 meta iifname != "aibuddy_backend" counter drop',
    'tcp dport 8887 ip saddr != 10.78.0.1 counter drop',
    'tcp dport 5092 meta iifname != "aibuddy_backend" counter drop',
    'tcp dport 5092 ip saddr != 10.78.0.1 counter drop',
    'tcp dport 8188 meta iifname != "aibuddy_backend" counter drop',
    'tcp dport 8188 ip saddr != 10.78.0.1 counter drop',
    'udp dport 5514 meta iifname != "aibuddy_backend" counter drop',
    'udp dport 5514 ip saddr != 10.78.0.1 counter drop',
]

# Full chain dump as rendered by "nft list chain" (normalized: no "meta").
_CHAIN_HEAD = ('table inet aibuddy_isolation {\n'
               '\tchain input {\n'
               '\t\ttype filter hook input priority filter - 10; policy accept;\n')
_RULE_LO = '\t\tiifname "lo" accept\n'
_RULES_FULL = (
    '\t\tiifname "lo" accept\n'
    '\t\ttcp dport 8886 iifname != "aibuddy_backend" counter drop\n'
    '\t\ttcp dport 8886 ip saddr != 10.78.0.1 counter drop\n'
    '\t\ttcp dport 8887 iifname != "aibuddy_backend" counter drop\n'
    '\t\ttcp dport 8887 ip saddr != 10.78.0.1 counter drop\n'
    '\t\ttcp dport 5092 iifname != "aibuddy_backend" counter drop\n'
    '\t\ttcp dport 5092 ip saddr != 10.78.0.1 counter drop\n'
    '\t\ttcp dport 8188 iifname != "aibuddy_backend" counter drop\n'
    '\t\ttcp dport 8188 ip saddr != 10.78.0.1 counter drop\n'
    '\t\tudp dport 5514 iifname != "aibuddy_backend" counter drop\n'
    '\t\tudp dport 5514 ip saddr != 10.78.0.1 counter drop\n'
    '\t}\n}\n')
_RULES_FULL_COUNTER_VALUES = (
    '\t\tiifname "lo" accept\n'
    '\t\ttcp dport 8886 iifname != "aibuddy_backend" counter packets 0 bytes 0 drop\n'
    '\t\ttcp dport 8886 ip saddr != 10.78.0.1 counter packets 0 bytes 0 drop\n'
    '\t\ttcp dport 8887 iifname != "aibuddy_backend" counter packets 0 bytes 0 drop\n'
    '\t\ttcp dport 8887 ip saddr != 10.78.0.1 counter packets 0 bytes 0 drop\n'
    '\t\ttcp dport 5092 iifname != "aibuddy_backend" counter packets 0 bytes 0 drop\n'
    '\t\ttcp dport 5092 ip saddr != 10.78.0.1 counter packets 0 bytes 0 drop\n'
    '\t\ttcp dport 8188 iifname != "aibuddy_backend" counter packets 0 bytes 0 drop\n'
    '\t\ttcp dport 8188 ip saddr != 10.78.0.1 counter packets 0 bytes 0 drop\n'
    '\t\tudp dport 5514 iifname != "aibuddy_backend" counter packets 0 bytes 0 drop\n'
    '\t\tudp dport 5514 ip saddr != 10.78.0.1 counter packets 0 bytes 0 drop\n'
    '\t}\n}\n')
_CHAIN_TAIL = '\t}\n}\n'

CHAIN_VARIANTS = {
    # The happy path: exactly the eleven expected rules in order.
    "full": _CHAIN_HEAD + _RULES_FULL,
    # Live nft renderings include the current counter values; the apply
    # script must normalize them away before comparing signatures.
    "counter-values": _CHAIN_HEAD + _RULES_FULL_COUNTER_VALUES,
    # Only the loopback rule present (incomplete installation).
    "incomplete": _CHAIN_HEAD + _RULE_LO + _CHAIN_TAIL,
    # Wrong chain priority.
    "wrong-priority": _CHAIN_HEAD.replace("filter - 10", "filter - 20") + _RULES_FULL,
    # Wrong policy (would turn the chain into a default deny).
    "policy-drop": _CHAIN_HEAD.replace("policy accept", "policy drop") + _RULES_FULL,
    # All nine rules present but the loopback accept moved to position two.
    "wrong-order": (_CHAIN_HEAD
                    + '\t\ttcp dport 8886 iifname != "aibuddy_backend" counter drop\n'
                    + _RULE_LO
                    + '\t\ttcp dport 8886 ip saddr != 10.78.0.1 counter drop\n'
                      '\t\ttcp dport 8887 iifname != "aibuddy_backend" counter drop\n'
                      '\t\ttcp dport 8887 ip saddr != 10.78.0.1 counter drop\n'
                      '\t\ttcp dport 5092 iifname != "aibuddy_backend" counter drop\n'
                      '\t\ttcp dport 5092 ip saddr != 10.78.0.1 counter drop\n'
                      '\t\ttcp dport 8188 iifname != "aibuddy_backend" counter drop\n'
                      '\t\ttcp dport 8188 ip saddr != 10.78.0.1 counter drop\n'
                      '\t\tudp dport 5514 iifname != "aibuddy_backend" counter drop\n'
                      '\t\tudp dport 5514 ip saddr != 10.78.0.1 counter drop\n'
                      + _CHAIN_TAIL),
    # An extra rule that would bypass the isolation (accept before drops).
    "extra-rule": (_CHAIN_HEAD
                   + '\t\ttcp dport 8886 accept\n'
                   + _RULES_FULL),
}

# Stateful fake nft shim modelling transactional semantics:
# - SHIM_STATE_FILE: existence of this file means "the table exists".
# - SHIM_MODE=install-fail: "nft -f" fails and the state file is untouched
#   (a rejected transaction leaves the previous rules in place).
# - SHIM_CHAIN selects the chain dump variant (see CHAIN_VARIANTS).
# - SHIM_LOG: when set, every nft invocation is appended as one line, so
#   tests can prove that a lifecycle script never calls nft at all.
NFT_SHIM = r"""#!/bin/sh
set -eu
LOG="${SHIM_LOG:-}"
if [ -n "$LOG" ]; then printf '%s\n' "$1" >> "$LOG"; fi
SF="${SHIM_STATE_FILE:-}"
MODE="${SHIM_MODE:-normal}"
CHAIN="${SHIM_CHAIN:-full}"
case "$1" in
    list)
        if [ "$2" = "table" ]; then
            if [ -n "$SF" ] && [ -e "$SF" ]; then
                exit 0
            fi
            exit 1
        fi
        # list chain inet aibuddy_isolation input
        case "$CHAIN" in
            full)
                printf '%s\n' "$SHIM_CHAIN_FULL"
                ;;
            counter-values)
                printf '%s\n' "$SHIM_CHAIN_COUNTER_VALUES"
                ;;
            incomplete)
                printf '%s\n' "$SHIM_CHAIN_INCOMPLETE"
                ;;
            wrong-priority)
                printf '%s\n' "$SHIM_CHAIN_WRONG_PRIORITY"
                ;;
            policy-drop)
                printf '%s\n' "$SHIM_CHAIN_POLICY_DROP"
                ;;
            wrong-order)
                printf '%s\n' "$SHIM_CHAIN_WRONG_ORDER"
                ;;
            extra-rule)
                printf '%s\n' "$SHIM_CHAIN_EXTRA_RULE"
                ;;
            *)
                exit 2
                ;;
        esac
        ;;
    -f)
        # "$2" is the transaction file
        if [ -n "${TX_DUMP:-}" ]; then
            cat "$2" > "$TX_DUMP"
        fi
        if [ "$MODE" = "install-fail" ]; then
            # Rejected transaction: state file untouched (previous rules
            # remain exactly as they were).
            exit 1
        fi
        # Transaction applied: the table now exists.
        if [ -n "$SF" ]; then
            touch "$SF"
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


def extract_exec_script(unit_text, name):
    """Extract the /bin/sh -c script argument of an Exec* line."""
    line = [l for l in unit_text.splitlines() if l.startswith(name + "=")][0]
    value = line[len(name) + 1:]
    _, _, rest = value.partition("/bin/sh -c ")
    return unquote_exec_value(rest)


class SandboxMixin:
    """Shared temp-dir sandbox: rules file, marker, state file, nft shim and
    a parameterized copy of the apply script."""

    def make_sandbox(self, prefix):
        tmp = tempfile.mkdtemp(prefix=prefix)
        self.tmp = tmp
        self.rules_file = os.path.join(tmp, "rules.nft")
        shutil.copy(NFT_FILE, self.rules_file)
        self.marker = os.path.join(tmp, "marker")
        self.state_file = os.path.join(tmp, "nft-state")
        self.tx_dump = os.path.join(tmp, "tx-dump")
        self.nft_log = os.path.join(tmp, "nft-log")
        shim_dir = os.path.join(tmp, "bin")
        os.makedirs(shim_dir)
        shim_path = os.path.join(shim_dir, "nft")
        with open(shim_path, "w", encoding="utf-8") as handle:
            handle.write(NFT_SHIM)
        os.chmod(shim_path, stat.S_IRWXU)
        script = read(APPLY_SCRIPT)
        script = script.replace("RULES_FILE=/etc/aibuddy-isolation.nft",
                                "RULES_FILE=%s" % self.rules_file)
        script = script.replace("MARKER=/run/aibuddy-isolation.active",
                                "MARKER=%s" % self.marker)
        script = script.replace("NFT=/usr/sbin/nft",
                                "NFT=%s" % shim_path)
        self.script = os.path.join(tmp, "apply")
        with open(self.script, "w", encoding="utf-8") as handle:
            handle.write(script)
        os.chmod(self.script, stat.S_IRWXU)
        return tmp

    def _chain_env(self):
        env = {}
        for variant, text in CHAIN_VARIANTS.items():
            env["SHIM_CHAIN_" + variant.upper().replace("-", "_")] = text
        return env

    def run_apply(self, table_exists, mode="normal", chain="full", log=False):
        env = dict(os.environ,
                   SHIM_STATE_FILE=self.state_file if table_exists else "",
                   SHIM_MODE=mode,
                   SHIM_CHAIN=chain,
                   TX_DUMP=self.tx_dump,
                   PATH=os.path.join(self.tmp, "bin") + ":" + os.environ["PATH"])
        env.update(self._chain_env())
        if log:
            env["SHIM_LOG"] = self.nft_log
        else:
            env.pop("SHIM_LOG", None)
        return subprocess.run(["/bin/sh", self.script], env=env,
                              capture_output=True, text=True)

    def shim_env(self, log=True):
        env = dict(os.environ,
                   SHIM_STATE_FILE=self.state_file,
                   TX_DUMP=self.tx_dump,
                   PATH=os.path.join(self.tmp, "bin") + ":" + os.environ["PATH"])
        env.update(self._chain_env())
        if log:
            env["SHIM_LOG"] = self.nft_log
        return env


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
        self.assertEqual(ports, {"8886", "8887", "5092", "8188"})
        udp_ports = set(re.findall(r"udp dport (\d+)", self.text))
        self.assertEqual(udp_ports, {"5514"})

    def test_no_foreign_table_or_global_rules(self):
        self.assertNotIn("flush ruleset", self.text)
        tables = re.findall(r"^table (\S+) (\S+) \{", self.text, re.MULTILINE)
        self.assertEqual(tables, [("inet", "aibuddy_isolation")])


class ApplyScriptTests(SandboxMixin, unittest.TestCase):
    """Idempotency, atomicity, failure behaviour and the extended rule
    verification (R102) via the stateful fake nft shim."""

    def setUp(self):
        self.make_sandbox("isolation-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_fresh_install_sets_marker(self):
        result = self.run_apply(table_exists=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(self.marker))

    def test_reinstall_transaction_is_atomic_delete_plus_create(self):
        # A pre-existing table: the transaction must contain the delete AND
        # the table definition in ONE file, applied with a single "nft -f".
        open(self.state_file, "w").close()
        result = self.run_apply(table_exists=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        tx = read(self.tx_dump)
        self.assertIn("delete table inet aibuddy_isolation;", tx)
        self.assertIn("table inet aibuddy_isolation {", tx)
        self.assertLess(tx.index("delete table"),
                        tx.index("table inet aibuddy_isolation {"))

    def test_first_install_transaction_has_no_delete(self):
        self.run_apply(table_exists=False)
        tx = read(self.tx_dump)
        self.assertNotIn("delete table", tx)
        self.assertIn("table inet aibuddy_isolation {", tx)

    def test_failed_install_leaves_no_marker(self):
        # A stale marker must not survive a failed installation, and the
        # rejected transaction must leave the previous state untouched.
        open(self.marker, "w").close()
        open(self.state_file, "w").close()
        result = self.run_apply(table_exists=True, mode="install-fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertTrue(os.path.exists(self.state_file))

    def test_verification_failure_leaves_no_marker(self):
        open(self.marker, "w").close()
        open(self.state_file, "w").close()
        result = self.run_apply(table_exists=True, chain="incomplete")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("verification failed", result.stderr)

    # --- R102: the verification must detect structural deviations ---

    def test_verification_detects_wrong_priority(self):
        result = self.run_apply(table_exists=True, chain="wrong-priority")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("verification failed", result.stderr)

    def test_verification_detects_policy_change(self):
        result = self.run_apply(table_exists=True, chain="policy-drop")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("verification failed", result.stderr)

    def test_verification_detects_wrong_rule_order(self):
        result = self.run_apply(table_exists=True, chain="wrong-order")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("verification failed", result.stderr)

    def test_verification_detects_extra_bypass_rule(self):
        result = self.run_apply(table_exists=True, chain="extra-rule")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertIn("verification failed", result.stderr)

    def test_verification_passes_only_for_exact_ruleset(self):
        # Sanity: the "full" variant is the one that must pass.
        result = self.run_apply(table_exists=True, chain="full")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(self.marker))

    def test_idempotent_double_install(self):
        first = self.run_apply(table_exists=False)
        self.assertEqual(first.returncode, 0, first.stderr)
        # After the first install the shim's state file exists, so the
        # second run sees a pre-existing table and must still succeed.
        second = self.run_apply(table_exists=True)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(os.path.exists(self.marker))

    def test_temp_transaction_file_cleaned_up(self):
        pattern = re.compile(r"^aibuddy-isolation\.[A-Za-z0-9]{6}$")
        before = {name for name in os.listdir("/tmp") if pattern.match(name)}
        self.run_apply(table_exists=False)
        after = {name for name in os.listdir("/tmp") if pattern.match(name)}
        self.assertEqual(after - before, set())


class AdapterGateTests(unittest.TestCase):
    """R85: exact IP comparison in the adapter start gate."""

    def setUp(self):
        unit = read(ADAPTER_UNIT)
        line = [l for l in unit.splitlines() if l.startswith("ExecStartPre=")][0]
        value = line[len("ExecStartPre="):]
        # The value is "/bin/sh -c '<script>'"; extract the script argument.
        script = unquote_exec_value(value.partition("/bin/sh -c ")[2])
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
    """Lifecycle semantics of the hardened isolation unit (R101/R104)."""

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

    def test_execreload_is_apply_script(self):
        # R101: explicit reload re-applies the rules atomically.
        self.assertIn("ExecReload=/usr/local/sbin/aibuddy-isolation-apply", self.text)

    def test_execstop_removes_only_marker_never_table(self):
        # R101: ExecStop must not touch the nftables table at all.
        line = [l for l in self.text.splitlines() if l.startswith("ExecStop=")][0]
        self.assertIn("rm -f /run/aibuddy-isolation.active", line)
        self.assertNotIn("nft", line)
        self.assertNotIn("delete table", line)

    def test_boot_ordering_before_user_manager(self):
        # R104: explicit ordering before the lingering user manager that
        # hosts parakeet.service and ai-buddy-adapter.service. Only the
        # directive lines are checked (comments may mention the old form).
        directives = "\n".join(l for l in self.text.splitlines()
                               if not l.lstrip().startswith("#"))
        self.assertIn("Before=user@1000.service", directives)
        self.assertIn("WantedBy=multi-user.target", directives)
        self.assertNotIn("Wants=network-pre.target", directives)
        self.assertNotIn("After=network-pre.target", directives)


class LifecycleSemanticsTests(SandboxMixin, unittest.TestCase):
    """R101: the unit lifecycle must never remove the protection rules.

    The real ExecStop/ExecReload scripts are extracted from the unit file
    and executed against the stateful nft shim, so the tests model the
    systemd lifecycle semantics (stop/reload/restart) without systemd.
    """

    def setUp(self):
        self.make_sandbox("isolation-lifecycle-")
        self.unit = read(ISOLATION_UNIT)
        self.execstop = extract_exec_script(self.unit, "ExecStop")
        self.execstop = self.execstop.replace(
            "/run/aibuddy-isolation.active", self.marker)
        reload_line = [l for l in self.unit.splitlines()
                       if l.startswith("ExecReload=")][0]
        self.reload_target = reload_line[len("ExecReload="):].replace(
            "/usr/local/sbin/aibuddy-isolation-apply", self.script)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_execstop(self):
        script_path = os.path.join(self.tmp, "execstop.sh")
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write(self.execstop)
        env = self.shim_env()
        return subprocess.run(["/bin/sh", script_path], env=env,
                              capture_output=True, text=True)

    def run_execreload(self, mode="normal"):
        script_path = os.path.join(self.tmp, "execreload.sh")
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexec %s\n" % self.reload_target)
        os.chmod(script_path, stat.S_IRWXU)
        env = dict(self.shim_env(), SHIM_MODE=mode)
        return subprocess.run(["/bin/sh", script_path], env=env,
                              capture_output=True, text=True)

    def test_stop_removes_marker_but_never_calls_nft(self):
        # Rules active, marker present: stop must remove ONLY the marker.
        open(self.state_file, "w").close()
        open(self.marker, "w").close()
        result = self.run_execstop()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(self.marker))
        # The rules (state file) must still be there...
        self.assertTrue(os.path.exists(self.state_file))
        # ...and the stop script must not have invoked nft at all.
        logged = read(self.nft_log) if os.path.exists(self.nft_log) else ""
        self.assertEqual(logged.strip(), "")

    def test_restart_keeps_rules_active_throughout(self):
        # A restart is ExecStop followed by ExecStart: after the stop phase
        # the rules must still be active, and the start phase must succeed.
        open(self.state_file, "w").close()
        open(self.marker, "w").close()
        stop = self.run_execstop()
        self.assertEqual(stop.returncode, 0, stop.stderr)
        self.assertTrue(os.path.exists(self.state_file),
                        "rules must survive the stop phase")
        self.assertFalse(os.path.exists(self.marker))
        start = self.run_apply(table_exists=True)
        self.assertEqual(start.returncode, 0, start.stderr)
        self.assertTrue(os.path.exists(self.marker))
        self.assertTrue(os.path.exists(self.state_file))

    def test_failed_reload_keeps_previous_rules(self):
        # A rejected reload transaction must leave the previous valid rules
        # in place; only the marker is (re)moved (fail-closed signal).
        open(self.state_file, "w").close()
        open(self.marker, "w").close()
        result = self.run_execreload(mode="install-fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(os.path.exists(self.state_file),
                        "previous rules must survive a failed reload")
        self.assertFalse(os.path.exists(self.marker))

    def test_counter_value_rendering_is_normalized(self):
        # The live nft renders counters as "counter packets N bytes M";
        # the signature check must normalize the values away and still pass.
        result = self.run_apply(table_exists=False, chain="counter-values")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(self.marker))

    def test_successful_reload_is_atomic_and_sets_marker(self):
        open(self.state_file, "w").close()
        result = self.run_execreload()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(self.marker))
        tx = read(self.tx_dump)
        # One transaction file: delete + create together (atomic).
        self.assertIn("delete table inet aibuddy_isolation;", tx)
        self.assertIn("table inet aibuddy_isolation {", tx)
        self.assertLess(tx.index("delete table"),
                        tx.index("table inet aibuddy_isolation {"))


class UnitSyntaxTests(unittest.TestCase):
    """systemd-level syntax verification of the versioned unit files."""

    def _verify(self, unit_path, unit_name):
        if not shutil.which("systemd-analyze"):
            self.skipTest("systemd-analyze not available")
        result = subprocess.run(
            ["systemd-analyze", "verify", unit_path],
            capture_output=True, text=True)
        # Filter the output down to real problems of the unit under test:
        # unrelated system units and the "Command ... is not executable"
        # warnings (deployment artifacts are not installed on the test host)
        # are environmental noise and must not fail the test.
        problems = []
        for line in (result.stdout + result.stderr).splitlines():
            if unit_name not in line:
                continue
            if "is not executable" in line:
                continue
            problems.append(line)
        self.assertEqual(problems, [],
                         "systemd-analyze verify problems for %s:\n%s"
                         % (unit_name, "\n".join(problems)))

    def test_isolation_unit_syntax(self):
        self._verify(ISOLATION_UNIT, "aibuddy-isolation.service")

    def test_adapter_unit_syntax(self):
        self._verify(ADAPTER_UNIT, "ai-buddy-adapter.service")


class GatewayExampleTests(unittest.TestCase):
    """R96/R103: the staging gateway example matches the live configuration."""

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

    def test_llm_route_uses_backend_address(self):
        # R103: the example must carry the live WireGuard backend address
        # for the LLM route (the stale pre-R52 LAN address is gone).
        self.assertEqual(self.routes["/llm"]["upstream"], "http://10.78.0.10:8886")
        self.assertEqual(self.routes["/llm"]["required_privilege"], "service.llm")
        self.assertNotIn("192.168.0.37", read(GATEWAY_EXAMPLE))

    def test_llm_pool_unchanged(self):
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