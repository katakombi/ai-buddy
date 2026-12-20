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

``config.json`` is a *runtime* configuration: ``staging/serve-staging.py``
serves both environments (staging and, since the release 0.1.0 cutover,
production on diphda) and reads it per request behind an mtime cache; the
legacy Python monolith ``proxy/hyoai-serve.py`` is no longer part of the
production chain.  The Next.js build never embeds the config.  A config update therefore needs NO rebuild and NO service restart.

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
``rollback --env ENV [--yes] [--ssh TARGET] [--remote-path PATH]``
    Restore the newest *valid* ``.bak-*`` backup on the remote, selected by the
    creation timestamp embedded in the backup name (never by file mtime, which
    ``cp -p`` preserves from the original file).  Production rollback also
    requires ``--yes``.

Hardening added by task 15d.6a (R86-R90)
-----------------------------------------
* R86  the effective config is validated against the selected target
       environment: absolute model/service endpoints must pin the target
       environment's host (exact hostname comparison, no substrings);
       relative endpoints are same-origin and environment-neutral.
* R87  the remote ``chmod --reference`` must succeed BEFORE the atomic swap
       (no suppressed errors); the target file must exist (a missing target is
       a controlled abort, never a blind create); the remote temporary file is
       removed when the swap fails; the backup completes before any swap.
* R88  strict JSON: duplicate object keys, ``NaN``/``Infinity`` literals and
       non-finite numbers are rejected; base and overrides must be JSON
       objects; ``_remove`` must be a list of non-empty dot-separated paths
       and is only allowed at the top level of an overrides file; the
       effective config is re-checked after the merge; output uses
       ``allow_nan=False``.
* R89  every dynamic argument in a remote shell command is quoted with
       ``shlex.quote``; remote paths with a leading ``-``, ``:`` or a newline
       are rejected explicitly (option injection / scp ambiguity).
* R90  backups are named ``<path>.bak-<YYYYMMDD-HHMMSS>-<random suffix>`` so
       rapid successive deploys never collide; rollback selects by the stamp
       in the name (old unstamped backups remain selectable), validates the
       candidate before restoring, pre-saves the current config so it is never
       lost irrecoverably, and restores atomically with permissions preserved.

Hardening added by task 15f.2 (R91-R94)
---------------------------------------
* R91  ssh targets and remote paths are validated against deliberately
       narrow, documented allowlists; the scp destination uses the raw
       validated path (modern scp transfers via SFTP, where shell-quoted
       paths would become literal filenames), while remote shell commands
       keep their quoting.
* R92  backup stamps carry a microsecond component so backups created
       within the same second sort chronologically; historical formats
       remain selectable and the sort semantics are documented.
* R93  rollback candidates pass the full deploy validation (strict JSON,
       expected structure, environment-specific endpoints, secret fields)
       before being restored; invalid candidates are skipped and a missing
       valid backup aborts without touching the current config.
* R94  nested '_remove' directives are rejected reliably at every depth,
       including inside arrays and deeper combinations.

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
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime
from shlex import quote as shquote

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
        "ssh": "kombrink@diphda.uberspace.de",
        "remote_path": "ai-buddy-prod/hyoai-config.json",
        "description": "production HyoAI config on diphda (serve-staging.py)",
    },
}

# R86: endpoint hosts derived from the actual deployment concept.  Staging is
# served at https://ai-dev.kombrink.page and production at
# https://ai.kombrink.page; both proxies run on diphda behind the Flint 2
# gateways.  Absolute endpoints in a config pin
# one of these hosts; relative endpoints (/llm, /mcp) resolve against the
# serving origin and are therefore environment-neutral.  Hostnames are compared
# exactly (urlsplit().hostname, lowercased) — never as substrings.
ENV_ENDPOINT_HOSTS = {
    "staging": frozenset({"ai-dev.kombrink.page"}),
    "production": frozenset({"ai.kombrink.page"}),
}

