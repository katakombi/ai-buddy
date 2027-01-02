#!/usr/bin/env python3
"""Minimal staging web backend for ai-dev.kombrink.page (Uberspace diphda).

Serves a static status page behind a Bearer-key gate, a public /healthz
probe, and (task 15b) a transparent /llm/* forward to the AI-Buddy gateway
on Flint 2 through the local wireproxy tunnel. The gateway performs API-key
authentication and privilege enforcement centrally, so the backend keeps no
second key store for LLM requests.

Design rules (task 14.0, hardened in task 15b):
- stdlib only; binds 0.0.0.0 because the Uberspace platform proxy cannot
  reach loopback-only user listeners (verified 2026-12-12: gitea :::3000
  and the production tunnel 0.0.0.0:8888 are proxied fine, while a
  127.0.0.1-only backend got 502). Isolation comes from the Uberspace
  host firewall: port 8887 is not opened via `uberspace port`, so only
  the web proxy can reach it — the same exposure pattern as gitea. The
  key gate protects the status page.
- fail-closed key gate for the status page: an unreadable/missing key store
  rejects everything except /healthz and the forwarded /llm/* surface
- /llm/* is a transparent streaming proxy (request body and SSE, client
  cancellation propagated upstream, bounded timeouts, no extra buffering).
  It deliberately does NOT apply the backend key gate, because the gateway
  authenticates the caller; there is no second LLM key store here.
- no secrets ever logged; request lines only, and query strings are stripped
  from logs (task 15b R38)
- bounded parallelism and socket timeouts (task 15b R39); the status-page
  key store is thread-safe and strictly validated (task 15b R43/R44)
"""

import argparse
import base64
import binascii
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import signal
import socket
import sys
import threading
import time
import uuid
import urllib.parse
import mimetypes
import re
import select

try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:  # Python 3.6 fallback (diphda default python3)
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn

    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

DEFAULT_KEYS = os.path.expanduser("~/etc/ai-buddy-staging/keys.json")
DEFAULT_STATUS_DIR = os.path.expanduser("~/ai-buddy-staging/status")
DEFAULT_PORT = 8887
DEFAULT_HOST = "0.0.0.0"
# task 15c: HyoAI static delivery (overridable via CLI below).
DEFAULT_HYOAI_DIR = os.path.expanduser("~/ai-buddy-staging/hyoai")
DEFAULT_CONFIG_FILE = os.path.expanduser("~/ai-buddy-staging/hyoai-config.json")
# Local wireproxy tunnel forward to the Flint 2 gateway (task 15b). An empty
# value disables /llm/* forwarding (used while the gateway is not running).
DEFAULT_LLM_UPSTREAM = "127.0.0.1:18889"
# task 15e.2: voice input (STT). mic.js is served from the mic directory and
# injected into the WebUI; /asr/* is forwarded to the gateway, which routes it
# to the Parakeet ASR service over the WireGuard backend network.
DEFAULT_MIC_DIR = os.path.expanduser("~/ai-buddy-staging/mic")
MIC_MAX_SECONDS_DEFAULT = 60
# IMG-02: generated image store. POST /img/store accepts a base64 PNG under
# the API key gate and writes it into the image directory; GET /img/<id>.png
# serves one image publicly under an unguessable id. Retention caps keep the
# directory bounded; the ids are uuid4 hex, so they cannot be guessed.
DEFAULT_IMAGES_DIR = os.path.expanduser("~/images")
IMG_MAX_BODY = 12 * 1024 * 1024       # base64 request body cap for /img/store
IMG_MAX_FILE_BYTES = 8 * 1024 * 1024  # one stored PNG
IMG_MAX_FILES = 500                   # retention: file count cap
IMG_MAX_TOTAL_BYTES = 200 * 1024 * 1024  # retention: total size cap
IMG_ID_RE = re.compile(r"[0-9a-f]{32}\.png")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_LLM_BODY = 32 * 1024 * 1024
# task 15f.3 (R98): bounded streaming proxy for the gateway-routed paths.
# MAX_ASR_BODY mirrors the gateway /asr max_body_bytes so an oversized
# recording is rejected by the proxy before a round trip is wasted.
MAX_ASR_BODY = 16 * 1024 * 1024
PROXY_CHUNK = 65536              # bytes per streaming step (bounded memory)
UPLOAD_TIMEOUT = 120.0           # total body-transfer deadline (R78 pattern)
PROXY_CHECK_CAP = 2.0            # max seconds a body read blocks before the
                                 # gateway is re-checked for an early response
REJECT_DRAIN_LIMIT = 65536       # R58: bounded drain of a rejected body
REJECT_DRAIN_SECONDS = 1.0       # R78: total drain budget
CONTENT_LENGTH_RE = re.compile(r"[0-9]+")  # R79: single non-negative integer
LLM_CONNECT_TIMEOUT = 10.0
LLM_READ_TIMEOUT = 300.0
MAX_CONNECTIONS = 32
REQUEST_TIMEOUT = 120.0
SERVICE = "aibuddy-staging"
ENV_NAME = "staging"
# Bind targets accepted by the guard in main() (see module docstring).
ALLOWED_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0")
# Headers never forwarded to the gateway: hop-by-hop, client-set forwarding
# headers and internal authorization headers. Task 15b: a client must not be
# able to forge identity or client IP; the gateway sets its own X-AI-Buddy-*
# headers from the connection and authenticates the API key itself. The
# caller's Authorization/x-api-key ARE forwarded (the gateway needs them).
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate",
              "proxy-authorization", "te", "trailers", "transfer-encoding",
              "upgrade"}



# ---------- HyoAI browser defaults ----------
# Ported verbatim from proxy/hyoai-serve.py. The static HyoAI build does not
# read uiDefaults or systemPrompt from config.json itself, so this process seeds
# each browser session with them (locale, skin, tool policies, sampling and the
# global system prompt) the same way the production proxy does. The staging
# chain adds the mic/voice-input wiring (task 15e.2); image generation stays
# production-only.
TOOL_POLICIES = ("ask", "allow", "deny")

# A generation label: digits, or a short human label such as 2026-12-03-sampling.
GENERATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")

# The generation is a root key of config.json, not part of the uiDefaults block,
# because a forced pass covers the system prompt as well and HYOAI keeps that
# prompt as a root key too. HYOAI drops unknown root keys without complaining.
SEED_VERSION_KEY = "seedVersion"

# Sampling and penalty fields as HYOAI stores them (lc:settings groups, camelCase;
# the transport renames them to the wire names top_k, min_p, repeat_penalty...).
# Bounds follow the numeric inputs in components/settings/tabs/.
SETTING_RANGES = {
    "sampling": {
        "temperature": (0.0, 2.0, False),
        "topK": (0, 2147483647, True),
        "topP": (0.0, 1.0, False),
        "minP": (0.0, 1.0, False),
        "maxTokens": (-1, 2147483647, True),
    },
    "penalties": {
        "repeatPenalty": (0.0, 10.0, False),
        "presencePenalty": (-2.0, 2.0, False),
        "frequencyPenalty": (-2.0, 2.0, False),
        "dryMultiplier": (0.0, 20.0, False),
        "dryBase": (0.0, 2.0, False),
        "dryAllowedLength": (0, 2147483647, True),
        "dryPenaltyLastN": (-1, 2147483647, True),
    },
}

