#!/usr/bin/env python3
"""Slim config deployment for the AI-Buddy HyoAI frontend config (task 15d.6).

Single source of truth
----------------------
``config/config.json`` is the only manually maintained base configuration.
Per-environment deviations live in small, explicit override files
``config/<env>.overrides.json`` (for example ``config/staging.overrides.json``).
The effective configuration is generated deterministically::

    effective = deep_merge(base, overrides)   # dicts merged recursively,
                                              # lists and scalars replaced
    effective = remove_paths(effective, overrides["_remove"])

``config.json`` is a *runtime* configuration: the production proxy
(``proxy/hyoai-serve.py``) and the staging server (``staging/serve-staging.py``)
read it per request behind an mtime cache, and the Next.js build never embeds
it.  A config update therefore needs NO rebuild and NO service restart.

Subcommands
-----------
``generate --env ENV [--out FILE]``
    Write the effective config to FILE, or to stdout when FILE is omitted
    (this is also the local preview path — nothing is deployed).
``validate --env ENV``
    Generate and validate; exit non-zero when validation fails.
``deploy --env ENV [--yes] [--ssh TARGET] [--remote-path PATH]``
    Validate locally FIRST (abort before any remote write on failure), then
    back up the remote config, upload to a temporary file on the same
    filesystem, copy the current file permissions onto it and swap it into
    place atomically.  Production deploy additionally requires ``--yes`` so it
    is never rolled out automatically.
``rollback --env ENV [--ssh TARGET] [--remote-path PATH]``
    Restore the newest ``.bak-*`` backup on the remote.

Safety guarantees required by task 15d.6
----------------------------------------
* invalid JSON (base or overrides) is rejected with a controlled error
* unknown environments are rejected (argparse ``choices``)
* validation failures abort before the target file is touched
* the base configuration is never modified by generation (deep copy)
* remote file permissions are preserved; the swap is atomic (rename)
* no gateway/adapter/gewell/web-server restarts, no other frontend artifacts
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_PATH = os.path.join(REPO_ROOT, "config", "config.json")
OVERRIDES_TEMPLATE = os.path.join(REPO_ROOT, "config", "{env}.overrides.json")

VALID_ENVS = ("staging", "production")

# Deploy targets.  Only non-secret values (host, user, path) are stored here;
# override with --ssh / --remote-path for a different setup.  Remote paths are
# relative to the remote user's home directory (the ssh login directory), which
# keeps them portable and avoids tilde-expansion pitfalls in remote commands.
TARGETS = {
    "staging": {
        "ssh": "kombrink@diphda.uberspace.de",
        "remote_path": "ai-buddy-staging/hyoai-config.json",
        "description": "staging HyoAI config on diphda (serve-staging.py)",
    },
    "production": {
        "ssh": "holu@192.168.0.37",
        "remote_path": "hyoai/public/config.json",
        "description": "production HyoAI config on gpu25 (hyoai-serve.py)",
    },
}

# Key names that must never carry a real value in a publicly served config.
SECRET_KEY_NAMES = {
    "apikey", "api_key", "secret", "password", "passwd", "token",
    "privatekey", "private_key", "credential", "credentials",
    "access_key", "secret_key", "auth_token", "session_key",
}


class ConfigError(Exception):
    """Controlled failure with an operator-readable message."""


def load_json(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise ConfigError(f"file not found: {path}")
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}")
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}")


def deep_merge(base, over):
    """Recursively merge ``over`` into a deep copy of ``base``.

    Dicts are merged key by key; every other value (lists, scalars) replaces
    the base value wholesale.  The ``_remove`` directive is handled separately
    by :func:`remove_paths` and is skipped here.
    """
    result = copy.deepcopy(base)
    for key, value in over.items():
        if key == "_remove":
            continue
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def remove_paths(cfg, removes):
    """Delete each dot-separated path from ``cfg`` (in place) and return it.

    A path that does not exist is a no-op, which keeps overrides robust.
    """
    for path in removes:
        parts = str(path).split(".")
        node = cfg
        for part in parts[:-1]:
            if not isinstance(node, dict):
                node = None
                break
            node = node.get(part)
        if isinstance(node, dict):
            node.pop(parts[-1], None)
    return cfg


def generate(env: str):
    """Build the effective config for ``env`` without touching the base."""
    if env not in VALID_ENVS:
        raise ConfigError(f"unknown environment '{env}' (valid: {', '.join(VALID_ENVS)})")
    base = load_json(BASE_PATH)
    overrides_path = OVERRIDES_TEMPLATE.format(env=env)
    overrides = load_json(overrides_path) if os.path.isfile(overrides_path) else {}
    if not isinstance(overrides, dict):
        raise ConfigError(f"overrides file must be a JSON object: {overrides_path}")
    merged = deep_merge(base, overrides)
    remove_paths(merged, overrides.get("_remove", []))
    return merged


def _find_secret_keys(node, path=""):
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            key_path = f"{path}/{key}"
            if key.lower() in SECRET_KEY_NAMES:
                non_empty = value not in (None, "", [], {})
                found.append((key_path, non_empty))
            found.extend(_find_secret_keys(value, key_path))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_find_secret_keys(value, f"{path}[{index}]"))
    return found


def validate(cfg):
    """Return a list of human-readable validation errors (empty == valid)."""
    errors = []
    if not isinstance(cfg, dict):
        return ["effective config is not a JSON object"]

    app_name = cfg.get("appName")
    if not isinstance(app_name, str) or not app_name.strip():
        errors.append("appName missing or not a non-empty string")

    models = cfg.get("models")
    if not isinstance(models, list) or not models:
        errors.append("models missing or empty")
    else:
        ids = []
        for index, model in enumerate(models):
            if not isinstance(model, dict):
                errors.append(f"models[{index}] is not an object")
                continue
            for field in ("id", "baseUrl", "model"):
                value = model.get(field)
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"models[{index}].{field} missing or empty")
            if isinstance(model.get("id"), str):
                ids.append(model["id"])
        default_model = cfg.get("defaultModel")
        if ids and default_model not in ids:
            errors.append(
                f"defaultModel '{default_model}' is not among model ids {ids}")

    prompt = cfg.get("systemPrompt")
    if prompt is not None and not isinstance(prompt, str):
        errors.append("systemPrompt present but not a string")

    for key_path, non_empty in _find_secret_keys(cfg):
        if non_empty:
            errors.append(f"secret-like field carries a value: {key_path}")
    return errors


def _dumps(cfg) -> str:
    return json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"


def cmd_generate(env, out):
    try:
        cfg = generate(env)
    except ConfigError as exc:
        print(f"generate failed: {exc}", file=sys.stderr)
        return 1
    errors = validate(cfg)
    if errors:
        print(f"Validation FAILED for env '{env}':", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    text = _dumps(cfg)
    if out:
        with open(out, "w", encoding="utf-8") as handle:
            handle.write(text)
        print(f"wrote {out} ({len(text.encode('utf-8'))} bytes, env '{env}')")
    else:
        sys.stdout.write(text)
    return 0


def cmd_validate(env):
    try:
        cfg = generate(env)
    except ConfigError as exc:
        print(f"validate failed: {exc}", file=sys.stderr)
        return 1
    errors = validate(cfg)
    if errors:
        print(f"Validation FAILED for env '{env}':", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"env '{env}': valid (effective config {len(_dumps(cfg).encode('utf-8'))} bytes)")
    return 0


def _run_remote(ssh_target, command):
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=15", "-o", "BatchMode=yes", ssh_target, command],
        capture_output=True, text=True,
    )


def cmd_deploy(env, yes, ssh_override, path_override):
    if env not in VALID_ENVS:
        print(f"unknown environment '{env}'", file=sys.stderr)
        return 1
    target = TARGETS[env]
    ssh_target = ssh_override or target["ssh"]
    remote_path = path_override or target["remote_path"]

    # 1) Generate + validate locally BEFORE any remote write.
    try:
        cfg = generate(env)
    except ConfigError as exc:
        print(f"Refusing to deploy — generation failed: {exc}", file=sys.stderr)
        return 1
    errors = validate(cfg)
    if errors:
        print(f"Refusing to deploy — validation failed for env '{env}':", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    # 2) Production is never rolled out automatically.
    if env == "production" and not yes:
        print("Production deploy requires --yes (no automatic rollout).",
              file=sys.stderr)
        return 1

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_path = f"{remote_path}.bak-{stamp}"
    remote_tmp = f"{remote_path}.new-{stamp}"

    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(_dumps(cfg))
        local_tmp = tmp.name
    try:
        # 3) Backup the current remote config, preserving permissions.
        proc = _run_remote(
            ssh_target,
            f"if [ -f {remote_path} ]; then cp -p {remote_path} {backup_path} "
            f"&& echo BACKED_UP; else echo NO_EXISTING_FILE; fi",
        )
        if "BACKED_UP" not in proc.stdout and "NO_EXISTING_FILE" not in proc.stdout:
            print(f"backup failed: {proc.stderr.strip()}", file=sys.stderr)
            return 1

        # 4) Upload to a temporary file on the remote (same directory => same
        #    filesystem, which makes the final rename atomic).
        sub = subprocess.run(
            ["scp", "-q", "-o", "ConnectTimeout=15", local_tmp,
             f"{ssh_target}:{remote_tmp}"],
            capture_output=True, text=True,
        )
        if sub.returncode != 0:
            print(f"upload failed: {sub.stderr.strip()}", file=sys.stderr)
            return 1

        # 5) Preserve the current file permissions, then swap atomically.
        proc = _run_remote(
            ssh_target,
            f"chmod --reference={remote_path} {remote_tmp} 2>/dev/null; "
            f"mv -f {remote_tmp} {remote_path} && echo SWAPPED",
        )
        if "SWAPPED" not in proc.stdout:
            print(f"atomic swap failed: {proc.stderr.strip()}", file=sys.stderr)
            _run_remote(ssh_target, f"rm -f {remote_tmp}")
            return 1
        print(f"deployed env '{env}' -> {ssh_target}:{remote_path}")
        print(f"backup: {ssh_target}:{backup_path}")
        print("effective on the next request (mtime cache); no restart needed")
        return 0
    finally:
        os.unlink(local_tmp)


def cmd_rollback(env, ssh_override, path_override):
    if env not in VALID_ENVS:
        print(f"unknown environment '{env}'", file=sys.stderr)
        return 1
    target = TARGETS[env]
    ssh_target = ssh_override or target["ssh"]
    remote_path = path_override or target["remote_path"]

    proc = _run_remote(ssh_target, f"ls -t {remote_path}.bak-* 2>/dev/null | head -1")
    backup = proc.stdout.strip()
    if not backup:
        print(f"rollback failed: no backup found for env '{env}'", file=sys.stderr)
        return 1
    proc = _run_remote(
        ssh_target,
        f"cp -p {backup} {remote_path}.rollback && mv -f {remote_path}.rollback "
        f"{remote_path} && echo RESTORED",
    )
    if "RESTORED" not in proc.stdout:
        print(f"rollback failed: {proc.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"rolled back env '{env}' from {backup}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        description="Generate, validate and deploy the AI-Buddy HyoAI config.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_env_args(p):
        p.add_argument("--env", required=True, choices=VALID_ENVS,
                       help="target environment")
        p.add_argument("--ssh", help="override the ssh target (user@host)")
        p.add_argument("--remote-path", help="override the remote config path")

    p_gen = sub.add_parser("generate", help="write the effective config (preview or --out)")
    add_env_args(p_gen)
    p_gen.add_argument("--out", help="output file (default: stdout)")

    p_val = sub.add_parser("validate", help="generate + validate, no deployment")
    add_env_args(p_val)

    p_dep = sub.add_parser("deploy", help="validate + back up + atomically replace the remote config")
    add_env_args(p_dep)
    p_dep.add_argument("--yes", action="store_true",
                       help="required for production (no automatic rollout)")

    p_rb = sub.add_parser("rollback", help="restore the newest remote backup")
    add_env_args(p_rb)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "generate":
            return cmd_generate(args.env, args.out)
        if args.command == "validate":
            return cmd_validate(args.env)
        if args.command == "deploy":
            return cmd_deploy(args.env, args.yes, args.ssh, args.remote_path)
        if args.command == "rollback":
            return cmd_rollback(args.env, args.ssh, args.remote_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())