# Hosts that both environments intentionally share (external services).  Empty
# in the current deployment concept; add a host here when both environments
# deliberately point at the same external endpoint.
SHARED_ENDPOINT_HOSTS = frozenset()

# Key names that must never carry a real value in a publicly served config.
SECRET_KEY_NAMES = {
    "apikey", "api_key", "secret", "password", "passwd", "token",
    "privatekey", "private_key", "credential", "credentials",
    "access_key", "secret_key", "auth_token", "session_key",
}

# R90/R92: backup names are "<remote_path>.bak-<stamp>" where stamp is
# "YYYYMMDD-HHMMSS" (the historical format, still selectable), optionally
# followed by "-<6 digits>" (microseconds, task 15f.2) and "-<6 hex chars>"
# (random suffix for uniqueness).  The microsecond component makes stamps
# created within the same second sort chronologically.
_STAMP = r"\d{8}-\d{6}"
_MICRO = r"\d{6}"
_BACKUP_SUFFIX = r"(?:-[0-9a-f]{6})?"


class ConfigError(Exception):
    """Controlled failure with an operator-readable message."""


# --------------------------------------------------------------------------
# Strict JSON loading (R88)
# --------------------------------------------------------------------------

def _strict_pairs(pairs):
    """object_pairs_hook: reject duplicate keys on every nesting level."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate object key {key!r}")
        obj[key] = value
    return obj


def _reject_constant(name):
    """parse_constant hook: reject NaN / Infinity / -Infinity literals."""
    raise ValueError(f"non-standard JSON constant {name}")


def _check_finite(node, path="$"):
    """Reject non-finite numbers that survive parsing (e.g. 1e400 -> inf)."""
    if isinstance(node, float) and not math.isfinite(node):
        raise ConfigError(f"non-finite number at {path}: {node}")
    if isinstance(node, dict):
        for key, value in node.items():
            _check_finite(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _check_finite(value, f"{path}[{index}]")


def load_json(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle, object_pairs_hook=_strict_pairs,
                             parse_constant=_reject_constant)
    except FileNotFoundError:
        raise ConfigError(f"file not found: {path}")
    except (json.JSONDecodeError, ValueError) as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}")
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}")
    _check_finite(data)
    return data


def parse_strict_json(text: str, source: str):
    """Parse a JSON text with the same strict rules as load_json."""
    try:
        data = json.loads(text, object_pairs_hook=_strict_pairs,
                          parse_constant=_reject_constant)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ConfigError(f"invalid JSON in {source}: {exc}")
    _check_finite(data)
    return data


# --------------------------------------------------------------------------
# Merge and removal (semantics preserved from task 15d.6, R88 tightened)
# --------------------------------------------------------------------------

def _assert_no_nested_remove(node, path="$"):
    """R94: reject ``_remove`` keys anywhere below the top level.

    ``_remove`` is a top-level directive of the overrides file only.  It
    must be rejected reliably in every other position — inside nested
    objects, inside arrays, objects inside arrays and deeper combinations —
    because otherwise it would be silently merged as ordinary data instead
    of raising a controlled error.
    """
    if isinstance(node, dict):
        if "_remove" in node:
            raise ConfigError(
                "'_remove' is only allowed at the top level of an overrides "
                f"file (found nested at {path})")
        for key, value in node.items():
            _assert_no_nested_remove(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _assert_no_nested_remove(value, f"{path}[{index}]")


def deep_merge(base, over):
    """Recursively merge ``over`` into a deep copy of ``base``.

    Dicts are merged key by key; every other value (lists, scalars) replaces
    the base value wholesale.  The top-level ``_remove`` directive is handled
    separately by :func:`remove_paths` and is skipped here; a ``_remove`` key
    nested anywhere else is rejected (R88: top level only; R94: reliably at
    every depth, including inside arrays).
    """
    result = copy.deepcopy(base)
    for key, value in over.items():
        if key == "_remove":
            continue
        _assert_no_nested_remove(value, f"$.{key}")
        if isinstance(value, dict):
            if isinstance(result.get(key), dict):
                result[key] = deep_merge(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _validate_remove(removes):
    """R88: _remove must be a list of non-empty dot-separated paths."""
    if not isinstance(removes, list):
        raise ConfigError("_remove must be a list of dot-separated paths")
    for path in removes:
        if not isinstance(path, str) or not path.strip():
            raise ConfigError("_remove entries must be non-empty strings")
        if any(not part for part in path.split(".")):
            raise ConfigError(f"_remove path {path!r} has empty segments")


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
    if not isinstance(base, dict):
        raise ConfigError(f"base config must be a JSON object: {BASE_PATH}")
    overrides_path = OVERRIDES_TEMPLATE.format(env=env)
    overrides = load_json(overrides_path) if os.path.isfile(overrides_path) else {}
    if not isinstance(overrides, dict):
        raise ConfigError(f"overrides file must be a JSON object: {overrides_path}")
    _validate_remove(overrides.get("_remove", []))
    merged = deep_merge(base, overrides)
    if "_remove" in merged:
        raise ConfigError("effective config must not contain '_remove' metadata")
    remove_paths(merged, overrides.get("_remove", []))
    return merged


# --------------------------------------------------------------------------
# Validation (R86: environment-aware endpoint checks)
# --------------------------------------------------------------------------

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


def _endpoint_error(url, env, allowed_hosts):
    """Return an error string when ``url`` pins a foreign environment.

    Relative URLs (no scheme, no netloc) resolve against the serving origin
    and are environment-neutral.  Absolute URLs must use http/https, carry a
    hostname and no credentials, and their hostname must match the target
    environment exactly (urlsplit().hostname is lowercased by the parser).
    """
    if not isinstance(url, str) or not url.strip():
        return None  # missing/invalid handled by the field checks
    parsed = urllib.parse.urlsplit(url.strip())
    if not parsed.scheme and not parsed.netloc:
        return None  # relative URL: same origin, environment-neutral
    if parsed.scheme not in ("http", "https"):
        return f"endpoint {url!r} has unsupported scheme {parsed.scheme!r}"
    if parsed.username is not None or parsed.password is not None:
        return f"endpoint {url!r} carries credentials"
    if not parsed.hostname:
        return f"endpoint {url!r} has no hostname"
    host = parsed.hostname
    if host in allowed_hosts:
        return None
    return (f"endpoint {url!r} pins host {host!r} which does not belong to "
            f"environment {env!r} (allowed: {sorted(allowed_hosts)})")


def _endpoint_errors(cfg, env, shared_hosts=None):
    """Check every model and service endpoint of ``cfg`` against ``env``."""
    allowed = ENV_ENDPOINT_HOSTS[env] | (
        SHARED_ENDPOINT_HOSTS if shared_hosts is None else shared_hosts)
    errors = []
    models = cfg.get("models")
    if isinstance(models, list):
        for index, model in enumerate(models):
            if isinstance(model, dict):
                error = _endpoint_error(model.get("baseUrl"), env, allowed)
                if error:
                    errors.append(f"models[{index}].baseUrl: {error}")
    mcp = cfg.get("mcp")
    if isinstance(mcp, dict):
        servers = mcp.get("servers")
        if isinstance(servers, list):
            for index, server in enumerate(servers):
                if isinstance(server, dict):
                    error = _endpoint_error(server.get("url"), env, allowed)
                    if error:
                        errors.append(f"mcp.servers[{index}].url: {error}")
    return errors


def validate(cfg, env=None, shared_hosts=None):
    """Return a list of human-readable validation errors (empty == valid).

    With ``env`` set, the endpoint checks of R86 are applied as well.
    """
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
            # R95: the HyoAI schema declares modalities.image/audio as
            # booleans; a capability string such as "off" fails the whole
            # config normalization, so reject non-boolean values here,
            # before any remote write.
            modalities = model.get("modalities")
            if modalities is not None:
                if not isinstance(modalities, dict):
                    errors.append(f"models[{index}].modalities is not an object")
                else:
                    for field in ("image", "audio"):
                        if field in modalities and not isinstance(
                                modalities[field], bool):
                            errors.append(
                                f"models[{index}].modalities.{field} must be "
                                f"a boolean, got {modalities[field]!r}")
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

    if env is not None and env in ENV_ENDPOINT_HOSTS:
        errors.extend(_endpoint_errors(cfg, env, shared_hosts))
    return errors


def _dumps(cfg) -> str:
    return json.dumps(cfg, ensure_ascii=False, indent=2,
                      allow_nan=False) + "\n"


# --------------------------------------------------------------------------
# Remote-path sanity and command builders (R89: quoted, R87: fail-closed)
# --------------------------------------------------------------------------

# R91: deliberately restricted, documented allowlists.  Modern scp (OpenSSH
# >= 9.0) transfers via SFTP, where the remote path is used literally
# instead of being interpreted by a remote shell; shell quoting for such
# paths would therefore create files whose names contain literal quote
# characters.  Restricting ssh targets and remote paths to characters that
# need no quoting at all keeps the legacy and SFTP transports identical.

_SSH_TARGET_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:@[A-Za-z0-9][A-Za-z0-9._-]*)?$")
_REMOTE_PATH_RE = re.compile(r"^[A-Za-z0-9/][A-Za-z0-9._/-]*$")


def _check_ssh_target(target):
    """R91: validate an ssh destination as a plain ``user@host`` or ``host``.

    The target is passed to ssh as a single argv element and embedded into
    the scp destination ``host:path``; a leading ``-`` would be parsed as an
    ssh option (option injection), and whitespace, ``:`` or shell
    metacharacters would break destination parsing.  The allowlist is
    deliberately narrow (ASCII letters, digits, ``.``, ``-``, ``_`` with an
    optional ``user@`` part); exotic forms such as IPv6 literals, port
    specs or quoted usernames are rejected on purpose.
    """
    # fullmatch (not match): "$" would otherwise tolerate a trailing newline
    if not isinstance(target, str) or not _SSH_TARGET_RE.fullmatch(target):
        raise ConfigError(
            f"ssh target {target!r} is not a plain user@host or host "
            "(allowed: ASCII letters, digits, '.', '-', '_', optional user@)")


def _check_remote_path(path):
    """Reject remote paths outside the documented allowlist (R91).

    Allowed: ASCII letters, digits, ``.``, ``-``, ``_``, ``/`` — the
    characters that need no quoting in any scp transport and in the remote
    shell.  Anything else (spaces, quotes, globs, ``:``, a leading ``-``,
    newlines, ``~``) is rejected before any remote call.
    """
    if not isinstance(path, str) or not path.strip():
        raise ConfigError("remote path must be a non-empty string")
    # fullmatch (not match): "$" would otherwise tolerate a trailing newline
    if not _REMOTE_PATH_RE.fullmatch(path):
        raise ConfigError(
            f"remote path {path!r} contains characters outside the allowed "
            "set [A-Za-z0-9._/-] (a leading '-', ':' or a newline included)")


def _scp_dest(ssh_target, path):
    """scp destination for a validated target and remote path.

    The path is intentionally NOT shell-quoted: validated remote paths need
    no quoting, and quoting them would make modern scp (SFTP transport)
    create a file whose name literally contains the quote characters (R91).
    """
    return f"{ssh_target}:{path}"


def _remote_exists_cmd(path):
    return (f"if [ -f {shquote(path)} ]; then echo EXISTS; "
            f"else echo MISSING; fi")


def _remote_backup_cmd(path, backup):
    """Backup with preserved permissions; the backup must be non-empty."""
    return (f"cp -p {shquote(path)} {shquote(backup)} "
            f"&& [ -s {shquote(backup)} ] && echo BACKED_UP")


def _remote_swap_cmd(path, tmp):
    """chmod must succeed BEFORE the atomic swap; on any failure the
    temporary file is removed and the error is reported (not suppressed)."""
    return (f"if chmod --reference={shquote(path)} {shquote(tmp)} "
            f"&& mv -f {shquote(tmp)} {shquote(path)}; then echo SWAPPED; "
            f"else rm -f {shquote(tmp)}; "
            f"echo DEPLOY_SWAP_FAILED >&2; fi")


def _remote_presave_cmd(path, pre_backup):
    """Save the current config before a rollback so it is never lost."""
    return (f"if [ -f {shquote(path)} ]; then "
            f"cp -p {shquote(path)} {shquote(pre_backup)} "
            f"&& [ -s {shquote(pre_backup)} ] && echo PRESAVED; "
            f"else echo NO_CURRENT; fi")


def _remote_restore_cmd(backup, path, tmp):
    """Restore atomically; cp -p preserves the backup's permissions."""
    return (f"if cp -p {shquote(backup)} {shquote(tmp)} "
            f"&& mv -f {shquote(tmp)} {shquote(path)}; then echo RESTORED; "
            f"else rm -f {shquote(tmp)}; echo RESTORE_FAILED >&2; fi")