SKIN_IDS = ("flat", "soft", "contrast", "warm", "forest", "dim")
LANG_IDS = ("en", "fr", "de")
THEME_IDS = ("system", "light", "dark")
CHAT_WIDTH_IDS = ("medium", "large", "xlarge")

TEXT_TYPES = {"application/json", "application/javascript", "application/manifest+json",
              "image/svg+xml", "text/html", "text/css", "text/plain", "text/javascript"}


def system_prompt(config_path, cli_default, _cache={}):
    """Read the global system prompt from config.json (key "systemPrompt").

    This value seeds the browser (see ui_defaults); it is no longer injected
    into requests, so the user can read and change it in the interface. The
    file is re-read when its mtime changes, and an empty string means no seed.
    HYOAI ignores unknown root keys, so this lives next to uiDefaults."""
    try:
        stamp = os.path.getmtime(config_path)
    except OSError:
        return cli_default
    hit = _cache.get("prompt")
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        with open(config_path, "rb") as handle:
            raw = json.loads(handle.read().decode("utf-8"))
    except (OSError, ValueError):
        _cache["prompt"] = (stamp, cli_default)
        return cli_default
    value = raw.get("systemPrompt") if isinstance(raw, dict) else None
    if value is None:
        value = cli_default
    elif not isinstance(value, str):
        value = ""
    value = value.strip()
    _cache["prompt"] = (stamp, value)
    return value


def read_generation(root, ui):
    """The deployment generation of config.json, as a string or None.

    A forced pass covers everything the deployment seeds, and the system prompt
    sits at the config root rather than in the uiDefaults block, so the
    generation lives at the root too: one scope, one place to edit.
    """
    label = SEED_VERSION_KEY
    value = root.get(label)
    if value is None and "version" in ui:
        sys.stderr.write("uiDefaults: version moved to the config root as %s, "
                         "reading it from there for now\n" % label)
        value = ui.get("version")
    if value is None:
        return None
    if isinstance(value, bool):
        sys.stderr.write("%s: ignoring true, use a number or a label\n" % label)
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        value = value.strip()
        if GENERATION.fullmatch(value):
            return value
        sys.stderr.write("%s: ignoring %r (needs %s)\n" % (label, value, GENERATION.pattern))
        return None
    sys.stderr.write("%s: ignoring %r (needs a number or a label)\n" % (label, value))
    return None


def ui_defaults(config_path, _cache={}) :
    """Read the defaults the proxy seeds into the browser: the uiDefaults object
    of the served config.json plus the root keys it seeds (the system prompt and
    the generation). HYOAI itself drops those unknown root keys, so they stay a
    plain JSON edit; the file is re-read when its mtime changes."""
    try:
        stamp = os.path.getmtime(config_path)
    except OSError:
        return ""
    hit = _cache.get("entry")
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        with open(config_path, "rb") as handle:
            raw = json.loads(handle.read().decode("utf-8"))
    except (OSError, ValueError):
        _cache["entry"] = (stamp, "")
        return ""
    root = raw if isinstance(raw, dict) else {}
    raw = root.get("uiDefaults")
    raw = raw if isinstance(raw, dict) else {}
    version = read_generation(root, raw)
    # The system prompt is a settings value in HYOAI, so it rides along here
    # although config.json keeps it as a root key.
    prompt = system_prompt(config_path, "")
    # Tool policies are settings too (settings.tools.policies, keyed
    # "<providerId>/<toolName>"); config.json has no schema for them, so they are
    # seeded the same way. enabledByDefault needs none of this, HYOAI reads it
    # from the config root itself.
    # Sampling defaults live in the same settings object, so they are seeded too.
    # Unknown fields are dropped rather than passed through: HYOAI would ignore
    # them anyway, and a typo here would silently do nothing forever.
    seed = {}
    for group, bounds in sorted(SETTING_RANGES.items()):
        declared_group = raw.get(group)
        if not isinstance(declared_group, dict):
            continue
        values = {}
        for key, value in declared_group.items():
            bound = bounds.get(key)
            if bound is None:
                sys.stderr.write("uiDefaults %s: unknown field %r\n" % (group, key))
                continue
            low, high, is_int = bound
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            if ok and is_int and float(value) != int(value):
                ok = False
            if ok and not (low <= value <= high):
                ok = False
            if ok and key == "maxTokens" and value == -1:
                pass           # the UI's own spelling of "no limit"
            if ok and key == "maxTokens" and value == 0:
                ok = False     # the UI spells unlimited as -1; 0 would reach the API
            if ok:
                values[key] = int(value) if is_int else float(value)
                if key in ("presencePenalty", "frequencyPenalty") and value:
                    # Not a rejected value: llama.cpp and vLLM accept penalties.
                    # gewell answers HTTP 400 unsupported_parameter to anything
                    # but 0, so a deployment aimed at it should know.
                    sys.stderr.write("uiDefaults penalties: %s=%s will make gewell "
                                     "return 400\n" % (key, value))
            else:
                sys.stderr.write("uiDefaults %s: ignoring %s=%r (needs %s in %s..%s)\n"
                                 % (group, key, value, "an integer" if is_int else "a number",
                                    low, high))
        if values:
            seed[group] = values
        elif declared_group:
            sys.stderr.write("uiDefaults %s: nothing usable in %r\n" % (group, declared_group))

    declared = raw.get("tools")
    declared = declared.get("policies") if isinstance(declared, dict) else None
    policies = {}
    if isinstance(declared, dict):
        for key, value in declared.items():
            if isinstance(key, str) and key and value in TOOL_POLICIES:
                policies[key] = value
            elif isinstance(key, str) and key:
                sys.stderr.write("uiDefaults tools: ignoring %r = %r\n" % (key, value))
    skin = raw.get("skin") if raw.get("skin") in SKIN_IDS else None
    lang = raw.get("lang") if raw.get("lang") in LANG_IDS else None
    theme = raw.get("theme") if raw.get("theme") in THEME_IDS else None
    width = raw.get("chatWidth") if raw.get("chatWidth") in CHAT_WIDTH_IDS else None
    if not (skin or lang or theme or width or prompt or policies or seed or version):
        _cache["entry"] = (stamp, "")
        return ""
    # chatWidth is a member of the display group of the settings object, so the
    # partial written to lc:settings has to nest it, matching withDefaults().
    patch = {"display": {"chatWidth": width}} if width else {}
    payload = json.dumps(json.dumps({
        "skin": skin, "lang": lang, "theme": theme, "prompt": prompt,
        "toolPolicies": policies, "seedSettings": seed, "version": version,
        "settings": patch,
        # A stored "soft" or "medium" usually came from HyoAI's own defaults
        # rather than from a deliberate choice, so the configured value wins by
        # default. "enforce": false in uiDefaults keeps a browser's own choice.
        "enforce": raw.get("enforce") is not False,
    }))
    # chatWidth lives in the display group of the settings object, so the patch
    # for lc:settings nests it, matching how withDefaults() merges groups.
    script = (
        "<script>(function(){try{"
        "var d=JSON.parse(%s),ls=window.localStorage;var OWN=Object.prototype.hasOwnProperty;"
        "function raw(k){try{return ls.getItem(k)}catch(e){return null}}"
        "function put(k,v){try{ls.setItem(k,v)}catch(e){}}"
        "var HADSET=raw('lc:settings')!==null;"
        # First sight (no version stored yet) is not a forced pass: the ordinary
        # seeding already writes every declared value on a blank browser.
        "var vmark='lc:buddy-version',vnow=(d.version==null?null:String(d.version)),"
        "vwas=raw(vmark);"
        "var FORCE=(vnow!==null&&vwas!==null&&vwas!==vnow);"
        # A bump is an explicit deploy, so it outranks "enforce": false too.
        "var EF=(d.enforce||FORCE);"
        "function merge(o){"
        "var cur=null;try{var t=raw('lc:settings');if(t)cur=JSON.parse(t)}catch(e){}"
        # First sight (no stored settings yet) is normal seeding, not an
        # overwrite: the declared values land in lc:settings even when
        # enforce is false, so a fresh browser shows the configured skin.
        # A stored choice is overwritten only under enforce or a bump.
        "if(cur==null){cur={}}"
        "if(o.skin&&(EF||!cur.skin))cur.skin=o.skin;"
        "if(o.display)cur.display=Object.assign({},cur.display||{},o.display);"
        ""
        "put('lc:settings',JSON.stringify(cur));}"
        "var S=%s,L=%s,T=%s,el=document.documentElement;"
        "if(d.skin&&S.indexOf(d.skin)>=0&&(EF||raw('lc:skin')==null)){"
        "put('lc:skin',d.skin);merge({skin:d.skin});"
        "if(el&&el.dataset)el.dataset.skin=d.skin;}"
        # Language seeding respects the browser when enforce is false: a fresh
        # browser keeps its own language (the configured lang is only a fallback
        # for browsers whose language is not offered). enforce or a version bump
        # still forces the configured lang.
        "var BL=((navigator.language||'')+'').slice(0,2).toLowerCase();"
        "var want=EF?d.lang:(L.indexOf(BL)>=0?BL:d.lang);"
        "if(want&&L.indexOf(want)>=0&&(EF||raw('lc:locale')==null)){"
        "put('lc:locale',want);if(el)el.lang=want;}"
        "if(d.theme&&T.indexOf(d.theme)>=0&&(EF||raw('theme')==null))"
        "put('theme',d.theme);"
        "if(d.settings&&Object.keys(d.settings).length)merge(d.settings);"
        # Seed the system prompt once, then leave it to its owner. The marker
        # records the value deployed last, so a prompt edited here is followed
        # by browsers that never touched it, while a browser whose prompt
        # differs from the marker changed it by hand and keeps it.
        "if(d.prompt){"
        "var mark='lc:buddy-prompt',flag=raw(mark),st=null,w=false;"
        "try{var t=raw('lc:settings');if(t)st=JSON.parse(t)}catch(e){}"
        "if(FORCE||flag!=='manual'){"
        "st=st||{};"
        "if(FORCE){st.systemPrompt=d.prompt;w=true;}"
        "var had=OWN.call(st,'systemPrompt'),cur=st.systemPrompt||'';"
        "if(flag==null){if(!had||cur===''||cur===d.prompt){st.systemPrompt=d.prompt;w=true;}}"
        "else if(cur===flag&&flag!==d.prompt){st.systemPrompt=d.prompt;w=true;}"
        "else if(!had){st.systemPrompt=d.prompt;w=true;}"
        "if(w){put(mark,d.prompt);put('lc:settings',JSON.stringify(st));}"
        "else if(flag==null&&had&&cur!==''){put(mark,'manual');}"
        "}}"
        # Tool policies, seeded like the prompt: an entry the browser already
        # has is its own business, while one it never touched follows a change
        # made here. The marker holds what was deployed, so "touched" is
        # something the browser changed, not merely a value that differs.
        "if(d.toolPolicies){"
        "var mark='lc:buddy-tools',flag=raw(mark),st=null,w=false;"
        "try{var t=raw('lc:settings');if(t)st=JSON.parse(t)}catch(e){}"
        "if(!HADSET)flag=null;"
        "st=st||{};st.tools=st.tools||{};"
        "var pol=st.tools.policies&&typeof st.tools.policies==='object'?st.tools.policies:{};"
        "var dep={};if(flag&&flag!=='manual'){try{dep=JSON.parse(flag)||{}}catch(e){dep={}}}"
        "for(var k in d.toolPolicies){var v=d.toolPolicies[k];"
        "if(FORCE){pol[k]=v;w=true;}"
        "else if(!OWN.call(pol,k)){if(!(flag&&OWN.call(dep,k))){pol[k]=v;w=true;}}"
        "else if(flag&&OWN.call(dep,k)&&pol[k]===dep[k]&&dep[k]!==v){pol[k]=v;w=true;}}"
        "st.tools.policies=pol;"
        "if(w){var nd={};for(var a in dep)nd[a]=dep[a];"
        "for(var b in d.toolPolicies)nd[b]=d.toolPolicies[b];"
        "put(mark,JSON.stringify(nd));put('lc:settings',JSON.stringify(st));}}"
        # Sampling and penalties: same rule as the policies, keyed by group and
        # field in one marker, because a hand-tuned temperature must outlive the
        # deployment that seeded the others.
        "if(d.seedSettings){"
        "var smark='lc:buddy-settings',sflag=raw(smark),s=null,sw=false;"
        "try{var t2=raw('lc:settings');if(t2)s=JSON.parse(t2)}catch(e){}"
        "if(!HADSET)sflag=null;"
        "s=s||{};var sdep={};if(sflag){try{sdep=JSON.parse(sflag)||{}}catch(e){sdep={}}}"
        "var snd={};"
        "for(var g in d.seedSettings){var grp=d.seedSettings[g];"
        "for(var f in grp){var id=g+'.'+f,v=grp[f];snd[id]=v;"
        "var cur2=s[g]&&typeof s[g]==='object'?s[g]:{};"
        "if(FORCE){cur2[f]=v;s[g]=cur2;sw=true;}"
        "else if(!OWN.call(cur2,f)){if(!(sflag&&OWN.call(sdep,id))){cur2[f]=v;s[g]=cur2;sw=true;}}"
        "else if(sflag&&OWN.call(sdep,id)&&cur2[f]===sdep[id]&&sdep[id]!==v){"
        "cur2[f]=v;s[g]=cur2;sw=true;}}}"
        "if(sw){var end={};for(var c in sdep)end[c]=sdep[c];"
        "for(var e2 in snd)end[e2]=snd[e2];"
        "put(smark,JSON.stringify(end));put('lc:settings',JSON.stringify(s));}}"
        "if(vnow!==null&&vwas!==vnow){put(vmark,vnow);}"
        "}catch(e){}})();</script>"
        % (payload, json.dumps(list(SKIN_IDS)), json.dumps(list(LANG_IDS)),
           json.dumps(list(THEME_IDS)))
    )
    _cache["entry"] = (stamp, script)
    return script


def inject_defaults(html, script):
    """Place the defaults script first inside <head>, ahead of the app's own
    pre-paint script, so the configured skin shows without a flash."""
    if not script:
        return html
    lowered = html.lower()
    for marker in ("<head>", "<head "):
        at = lowered.find(marker)
        if at != -1:
            at = html.index(">", at) + 1
            return html[:at] + script + html[at:]
    return script + html