# --------------------------------------------------------------------------
# Backup selection (R90: stamp-based, never mtime-based)
# --------------------------------------------------------------------------

def _backup_stamp():
    """Chronologically sortable creation stamp (R92).

    Format ``YYYYMMDD-HHMMSS-FFFFFF-<6 random hex chars>``: the
    microsecond component makes backups created within the same second
    sort chronologically, and the random suffix keeps names unique even if
    two processes ever share a microsecond.
    """
    now = datetime.now()
    return (now.strftime("%Y%m%d-%H%M%S")
            + "-%06d" % now.microsecond
            + "-" + os.urandom(3).hex())


def _backup_pattern(remote_path):
    """Full regex for unambiguous backups of exactly this target path.

    Accepts the historical stamp (``YYYYMMDD-HHMMSS`` with optional random
    hex suffix) and the task 15f.2 stamp (``YYYYMMDD-HHMMSS-FFFFFF`` with
    optional random hex suffix).  A historical all-digit hex suffix is
    indistinguishable from a microsecond component and is interpreted as
    one; the intra-second order of historical backups was never guaranteed.
    """
    return re.compile(
        re.escape(remote_path + ".bak-")
        + f"({_STAMP})(?:-({_MICRO}))?{_BACKUP_SUFFIX}")


def backup_candidates(names, remote_path):
    """Filter ``names`` to unambiguous backups of ``remote_path`` and sort
    them newest-first (R90/R92).

    Sort key ``(second stamp, microsecond component, name)`` descending:
    candidates sort chronologically by their creation stamp.  Historical
    backups without a microsecond component sort as ``000000``, i.e. within
    one second they are considered older than any backup carrying a
    microsecond component — a deterministic, documented tie-break for
    historical names whose intra-second order was never guaranteed.  File
    mtimes are never used (``cp -p`` preserves them from the source file).
    """
    pattern = _backup_pattern(remote_path)
    candidates = []
    for name in names:
        match = pattern.fullmatch(name)
        if match:
            candidates.append(
                (match.group(1), match.group(2) or "000000", name))
    candidates.sort(reverse=True)
    return candidates