class KeyStore:
    """mtime-cached status-page key store; fails closed when unreadable.

    Thread-safe (task 15b R43): a lock serializes reloads and digest reads so
    concurrent requests never observe a half-updated digest set. Entries are
    strictly validated (task 15b R44): a malformed store fails closed instead
    of crashing a request thread.
    """

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._mtime = None
        self._digests = set()

    def _reload(self):
        with self._lock:
            try:
                st = os.stat(self.path)
            except OSError:
                self._mtime = None
                self._digests = set()
                return False
            if self._mtime is not None and self._mtime == st.st_mtime:
                return True
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                self._mtime = None
                self._digests = set()
                return False
            if not isinstance(data, dict):
                self._mtime = None
                self._digests = set()
                return False
            digests = set()
            keys = data.get("keys")
            if not isinstance(keys, list):
                keys = []
            for entry in keys:
                if not isinstance(entry, dict):
                    continue
                value = entry.get("value")
                digest = entry.get("sha256")
                if isinstance(value, str) and value:
                    digests.add(hashlib.sha256(value.encode("utf-8")).hexdigest())
                elif isinstance(digest, str) and digest:
                    digests.add(digest.lower())
            self._digests = digests
            self._mtime = st.st_mtime
            return True

    def check(self, candidate):
        if not candidate:
            return False
        if not self._reload():
            return False
        with self._lock:
            digests = self._digests
        cand = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        return any(hmac.compare_digest(cand, known) for known in digests)


class StagingServer(ThreadingHTTPServer):
    daemon_threads = True
    # task 15b R39: bound concurrent connections so slow or abusive clients
    # cannot exhaust threads. The cap is enforced before a thread is spawned;
    # overflow connections are shed with a 503 instead.
    max_connections = MAX_CONNECTIONS
    _conn_count = 0
    _conn_lock = threading.Lock()
    # (host, port) of the local wireproxy forward to the gateway, or None to
    # disable /llm/* forwarding (wired in main()).
    llm_upstream = None
    # task 15c: HyoAI static delivery (wired in main()).
    hyoai_dir = None
    config_path = None
    # task 15e.2: voice-input wiring (wired in main()): a dict with the mic
    # asset directory and the injection script tag, or None when mic.js is
    # absent so the mic feature stays disabled.
    mic = None
    # IMG-02: directory of the generated image store (wired in main()).
    images_dir = None

    def process_request(self, request, client_address):
        with StagingServer._conn_lock:
            if StagingServer._conn_count >= self.max_connections:
                self._shed(request)
                return
            StagingServer._conn_count += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with StagingServer._conn_lock:
                StagingServer._conn_count -= 1
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with StagingServer._conn_lock:
                StagingServer._conn_count -= 1

    def _shed(self, request):
        body = b'{"error":{"message":"server overloaded","type":"server_error"}}'
        # R110: shed connections never reach the handler, so the completion
        # line is emitted here to keep the request count complete.
        emit_log_line(format_request_line(utc_ms_stamp(), "-", "-", 503,
                                          0.0, "-", "", False))
        try:
            request.settimeout(1.0)
            request.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"Connection: close\r\n\r\n" + body)
        except OSError:
            pass
        finally:
            try:
                request.close()
            except OSError:
                pass


# task 0.1.0-LOG (R110): request logging carries an internally generated
# request id, the external BeaverNet id as a separate validated field, an
# ISO-8601 UTC millisecond timestamp, the final status and the total
# duration (including streaming aborts). The log file rotates by size and
# never truncates destructively.
LOG_MAX_BYTES_DEFAULT = 5 * 1024 * 1024
LOG_BACKUPS_DEFAULT = 5
BEAVERNET_HEADER = "x-beavernet-request-id"
BEAVERNET_MAX_LEN = 64
BEAVERNET_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

LOG_SINK = None


def utc_ms_stamp():
    """ISO-8601 UTC timestamp with millisecond precision (R110)."""
    now = time.time()
    return "%s.%03dZ" % (time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)),
                         int((now % 1.0) * 1000))


def new_request_id():
    """Internal request identity: generated here, never taken from a client."""
    return uuid.uuid4().hex


def clean_bevernet_id(raw):
    """Validate the external BeaverNet id: bounded length and safe charset.

    An invalid or missing value yields "" so the log line stays well-formed;
    the external id is never adopted as the internal identity (R110).
    """
    if not raw:
        return ""
    value = raw.strip()
    if not value or len(value) > BEAVERNET_MAX_LEN or \
            not BEAVERNET_ID_RE.match(value):
        return ""
    return value


def format_request_line(stamp, method, path, code, duration, request_id,
                        beavernet_id, aborted):
    """One completion log line: status and total duration after the request
    ended, including streaming aborts (R110). Never carries query strings,
    headers, credentials or conversation content.
    """
    parts = [stamp, method, path, str(code), "dur=%.3fs" % duration,
             "id=%s" % request_id, "bev=%s" % (beavernet_id or "-")]
    if aborted:
        parts.append("ab=1")
    return " ".join(parts)


def emit_log_line(text):
    if LOG_SINK is not None:
        LOG_SINK.write(text)
    else:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()


class LogSink:
    """Append-only log file with size-based rotation (R110).

    The writer rotates itself, so the file descriptor is always reopened
    reliably and no external truncation can freeze a running writer into an
    unlinked inode. Older archives shift to higher indices and are dropped
    beyond the configured backup count.
    """

    def __init__(self, path, max_bytes, backups):
        self.path = path
        self.max_bytes = max(1, max_bytes)
        self.backups = max(1, backups)
        self._fh = open(path, "a", encoding="utf-8")

    def write(self, line):
        self._fh.write(line + "\n")
        self._fh.flush()
        try:
            if os.fstat(self._fh.fileno()).st_size > self.max_bytes:
                self._rotate()
        except OSError:
            pass

    def _rotate(self):
        self._fh.close()
        for index in range(self.backups - 1, 0, -1):
            older = "%s.%d" % (self.path, index)
            if os.path.exists(older):
                os.replace(older, "%s.%d" % (self.path, index + 1))
        os.replace(self.path, "%s.1" % self.path)
        self._fh = open(self.path, "a", encoding="utf-8")

    def close(self):
        try:
            self._fh.close()
        except OSError:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "aibuddy-staging/0.1"  # replaced in main() from --service
    sys_version = ""
    store = None  # wired in main()
    status_dir = None

    def setup(self):
        # task 15b R39: arm the connection timeout before the request line and
        # headers are parsed, so a slow or incomplete request cannot pin a
        # thread indefinitely.
        super().setup()
        try:
            self.connection.settimeout(REQUEST_TIMEOUT)
        except OSError:
            pass

    def log_message(self, fmt, *args):
        # task 15b R38: log the path only — never the query string, headers or
        # credentials. R110: ISO-8601 UTC millisecond timestamp.
        path = (self.path or "").split("?", 1)[0]
        emit_log_line("%s %s %s" % (utc_ms_stamp(), self.command, path))

    def log_request(self, code="-", size="-"):
        # R110: the completion line (status plus total duration, including
        # streaming aborts) is emitted once at request end in _route(), so
        # the base class' early per-status log stays silent.
        pass

    def _client_key(self):
        auth = self.headers.get("Authorization", "")
        if auth[:7].lower() == "bearer ":
            return auth[7:].strip()
        return self.headers.get("x-api-key", "").strip() or None

    def _send(self, code, body=b"", content_type="application/json; charset=utf-8", extra=None,
              cache_control="no-store"):
        self._req_code = code  # R110: captured for the completion log line
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _json(self, code, obj, extra=None):
        self._send(code, json.dumps(obj).encode("utf-8"), extra=extra)

    def _error(self, code, message, ctype, extra=None):
        self._json(code, {"error": {"message": message, "type": "invalid_request_error", "code": ctype}}, extra)

    def do_GET(self):
        self._route()

    def do_HEAD(self):
        self._route()

    def do_POST(self):
        self._route()

    def do_PUT(self):
        self._route()

    def do_DELETE(self):
        self._route()

    def do_OPTIONS(self):
        self._route()

    def _route(self):
        # R110: per-request identity and completion bookkeeping. The internal
        # id is generated here and forwarded over the trusted hop; the
        # external BeaverNet id stays a separate validated field.
        self._req_t0 = time.monotonic()
        self._req_code = None
        self._req_aborted = False
        self._request_id = new_request_id()
        self._beavernet_id = clean_bevernet_id(
            self.headers.get(BEAVERNET_HEADER, ""))
        try:
            self._dispatch()
        finally:
            self._log_request_line()

    def _log_request_line(self):
        path = (self.path or "").split("?", 1)[0]
        started = getattr(self, "_req_t0", None)
        duration = time.monotonic() - started if started is not None else 0.0
        code = getattr(self, "_req_code", None)
        emit_log_line(format_request_line(
            utc_ms_stamp(), self.command, path,
            code if code is not None else "-", duration,
            getattr(self, "_request_id", "-"),
            getattr(self, "_beavernet_id", ""),
            getattr(self, "_req_aborted", False)))

    def _dispatch(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._json(200, {"status": "ok", "env": ENV_NAME, "service": SERVICE})
            return
        # task 15b: /llm/* is forwarded transparently to the gateway, which
        # performs API-key authentication and privilege enforcement. The
        # backend applies no key gate here (no second LLM key store).
        if path == "/llm" or path.startswith("/llm/"):
            self._proxy_gateway()
            return
        # task 15e.2: /asr/* is forwarded to the gateway (which routes it to
        # the Parakeet ASR service over the backend network). Task 15f.4 R100:
        # the ASR API routing is independent of the mic assets; only the mic
        # UI injection and the /mic/* asset serving depend on mic.js being
        # present (server.mic). The gateway remains the only authentication,
        # privilege and admission instance for /asr/*.
        if path == "/asr" or path.startswith("/asr/"):
            self._proxy_gateway()
            return
        # IMG-02: /images/* is forwarded to the gateway, which routes it to
        # the Teveration image service over the backend network. The gateway
        # remains the only authentication and admission instance for /images/*.
        if path == "/images" or path.startswith("/images/"):
            self._proxy_gateway()
            return
        # IMG-02: generated images. /img/store accepts a base64 PNG under the
        # API key gate; /img/<id>.png serves one image publicly.
        if path == "/img/store":
            self._img_store()
            return
        if path.startswith("/img/"):
            self._img_serve(path)
            return
        mic = self.server.mic
        if mic and path.startswith("/mic/"):
            self._mic_static()
            return
        # task 15c: the status page keeps its Bearer key gate but moves off the
        # site root so the HyoAI build can own /; it stays a curl/monitor surface.
        if path == "/_status" or path.startswith("/_status/"):
            if not self.store.check(self._client_key()):
                self._error(
                    401,
                    "missing or unknown staging api key",
                    "invalid_api_key",
                    {"WWW-Authenticate": 'Bearer realm="ai-buddy-staging"'},
                )
                return
            self._send_status()
            return
        # WebUI and /config.json are served publicly (comparable to the
        # production WebUI). The gateway's Bearer auth on /llm/* and the
        # /_status key gate are untouched.
        if path == "/config.json":
            self._send_config()
            return
        self._send_static(path)

    def _send_status(self):
        try:
            with open(os.path.join(self.status_dir, "index.html"), "rb") as fh:
                body = fh.read()
        except OSError:
            self._error(500, "status page unavailable", "server_error")
            return
        self._send(200, body, "text/html; charset=utf-8")

    def _send_config(self):
        try:
            with open(self.server.config_path, "rb") as fh:
                body = fh.read()
        except OSError:
            self._error(500, "config unavailable", "server_error")
            return
        self._send(200, body, "application/json; charset=utf-8")

    def _seed_html(self, body):
        """Seed an HTML body with the browser defaults plus the mic tag.

        The mic script tag is appended only when the voice-input feature is
        wired (task 15e.2), matching the production proxy's injection.
        """
        script = ui_defaults(self.server.config_path)
        if self.server.mic:
            script = (script or "") + self.server.mic["tag"]
        return inject_defaults(body.decode("utf-8", "replace"), script).encode("utf-8")

    def _mic_static(self):
        """Serve the injected mic assets: mic.js plus locale catalogs.

        Task 15e.2. Only mic.js and the localisation catalogs are served; the
        assets come from the mic directory wired in main().
        """
        name = self.path[len("/mic/"):].split("?", 1)[0]
        allowed = (name == "mic.js" or
                   re.fullmatch(r"strings\.[A-Za-z]{2}(-[A-Za-z0-9]+)?\.json", name))
        if self.command not in ("GET", "HEAD") or not allowed:
            self._error(404, "not found", "not_found")
            return
        target = os.path.join(self.server.mic["dir"], name)
        if not os.path.isfile(target):
            self._error(404, "not found", "not_found")
            return
        try:
            with open(target, "rb") as fh:
                data = fh.read()
        except OSError:
            self._error(404, "not found", "not_found")
            return
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if ctype in TEXT_TYPES and "charset" not in ctype:
            ctype += "; charset=utf-8"
        self._send(200, data, ctype, cache_control="no-store")

    def _img_store(self):
        """Store one generated PNG and answer with its public /img link.

        IMG-02. The body is a JSON object with a "data" field holding a base64
        PNG (a data URL is accepted too) and an optional "id" field holding the
        32-hex identifier the caller already announced in its link, so the
        background job and the link agree on one file name. The write is atomic
        and the store keeps itself within the retention caps.
        """
        images_dir = self.server.images_dir
        if images_dir is None:
            self._error(503, "image store not configured", "server_error")
            return
        if not self.store.check(self._client_key()):
            self._error(
                401,
                "missing or unknown staging api key",
                "invalid_api_key",
                {"WWW-Authenticate": 'Bearer realm="ai-buddy-staging"'},
            )
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            self._error(400, "a request body is required", "invalid_request_error")
            return
        if length > IMG_MAX_BODY:
            self._error(413, "image payload too large", "request_too_large")
            return
        body = self.rfile.read(length)
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, UnicodeDecodeError):
            self._error(400, "the body must be a JSON object", "invalid_request_error")
            return
        if not isinstance(payload, dict):
            self._error(400, "the body must be a JSON object", "invalid_request_error")
            return
        data = payload.get("data")
        if not isinstance(data, str) or not data.strip():
            self._error(400, "data is required", "invalid_request_error")
            return
        data = data.strip()
        if data.startswith("data:"):
            _, _, data = data.partition("base64,")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            self._error(400, "data must be base64", "invalid_request_error")
            return
        if not raw.startswith(PNG_MAGIC):
            self._error(400, "expected a PNG payload", "invalid_request_error")
            return
        if len(raw) > IMG_MAX_FILE_BYTES:
            self._error(413, "image payload too large", "request_too_large")
            return
        img_id = payload.get("id")
        if not (isinstance(img_id, str) and re.fullmatch(r"[0-9a-f]{32}", img_id)):
            img_id = uuid.uuid4().hex
        name = "%s.png" % img_id
        tmp = os.path.join(images_dir, ".%s.tmp" % img_id)
        final = os.path.join(images_dir, name)
        with open(tmp, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, final)
        self._enforce_image_retention(images_dir)
        self._json(200, {"url": "/img/%s" % name})

    def _enforce_image_retention(self, images_dir):
        """Drop the oldest stored images until both caps hold again.

        IMG-02. Only uuid-named PNGs are touched; foreign files in the
        directory are left alone and not counted.
        """
        entries = []
        total = 0
        for name in os.listdir(images_dir):
            if not IMG_ID_RE.fullmatch(name):
                continue
            path = os.path.join(images_dir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            entries.append((st.st_mtime, name, st.st_size))
            total += st.st_size
        if len(entries) <= IMG_MAX_FILES and total <= IMG_MAX_TOTAL_BYTES:
            return
        entries.sort()
        remaining = len(entries)
        for mtime, name, size in entries:
            if remaining <= IMG_MAX_FILES and total <= IMG_MAX_TOTAL_BYTES:
                break
            try:
                os.unlink(os.path.join(images_dir, name))
            except OSError:
                continue
            remaining -= 1
            total -= size

    def _img_serve(self, path):
        """Serve one stored PNG publicly under its unguessable id."""
        images_dir = self.server.images_dir
        name = path[len("/img/"):].split("?", 1)[0]
        if images_dir is None or self.command not in ("GET", "HEAD") \
                or not IMG_ID_RE.fullmatch(name):
            self._error(404, "not found", "not_found")
            return
        target = os.path.join(images_dir, name)
        if not os.path.isfile(target):
            self._error(404, "not found", "not_found")
            return
        try:
            with open(target, "rb") as fh:
                data = fh.read()
        except OSError:
            self._error(404, "not found", "not_found")
            return
        self._send(200, data, "image/png",
                   cache_control="public, max-age=31536000, immutable")

    def _send_static(self, path):
        """Serve a file from the HyoAI static build under the site root."""
        root = os.path.abspath(self.server.hyoai_dir)
        rel = urllib.parse.unquote(path).lstrip("/")
        target = os.path.normpath(os.path.join(root, rel)) if rel else os.path.join(root, "index.html")
        if not (target == root or target.startswith(root + os.sep)):
            self._send_404_page()
            return
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            # trailingSlash build: /chat is served from <dir>/chat/index.html
            alt = os.path.join(root, rel, "index.html") if rel else os.path.join(root, "index.html")
            if os.path.isfile(alt):
                target = alt
            else:
                self._send_404_page()
                return
        try:
            with open(target, "rb") as fh:
                body = fh.read()
        except OSError:
            self._send_404_page()
            return
        ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        if ctype in TEXT_TYPES and "charset" not in ctype:
            ctype += "; charset=utf-8"
        # Content-hashed assets are immutable and cacheable long-term; HTML and
        # config.json stay no-store so an update is picked up immediately.
        if "/_next/static/" in target.replace(os.sep, "/"):
            cache = "public, max-age=31536000, immutable"
        else:
            cache = "no-store"
        if target.endswith(".html"):
            body = self._seed_html(body)
        self._send(200, body, ctype, cache_control=cache)

    def _send_404_page(self):
        target = os.path.join(os.path.abspath(self.server.hyoai_dir), "404.html")
        try:
            with open(target, "rb") as fh:
                body = fh.read()
        except OSError:
            self._error(404, "not found", "invalid_request_error")
            return
        body = self._seed_html(body)
        self._send(404, body, "text/html; charset=utf-8")

    def _validate_proxy_framing(self, max_body):
        """R98/R79: central, unambiguous request-framing validation for the
        gateway-routed paths (/llm/*, /asr/*).

        Returns the validated body length, or None after sending a controlled
        400 for invalid or ambiguous framing. Transfer-Encoding is rejected
        (unsupported framing, also in combination with Content-Length);
        Content-Length must be a single non-negative decimal integer --
        duplicates (even with identical values), signs, comma-separated lists,
        empty or non-numeric values are rejected instead of guessed. Extremely
        large digit strings are treated as oversized without an unbounded
        integer conversion. On rejection the connection is closed and no body
        is drained, because the body extent is unknown.
        """
        if self.headers.get_all("transfer-encoding"):
            self._reject_proxy(400, "transfer-encoding is not supported",
                               "invalid_request_error")
            return None
        cl_values = self.headers.get_all("content-length")
        if not cl_values:
            return 0  # no declared body
        if len(cl_values) > 1:
            self._reject_proxy(400, "ambiguous content-length",
                               "invalid_request_error")
            return None
        value = cl_values[0].strip()
        if not CONTENT_LENGTH_RE.fullmatch(value):
            self._reject_proxy(400, "invalid content-length",
                               "invalid_request_error")
            return None
        digits = value.lstrip("0") or "0"
        if len(digits) > len(str(max_body)):
            return max_body + 1  # certainly oversized, no huge int conversion
        return int(digits)

    def _reject_proxy(self, status, message, ctype, length=0):
        """Answer an error for a gateway-routed request that may carry a body.

        The response goes out FIRST so a slowly arriving body can never delay
        it (R58), then at most REJECT_DRAIN_LIMIT bytes are drained within a
        total budget of REJECT_DRAIN_SECONDS (R78), and the connection is
        closed so unread bytes can never desync a reused keep-alive socket
        (R60). The error shape matches _error so clients parse it uniformly.
        """
        self.close_connection = True
        body = json.dumps({"error": {"message": message,
                                     "type": "invalid_request_error",
                                     "code": ctype}}).encode("utf-8")
        self._send(status, body, extra={"connection": "close"})
        self._drain_request_bounded(length)

    def _drain_request_bounded(self, length):
        """Bounded best-effort drain of a rejected request body (R58/R78).

        Reads at most REJECT_DRAIN_LIMIT bytes within a total budget of
        REJECT_DRAIN_SECONDS. Every round performs a single underlying socket
        read via read1(), which returns as soon as any data is available;
        the socket timeout is re-armed from the remaining deadline before
        every round and restored afterwards. Any timeout or reset simply ends
        the drain -- the connection is closed by the caller either way.
        """
        if not (0 < length <= MAX_LLM_BODY):
            return  # nothing sensible to drain (absent or oversized)
        deadline = time.monotonic() + REJECT_DRAIN_SECONDS
        remaining = min(length, REJECT_DRAIN_LIMIT)
        read1 = getattr(self.rfile, "read1", None)
        saved = None
        try:
            saved = self.connection.gettimeout()
            while remaining > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                try:
                    self.connection.settimeout(left)
                    if read1 is not None:
                        chunk = read1(min(65536, remaining))
                    else:
                        chunk = self.rfile.read(min(65536, remaining))
                except OSError:
                    break  # timeout or reset: the drain budget is spent
                if not chunk:
                    break  # EOF
                remaining -= len(chunk)
        finally:
            try:
                self.connection.settimeout(saved)
            except (OSError, TypeError, ValueError):
                pass

    def _proxy_gateway(self):
        """Forward a gateway-routed path (/llm/* or /asr/*) to the gateway
        through the local wireproxy tunnel.

        The request body is streamed incrementally (task 15f.3, R98): headers
        go to the gateway first, then the body is forwarded in bounded chunks
        while watching for an early gateway rejection, so a rejected request
        never forces a full client upload and per-upload memory stays at one
        chunk regardless of body size. The gateway remains the only
        authentication instance; Authorization and x-api-key are forwarded
        transparently and no preflight request is made. The response is
        streamed back without extra buffering (SSE line by line), client
        cancellation closes the upstream connection, and all timeouts are
        bounded overall durations. Never logs headers, bodies or keys.
        """
        upstream = self.server.llm_upstream
        if not upstream:
            self._error(503, "gateway forwarding disabled", "server_error")
            return
        host, port = upstream
        # R98/R79: unambiguous framing first, then the per-service size cap.
        path = self.path.split("?", 1)[0]
        max_body = MAX_ASR_BODY if path.startswith("/asr") else MAX_LLM_BODY
        length = self._validate_proxy_framing(max_body)
        if length is None:
            return
        if length > max_body:
            self._reject_proxy(413, "request body too large",
                               "request_too_large")
            return
        # R98: stream the request body incrementally instead of buffering it
        # fully in RAM. The client's Content-Length is replaced by the single
        # validated length so no duplicate or ambiguously framed header is
        # ever forwarded; the gateway stays the only authentication instance.
        # R109: the client's Expect header is dropped as well, because
        # 100-continue is deliberately never negotiated with the gateway; no
        # interim 100 answer can be provoked (clients such as curl fall back
        # to sending the body after a short wait; browsers never send Expect).
        headers = {}
        for name, value in self.headers.items():
            low = name.lower()
            if low in HOP_BY_HOP or low.startswith("x-ai-buddy-") \
                    or low.startswith("x-forwarded-") or low == "x-real-ip" \
                    or low == "content-length" or low == "expect":
                continue
            headers[name] = value
        if length:
            headers["Content-Length"] = str(length)
        # R110: the internal request id travels over the trusted hop; the
        # client's own x-ai-buddy-* headers were dropped above, so a client
        # can never inject or overwrite the internal identity.
        headers["X-AI-Buddy-Request-ID"] = getattr(self, "_request_id", "-")
        # R110: the proxy is the trusted edge: it resolves the client IP
        # (first valid X-Forwarded-For value from the front proxy, else the
        # direct peer) and passes it as X-Real-IP, the single source the
        # gateway trusts for client IPs once this hop is trusted.
        client_ip = ""
        forwarded = self.headers.get("X-Forwarded-For", "")
        if forwarded:
            try:
                client_ip = str(ipaddress.ip_address(
                    forwarded.split(",")[0].strip()))
            except ValueError:
                client_ip = ""
        if not client_ip:
            client_ip = self.client_address[0]
        headers["X-Real-IP"] = client_ip

        gw = None
        try:
            gw = socket.create_connection((host, port),
                                          timeout=LLM_CONNECT_TIMEOUT)
            gw.settimeout(LLM_READ_TIMEOUT)
            head = ("%s %s HTTP/1.1\r\n" % (self.command, self.path)).encode(
                "utf-8", "surrogateescape")
            for name, value in headers.items():
                head += ("%s: %s\r\n" % (name, value)).encode(
                    "utf-8", "surrogateescape")
            head += b"\r\n"
            gw.sendall(head)
            outcome = self._stream_request_body(gw, length)
            if outcome == "abort":
                # client disappeared mid-upload: the upstream connection is
                # closed in the finally block so the cancellation propagates
                return
            self._relay_gateway_response(gw)
        except socket.timeout:
            self._error(504, "gateway timeout", "gateway_timeout")
        except OSError:
            self._error(502, "gateway unavailable", "server_error")
        finally:
            if gw is not None:
                try:
                    gw.close()
                except OSError:
                    pass

    def _stream_request_body(self, gw, length):
        """Stream the request body to the gateway in bounded chunks while
        watching for an early gateway rejection (task 15f.3, R98).

        Returns "relay" when a gateway response is pending on the raw socket
        (the body was fully forwarded, or the gateway answered early and the
        remaining upload must not be forced), or "abort" when the client
        disappeared mid-upload. Memory stays at one PROXY_CHUNK buffer
        regardless of the total upload size. The whole transfer is bounded by
        UPLOAD_TIMEOUT (R78: an overall duration, not just per-read timeouts);
        each client read is capped at PROXY_CHECK_CAP so a stalled client
        cannot hide a pending gateway rejection for long, and a send that
        blocks beyond the remaining deadline fails the upload (gateway stall).
        A client read that times out recreates the request file object
        (R107: CPython's SocketIO refuses further reads after one timeout),
        the gateway-send timeout is recomputed immediately before every write
        (R108), and a pending 1xx interim response never stops the transfer
        (R109).
        """
        if length == 0:
            return "relay"
        deadline = time.monotonic() + UPLOAD_TIMEOUT
        remaining = length
        saved_timeout = None
        try:
            saved_timeout = self.connection.gettimeout()
            while remaining > 0:
                # early gateway response? non-blocking, checked every round
                if select.select([gw], [], [], 0)[0]:
                    if not self._pending_response_is_interim(gw):
                        # the gateway answered before the body was complete
                        # (an early 401/403/413/429/503 or its own upload
                        # timeout): stop forwarding and let the caller relay
                        # that response
                        self.close_connection = True
                        return "relay"
                    # R109: the pending bytes are a 1xx interim answer and
                    # the peek did not consume them; fall through and keep
                    # streaming the body (re-checking next round)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise socket.timeout("upload deadline exceeded")
                self.connection.settimeout(min(left, PROXY_CHECK_CAP))
                try:
                    chunk = self.rfile.read1(min(PROXY_CHUNK, remaining))
                except socket.timeout:
                    # R107: CPython's SocketIO permanently refuses further
                    # reads after a timeout ("cannot read from timed out
                    # object"), so the file object is replaced to keep
                    # streaming. A read1 timeout implies the BufferedReader
                    # buffer was empty, so recreating it loses no buffered
                    # data, and no raw-socket read ever runs in parallel.
                    self.rfile = self.connection.makefile("rb")
                    continue  # no client data yet: re-check the gateway
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True
                    return "abort"
                if not chunk:
                    self.close_connection = True
                    return "abort"  # client closed mid-upload
                try:
                    # R108: recompute the remaining time right before the
                    # write; reusing the pre-read value would let the client
                    # read extend the total deadline
                    send_left = deadline - time.monotonic()
                    if send_left <= 0:
                        raise socket.timeout("upload deadline exceeded")
                    gw.settimeout(send_left)
                    gw.sendall(chunk)
                except socket.timeout:
                    raise  # gateway stopped reading: bounded overall failure
                except (BrokenPipeError, ConnectionResetError, OSError):
                    # the gateway closed mid-upload; an error response may be
                    # pending, so let the caller try to relay it
                    self.close_connection = True
                    return "relay"
                remaining -= len(chunk)
            return "relay"
        finally:
            if saved_timeout is not None:
                try:
                    self.connection.settimeout(saved_timeout)
                except (OSError, TypeError, ValueError):
                    pass

    @staticmethod
    def _pending_response_is_interim(gw):
        """True when the gateway's pending response is a 1xx interim answer.

        R109: the peek does not consume the bytes, so the relay can still
        parse them later; only a final (non-1xx) response stops the upload.
        An incomplete status line counts as interim so the next round
        re-peeks and the decision self-corrects.
        """
        try:
            data = gw.recv(64, socket.MSG_PEEK)
        except (OSError, AttributeError, ValueError):
            return False
        if not data.startswith(b"HTTP/"):
            return False
        line, sep, _rest = data.partition(b"\r\n")
        if not sep:
            return True  # status line incomplete: keep streaming, re-check
        parts = line.split()
        if len(parts) < 2:
            return False
        try:
            code = int(parts[1])
        except ValueError:
            return False
        return 100 <= code < 200

    def _relay_gateway_response(self, gw):
        """Read the gateway response from the raw socket and stream it to the
        client without extra buffering (existing behavior preserved): a
        declared Content-Length is copied in bounded chunks, otherwise (SSE)
        lines are forwarded chunk-encoded as they arrive. A mid-stream timeout
        or client cancellation ends the stream and closes rather than hanging
        on a dead upstream. Errors before the first response byte is relayed
        are mapped to 502/504; this method never raises to the caller.
        """
        resp = http.client.HTTPResponse(gw)
        try:
            gw.settimeout(LLM_READ_TIMEOUT)
            try:
                resp.begin()
            except http.client.RemoteDisconnected:
                self._error(502, "gateway closed without response",
                            "server_error")
                return
            except http.client.BadStatusLine:
                self._error(502, "gateway protocol error", "server_error")
                return
            except http.client.HTTPException:
                self._error(502, "gateway protocol error", "server_error")
                return
            except socket.timeout:
                self._error(504, "gateway timeout", "gateway_timeout")
                return
            except OSError:
                self._error(502, "gateway unavailable", "server_error")
                return
            self._req_code = resp.status  # R110
            self.send_response(resp.status)
            for name, value in resp.getheaders():
                if (name.lower() in HOP_BY_HOP
                        or name.lower() == "content-length"):
                    continue
                self.send_header(name, value)
            declared = resp.headers.get("content-length")
            try:
                if declared is not None and declared.isdigit():
                    self.send_header("content-length", declared)
                    self.end_headers()
                    remaining = int(declared)
                    while remaining > 0:
                        chunk = resp.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                else:
                    # server-sent events: forward line by line as they arrive,
                    # chunked, with no extra buffering or pacing
                    self.send_header("transfer-encoding", "chunked")
                    self.end_headers()
                    while True:
                        line = resp.readline()
                        if not line:
                            break
                        self.wfile.write(b"%x\r\n" % len(line) + line
                                         + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except socket.timeout:
                # the gateway went silent mid-response: headers (and possibly
                # part of the body) are already on the wire, so end the stream
                # and close rather than hang on a dead upstream
                self.close_connection = True
            except (BrokenPipeError, ConnectionResetError):
                # client cancelled: stop reading the gateway so the
                # cancellation propagates to the adapter/upstream. R110: the
                # completion line still carries status and total duration.
                self._req_aborted = True
        except OSError:
            # failed before or while starting the relay; the connection is
            # closed by the caller's finally block
            self.close_connection = True
        finally:
            try:
                resp.close()
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser(description="AI-Buddy staging backend (diphda)")
    ap.add_argument("--env", default="staging")
    ap.add_argument("--service", default="aibuddy-staging")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--keys-file", default=DEFAULT_KEYS)
    ap.add_argument("--status-dir", default=DEFAULT_STATUS_DIR)
    ap.add_argument("--llm-upstream", default=DEFAULT_LLM_UPSTREAM,
                    help="host:port of the local wireproxy forward to the gateway; "
                         "empty disables /llm/* forwarding")
    ap.add_argument("--hyoai-dir", default=DEFAULT_HYOAI_DIR,
                    help="static HyoAI build served at / (task 15c)")
    ap.add_argument("--config-file", default=DEFAULT_CONFIG_FILE,
                    help="HyoAI config.json served at /config.json and used to seed "
                         "browser defaults (task 15c)")
    ap.add_argument("--mic-dir", default=DEFAULT_MIC_DIR,
                    help="directory holding mic.js + locale catalogs (task 15e.2)")
    ap.add_argument("--images-dir", default=DEFAULT_IMAGES_DIR,
                    help="directory of the generated image store (IMG-02)")
    ap.add_argument("--mic-max-seconds", type=int, default=MIC_MAX_SECONDS_DEFAULT,
                    help="max recording seconds advertised to mic.js (task 15e.2)")
    ap.add_argument("--log-file", default=None,
                    help="rotating request log file (R110); stderr when unset")
    ap.add_argument("--log-max-bytes", type=int, default=LOG_MAX_BYTES_DEFAULT,
                    help="rotate the request log above this size in bytes (R110)")
    ap.add_argument("--log-backups", type=int, default=LOG_BACKUPS_DEFAULT,
                    help="number of rotated request log archives to keep (R110)")
    args = ap.parse_args()
    global SERVICE, ENV_NAME
    SERVICE = args.service
    ENV_NAME = args.env
    Handler.server_version = "%s/0.1" % args.service
    global LOG_SINK
    if args.log_file:
        LOG_SINK = LogSink(args.log_file, args.log_max_bytes,
                           args.log_backups)
    if args.host not in ALLOWED_HOSTS:
        sys.exit("refusing to bind host %r (allowed: %s)" % (args.host, ", ".join(ALLOWED_HOSTS)))
    llm_upstream = None
    if args.llm_upstream:
        try:
            llm_host, llm_port = args.llm_upstream.rsplit(":", 1)
            llm_upstream = (llm_host, int(llm_port))
        except ValueError:
            sys.exit("invalid --llm-upstream %r (expected host:port)" % args.llm_upstream)
    Handler.store = KeyStore(args.keys_file)
    Handler.status_dir = args.status_dir
    httpd = StagingServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    httpd.llm_upstream = llm_upstream
    httpd.hyoai_dir = args.hyoai_dir
    httpd.config_path = args.config_file
    mic = None
    if os.path.isfile(os.path.join(args.mic_dir, "mic.js")):
        mic = {"dir": args.mic_dir,
               "tag": '<script src="/mic/mic.js" defer '
                      'data-asr="/asr/v1/audio/transcriptions" '
                      'data-max-seconds="%d"></script>\n' % max(5, args.mic_max_seconds)}
    httpd.mic = mic
    httpd.images_dir = os.path.abspath(args.images_dir)
    os.makedirs(httpd.images_dir, exist_ok=True)

    def terminate(signum, frame):
        # shutdown() must not run inside the signal handler's thread
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    sys.stderr.write("%s listening on %s:%d (llm-upstream=%s)\n"
                     % (SERVICE, args.host, args.port, args.llm_upstream or "disabled"))
    sys.stderr.flush()
    httpd.serve_forever()


if __name__ == "__main__":
    main()