def _backup_rejection(text, env):
    """R93: full validation of a rollback candidate.

    A backup must pass the same validation as a freshly generated config:
    strict JSON parsing (duplicate keys, non-standard constants, non-finite
    numbers), the expected configuration structure, the environment-specific
    endpoint check and the secret-field check.  Returns ``None`` when the
    candidate is valid, otherwise a human-readable rejection reason.
    """
    try:
        cfg = parse_strict_json(text, "<backup>")
    except ConfigError as exc:
        return str(exc)
    if not isinstance(cfg, dict):
        return "backup is not a JSON object"
    if "_remove" in cfg:
        return ("backup carries '_remove' metadata "
                "(never part of an effective config)")
    errors = validate(cfg, env=env)
    if errors:
        return "; ".join(errors)
    return None


def _run_remote(ssh_target, command):
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=15", "-o", "BatchMode=yes", ssh_target, command],
        capture_output=True, text=True,
    )


# --------------------------------------------------------------------------
# Subcommands
# --------------------------------------------------------------------------

def cmd_generate(env, out):
    try:
        cfg = generate(env)
    except ConfigError as exc:
        print(f"generate failed: {exc}", file=sys.stderr)
        return 1
    errors = validate(cfg, env=env)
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
    errors = validate(cfg, env=env)
    if errors:
        print(f"Validation FAILED for env '{env}':", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"env '{env}': valid (effective config {len(_dumps(cfg).encode('utf-8'))} bytes)")
    return 0


def cmd_deploy(env, yes, ssh_override, path_override):
    if env not in VALID_ENVS:
        print(f"unknown environment '{env}'", file=sys.stderr)
        return 1
    target = TARGETS[env]
    ssh_target = ssh_override or target["ssh"]
    remote_path = path_override or target["remote_path"]

    # 1) Generate + validate locally BEFORE any remote write (R86: the
    #    endpoint checks are environment-aware and run here; R91: the ssh
    #    target and the remote path pass their allowlists here).
    try:
        cfg = generate(env)
        _check_ssh_target(ssh_target)
        _check_remote_path(remote_path)
    except ConfigError as exc:
        print(f"Refusing to deploy — {exc}", file=sys.stderr)
        return 1
    errors = validate(cfg, env=env)
    if errors:
        print(f"Refusing to deploy — validation failed for env '{env}':",
              file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    # 2) Production is never rolled out automatically.
    if env == "production" and not yes:
        print("Production deploy requires --yes (no automatic rollout).",
              file=sys.stderr)
        return 1

    stamp = _backup_stamp()
    backup_path = f"{remote_path}.bak-{stamp}"
    remote_tmp = f"{remote_path}.new-{stamp}"

    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(_dumps(cfg))
        local_tmp = tmp.name
    try:
        # 3) The target must exist: deploying replaces a managed config, it
        #    never creates one blindly (R87: explicit, safe handling).
        proc = _run_remote(ssh_target, _remote_exists_cmd(remote_path))
        if "EXISTS" not in proc.stdout:
            print(f"deploy aborted — target file missing on remote "
                  f"{ssh_target}:{remote_path}: {proc.stderr.strip() or 'no response'}",
                  file=sys.stderr)
            return 1

        # 4) Backup the current remote config (permissions preserved) and
        #    require it to complete BEFORE anything is swapped (R87).
        proc = _run_remote(ssh_target, _remote_backup_cmd(remote_path, backup_path))
        if "BACKED_UP" not in proc.stdout:
            print(f"backup failed (target unchanged): {proc.stderr.strip()}",
                  file=sys.stderr)
            return 1

        # 5) Upload to a temporary file on the remote (same directory => same
        #    filesystem, which makes the final rename atomic).  The remote
        #    path is passed raw and unquoted: validated paths need no
        #    quoting, and quoting would corrupt the destination under the
        #    modern SFTP transport (R91).
        sub = subprocess.run(
            ["scp", "-q", "-o", "ConnectTimeout=15", local_tmp,
             _scp_dest(ssh_target, remote_tmp)],
            capture_output=True, text=True,
        )
        if sub.returncode != 0:
            print(f"upload failed: {sub.stderr.strip()}", file=sys.stderr)
            _run_remote(ssh_target, f"rm -f {shquote(remote_tmp)}")
            return 1

        # 6) Preserve the current file permissions, then swap atomically.
        #    chmod must succeed first; failures are reported and the
        #    temporary file is removed (R87).
        proc = _run_remote(ssh_target, _remote_swap_cmd(remote_path, remote_tmp))
        if "SWAPPED" not in proc.stdout:
            print(f"atomic swap failed: {proc.stderr.strip()}", file=sys.stderr)
            return 1
        print(f"deployed env '{env}' -> {ssh_target}:{remote_path}")
        print(f"backup: {ssh_target}:{backup_path}")
        print("effective on the next request (mtime cache); no restart needed")
        return 0
    finally:
        os.unlink(local_tmp)


def cmd_rollback(env, yes, ssh_override, path_override):
    if env not in VALID_ENVS:
        print(f"unknown environment '{env}'", file=sys.stderr)
        return 1
    target = TARGETS[env]
    ssh_target = ssh_override or target["ssh"]
    remote_path = path_override or target["remote_path"]

    try:
        _check_ssh_target(ssh_target)
        _check_remote_path(remote_path)
    except ConfigError as exc:
        print(f"rollback aborted — {exc}", file=sys.stderr)
        return 1

    # Production rollback is as explicit as production deploy (R90).
    if env == "production" and not yes:
        print("Production rollback requires --yes.", file=sys.stderr)
        return 1

    # 1) Select candidates by the stamp in the name — newest first (R90).
    proc = _run_remote(ssh_target,
                       f"ls -1 {shquote(remote_path)}.bak-* 2>/dev/null")
    names = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    candidates = backup_candidates(names, remote_path)
    if not candidates:
        print(f"rollback failed: no backup found for env '{env}'",
              file=sys.stderr)
        return 1

    # 2) Validate each candidate with the full deploy validation (R93),
    #    newest-first; invalid candidates are skipped with a reason.
    backup = None
    for _stamp, _micro, name in candidates:
        proc = _run_remote(ssh_target, f"cat {shquote(name)}")
        if proc.returncode != 0:
            print(f"skipping backup {name}: unreadable "
                  f"({proc.stderr.strip() or 'no response'})",
                  file=sys.stderr)
            continue
        rejection = _backup_rejection(proc.stdout, env)
        if rejection:
            print(f"skipping backup {name}: {rejection}", file=sys.stderr)
            continue
        backup = name
        break
    if backup is None:
        print(f"rollback failed: no valid backup for env '{env}' "
              "(current config unchanged)", file=sys.stderr)
        return 1

    # 3) Pre-save the current config so a rollback never loses it (R90).
    pre_backup = f"{remote_path}.bak-{_backup_stamp()}"
    proc = _run_remote(ssh_target, _remote_presave_cmd(remote_path, pre_backup))
    if "PRESAVED" not in proc.stdout and "NO_CURRENT" not in proc.stdout:
        print(f"rollback aborted — pre-save failed: {proc.stderr.strip()}",
              file=sys.stderr)
        return 1

    # 4) Restore atomically; cp -p preserves the backup's permissions (R90).
    remote_tmp = f"{remote_path}.tmp-{_backup_stamp()}"
    proc = _run_remote(ssh_target, _remote_restore_cmd(backup, remote_path, remote_tmp))
    if "RESTORED" not in proc.stdout:
        print(f"rollback failed: {proc.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"rolled back env '{env}' from {backup}")
    if "NO_CURRENT" in proc.stdout:
        print("note: no previous config existed; the backup was restored fresh")
    else:
        print(f"previous config preserved: {ssh_target}:{pre_backup}")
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

    p_rb = sub.add_parser("rollback", help="restore the newest valid remote backup")
    add_env_args(p_rb)
    p_rb.add_argument("--yes", action="store_true",
                      help="required for production (no automatic rollback)")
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
            return cmd_rollback(args.env, args.yes, args.ssh, args.remote_path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())